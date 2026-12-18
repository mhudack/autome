"""Support replies emailed in full: the person's opt-in (HUD-118).

By default an operator's reply emails the person a notice (`support_reply`):
there is a reply, here is the link. A person who opts in gets
`support_reply_thread` instead: the reply and their earlier messages, which
may hold health data. CLAUDE.md ("Email") allows full content by email only
as a separate, explicit opt-in per person with its own consent, so:

* Off unless the person turned it on from their own app session, the web
  cookie or the iOS app's token (routers/support.py, the same gate as
  sending a request), and from the web cookie only with the CSRF check
  that sending a draft takes (S12). An AI connector's token can't turn it
  on; any of the person's credentials can turn it off.
* Each consent records the wording version it was given under
  (CONSENT_VERSION). A consent under an older wording doesn't count: a new
  wording means asking again.
* Checked twice: when the reply is queued (which kind to render), and again
  just before the dispatcher hands the message to the provider
  (`recheck_before_send`). A full email queued before the person turned it
  off is rewritten in place to the notice, which also clears the text from
  the outbox, and the notice is what goes.

No database writes outside the person's own rows and the one outbox row
being sent. Never imports services/support (screenshots need PIL; the
dispatcher must not).
"""

from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

# Bump this when the wording changes; everyone's consent then lapses until
# they agree to the new text. The frontend shows CONSENT_WORDING verbatim
# (GET /api/support/email-preference returns it), so there is one copy.
# v2 (privacy counsel's re-review): first person throughout, names the
# provider's operator, and says where to turn it off.
CONSENT_VERSION = "support-email-full-v2"
CONSENT_WORDING = ("Email me replies in full, including my earlier messages in the thread. "
                   "Anyone with access to my inbox can read them, and they pass through "
                   "Autome's email provider. I can turn this off in Settings.")

_REPLY_KEY = re.compile(r"^support:reply:(\d+)$")


def status(conn, user_id: int) -> dict:
    """The person's current setting, for the support form and Settings."""
    r = conn.execute(
        "SELECT consent_version, consented_at FROM support_email_consents "
        "WHERE user_id = %s AND withdrawn_at IS NULL", (user_id,)).fetchone()
    r = dict(r) if r else None
    on = bool(r and r["consent_version"] == CONSENT_VERSION)
    at = r["consented_at"] if on else None
    return {"enabled": on,
            "consented_at": at.isoformat() if hasattr(at, "isoformat") else at,
            "version": CONSENT_VERSION, "wording": CONSENT_WORDING}


def enabled(conn, user_id: Optional[int]) -> bool:
    if not user_id:
        return False
    user_id = int(user_id)
    r = conn.execute(
        "SELECT 1 FROM support_email_consents WHERE user_id = %s AND withdrawn_at IS NULL "
        "AND consent_version = %s", (user_id, CONSENT_VERSION)).fetchone()
    return bool(r)


def set_enabled(conn, user_id: int, on: bool, version: Optional[str] = None) -> dict:
    """Turn it on (with the version of the wording the person saw, which
    must be the current one) or off. Idempotent. Commits."""
    try:
        conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (11800, int(user_id)))
        live = conn.execute(
            "SELECT id, consent_version FROM support_email_consents "
            "WHERE user_id = %s AND withdrawn_at IS NULL FOR UPDATE", (user_id,)).fetchone()
        live = dict(live) if live else None
        if on:
            if version != CONSENT_VERSION:
                raise ValueError("stale_wording")
            if live and live["consent_version"] == CONSENT_VERSION:
                conn.commit()
                return status(conn, user_id)
            if live:
                conn.execute("UPDATE support_email_consents SET withdrawn_at = now() WHERE id = %s",
                             (live["id"],))
            conn.execute("INSERT INTO support_email_consents (user_id, consent_version) VALUES (%s, %s)",
                         (user_id, CONSENT_VERSION))
        elif live:
            conn.execute("UPDATE support_email_consents SET withdrawn_at = now() WHERE id = %s",
                         (live["id"],))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("support email: user %s %s", user_id, "opted in" if on else "opted out")
    return status(conn, user_id)


def kind_for(conn, user_id: int) -> str:
    """Which email an operator's reply sends this person."""
    return "support_reply_thread" if enabled(conn, user_id) else "support_reply"


def recheck_before_send(conn, row) -> Optional[dict]:
    """The dispatcher's last look at a claimed support_reply_thread row.

    Returns None to send it as queued (the person is still opted in). If
    they aren't, rewrites the row in place to the `support_reply` notice,
    fenced on the claim like every dispatcher write, commits, and returns
    the new {kind, subject, html, text}. Returns {"drop": reason} if the
    notice can't be built (the message is gone), having cleared the row's
    html and text under the same fence, or {"drop": "claim lost"}."""
    from .mail.render import render

    if enabled(conn, row.get("user_id")):
        return None
    m = _REPLY_KEY.match(row.get("dedupe_key") or "")
    msg = None
    if m and row.get("user_id"):
        uid = int(row["user_id"])
        msg = conn.execute("SELECT request_id FROM support_messages WHERE id = %s AND user_id = %s",
                           (int(m.group(1)), uid)).fetchone()
    if not msg:
        # Nothing to send, and the text mustn't wait 30 days for retention:
        # clear it now, fenced on the claim like the rewrite below.
        done = conn.execute(
            "UPDATE email_outbox SET html = '', text = '', updated_at = now() "
            "WHERE id = %s AND status = 'sending' AND attempts = %s AND send_started_at IS NULL "
            "RETURNING id", (row["id"], row["attempts"])).fetchone()
        conn.commit()
        if not done:
            return {"drop": "claim lost"}
        return {"drop": "no opt-in, and the reply it was for is gone"}
    r = render("support_reply", {"request_id": int(dict(msg)["request_id"])})
    done = conn.execute(
        "UPDATE email_outbox SET kind = 'support_reply', subject = %s, html = %s, text = %s, "
        "updated_at = now() WHERE id = %s AND status = 'sending' AND attempts = %s "
        "AND send_started_at IS NULL RETURNING id",
        (r.subject, r.html, r.text, row["id"], row["attempts"])).fetchone()
    conn.commit()
    if not done:
        return {"drop": "claim lost"}
    logger.info("email: outbox=%s support_reply_thread -> support_reply (no opt-in at send)", row["id"])
    return {"kind": "support_reply", "subject": r.subject, "html": r.html, "text": r.text}
