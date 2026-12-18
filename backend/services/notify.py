"""Tell a person something: their phones, their browsers, else email (HUD-320).

    from backend.services.notify import notify
    notify(user_id, "gratitude_prompt",
           email_dedupe_key=f"gratitude_prompt:{user_id}:{local_date}")

Shared, not tied to any one feature: the gratitude prompt is the first
caller, and HUD-148's reminders are meant to be the next.

* A caller names a kind from KINDS and nothing else. Each kind's title, body,
  tap URL and email kind are fixed here, like the mail kinds
  (services/mail/kinds.py): push text reaches Apple, Google, Mozilla and
  Microsoft, so it carries no health data (CLAUDE.md, "Email"), and a
  registry a reviewer reads is how that is kept, not a comment at each call
  site. A new kind is an entry here, reviewed like a mail kind. There is no
  way to pass a title or a body.
* Every APNs device token (services/push.py) and every browser subscription
  (services/webpush.py) the person has gets the push. The phone app and the
  service worker both open `url` when the notification is tapped.
* If nothing was delivered (no registrations, or every send failed) and the
  kind has an email kind, the email goes through the outbox instead:
  enqueued and committed here, then the dispatcher is kicked after the
  commit (CLAUDE.md, "Email").
* Never raises into the caller, an unknown kind included (logged, nothing
  sent). Returns what happened:
  {"apns": devices that took it, "web": browsers that took it,
   "email": whether an email is queued to go}.

Logs carry the user id, the kind and the counts.
"""

from __future__ import annotations

from dataclasses import dataclass

import logging
from datetime import datetime, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PushKind:
    name: str
    title: str
    body: str
    url: str                       # a path on our own site, opened on tap
    email_kind: Optional[str] = None   # a mail kind (mail/kinds.py) to fall back to


KINDS: dict[str, PushKind] = {
    # The daily gratitude prompt (services/gratitude_prompts.py). The
    # question only; nothing anyone wrote.
    "gratitude_prompt": PushKind(
        "gratitude_prompt", title="Gratitude",
        body="What are you grateful for today?",
        url="/gratitude", email_kind="gratitude_prompt"),
    # The weekly digest (services/weekly_digest.py, HUD-43): a teaser that
    # opens the app. The numbers are in the email, never in the push. No email fallback: the digest email is queued on its own.
    "weekly_digest": PushKind(
        "weekly_digest", title="Your week", body="Your week is ready.", url="/"),
}


def _send_apns(user_id, title, body, url) -> int:
    from .push import send_push
    return int(send_push(user_id, title, body, {"url": url}) or 0)


def _send_web(user_id, title, body, url) -> int:
    from .webpush import send_web_push
    return int(send_web_push(user_id, title, body, url) or 0)


def _send_email(user_id, email_kind, email_context, dedupe_key) -> bool:
    from ..database import get_db_context
    from .mail import enqueue, kick_after_commit
    with get_db_context() as conn:
        person = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone()
        if not person or not person["email"]:
            return False
        queued = enqueue(conn, email_kind, person["email"], context=email_context or None,
                         dedupe_key=dedupe_key, user_id=user_id)
        conn.commit()
    if queued is None:
        # Already queued under this key (a retry): whatever it was, it stands.
        return False
    kick_after_commit()
    return queued.will_send


def notify(user_id: int, kind: str, *, email_dedupe_key: Optional[str] = None,
           send_apns: Callable = _send_apns, send_web: Callable = _send_web,
           send_email: Callable = _send_email) -> dict:
    """Push the kind's fixed message to every device and browser; email only
    if none took it. The send_* arguments are for the tests."""
    out = {"apns": 0, "web": 0, "email": False}
    k = KINDS.get(kind)
    if k is None:
        logger.error("notify: unknown kind %r for user %s; nothing sent", kind, user_id)
        return out
    title, body, url, email_kind = k.title, k.body, k.url, k.email_kind
    try:
        out["apns"] = int(send_apns(user_id, title, body, url) or 0)
    except Exception as e:  # noqa: BLE001
        logger.error("notify: %s apns failed for user %s: %s", kind, user_id, type(e).__name__)
    try:
        out["web"] = int(send_web(user_id, title, body, url) or 0)
    except Exception as e:  # noqa: BLE001
        logger.error("notify: %s web push failed for user %s: %s", kind, user_id, type(e).__name__)
    if out["apns"] + out["web"] == 0 and email_kind:
        key = email_dedupe_key or (
            f"{email_kind}:{user_id}:{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M')}")
        try:
            out["email"] = bool(send_email(user_id, email_kind, None, key))
        except Exception as e:  # noqa: BLE001
            logger.error("notify: %s email fallback failed for user %s: %s", kind, user_id, type(e).__name__)
    logger.info("notify: %s user %s apns=%d web=%d email=%s", kind, user_id, out["apns"], out["web"], out["email"])
    return out


def channels(result: dict) -> str:
    """The ledger's record of where it went: "apns,web", "email", "none"."""
    got = [c for c in ("apns", "web") if result.get(c)]
    if result.get("email"):
        got.append("email")
    return ",".join(got) or "none"
