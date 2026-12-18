"""Single-user mode for self-hosting (HUD-448).

`FULLDNA_SINGLE_USER=1` swaps Google sign-in for one local login: the
secret in `FULLDNA_ADMIN_TOKEN`, traded at `POST /api/auth/local/login` for
the ordinary session cookie. One account exists, created at startup, and it
is the only person any credential may resolve to.

Off unless the variable is exactly 1/true/yes. Everything here reads the
environment at call time, so a test can flip it and flipping it back leaves
nothing behind.

The mode refuses to start on Fly (a hosted, multi-tenant deployment must
never run with one shared secret as its only gate) and with a missing or
short secret. Waitlist, invites, the operator and agent surfaces and the
Google sign-in routes answer 404 (`is_hidden`, enforced by middleware in
main.py), so the hosted product's multi-tenant machinery is not reachable.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

MIN_SECRET_CHARS = 32
# A placeholder identity, not a mailbox: nothing is ever sent to it.
_OWNER_HOST = "fulldna.local"
DEFAULT_OWNER_EMAIL = f"owner@{_OWNER_HOST}"

# Prefixes (and everything under them) that answer 404 in this mode: the
# hosted product's multi-tenant surfaces, and the Google sign-in flows.
HIDDEN_PREFIXES = (
    "/api/demo",
    "/api/mail",
    "/api/waitlist",
    "/api/invites",
    "/api/admin",
    "/api/operator",
    "/api/support",
    "/api/webhooks",
    "/api/internal",
    "/api/auth/login",
    "/api/auth/callback",
    "/api/auth/mobile",
)


class SingleUserConfigError(RuntimeError):
    """The mode was asked for with a configuration it refuses to run on."""


def enabled() -> bool:
    return os.getenv("FULLDNA_SINGLE_USER", "").strip().lower() in ("1", "true", "yes")


def owner_email() -> str:
    return (os.getenv("FULLDNA_OWNER_EMAIL", "").strip() or DEFAULT_OWNER_EMAIL).lower()


def is_hidden(path: str) -> bool:
    """Whether this path answers 404 in single-user mode (mode on assumed)."""
    return any(path == p or path.startswith(p + "/") for p in HIDDEN_PREFIXES)


def check_startup() -> None:
    """Raise if the mode is on and the process must not run it. Called while
    main.py is imported, so a bad configuration stops the server from
    starting rather than starting open."""
    if not enabled():
        return
    if os.getenv("FLY_APP_NAME") or os.getenv("FLY_MACHINE_ID"):
        raise SingleUserConfigError(
            "FULLDNA_SINGLE_USER is for self-hosting and refuses to run on Fly")
    secret = os.getenv("FULLDNA_ADMIN_TOKEN", "").strip()
    if len(secret) < MIN_SECRET_CHARS:
        raise SingleUserConfigError(
            f"FULLDNA_SINGLE_USER needs FULLDNA_ADMIN_TOKEN of at least "
            f"{MIN_SECRET_CHARS} characters")


def secret_matches(candidate: Optional[str]) -> bool:
    """Constant-time comparison against FULLDNA_ADMIN_TOKEN. False when the
    mode is off or the secret is unusable, whatever the candidate is."""
    if not enabled():
        return False
    secret = os.getenv("FULLDNA_ADMIN_TOKEN", "").strip()
    if len(secret) < MIN_SECRET_CHARS or not candidate:
        return False
    a = hashlib.sha256(candidate.strip().encode("utf-8")).digest()
    b = hashlib.sha256(secret.encode("utf-8")).digest()
    return hmac.compare_digest(a, b)


# Failed logins, counted across every caller. The per-caller rate limit keys
# on X-Forwarded-For, which a server with no proxy in front lets the caller
# choose, so it cannot be the only brake on guessing the one secret.
FAILED_LOGIN_LIMIT = 20
FAILED_LOGIN_WINDOW_S = 60.0
_failures: list = []
_failures_lock = threading.Lock()


def login_locked(now: Optional[float] = None) -> bool:
    """Whether too many wrong guesses have landed in the last minute."""
    now = time.monotonic() if now is None else now
    with _failures_lock:
        _failures[:] = [t for t in _failures if now - t < FAILED_LOGIN_WINDOW_S]
        return len(_failures) >= FAILED_LOGIN_LIMIT


def note_failed_login(now: Optional[float] = None) -> None:
    now = time.monotonic() if now is None else now
    with _failures_lock:
        _failures.append(now)


def reset_failed_logins() -> None:
    with _failures_lock:
        _failures.clear()


def is_owner(*addresses: Optional[str]) -> bool:
    """Whether every given address is the one account's. In this mode that is
    the only person `_admitted` lets through."""
    want = owner_email()
    given = [a for a in addresses if a]
    return bool(given) and all(a.strip().lower() == want for a in given)


def ensure_account() -> None:
    """Create the one account on first start; later starts change nothing."""
    if not enabled():
        return
    from ..database import get_db_context
    from ..auth.dependencies import record_identity
    email = owner_email()
    from . import db_context
    with db_context.auth_bound(email=email, source="server_config"):
        with get_db_context() as conn:
            conn.execute(
                "INSERT INTO users (email, name, picture, last_login) "
                "VALUES (%s, %s, '', NOW()) ON CONFLICT (email) DO NOTHING",
                (email, "Owner"))
            conn.commit()
        record_identity(email, name="Owner", email_verified=True)
    logger.info("single-user mode: account ready")
