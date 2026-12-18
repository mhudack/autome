"""Keep invite codes out of the access log (HUD-56).

The app no longer puts an invite code in a URL it requests: sign-in posts it
(POST /api/auth/login/start) and the page strips `?invite=` from the address
bar on load. Two requests still carry one, and neither is ours to change:
the first load of a shared link (`/?invite=CODE`, the format people already
have) and sign-ins from app builds and cached pages from before this. A code
is single-use and expires, but until it's spent it is a credential, so
uvicorn's access line records `invite=[redacted]` instead.

HUD-320: an email unsubscribe link (/api/mail/unsubscribe?a=…&c=…&t=…)
carries the recipient's address, base64url-encoded and so readable by anyone,
and the token that unsubscribes it. On that path `a` and `t` are redacted
too; `c`, the category, stays.

HUD-379: Linear's redirect back after a role's install
(/api/linear-agents/callback?code=…&state=…) carries the OAuth code and the
one-time state; both are redacted on that path.

HUD-443: an email address anywhere in the path or query string (a script's
`?email=` lookup, a pasted link) becomes `[email]`, raw or percent-encoded
(`%40`, `%2540`), and an `email=`, `e-mail=` or `user_email=` parameter's
value is redacted whatever it looks like. A path with a `%` is also decoded
once: if that shows an address or such a parameter the raw form hid
(`user%40example%2Ecom`), the line records the decoded path, redacted. Logs refer to people by user id. The handler-level scrubber in
services/secret_scrub.py masks addresses in every line too; this is the
access log's own pass, which keeps the line's shape.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote, unquote

from ..services.secret_scrub import mask_addresses

_INVITE = re.compile(r"([?&](?:invite|invite_code)=)[^&#\s]*", re.IGNORECASE)
# The older `?code=` form, read only on the two public pages (elsewhere
# `code` is an OAuth code, which isn't ours to rewrite here).
_CODE_ON_PUBLIC = re.compile(r"^(/(?:waitlist)?/?\?(?:[^#]*&)?code=)[^&#\s]*", re.IGNORECASE)
# HUD-41: a shared bio-age card's token is its only credential, in the path.
_CARD_TOKEN = re.compile(r"^(/(?:s|api/share/bio-age)/)[A-Za-z0-9_-]{22,64}", re.IGNORECASE)
_UNSUBSCRIBE_PATH = "/api/mail/unsubscribe"
_UNSUBSCRIBE_PARAMS = re.compile(r"([?&](?:a|t)=)[^&#\s]*", re.IGNORECASE)
_LINEAR_CALLBACK_PATH = "/api/linear-agents/callback"
_LINEAR_CALLBACK_PARAMS = re.compile(r"([?&](?:code|state)=)[^&#\s]*", re.IGNORECASE)
_NOT_PRINTABLE = re.compile(r"[^\x21-\x7e]")
_EMAIL_PARAM = re.compile(r"([?&](?:user[_-]?)?e-?mail=)[^&#\s]*", re.IGNORECASE)


def redact(path: str) -> str:
    out = _redact_once(path)
    if "%" in out:
        decoded = unquote(out)
        again = _redact_once(decoded)
        if again != decoded:
            # Decoding turns %0d%0a, %1b or a bidi override into the real
            # character, which would let a request forge a log line or plant
            # terminal escapes; anything that isn't printable ASCII goes back
            # to its %XX form.
            return _NOT_PRINTABLE.sub(lambda m: quote(m.group(), safe=""), again)
    return out


def _redact_once(path: str) -> str:
    path = _CARD_TOKEN.sub(r"\1[redacted]", path)
    if path.lower().startswith(_UNSUBSCRIBE_PATH):
        path = _UNSUBSCRIBE_PARAMS.sub(r"\1[redacted]", path)
    if path.lower().startswith(_LINEAR_CALLBACK_PATH):
        path = _LINEAR_CALLBACK_PARAMS.sub(r"\1[redacted]", path)
    if "mail=" in path.lower():
        path = _EMAIL_PARAM.sub(r"\1[redacted]", path)
    path = mask_addresses(path)
    return _CODE_ON_PUBLIC.sub(r"\1[redacted]", _INVITE.sub(r"\1[redacted]", path))


class InviteRedactor(logging.Filter):
    """uvicorn.access records carry (client, method, path, version, status)
    as args; only the path is rewritten, and only when it has a code or an
    address. Never raises: a filter that throws would drop the line."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            args = record.args
            if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
                low = args[2].lower()
                if ("invite" in low or "code=" in low or "@" in low or "%" in low
                        or "mail=" in low
                        or low.startswith(_UNSUBSCRIBE_PATH)
                        or low.startswith(_LINEAR_CALLBACK_PATH)):
                    record.args = args[:2] + (redact(args[2]),) + args[3:]
        except Exception:
            pass  # the handler's SecretScrubFilter still masks addresses
        return True


def install() -> None:
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, InviteRedactor) for f in log.filters):
        log.addFilter(InviteRedactor())
