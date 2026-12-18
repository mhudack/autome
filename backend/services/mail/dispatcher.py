"""Sending what's due in the outbox.

    python -m backend.services.mail.dispatcher     # once, from a shell with the app's env

In production it runs two ways: right after a commit that queued mail
(outbox.kick_after_commit), and every minute from cron through the app
(POST /api/internal/email/dispatch, scripts/email-dispatch.sh — cron has
none of the app's environment, so it asks the app instead of importing it).

One pass:

1. Rows stuck in 'sending' past STALE_SECONDS lost their sender. If
   `send_started_at` is empty the row was claimed but never handed to the
   provider (a reload mid-batch), so it goes back to 'pending'. If it is set,
   the provider may have it: that is an unknown outcome.
2. Due 'pending' rows are claimed with FOR UPDATE SKIP LOCKED and marked
   'sending' in a short transaction, so two dispatchers never take the same
   row and no lock is held across a network call.
3. Each row is marked started (committed), sent, and its outcome recorded in
   its own transaction.

Every write after the claim is fenced on (status = 'sending', attempts = the
claim's count). A claim increments attempts, so if a slow sender's row was
recovered and claimed again by someone else, the slow sender's writes match
nothing and it stands down instead of sending a second copy.

Outcomes (providers.py): sent → 'sent'. retry (429, 5xx, never connected) →
back to 'pending' with exponential backoff, 'failed' after MAX_ATTEMPTS.
failed (other 4xx) → 'failed' at once. unknown (timeout after the request
went out) → 'pending' again only for kinds marked retry_unknown (digest
type), otherwise 'unknown' for good: a security notice is never sent twice.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from .kinds import KINDS
from .providers import Message, Provider, SendResult, get_provider

logger = logging.getLogger(__name__)

BASE_DELAY = 60          # seconds before the first retry
MAX_DELAY = 3600         # backoff cap
MAX_ATTEMPTS = 8         # then 'failed'
STALE_SECONDS = 15 * 60  # a 'sending' row untouched this long lost its sender
BATCH = 50
HARD_BOUNCE_DAYS = 730   # a hard-bounce suppression lifts after 24 months


def backoff_seconds(attempts: int, retry_after: Optional[float] = None) -> int:
    """Delay before the next try, after `attempts` tries so far (≥1)."""
    delay = BASE_DELAY * (2 ** max(0, attempts - 1))
    if retry_after:
        delay = max(delay, retry_after)
    return int(min(MAX_DELAY, delay))


@dataclass
class Decision:
    status: str
    delay: Optional[int] = None          # seconds until next attempt, when pending
    error: Optional[str] = None
    message_id: Optional[str] = None
    suppress_reason: Optional[str] = None


def decide(kind: str, attempts: int, result: SendResult) -> Decision:
    """Pure: what a send outcome means for the row."""
    k = KINDS.get(kind)
    if result.outcome == "sent":
        return Decision("sent", message_id=result.message_id, error=result.error)
    if result.outcome == "suppressed":
        return Decision("suppressed", error=result.error, suppress_reason=result.suppress_reason)
    if result.outcome == "failed":
        return Decision("failed", error=result.error, suppress_reason=result.suppress_reason)
    if result.outcome == "retry":
        if attempts >= MAX_ATTEMPTS:
            return Decision("failed", error=f"gave up after {attempts} attempts: {result.error}")
        return Decision("pending", delay=backoff_seconds(attempts, result.retry_after), error=result.error)
    # unknown, or anything unrecognized
    if k is not None and k.retry_unknown and attempts < MAX_ATTEMPTS:
        return Decision("pending", delay=backoff_seconds(attempts), error=f"unknown: {result.error}")
    return Decision("unknown", error=result.error)


def record(conn, row_id: int, attempts: int, address: str, provider_name: Optional[str],
           d: Decision) -> bool:
    """Write an outcome. Fenced on the claim: returns False (and writes
    nothing) if the row is no longer this claim's."""
    row = conn.execute(
        "UPDATE email_outbox SET status = %s, last_error = %s, provider = COALESCE(%s, provider), "
        "provider_message_id = COALESCE(%s, provider_message_id), "
        "next_attempt_at = CASE WHEN %s::int IS NULL THEN next_attempt_at "
        "                       ELSE now() + make_interval(secs => %s::int) END, "
        "sent_at = CASE WHEN %s = 'sent' THEN now() ELSE sent_at END, "
        "updated_at = now() WHERE id = %s AND status = 'sending' AND attempts = %s RETURNING id",
        (d.status, d.error, provider_name, d.message_id, d.delay, d.delay, d.status, row_id,
         attempts)).fetchone()
    if not row:
        return False
    if d.suppress_reason:
        suppress(conn, address, d.suppress_reason, "send")
    return True


def suppress(conn, address: str, reason: str, source: str) -> None:
    """Never mail this address again — for 24 months after a hard bounce
    (mailboxes get re-created), for good after a complaint. A complaint is
    never downgraded to an expiring suppression by a later bounce."""
    days = None if reason == "complaint" else HARD_BOUNCE_DAYS
    conn.execute(
        "INSERT INTO email_suppressions (address, reason, source, expires_at) "
        "VALUES (lower(%s), %s, %s, CASE WHEN %s::int IS NULL THEN NULL "
        "                                ELSE now() + make_interval(days => %s::int) END) "
        "ON CONFLICT (address) DO UPDATE SET "
        "reason = CASE WHEN email_suppressions.reason = 'complaint' THEN 'complaint' ELSE EXCLUDED.reason END, "
        "source = CASE WHEN email_suppressions.reason = 'complaint' THEN email_suppressions.source "
        "              ELSE EXCLUDED.source END, "
        "expires_at = CASE WHEN email_suppressions.reason = 'complaint' THEN NULL "
        "                  ELSE EXCLUDED.expires_at END",
        (address, reason, source, days, days))


def recover_stale(conn) -> int:
    rows = conn.execute(
        "SELECT id, kind, attempts, to_address, send_started_at FROM email_outbox "
        "WHERE status = 'sending' AND updated_at < now() - make_interval(secs => %s) "
        "ORDER BY id FOR UPDATE SKIP LOCKED",
        (STALE_SECONDS,)).fetchall()
    for r in rows:
        if r["send_started_at"] is None:
            # Claimed, never handed over: nothing went out. Back in line. The
            # attempt stays counted, which is what fences the lost sender.
            conn.execute(
                "UPDATE email_outbox SET status = 'pending', updated_at = now() "
                "WHERE id = %s AND status = 'sending'", (r["id"],))
            logger.warning("email: outbox=%s kind=%s claimed but never sent -> pending",
                           r["id"], r["kind"])
            continue
        d = decide(r["kind"], r["attempts"], SendResult("unknown", error="sender lost mid-send"))
        record(conn, r["id"], r["attempts"], r["to_address"], None, d)
        logger.warning("email: outbox=%s kind=%s stale in sending -> %s", r["id"], r["kind"], d.status)
    conn.commit()
    return len(rows)


def claim(conn, limit: int = BATCH) -> list:
    rows = conn.execute(
        "UPDATE email_outbox SET status = 'sending', attempts = attempts + 1, "
        "send_started_at = NULL, updated_at = now() "
        "WHERE id IN (SELECT id FROM email_outbox WHERE status = 'pending' "
        "             AND next_attempt_at <= now() ORDER BY next_attempt_at, id "
        "             LIMIT %s FOR UPDATE SKIP LOCKED) "
        "RETURNING id, kind, to_address, from_address, reply_to, subject, html, text, headers, attempts, "
        "user_id, dedupe_key",
        (limit,)).fetchall()
    conn.commit()
    return rows


def mark_started(conn, row_id: int, attempts: int) -> bool:
    """Committed before the provider call. False: the row isn't ours any more."""
    row = conn.execute(
        "UPDATE email_outbox SET send_started_at = now(), updated_at = now() "
        "WHERE id = %s AND status = 'sending' AND attempts = %s AND send_started_at IS NULL "
        "RETURNING id", (row_id, attempts)).fetchone()
    conn.commit()
    return bool(row)


def send_one(conn, provider: Provider, row) -> Optional[Decision]:
    """Send one claimed row. None if the claim was lost before sending."""
    from .outbox import is_suppressed, opted_out
    k = KINDS.get(row["kind"])
    rid, attempts = row["id"], row["attempts"]
    # The address may have bounced or complained since this was queued.
    if is_suppressed(conn, row["to_address"]):
        d = Decision("suppressed", error="address suppressed before send")
    elif k is not None and k.category and opted_out(conn, row["to_address"], k.category):
        d = Decision("suppressed", error=f"unsubscribed from {k.category}")
    elif k is not None and k.before_send is not None and (change := k.before_send(conn, dict(row))):
        # The kind's last look (support_reply_thread: is the person still
        # opted in?). It may have rewritten the row to another kind.
        if change.get("drop") == "claim lost":
            logger.warning("email: outbox=%s claim lost before send; not sending", rid)
            return None
        if "drop" in change:
            d = Decision("suppressed", error=change["drop"])
        else:
            return send_one(conn, provider, {**dict(row), **change})
    else:
        if not mark_started(conn, rid, attempts):
            logger.warning("email: outbox=%s claim lost before send; not sending", rid)
            return None
        msg = Message(outbox_id=rid, kind=row["kind"], to=row["to_address"],
                      from_=row["from_address"], reply_to=row["reply_to"], subject=row["subject"],
                      html=row["html"], text=row["text"], headers=dict(row["headers"] or {}))
        try:
            result = provider.send(msg)
        except Exception as e:  # noqa: BLE001 — a provider bug: outcome unknown
            logger.exception("email: provider raised for outbox=%s", rid)
            result = SendResult("unknown", error=f"provider raised {type(e).__name__}")
        d = decide(row["kind"], attempts, result)
    if d.status == "suppressed" and k is not None and k.own_address:
        # Not sent, so it keeps no copy of the person's numbers.
        conn.execute("UPDATE email_outbox SET html = '', text = '' WHERE id = %s AND status = 'sending' "
                     "AND attempts = %s", (rid, attempts))
    if not record(conn, rid, attempts, row["to_address"], provider.name, d):
        logger.warning("email: outbox=%s claim lost before its outcome (%s) was recorded", rid, d.status)
    conn.commit()
    logger.info("email: outbox=%s kind=%s attempt=%s -> %s", rid, row["kind"], attempts, d.status)
    return d


def dispatch(get_conn=None, provider: Optional[Provider] = None, limit: int = BATCH,
             max_batches: int = 10) -> dict:
    """One pass. Returns counts by resulting status."""
    if get_conn is None:
        from ...database import get_db_context as get_conn
    provider = provider or get_provider()
    counts: dict = {}
    from .. import db_context
    with db_context.cross_user("mail.dispatch"), get_conn() as conn:
        stale = recover_stale(conn)
        if stale:
            counts["stale"] = stale
        for _ in range(max_batches):
            rows = claim(conn, limit)
            unsent = [(r["id"], r["attempts"]) for r in rows]
            try:
                for row in rows:
                    d = send_one(conn, provider, row)
                    unsent.pop(0)
                    status = d.status if d else "lost"
                    counts[status] = counts.get(status, 0) + 1
            except Exception:
                # Rows claimed but never handed to the provider go back as
                # they were. The row in flight when this raised is left to
                # recover_stale, which can tell from send_started_at whether
                # it reached the provider.
                release(conn, unsent[1:])
                raise
            if len(rows) < limit:
                break
    return counts


def release(conn, claims: list) -> None:
    """Hand back claimed rows never given to the provider. `claims` is
    [(id, attempts)] as claimed; fenced like record(), so a row someone else
    has since reclaimed is left alone."""
    if not claims:
        return
    try:
        conn.rollback()
        for rid, attempts in claims:
            conn.execute(
                "UPDATE email_outbox SET status = 'pending', attempts = GREATEST(attempts - 1, 0), "
                "updated_at = now() WHERE id = %s AND status = 'sending' AND attempts = %s "
                "AND send_started_at IS NULL",
                (rid, attempts))
        conn.commit()
    except Exception:  # noqa: BLE001
        logger.exception("email: could not release %d claimed rows", len(claims))


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    from ..secret_scrub import install_log_scrubbing
    install_log_scrubbing()
    print(dispatch())
    sys.exit(0)
