"""Unsubscribe links for the kinds that carry a category (HUD-320; design
noted on HUD-43). Policy: CLAUDE.md, "Email" (reminders and the digest carry
an unsubscribe; account and security notices never do).

A category kind's message carries:

* a visible link, `${unsubscribe_url}` in its templates;
* `List-Unsubscribe: <that url>` and `List-Unsubscribe-Post:
  List-Unsubscribe=One-Click` (RFC 8058), so a mail client's own button
  unsubscribes with one POST and no page.

The URL names the address (base64url: an encoding, not a secret, so anyone
holding the link can read the address back; the access log redacts `a=` and
`t=` on this path, middleware/log_redaction.py), the category, and a token: an HMAC-SHA256 over (address,
category) under a key derived from JWT_SECRET_KEY with its own label, the
way utils/oauth_binding.py derives its keys, so the token can't be confused
with any other MAC made from the same secret. No state: nothing to store per
message, and a link keeps working for as long as the secret does. Tokens
have no expiry on purpose: CAN-SPAM needs an unsubscribe to work for at
least 30 days after the message, and an old reminder found months later
should still work (test_mail_unsubscribe.py pins it). Rotating
JWT_SECRET_KEY voids old links, which then answer "link not valid" and the
person can still unsubscribe from Settings or by replying.

POST records the opt-out in email_preferences (m167), which `enqueue`
already honors. GET never changes anything (link scanners fetch every link
in a message); it shows a page with one button that POSTs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Optional
from urllib.parse import urlencode

from .render import site_url

PATH = "/api/mail/unsubscribe"
_LABEL = b"hh-mail-unsubscribe\x00"


def _key() -> bytes:
    from ...auth.config import auth_config
    return hashlib.sha256(_LABEL + auth_config.jwt_secret_key.encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def categories() -> frozenset:
    from .kinds import KINDS
    return frozenset(k.category for k in KINDS.values() if k.category)


def token(address: str, category: str) -> str:
    msg = b"unsubscribe\x00" + address.encode() + b"\x00" + category.encode()
    return _b64(hmac.new(_key(), msg, hashlib.sha256).digest())


def url(address: str, category: str) -> str:
    q = urlencode({"a": _b64(address.encode()), "c": category, "t": token(address, category)})
    return f"{site_url()}{PATH}?{q}"


def headers(link: str) -> dict:
    return {"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


def verify(a: Optional[str], c: Optional[str], t: Optional[str]) -> Optional[str]:
    """The address, when (a, c, t) is a link we made for a category that
    exists; None otherwise. Never raises."""
    if not (isinstance(a, str) and isinstance(c, str) and isinstance(t, str)):
        return None
    if len(a) > 400 or len(t) > 100 or c not in categories():
        return None
    try:
        address = _unb64(a).decode("utf-8")
        from .outbox import normalize_address
        if normalize_address(address) != address:
            return None
    except Exception:  # noqa: BLE001
        return None
    if not hmac.compare_digest(token(address, c).encode(), t.encode()):
        return None
    return address


def record(conn, address: str, category: str, source: str = "one_click") -> None:
    """Opt the address out of the category. Idempotent; the caller commits.
    The user id is the account's that has this address, if any."""
    who = conn.execute("SELECT id FROM users WHERE lower(email) = %s LIMIT 1", (address,)).fetchone()
    user_id = who["id"] if who else None
    conn.execute(
        "INSERT INTO email_preferences (user_id, address, category, source) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (address, category) DO NOTHING",
        (user_id, address, category, source))
    if category == "digest" and user_id is not None:
        # The Settings switch and the email's link are one choice (HUD-43):
        # the push stops too.
        conn.execute(
            "INSERT INTO user_preferences (user_id, key, value, updated_at) "
            "VALUES (%s, 'digest.enabled', 'false'::jsonb, CURRENT_TIMESTAMP) "
            "ON CONFLICT (user_id, key) DO UPDATE SET value = 'false'::jsonb, updated_at = CURRENT_TIMESTAMP",
            (user_id,))
