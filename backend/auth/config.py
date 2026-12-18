"""Authentication configuration."""

import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Set

logger = logging.getLogger(__name__)

# How long a read of access_grants is trusted. Every authenticated request
# asks is_email_allowed (`_admitted`), so this is what keeps the gate off the
# database — and it is also how long a revocation can take to land.
GRANTS_TTL_S = 60.0


def load_access_grants(*, revoked_only: bool = False) -> Set[str]:
    """Lowercase emails with a live (unrevoked) grant — or, when `revoked_only`
    is True (for OPEN_SIGNUPS), addresses that have a revoked grant and no
    newer live grant. Raises if the table can't be read — the caller decides
    what an unreadable gate means."""
    from ..database import get_db_context
    from ..services import db_context
    with db_context.cross_user("auth.allowlist"), get_db_context() as conn:
        if not revoked_only:
            rows = conn.execute(
                "SELECT lower(email) AS email FROM access_grants WHERE revoked_at IS NULL"
            ).fetchall()
            return {r["email"] for r in rows}
        rows = conn.execute(
            "SELECT lower(email) AS email, revoked_at FROM access_grants"
        ).fetchall()
    live = {r["email"] for r in rows if r["revoked_at"] is None}
    return {r["email"] for r in rows if r["revoked_at"] is not None} - live


def _load_revoked_grants() -> Set[str]:
    return load_access_grants(revoked_only=True)


@dataclass
class AuthConfig:
    """Authentication configuration loaded from environment."""

    # Google OAuth
    google_client_id: str
    google_client_secret: str
    google_redirect_uri: str

    # Allowed users (email whitelist)
    allowed_users: List[str]

    # Google OAuth client ids besides `google_client_id` that may present an
    # ID token — a native app registered as its own client has its own
    # audience. Empty means only the web client's tokens are accepted, which
    # is the safe default. Its one reader, /api/auth/mobile/token, was retired
    # in HUD-105; the check stays for whatever verifies an ID token next.
    extra_google_audiences: List[str]

    # Who may drive the server-side Claude session and rewrite its
    # credentials. A strict subset of allowed_users: signing in is not the
    # same permission as operating the machine.
    operators: List[str]

    # JWT settings
    jwt_secret_key: str
    # Explicit opt-out from the allowlist, for local dev and first boot. Only
    # consulted when ALLOWED_USERS is empty. Defaulted, so it lives down here
    # with the other defaulted fields — a dataclass will not take one above a
    # required one.
    allow_any_google_user: bool = False

    # Public self-serve signups: any Google-verified email is admitted unless
    # explicitly revoked in access_grants (no live grant, at least one revoked
    # row). Deliberately separate from ALLOW_ANY_GOOGLE_USER so the empty-list
    # typo guard stays intact when OPEN_SIGNUPS is off.
    open_signups: bool = False

    jwt_algorithm: str = "HS256"
    session_expire_days: int = 28
    mcp_token_expire_days: int = 30
    refresh_token_expire_days: int = 90
    # OAuth MCP access-token TTL (seconds). Default 24 hours so multi-process
    # CLI clients (Antigravity, Codex, Claude Code) do not hammer /oauth/token
    # hourly while keeping stateless access tokens bounded.
    oauth_access_token_expire_seconds: int = 86400
    # Whether /oauth/token rotates refresh tokens on every exchange. Default
    # False: local multi-process CLI/IDE MCP clients share one token file on
    # disk and hold stale in-memory copies across sessions, causing single-use
    # rotation to trip reuse detection and revoke healthy chains. Set
    # OAUTH_ROTATE_REFRESH_TOKENS=1 to enforce single-use rotation + grace.
    oauth_rotate_refresh_tokens: bool = False
    # Concurrency grace window (seconds) for OAuth refresh-token rotation when
    # `oauth_rotate_refresh_tokens` is enabled: concurrent MCP sessions/workers
    # presenting a just-rotated refresh token within this window receive the
    # already-minted successor instead of revoking the entire chain.
    oauth_refresh_grace_seconds: int = 60

    # Cookie settings
    cookie_name: str = "fulldna_session"
    cookie_secure: bool = False  # Set True in production with HTTPS
    cookie_httponly: bool = True
    cookie_samesite: str = "lax"
    cookie_domain: str | None = None

    # Frontend URL for redirects
    frontend_url: str = "http://localhost:5173"

    # Who may sign in lives in the access_grants table (m151, HUD-16), read
    # through this loader and cached for GRANTS_TTL_S. ALLOWED_USERS seeded
    # that table and is now only the fallback for a database that can't be
    # read at all (first boot before the migration, an outage before the
    # first successful read).
    grants_loader: Callable[[], Set[str]] = field(default=load_access_grants, repr=False, compare=False)
    revoked_loader: Callable[[], Set[str]] = field(default=_load_revoked_grants, repr=False, compare=False)
    _grants: Optional[Set[str]] = field(default=None, repr=False, compare=False)
    _grants_at: float = field(default=0.0, repr=False, compare=False)
    _grants_failed_at: float = field(default=-1e9, repr=False, compare=False)
    _revoked: Optional[Set[str]] = field(default=None, repr=False, compare=False)
    _revoked_at: float = field(default=0.0, repr=False, compare=False)
    _revoked_failed_at: float = field(default=-1e9, repr=False, compare=False)
    # In-process immediate blocklist for accounts with a deletion in flight
    # (closes the window between request_deletion and run_deletion for
    # OPEN_SIGNUPS accounts that have no access_grants row).
    _deleting: Set[str] = field(default_factory=set, repr=False, compare=False)
    _grants_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @classmethod
    def from_env(cls) -> "AuthConfig":
        """Load configuration from environment variables."""
        # Generate a default secret key if not provided (for development only)
        default_secret = secrets.token_urlsafe(32)

        allowed_users_str = os.getenv("ALLOWED_USERS", "")
        allowed_users = [
            email.strip()
            for email in allowed_users_str.split(",")
            if email.strip()
        ]

        return cls(
            google_client_id=os.getenv("GOOGLE_CLIENT_ID", ""),
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", ""),
            google_redirect_uri=os.getenv(
                "GOOGLE_REDIRECT_URI",
                "http://localhost:8000/api/auth/callback"
            ),
            allowed_users=allowed_users,
            extra_google_audiences=[
                a.strip()
                for a in os.getenv("GOOGLE_EXTRA_AUDIENCES", "").split(",")
                if a.strip()
            ],
            operators=[
                e.strip() for e in os.getenv("OPERATORS", "").split(",") if e.strip()
            ],
            allow_any_google_user=os.getenv(
                "ALLOW_ANY_GOOGLE_USER", "false").lower() in ("1", "true", "yes"),
            open_signups=os.getenv(
                "OPEN_SIGNUPS", "false").lower() in ("1", "true", "yes"),
            jwt_secret_key=os.getenv("JWT_SECRET_KEY", default_secret),
            jwt_algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
            session_expire_days=int(os.getenv("SESSION_EXPIRE_DAYS", "28")),
            mcp_token_expire_days=int(os.getenv("MCP_TOKEN_EXPIRE_DAYS", "30")),
            refresh_token_expire_days=int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "90")),
            oauth_access_token_expire_seconds=max(
                300, min(604800, int(os.getenv("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "86400")))
            ),
            oauth_rotate_refresh_tokens=os.getenv(
                "OAUTH_ROTATE_REFRESH_TOKENS", "false"
            ).lower() in ("1", "true", "yes"),
            oauth_refresh_grace_seconds=max(
                0, min(300, int(os.getenv("OAUTH_REFRESH_GRACE_SECONDS", "60")))
            ),
            cookie_secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
            cookie_domain=os.getenv("COOKIE_DOMAIN"),
            frontend_url=os.getenv("FRONTEND_URL", "http://localhost:5173"),
        )

    def accepted_google_audiences(self) -> List[str]:
        """Client ids whose ID tokens this deployment will accept.

        Google's tokeninfo endpoint confirms Google signed a token; it says
        nothing about who the token was issued TO. Without checking `aud`, an
        ID token minted by any other Google OAuth client in the world is
        accepted — so anyone running any Google app holds a credential this
        service would trade for its own.
        """
        return [a for a in ([self.google_client_id] + self.extra_google_audiences) if a]

    def is_operator(self, email: str) -> bool:
        """May this account drive the shared Claude session?

        Fails closed, and deliberately has no fall-back to allowed_users: the
        session holds one identity's MCP tools, the plugin surface and the
        filesystem, so "can sign in" must not imply "can run prompts as the
        server". An unset OPERATORS closes those routes to everyone.
        """
        if not self.operators:
            return False
        normalized = email.strip().lower()
        return any(normalized == o.strip().lower() for o in self.operators)

    def granted_emails(self) -> Optional[Set[str]]:
        """The live grants, cached for GRANTS_TTL_S. None only if the table
        has never been readable in this process; after one good read, a
        failed refresh keeps serving the last good set rather than flipping
        the gate."""
        now = time.monotonic()
        if self._grants is not None and now - self._grants_at < GRANTS_TTL_S:
            return self._grants
        if now - self._grants_failed_at < 5.0:
            return self._grants  # a read just failed; don't hammer a sick database
        with self._grants_lock:
            if self._grants is not None and time.monotonic() - self._grants_at < GRANTS_TTL_S:
                return self._grants
            try:
                self._grants = {e.strip().lower() for e in self.grants_loader()}
                self._grants_at = time.monotonic()
            except Exception as e:
                self._grants_failed_at = time.monotonic()
                logger.warning("access_grants unreadable (%s); %s", type(e).__name__,
                               "keeping the last good set" if self._grants is not None
                               else "falling back to ALLOWED_USERS")
            return self._grants

    def revoked_emails(self) -> Optional[Set[str]]:
        """Explicitly revoked addresses (revoked_at IS NOT NULL and no live
        grant), cached for GRANTS_TTL_S. None only if access_grants has never
        been readable in this process."""
        now = time.monotonic()
        if self._revoked is not None and now - self._revoked_at < GRANTS_TTL_S:
            return self._revoked
        if now - self._revoked_failed_at < 5.0:
            return self._revoked
        with self._grants_lock:
            if self._revoked is not None and time.monotonic() - self._revoked_at < GRANTS_TTL_S:
                return self._revoked
            try:
                self._revoked = {e.strip().lower() for e in self.revoked_loader()}
                self._revoked_at = time.monotonic()
            except Exception as e:
                self._revoked_failed_at = time.monotonic()
                logger.warning("access_grants (revoked) unreadable (%s); %s", type(e).__name__,
                               "keeping the last good set" if self._revoked is not None
                               else "failing closed to ALLOWED_USERS")
            return self._revoked

    def grants_unavailable(self) -> bool:
        """access_grants has never been read in this process and the last read
        failed: is_email_allowed is answering from ALLOWED_USERS alone."""
        if self.open_signups:
            return self._revoked is None and time.monotonic() - self._revoked_failed_at < 5.0
        return self._grants is None and time.monotonic() - self._grants_failed_at < 5.0

    def grants_fresh(self) -> bool:
        """Whether is_email_allowed can answer without touching the database."""
        now = time.monotonic()
        if self.open_signups:
            return (self._revoked is not None and now - self._revoked_at < GRANTS_TTL_S) \
                or (now - self._revoked_failed_at < 5.0)
        return (self._grants is not None and now - self._grants_at < GRANTS_TTL_S) \
            or (now - self._grants_failed_at < 5.0)

    def forget_grants(self) -> None:
        """Drop the cache, so a grant or revocation made in this process
        applies at once (other processes pick it up within GRANTS_TTL_S)."""
        with self._grants_lock:
            self._grants = None
            self._grants_at = 0.0
            self._grants_failed_at = -1e9
            self._revoked = None
            self._revoked_at = 0.0
            self._revoked_failed_at = -1e9

    def block_addresses(self, addresses) -> None:
        """Immediately refuse these addresses in this process (e.g. while an
        account deletion is running before the users row is removed)."""
        with self._grants_lock:
            for a in addresses or ():
                norm = (a or "").strip().lower()
                if norm:
                    self._deleting.add(norm)

    def unblock_addresses(self, addresses) -> None:
        with self._grants_lock:
            for a in addresses or ():
                self._deleting.discard((a or "").strip().lower())

    def _allowed_pool(self) -> Set[str]:
        grants = self.granted_emails()
        if grants is not None:
            return grants
        return {u.strip().lower() for u in self.allowed_users if u.strip()}

    def is_email_allowed(self, email: str) -> bool:
        """Allowed if OPEN_SIGNUPS is enabled (and the address is not revoked
        in access_grants), or if the email has a live row in access_grants.

        Fails CLOSED. An empty list used to mean "allow anyone", which made a
        mistyped or dropped env var open the whole service to any Google
        account without failing anything or logging a word — the one gate
        between a stranger and this database, undone by a typo. The same holds
        for the table: no grants admits nobody. When OPEN_SIGNUPS is enabled
        and access_grants has never been readable in this process, fail closed
        to ALLOWED_USERS rather than admitting potentially revoked accounts.

        Reserved agent addresses are always refused, even under OPEN_SIGNUPS.

        Local dev and first boot opt out explicitly with ALLOW_ANY_GOOGLE_USER,
        which is loud in the startup log.
        """
        addr = (email or "").strip().lower()
        if not addr:
            return False
        if addr.rstrip(".").endswith(".invalid"):
            return False
        if addr in self._deleting:
            return False
        if self.open_signups:
            revoked = self.revoked_emails()
            if revoked is not None:
                return addr not in revoked
            fallback = {u.strip().lower() for u in self.allowed_users if u.strip()}
            return addr in fallback
        pool = self._allowed_pool()
        if not pool:
            return self.allow_any_google_user
        return addr in pool

    def describe_access(self) -> str:
        """One line for the startup log, so the gate's state is visible
        without reading the environment by hand."""
        if self.open_signups:
            revoked = self.revoked_emails()
            if revoked is not None:
                return (f"sign-in OPEN TO ANY GOOGLE ACCOUNT "
                        f"(OPEN_SIGNUPS is set; {len(revoked)} revoked address(es) blocked)")
            return ("sign-in OPEN_SIGNUPS is set, but access_grants is unreadable — "
                    "falling back to ALLOWED_USERS")
        grants = self.granted_emails()
        source = ("access_grants (ALLOWED_USERS only seeded it and no longer grants access)"
                  if grants is not None else "ALLOWED_USERS (access_grants unreadable)")
        pool = self._allowed_pool()
        if pool:
            return f"sign-in restricted to {len(pool)} allowed user(s) from {source}"
        if self.allow_any_google_user:
            return ("sign-in OPEN TO ANY GOOGLE ACCOUNT "
                    f"(ALLOW_ANY_GOOGLE_USER is set, {source} is empty)")
        return f"sign-in CLOSED: {source} is empty and ALLOW_ANY_GOOGLE_USER is not set"


# Global config instance
auth_config = AuthConfig.from_env()
