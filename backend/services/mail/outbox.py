"""Writing mail into the outbox, and waking the dispatcher afterwards.

    with get_db_context() as conn:
        ... the change ...
        mail.enqueue(conn, "waitlist_approved", address, dedupe_key=f"approval:{id}")
        conn.commit()
    mail.kick_after_commit()

`enqueue` renders the message and INSERTs it in the CALLER's transaction,
so mail exists if and only if the change that caused it committed. It never
sends. `kick_after_commit` wakes the dispatcher in a background thread once
the caller has committed: called inside the transaction it would either find
nothing (the row isn't visible yet) or, worse, mail about a change that then
rolled back. The every-minute cron run picks up anything a kick missed.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import threading
import unicodedata
from typing import NamedTuple, Optional

from . import unsubscribe
from .kinds import get_kind
from .render import from_address, render, reply_to_address

logger = logging.getLogger(__name__)

_DEFAULT = object()
_ADDRESS_RE = re.compile(r"^[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\]+$")


_LABEL_RE = re.compile(r"^[^.\-][^.]*(?<!-)$")


def normalize_address(addr: str) -> str:
    """One bare address, lowercased. Refuses anything that could become a
    second recipient or a header (a comma, a newline, angle brackets),
    invisible or control characters (Unicode Cc and Cf: zero-width joiners,
    bidi overrides, DEL), consecutive or edge dots, and domain labels that
    start or end with a hyphen."""
    a = (addr or "").strip().lower()
    if not a or len(a) > 254 or not _ADDRESS_RE.match(a):
        raise ValueError("not a single email address")
    if any(unicodedata.category(ch) in ("Cc", "Cf") or ch == "\x7f" for ch in a):
        raise ValueError("control or invisible character in address")
    local, domain = a.rsplit("@", 1)
    if ".." in a or local.startswith(".") or local.endswith("."):
        raise ValueError("misplaced dot in address")
    if not all(label and _LABEL_RE.match(label) for label in domain.split(".")):
        raise ValueError("bad domain label in address")
    return a


def is_suppressed(conn, address: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM email_suppressions WHERE address = %s "
        "AND (expires_at IS NULL OR expires_at > now())", (address,)).fetchone()
    return bool(row)


def opted_out(conn, address: str, category: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM email_preferences WHERE address = %s AND category = %s",
        (address, category)).fetchone()
    return bool(row)


class Enqueued(NamedTuple):
    id: int
    status: str          # 'pending' (it will be sent) or 'suppressed'

    @property
    def will_send(self) -> bool:
        return self.status == "pending"


def enqueue(conn, kind: str, to: str, context: Optional[dict] = None, dedupe_key: str = "",
            user_id: Optional[int] = None, reply_to=_DEFAULT) -> Optional[Enqueued]:
    """Queue one message. Returns (outbox id, status), or None when the
    dedupe key already exists (queued before; nothing changes).

    A suppressed address (hard bounce, complaint) or an opted-out category
    is still written, as status 'suppressed', so the record shows the
    message was due and why it didn't go. Raises ValueError for an unusable
    address, an unknown kind or context keys the kind doesn't allow."""
    k = get_kind(kind)
    if not dedupe_key or not isinstance(dedupe_key, str):
        raise ValueError("dedupe_key is required")
    address = normalize_address(to)
    # HUD-240: the team's agents are users rows with reserved .invalid
    # addresses. Nothing is ever mailed to one, or on one's behalf.
    if address.rstrip(".").endswith(".invalid"):
        raise ValueError("not a deliverable address (.invalid)")
    if user_id is not None:
        who = conn.execute("SELECT kind FROM users WHERE id = %s", (user_id,)).fetchone()
        if who is not None and who["kind"] not in (None, "person"):
            raise ValueError("agents are never mailed")
    if k.own_address:
        # A kind that carries the person's own data goes to the account's own
        # address and nowhere else (weekly_digest, HUD-43).
        own = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone() if user_id else None
        if not own or (own["email"] or "").strip().lower() != address:
            raise ValueError(f"{kind}: only to the account's own address")
    unsubscribe_link = None
    if k.category:
        unsubscribe_link = unsubscribe.url(address, k.category)
    rendered = render(kind, context, unsubscribe_url=unsubscribe_link) if unsubscribe_link else render(kind, context)
    reply = reply_to_address() if reply_to is _DEFAULT else reply_to

    status, last_error = "pending", None
    if is_suppressed(conn, address):
        status, last_error = "suppressed", "address suppressed at enqueue"
    elif k.category and opted_out(conn, address, k.category):
        status, last_error = "suppressed", f"unsubscribed from {k.category}"

    # A kind with a category carries one-click List-Unsubscribe headers and
    # the same link in its body (mail/unsubscribe.py, RFC 8058). Account and
    # security notices carry neither (CLAUDE.md, "Email").
    headers: dict = unsubscribe.headers(unsubscribe_link) if unsubscribe_link else {}

    if k.own_address and status == "suppressed":
        # Never to be sent, so it keeps no copy of the person's numbers.
        rendered = dataclasses.replace(rendered, html="", text="")

    row = conn.execute(
        "INSERT INTO email_outbox (user_id, kind, to_address, from_address, reply_to, subject, "
        "html, text, headers, dedupe_key, status, last_error) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s) "
        "ON CONFLICT (dedupe_key) DO NOTHING RETURNING id",
        (user_id, kind, address, from_address(), reply, rendered.subject, rendered.html,
         rendered.text, json.dumps(headers), dedupe_key, status, last_error)).fetchone()
    if not row:
        logger.info("email: kind=%s already queued (dedupe)", kind)
        return None
    logger.info("email: queued outbox=%s kind=%s status=%s", row["id"], kind, status)
    return Enqueued(row["id"], status)


# ─── The post-commit kick ─────────────────────────────────────────────

_kick_lock = threading.Lock()
_kick_running = False
_kick_again = False


def _kick_loop():
    global _kick_running, _kick_again
    from .dispatcher import dispatch
    while True:
        with _kick_lock:
            _kick_again = False
        try:
            dispatch()
        except Exception:  # noqa: BLE001
            logger.exception("email: kicked dispatch failed; cron will retry")
        with _kick_lock:
            if not _kick_again:
                _kick_running = False
                return


def kick_after_commit() -> None:
    """Wake the dispatcher in a background thread. Call AFTER commit. Never
    raises and never blocks the request. One thread at a time; a kick that
    lands while one runs makes it go round once more."""
    global _kick_running, _kick_again
    if os.environ.get("EMAIL_KICK", "1") == "0":
        return
    try:
        with _kick_lock:
            if _kick_running:
                _kick_again = True
                return
            _kick_running = True
        from .. import db_context
        db_context.spawn(_kick_loop, name="email-kick")
    except Exception:  # noqa: BLE001
        with _kick_lock:
            _kick_running = False
        logger.exception("email: kick failed to start; cron will pick it up")
