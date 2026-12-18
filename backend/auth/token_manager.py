"""JWT token management for sessions and MCP authentication."""

import json
import logging
import secrets
import hashlib
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from dataclasses import dataclass

from jose import jwt, JWTError

from .config import auth_config
from ..database import get_db, get_db_context
from ..services import db_context


def _purge_spent_grants(conn) -> int:
    """Delete OAuth rows that can no longer authorise anything.

    569 refresh tokens had accumulated by August, 565 of them already used,
    going back to April, and nothing ever removed one. They are hashes rather
    than usable secrets, so this is tidiness more than exposure — but a table
    of credential material that only grows is the same shape as the
    oauth_states pile, and that one had been growing since May.

    The subtlety is *when* a used token can go. Reuse detection depends on
    finding it: `exchange_refresh_token` treats a second presentation as a
    compromise and revokes the whole chain, and it can only do that while the
    row is still there. Delete on use and a replay looks like an unknown
    token — refused, but silently, with no chain revocation.

    So expiry is the line, not use. Until a token expires it is kept, used or
    not, and reuse detection works for its whole validity. After expiry a
    replay is refused on expiry anyway, and the row is worth nothing.
    """
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).isoformat()
    long_gone = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    removed = 0
    try:
        for sql, params in (
            ("DELETE FROM oauth_refresh_tokens WHERE expires_at < ?", (now,)),
            ("DELETE FROM oauth_refresh_tokens WHERE revoked_at IS NOT NULL "
             "AND revoked_at < ?", (long_gone,)),
            ("DELETE FROM oauth_authorization_codes WHERE expires_at < ?", (now,)),
        ):
            cur = conn.execute(sql, params)
            removed += getattr(getattr(cur, "_cursor", None), "rowcount", 0) or 0
    except Exception:
        # Housekeeping must never be why a sign-in fails.
        logging.getLogger(__name__).exception("oauth: purge of spent grants failed")
        return 0
    return removed


def _log_legacy_static(client_id: str, user_id: Optional[int]) -> None:
    """A client made before dynamic registration authenticated with its static
    secret (HUD-299). New ones are no longer issued; this log shows when the
    last one has gone quiet and the path can be removed."""
    # hh_dcr_ are self-registered; what's left is the old Settings shape.
    if not client_id.startswith("hh_dcr_"):
        logging.getLogger(__name__).info(
            "oauth: legacy static client credential used | user_id=%s client_id=%s", user_id, client_id)


def _email_for(user_id: Optional[int]) -> str:
    """The address belonging to a person id.

    These four tables key on the id now, but the things they feed still speak
    email: an OAuth access token carries `sub` and `email` claims, and the MCP
    dispatcher resolves its caller from an address. So the id is what is
    stored and filtered on, and the address is looked up at the edge where the
    protocol needs one. An unbound client (registered but not yet consented
    to) has no id and no address, and gets "".
    """
    if not user_id:
        return ""
    with db_context.maybe_as_user(user_id):
        with get_db_context() as conn:
            row = conn.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["email"] if row else ""


@dataclass
class TokenPayload:
    """Decoded token payload."""
    sub: str  # User email
    email: str
    name: str
    picture: str
    token_type: str  # "session" or "mcp"
    exp: datetime
    iat: datetime
    jti: Optional[str] = None  # Token ID (for MCP tokens)
    binding: Optional[str] = None  # waitlist tokens: HMAC of the browser's binding nonce


class SessionCheckUnavailable(Exception):
    """The revocation list can't be read and no recent copy exists. Not a
    verdict on the session: callers answer 503, never admit it (HUD-434)."""


class TokenManager:
    """Manages JWT tokens for web sessions and MCP access."""

    def __init__(self):
        self.secret_key = auth_config.jwt_secret_key
        self.algorithm = auth_config.jwt_algorithm

    def create_session_token(
        self,
        email: str,
        name: str,
        picture: str,
    ) -> str:
        """Create a JWT token for web session (stored in cookie)."""
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=auth_config.session_expire_days)

        payload = {
            "sub": email,
            "email": email,
            "name": name,
            "picture": picture,
            "token_type": "session",
            "iat": now,
            "exp": expires,
            # So logging out can end THIS session (revoked_sessions, m148).
            "jti": secrets.token_urlsafe(16),
        }

        return jwt.encode(payload, self.secret_key, algorithm=self.algorithm)

    def create_mcp_token(
        self,
        user_id: int,
        email: str,
        name: str,
        client_id: Optional[str] = None,
        client_name: Optional[str] = None,
        native_app: bool = False,
    ) -> tuple[str, str]:
        """
        Create a JWT token for MCP access (bearer token).

        `native_app` marks the token the iOS app signs in with (HUD-34): only
        the two native sign-in routes set it, and the account routes (export,
        delete) accept a bearer token only when it is set. The client name is
        a label anyone minting a token could choose, so it proves nothing.

        Returns:
            tuple: (token, token_id)
        """
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=auth_config.mcp_token_expire_days)
        token_id = secrets.token_urlsafe(16)

        payload = {
            "sub": email,
            "email": email,
            "name": name,
            "token_type": "mcp",
            "jti": token_id,
            "scope": "mcp:read mcp:tools",
            "iat": now,
            "exp": expires,
        }

        token = jwt.encode(payload, self.secret_key, algorithm=self.algorithm)

        # Store token hash in database for tracking/revocation
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with db_context.maybe_as_user(user_id), get_db_context() as conn:
            conn.execute(
                """
                INSERT INTO mcp_tokens
                (id, user_id, token_hash, client_id, client_name, created_at, expires_at, native_app)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    token_id,
                    user_id,
                    token_hash,
                    client_id,
                    client_name,
                    now.isoformat(),
                    expires.isoformat(),
                    bool(native_app),
                )
            )
            conn.commit()

        return token, token_id

    def create_refresh_token(self, mcp_token_id: str) -> str:
        """Create a refresh token for MCP token renewal."""
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=auth_config.refresh_token_expire_days)
        refresh_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()

        with get_db_context() as conn:
            conn.execute(
                """
                INSERT INTO mcp_refresh_tokens
                (id, token_hash, mcp_token_id, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    secrets.token_urlsafe(16),
                    token_hash,
                    mcp_token_id,
                    now.isoformat(),
                    expires.isoformat(),
                )
            )
            conn.commit()

        return refresh_token

    # Long enough to answer a one-minute survey, or come back to it after a
    # distraction; it was 30 before HUD-105 made the token single-use.
    WAITLIST_TOKEN_MINUTES = 15

    def create_waitlist_token(self, email: str, name: str = "", binding: str = "") -> str:
        """A short-lived proof that Google verified this address, for someone
        sign-in turned away (HUD-17): the waitlist form reads the email from
        it instead of trusting a typed one. Carries email and name only, and
        is no kind of session — `token_type` keeps every session and bearer
        check from accepting it.

        HUD-105: `binding` is the HMAC of a nonce held in a cookie by the
        browser that came back from Google (utils/oauth_binding.py), so the
        token works only there; `jti` lets joining or redeeming an invite
        spend it (routers/waitlist.py)."""
        now = datetime.now(timezone.utc)
        payload = {
            "sub": email.lower(),
            "email": email.lower(),
            "name": (name or "")[:200],
            "token_type": "waitlist",
            "iat": now,
            "exp": now + timedelta(minutes=self.WAITLIST_TOKEN_MINUTES),
            "jti": secrets.token_urlsafe(16),
            "bnd": binding,
        }
        return jwt.encode(payload, self.secret_key, algorithm=self.algorithm)

    def decode_waitlist_token(self, token: str) -> Optional[TokenPayload]:
        payload = self.decode_token(token)
        if not payload or payload.token_type != "waitlist":
            return None
        return payload

    def decode_token(self, token: str) -> Optional[TokenPayload]:
        """Decode and validate a JWT token."""
        try:
            payload = jwt.decode(
                token,
                self.secret_key,
                algorithms=[self.algorithm],
            )

            return TokenPayload(
                sub=payload["sub"],
                email=payload["email"],
                name=payload.get("name", ""),
                picture=payload.get("picture", ""),
                token_type=payload["token_type"],
                exp=datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
                iat=datetime.fromtimestamp(payload["iat"], tz=timezone.utc),
                jti=payload.get("jti"),
                binding=payload.get("bnd"),
            )
        except JWTError:
            return None

    # Revoked session ids, re-read at most once a minute: a cookie session is
    # checked on every request and must not cost a query each time.
    _revoked_ttl_s = 60.0
    # How long a failed re-read may keep serving the last list. A process that
    # has never loaded it, or whose list is older than this, can't say a cookie
    # is not revoked, so it answers "unavailable" (HUD-434).
    _revoked_max_age_s = 300.0
    _revoked: set = set()
    _revoked_until: float = 0.0
    _revoked_loaded_at: Optional[float] = None

    def session_is_revoked(self, jti: Optional[str]) -> bool:
        """True if the session was signed out. Raises SessionCheckUnavailable
        when the list can't be read and the copy in memory is missing or stale:
        failing open there let a revoked cookie in after a restart, while the
        database was failing. Blocking: call it from a thread."""
        if not jti:
            return False
        import time as _time
        now = _time.time()
        if now >= TokenManager._revoked_until:
            try:
                with db_context.cross_user("auth.revoked_sessions"), get_db_context() as conn:
                    rows = conn.execute(
                        "SELECT jti FROM revoked_sessions WHERE expires_at > now()"
                    ).fetchall()
                TokenManager._revoked = {r["jti"] for r in rows}
                TokenManager._revoked_until = now + TokenManager._revoked_ttl_s
                TokenManager._revoked_loaded_at = now
            except Exception as e:  # noqa: BLE001
                logging.getLogger(__name__).error(
                    "could not read revoked_sessions | type=%s", type(e).__name__)
                # Retry in 5 s, not on every request: a failing database
                # doesn't need a query per cookie on top.
                TokenManager._revoked_until = now + 5.0
        loaded = TokenManager._revoked_loaded_at
        if loaded is None or now - loaded > TokenManager._revoked_max_age_s:
            raise SessionCheckUnavailable()
        return jti in TokenManager._revoked

    def revoke_session(self, payload: "TokenPayload", user_id: Optional[int]) -> None:
        """End one session: record its jti until it would have expired."""
        if not payload.jti:
            return
        with db_context.auth_bound(key=("revoked_sessions", payload.jti), source="jwt"), get_db_context() as conn:
            conn.execute(
                "INSERT INTO revoked_sessions (jti, user_id, expires_at) VALUES (?, ?, ?) "
                "ON CONFLICT (jti) DO NOTHING",
                (payload.jti, user_id, payload.exp.isoformat()),
            )
            conn.commit()
        TokenManager._revoked.add(payload.jti)

    # Throttle `UPDATE mcp_tokens SET last_used_at` to at most once per minute
    # per token (HUD-524). The iOS app opens with ~40 parallel bearer requests;
    # an unconditional UPDATE + COMMIT on every request serialized all 40 behind
    # a single Postgres row lock. The live `SELECT revoked_at` still runs on
    # every request so revocation and account deletion remain immediate.
    _mcp_touch_ttl_s: float = 60.0
    _mcp_touch_max: int = 4096
    _mcp_touch_lock: threading.Lock = threading.Lock()
    _mcp_touch_at: dict[str, float] = {}

    @classmethod
    def _claim_mcp_touch(cls, jti: str) -> bool:
        now_mono = time.monotonic()
        with cls._mcp_touch_lock:
            prev = cls._mcp_touch_at.get(jti)
            if prev is not None and (now_mono - prev) < cls._mcp_touch_ttl_s:
                return False
            if len(cls._mcp_touch_at) >= cls._mcp_touch_max:
                cutoff = now_mono - cls._mcp_touch_ttl_s
                cls._mcp_touch_at = {k: v for k, v in cls._mcp_touch_at.items() if v > cutoff}
                if len(cls._mcp_touch_at) >= cls._mcp_touch_max:
                    oldest = sorted(cls._mcp_touch_at.items(), key=lambda kv: kv[1])[: len(cls._mcp_touch_at) // 2]
                    for k, _ in oldest:
                        cls._mcp_touch_at.pop(k, None)
            cls._mcp_touch_at[jti] = now_mono
            return True

    def validate_mcp_token(self, token: str) -> Optional[TokenPayload]:
        """Validate an MCP bearer token, checking if it's revoked."""
        payload = self.decode_token(token)

        if not payload:
            return None

        if payload.token_type != "mcp":
            return None

        # Check if token is revoked
        if payload.jti:
            with db_context.auth_bound(key=("mcp_tokens", payload.jti), source="jwt"), get_db_context() as conn:
                row = conn.execute(
                    "SELECT revoked_at FROM mcp_tokens WHERE id = ?",
                    (payload.jti,)
                ).fetchone()

                # No row is no token. A token's row goes when its account is
                # deleted (HUD-34), and "no revoked row" used to mean valid —
                # so a deleted account's bearer tokens came back to life on a
                # new account at the same address.
                if not row or row["revoked_at"]:
                    return None

                # Update last used timestamp at most once per minute per token
                # (keeps `SELECT revoked_at` column-grant minimal for `hh_auth`
                # and avoids `UPDATE` row-lock contention under bursts).
                if self._claim_mcp_touch(payload.jti):
                    try:
                        conn.execute(
                            "UPDATE mcp_tokens SET last_used_at = ? WHERE id = ?",
                            (datetime.now(timezone.utc).isoformat(), payload.jti)
                        )
                        conn.commit()
                    except Exception:
                        with self._mcp_touch_lock:
                            self._mcp_touch_at.pop(payload.jti, None)
                        raise

        return payload

    def revoke_mcp_token(self, token_id: str, user_id: int) -> bool:
        """Revoke one of `user_id`'s MCP tokens.

        The owner is required, not optional. This took an id alone, so any
        authenticated user could revoke anyone's token — a denial of service
        rather than a disclosure, and gated in practice by ids being 128-bit
        random, but nothing about the query said so (tenancy audit, finding
        11). A wrong owner now returns False, which the route turns into the
        same 404 as a wrong id, so the response cannot confirm an id exists.
        """
        with get_db_context() as conn:
            result = conn.execute(
                "UPDATE mcp_tokens SET revoked_at = ? "
                "WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                (datetime.now(timezone.utc).isoformat(), token_id, user_id)
            )
            revoked = result._cursor.rowcount > 0
            if revoked:
                # A phone signed out here can't unregister its push token
                # itself, and register never re-points a claimed one (HUD-434).
                conn.execute(
                    "DELETE FROM push_device_tokens WHERE mcp_token_id = %s AND user_id = %s",
                    (token_id, user_id))
            conn.commit()
            if revoked:
                with self._mcp_touch_lock:
                    self._mcp_touch_at.pop(token_id, None)
            return revoked

    def get_user_mcp_tokens(self, user_id: int) -> list[dict]:
        """Get all active MCP tokens for a user."""
        with get_db_context() as conn:
            rows = conn.execute(
                """
                SELECT id, client_id, client_name, created_at, expires_at, last_used_at
                FROM mcp_tokens
                WHERE user_id = ? AND revoked_at IS NULL
                ORDER BY created_at DESC
                """,
                (user_id,)
            ).fetchall()

            return [dict(row) for row in rows]

    # OAuth Client Credentials Methods

    def register_dynamic_client(
        self,
        name: str,
        redirect_uris: list[str],
        token_endpoint_auth_method: str = "none",
    ) -> dict:
        """RFC 7591 dynamic registration. Public clients ('none') get no
        secret and must use PKCE; confidential ones get a secret. The
        client is NOT user-bound and NOT approved — the consent screen at
        authorize time supplies both."""
        now = datetime.now(timezone.utc)
        client_id = f"hh_dcr_{secrets.token_urlsafe(16)}"
        client_secret = None
        client_secret_hash = ""
        if token_endpoint_auth_method != "none":
            token_endpoint_auth_method = "client_secret_post"
            client_secret = secrets.token_urlsafe(32)
            client_secret_hash = hashlib.sha256(client_secret.encode()).hexdigest()

        with db_context.auth_bound(key=("oauth_clients", client_id), source="minted"), get_db_context() as conn:
            conn.execute(
                """
                INSERT INTO oauth_clients
                (client_id, client_secret_hash, name, created_at,
                 redirect_uris, token_endpoint_auth_method)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (client_id, client_secret_hash, name, now.isoformat(),
                 json.dumps(redirect_uris), token_endpoint_auth_method)
            )
            conn.commit()

        return {
            "client_id": client_id,
            "client_secret": client_secret,
            "client_id_issued_at": int(now.timestamp()),
            "token_endpoint_auth_method": token_endpoint_auth_method,
        }

    def validate_client_auth(
        self, client_id: str, client_secret: Optional[str]
    ) -> Optional[dict]:
        """Validate client authentication for the token endpoint.

        Confidential clients must present their secret. Public clients
        (token_endpoint_auth_method 'none') authenticate with no secret —
        their proof is PKCE, enforced at code exchange. Returns the client
        row as a dict, or None."""
        with db_context.auth_bound(key=("oauth_clients", client_id), source="presented"), get_db_context() as conn:
            row = conn.execute(
                """
                SELECT client_id, client_secret_hash, user_id, scope, name,
                       expires_at, revoked_at, token_endpoint_auth_method
                FROM oauth_clients WHERE client_id = ?
                """,
                (client_id,)
            ).fetchone()

        if not row or row["revoked_at"]:
            return None
        if row["expires_at"]:
            if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
                return None

        method = row["token_endpoint_auth_method"] or "client_secret_post"
        if method == "none":
            # Public client: a secret is neither required nor accepted.
            if client_secret:
                return None
        else:
            if not client_secret:
                return None
            presented = hashlib.sha256(client_secret.encode()).hexdigest()
            if presented != row["client_secret_hash"]:
                return None

        with db_context.auth_bound(key=("oauth_clients", client_id), source="presented"), get_db_context() as conn:
            conn.execute(
                "UPDATE oauth_clients SET last_used_at = ? WHERE client_id = ?",
                (datetime.now(timezone.utc).isoformat(), client_id)
            )
            conn.commit()

        if method != "none":
            _log_legacy_static(client_id, row["user_id"])
        return {
            "user_id": row["user_id"],
            "user_email": _email_for(row["user_id"]),
            "scope": row["scope"],
            "name": row["name"],
            "token_endpoint_auth_method": method,
        }

    def validate_oauth_client(self, client_id: str, client_secret: str) -> Optional[dict]:
        """
        Validate OAuth client credentials.

        Returns:
            dict with user_email and scope if valid, None otherwise
        """
        client_secret_hash = hashlib.sha256(client_secret.encode()).hexdigest()

        with db_context.auth_bound(key=("oauth_clients", client_id), source="presented"), get_db_context() as conn:
            row = conn.execute(
                """
                SELECT user_id, scope, name, expires_at, revoked_at
                FROM oauth_clients
                WHERE client_id = ? AND client_secret_hash = ?
                """,
                (client_id, client_secret_hash)
            ).fetchone()

            if not row:
                return None

            # Check if revoked
            if row["revoked_at"]:
                return None

            # Check if expired
            if row["expires_at"]:
                expires = datetime.fromisoformat(row["expires_at"])
                if expires < datetime.now(timezone.utc):
                    return None

            # Update last used timestamp
            conn.execute(
                "UPDATE oauth_clients SET last_used_at = ? WHERE client_id = ?",
                (datetime.now(timezone.utc).isoformat(), client_id)
            )
            conn.commit()

            _log_legacy_static(client_id, row["user_id"])
            return {
                "user_id": row["user_id"],
                "user_email": _email_for(row["user_id"]),
                "scope": row["scope"],
                "name": row["name"],
            }

    def store_mobile_code(self, code: str, user_id: Optional[int], expires, params_json: str) -> None:
        """The one-time code an app sign-in redeems, kept as the person it is
        for, so deleting the account deletes a code still waiting."""
        from ..database import purge_expired_oauth_states
        with db_context.maybe_as_user(user_id), get_db_context() as conn:
            purge_expired_oauth_states(conn)
            conn.execute(
                # user_id in its column too, so deleting the account deletes a
                # code still waiting to be redeemed (services/account_data.py).
                "INSERT INTO oauth_states (state, expires_at, flow, params, user_id) "
                "VALUES (?, ?, 'mobile_code', ?, ?)",
                (code, expires, params_json, user_id),
            )
            conn.commit()

    def create_access_token_for_client(
        self,
        client_id: str,
        user_email: str,
        scope: str,
    ) -> tuple[str, int]:
        """
        Create a short-lived access token for an OAuth client.

        Returns:
            tuple: (access_token, expires_in_seconds)
        """
        now = datetime.now(timezone.utc)
        expires_in = max(
            300,
            min(604800, int(getattr(auth_config, "oauth_access_token_expire_seconds", 86400))),
        )
        expires = now + timedelta(seconds=expires_in)

        payload = {
            "sub": user_email,
            "email": user_email,
            "token_type": "mcp",
            "client_id": client_id,
            "scope": scope,
            "iat": now,
            "exp": expires,
        }

        token = jwt.encode(payload, self.secret_key, algorithm=self.algorithm)
        return token, expires_in

    def create_oauth_refresh_token(
        self,
        client_id: str,
        user_id: int,
        scope: Optional[str],
    ) -> str:
        """Create an opaque refresh token for an OAuth client + user pair."""
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=auth_config.refresh_token_expire_days)
        refresh_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()

        with db_context.maybe_as_user(user_id), get_db_context() as conn:
            _purge_spent_grants(conn)
            conn.execute(
                """
                INSERT INTO oauth_refresh_tokens
                (id, token_hash, client_id, user_id, scope, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    secrets.token_urlsafe(16),
                    token_hash,
                    client_id,
                    user_id,
                    scope,
                    now.isoformat(),
                    expires.isoformat(),
                )
            )
            conn.commit()

        return refresh_token

    # Bounded in-process grace cache for concurrent OAuth refresh-token
    # rotation: maps sha256(old_refresh_token) -> (expires_mono, result_dict).
    # Only ever consulted AFTER validate_client_auth() and a live DB check that
    # the refresh token row is unrevoked, unexpired, and used within the grace
    # window — never bypasses DB revocation.
    _refresh_grace_max: int = 512
    _refresh_grace_lock: threading.Lock = threading.Lock()
    _refresh_grace: dict[str, tuple[float, dict]] = {}
    _refresh_key_locks: dict[str, tuple[threading.Lock, int]] = {}

    @classmethod
    def clear_refresh_grace(
        cls,
        *,
        client_id: Optional[str] = None,
        user_id: Optional[int] = None,
        token_hash: Optional[str] = None,
    ) -> None:
        """Drop cached rotated refresh tokens (all, by hash, or by user/client)."""
        with cls._refresh_grace_lock:
            if token_hash is not None:
                cls._refresh_grace.pop(token_hash, None)
                return
            if client_id is None and user_id is None:
                cls._refresh_grace.clear()
                return
            drop = [
                k for k, (_exp, v) in cls._refresh_grace.items()
                if (client_id is None or v.get("client_id") == client_id)
                and (user_id is None or v.get("user_id") == user_id)
            ]
            for k in drop:
                cls._refresh_grace.pop(k, None)

    @classmethod
    def _prune_refresh_grace_locked(cls, now_mono: float) -> None:
        expired = [k for k, (exp, _v) in cls._refresh_grace.items() if exp <= now_mono]
        for k in expired:
            cls._refresh_grace.pop(k, None)
        if len(cls._refresh_grace) > cls._refresh_grace_max:
            overflow = len(cls._refresh_grace) - cls._refresh_grace_max
            oldest = sorted(cls._refresh_grace.items(), key=lambda kv: kv[1][0])[:overflow]
            for k, _ in oldest:
                cls._refresh_grace.pop(k, None)

    @classmethod
    def _acquire_refresh_key_lock(cls, token_hash: str) -> threading.Lock:
        with cls._refresh_grace_lock:
            lock, waiters = cls._refresh_key_locks.get(token_hash, (threading.Lock(), 0))
            cls._refresh_key_locks[token_hash] = (lock, waiters + 1)
        lock.acquire()
        return lock

    @classmethod
    def _release_refresh_key_lock(cls, token_hash: str, lock: threading.Lock) -> None:
        lock.release()
        with cls._refresh_grace_lock:
            entry = cls._refresh_key_locks.get(token_hash)
            if entry and entry[0] is lock:
                if entry[1] <= 1:
                    cls._refresh_key_locks.pop(token_hash, None)
                else:
                    cls._refresh_key_locks[token_hash] = (lock, entry[1] - 1)

    def exchange_refresh_token(
        self,
        refresh_token: str,
        client_id: str,
        client_secret: Optional[str],
    ) -> Optional[dict]:
        """
        Exchange a refresh token for a new access + refresh token pair.

        Implements rotation with a short concurrency grace window
        (`auth_config.oauth_refresh_grace_seconds`, default 60s):
        - First presentation atomically marks `used_at` and mints a successor.
        - Concurrent presentations of the just-rotated token within the grace
          window (after client auth + live DB unrevoked/unexpired verification)
          receive the same already-minted successor so parallel MCP sessions or
          retries do not revoke their own chain.
        - Any presentation after the grace window (OAuth 2.1 §6.1 reuse) revokes
          the entire refresh-token chain for this `(client_id, user_id)` pair.
        """
        # Validate client authentication (public clients present no secret;
        # possession of the rotating refresh token is their credential)
        client_info = self.validate_client_auth(client_id, client_secret)
        if not client_info:
            return None

        token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
        rotate = bool(getattr(auth_config, "oauth_rotate_refresh_tokens", False))
        grace_s = max(0, min(300, int(getattr(auth_config, "oauth_refresh_grace_seconds", 60))))

        key_lock = self._acquire_refresh_key_lock(token_hash)
        try:
            now = datetime.now(timezone.utc)
            now_mono = time.monotonic()
            reused = None
            in_grace = False

            with db_context.auth_bound(key=("oauth_refresh_tokens", token_hash), source="presented"), get_db_context() as conn:
                row = conn.execute(
                    """
                    SELECT id, client_id, user_id, scope, expires_at, used_at, revoked_at
                    FROM oauth_refresh_tokens
                    WHERE token_hash = ?
                    """,
                    (token_hash,)
                ).fetchone()

                if not row:
                    self.clear_refresh_grace(token_hash=token_hash)
                    return None

                if row["client_id"] != client_id:
                    return None

                if row["revoked_at"]:
                    self.clear_refresh_grace(token_hash=token_hash)
                    return None

                expires = datetime.fromisoformat(row["expires_at"])
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires < now:
                    self.clear_refresh_grace(token_hash=token_hash)
                    return None

                if not rotate:
                    # Non-rotating mode (default for multi-process CLI/IDE MCP
                    # clients): keep the same 90-day refresh token valid until
                    # revoked or expired, stamping `used_at` for observability.
                    upd = conn.execute(
                        "UPDATE oauth_refresh_tokens SET used_at = ? "
                        "WHERE id = ? AND revoked_at IS NULL",
                        (now.isoformat(), row["id"])
                    )
                    conn.commit()
                    raw_rc = getattr(upd, "rowcount", None)
                    if not isinstance(raw_rc, int):
                        raw_rc = getattr(getattr(upd, "_cursor", None), "rowcount", 0)
                    if not (isinstance(raw_rc, int) and raw_rc > 0):
                        return None
                    reuse_row = (row["user_id"], row["scope"] or "mcp:read mcp:tools")
                else:
                    reuse_row = None

                if reuse_row is None:
                    if row["used_at"]:
                        used_at = datetime.fromisoformat(row["used_at"])
                        if used_at.tzinfo is None:
                            used_at = used_at.replace(tzinfo=timezone.utc)
                        age_s = (now - used_at).total_seconds()
                        # Allow up to 5s of negative clock skew (e.g. NTP step) so
                        # healthy concurrent retries do not falsely revoke the chain;
                        # grace cache expiry remains strictly bounded by monotonic time.
                        if grace_s > 0 and -5.0 <= age_s <= grace_s:
                            in_grace = True
                        else:
                            reused = row
                    else:
                        # Atomically claim this refresh token (rotation).
                        upd = conn.execute(
                            "UPDATE oauth_refresh_tokens SET used_at = ? "
                            "WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
                            (now.isoformat(), row["id"])
                        )
                        conn.commit()
                        raw_rc = getattr(upd, "rowcount", None)
                        if not isinstance(raw_rc, int):
                            raw_rc = getattr(getattr(upd, "_cursor", None), "rowcount", 0)
                        claimed = raw_rc if isinstance(raw_rc, int) else 0
                        if claimed == 0:
                            # Lost a cross-process race between SELECT and UPDATE.
                            if grace_s > 0:
                                in_grace = True
                            else:
                                reused = row

            if reuse_row is not None:
                uid_out, scope_out = reuse_row
                return {
                    "user_id": uid_out,
                    "user_email": _email_for(uid_out),
                    "scope": scope_out,
                    "refresh_token": refresh_token,
                }

            if in_grace:
                with self._refresh_grace_lock:
                    self._prune_refresh_grace_locked(now_mono)
                    cached = self._refresh_grace.get(token_hash)
                    if (
                        cached
                        and cached[0] > now_mono
                        and cached[1].get("client_id") == client_id
                        and cached[1].get("user_id") == row["user_id"]
                    ):
                        return {
                            "user_id": cached[1]["user_id"],
                            "user_email": cached[1]["user_email"],
                            "scope": cached[1]["scope"],
                            "refresh_token": cached[1]["refresh_token"],
                        }
                # Within the grace window, but the successor is not in this
                # process's cache (e.g. a server restart occurred mid-window):
                # fail closed without revoking the healthy rotated chain.
                return None

            if reused is not None:
                # Token reuse detected outside grace window — revoke the entire
                # chain for this user+client (OAuth 2.1 §6.1).
                user_id = reused["user_id"]
                self.clear_refresh_grace(client_id=reused["client_id"], user_id=user_id)
                with db_context.maybe_as_user(user_id), get_db_context() as conn:
                    conn.execute(
                        """
                        UPDATE oauth_refresh_tokens
                        SET revoked_at = ?
                        WHERE client_id = ? AND user_id = ? AND revoked_at IS NULL
                        """,
                        (now.isoformat(), reused["client_id"], user_id)
                    )
                    conn.commit()
                return None

            # Mint a fresh refresh token for the next rotation
            new_refresh = self.create_oauth_refresh_token(
                client_id=row["client_id"],
                user_id=row["user_id"],
                scope=row["scope"],
            )
            result = {
                "user_id": row["user_id"],
                "user_email": _email_for(row["user_id"]),
                "scope": row["scope"] or "mcp:read mcp:tools",
                "refresh_token": new_refresh,
            }
            if grace_s > 0:
                with self._refresh_grace_lock:
                    self._refresh_grace[token_hash] = (
                        time.monotonic() + grace_s,
                        {"client_id": row["client_id"], **result},
                    )
                    self._prune_refresh_grace_locked(time.monotonic())
            return result
        finally:
            self._release_refresh_key_lock(token_hash, key_lock)

    def get_user_oauth_clients(self, user_id: int) -> list[dict]:
        """Get all active OAuth clients for a user."""
        with get_db_context() as conn:
            rows = conn.execute(
                """
                SELECT client_id, name, created_at, expires_at, last_used_at
                FROM oauth_clients
                WHERE user_id = ? AND revoked_at IS NULL
                ORDER BY created_at DESC
                """,
                (user_id,)
            ).fetchall()

            return [dict(row) for row in rows]

    def revoke_oauth_client(self, client_id: str, user_id: int) -> bool:
        """Revoke an OAuth client (and its refresh tokens) by client_id for a specific user."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with get_db_context() as conn:
            result = conn.execute(
                "UPDATE oauth_clients SET revoked_at = ? WHERE client_id = ? AND user_id = ?",
                (now_iso, client_id, user_id)
            )
            revoked = result._cursor.rowcount > 0
            if revoked:
                conn.execute(
                    """
                    UPDATE oauth_refresh_tokens
                    SET revoked_at = ?
                    WHERE client_id = ? AND user_id = ? AND revoked_at IS NULL
                    """,
                    (now_iso, client_id, user_id)
                )
            conn.commit()
        if revoked:
            # Purge AFTER commit so no in-flight rotation can repopulate the
            # cache for this revoked client, across all users who consented.
            self.clear_refresh_grace(client_id=client_id)
        return revoked

    # OAuth Authorization Code Methods

    def get_oauth_client_by_id(self, client_id: str) -> Optional[dict]:
        """Get OAuth client info by client_id (without validating secret)."""
        with db_context.auth_bound(key=("oauth_clients", client_id), source="presented"), get_db_context() as conn:
            row = conn.execute(
                """
                SELECT client_id, user_id, name, scope, revoked_at,
                       redirect_uris, token_endpoint_auth_method, approved_at
                FROM oauth_clients
                WHERE client_id = ?
                """,
                (client_id,)
            ).fetchone()

            if not row or row["revoked_at"]:
                return None

            return dict(row)

    def approve_oauth_client(self, client_id: str, user_id: int) -> None:
        """Record THIS person's consent to a client.

        Consent used to be a column on the client, so one person's approval
        skipped the consent screen for everybody (tenancy audit, Oct 2026).
        It is a row per (person, client) now. The client is still bound to
        its first approver so it shows in their list and they can revoke it;
        the binding grants nothing — client_credentials is refused for
        self-registered clients (see the token endpoint)."""
        now = datetime.now(timezone.utc).isoformat()
        # Bind first, under its reason, which finds only a client nobody owns
        # and can bind it only to this person. Then the consent, as the person.
        # In that order a crash between them leaves a bound client with no
        # consent, so the screen comes back and approving finishes the job. The
        # other way round has_consent is true, the screen is skipped, and the
        # client stays unbound: invisible in Connected Apps and unrevocable.
        with db_context.cross_user("oauth.approve_client", subject=user_id), get_db_context() as conn:
            conn.execute(
                """
                UPDATE oauth_clients
                SET approved_at = COALESCE(approved_at, ?), user_id = COALESCE(user_id, ?)
                WHERE client_id = ?
                """,
                (now, user_id, client_id)
            )
            conn.commit()
        with db_context.maybe_as_user(user_id), get_db_context() as conn:
            conn.execute(
                "INSERT INTO oauth_client_consents (user_id, client_id, approved_at) "
                "VALUES (?, ?, ?) ON CONFLICT (user_id, client_id) DO UPDATE SET approved_at = EXCLUDED.approved_at",
                (user_id, client_id, now)
            )
            conn.commit()

    def has_consent(self, user_id: int, client_id: str) -> bool:
        """Has this person approved this client themselves?"""
        with get_db_context() as conn:
            return conn.execute(
                "SELECT 1 FROM oauth_client_consents WHERE user_id = ? AND client_id = ?",
                (user_id, client_id)
            ).fetchone() is not None

    def create_authorization_code(
        self,
        client_id: str,
        user_id: int,
        redirect_uri: str,
        scope: Optional[str] = None,
        code_challenge: Optional[str] = None,
        code_challenge_method: Optional[str] = None,
    ) -> str:
        """Create an authorization code for the OAuth Authorization Code flow."""
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=10)  # Auth codes expire quickly
        code = secrets.token_urlsafe(32)

        with db_context.maybe_as_user(user_id), get_db_context() as conn:
            _purge_spent_grants(conn)
            conn.execute(
                """
                INSERT INTO oauth_authorization_codes
                (code, client_id, user_id, redirect_uri, scope, code_challenge, code_challenge_method, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, client_id, user_id, redirect_uri, scope, code_challenge, code_challenge_method, now.isoformat(), expires.isoformat())
            )
            conn.commit()

        return code

    def exchange_authorization_code(
        self,
        code: str,
        client_id: str,
        client_secret: Optional[str],
        redirect_uri: str,
        code_verifier: Optional[str] = None,
    ) -> Optional[dict]:
        """
        Exchange an authorization code for tokens.

        Returns dict with user_email and scope if valid, None otherwise.
        """
        # First validate client authentication (secret, or 'none' + PKCE)
        client_info = self.validate_client_auth(client_id, client_secret)
        if not client_info:
            return None
        # A public client's only proof of identity is PKCE — a code issued
        # without a challenge must not be redeemable secretless.
        if client_info["token_endpoint_auth_method"] == "none" and not code_verifier:
            return None

        with db_context.auth_bound(key=("oauth_authorization_codes", code), source="presented"), get_db_context() as conn:
            row = conn.execute(
                """
                SELECT code, client_id, user_id, redirect_uri, scope, code_challenge, code_challenge_method, expires_at, used_at
                FROM oauth_authorization_codes
                WHERE code = ? AND client_id = ?
                """,
                (code, client_id)
            ).fetchone()

            if not row:
                return None

            # Check if already used
            if row["used_at"]:
                return None

            # Check if expired
            expires = datetime.fromisoformat(row["expires_at"])
            if expires < datetime.now(timezone.utc):
                return None

            # Validate redirect_uri matches
            if row["redirect_uri"] != redirect_uri:
                return None

            # Public clients must have bound a challenge at authorize time —
            # a challengeless code redeemed secretless proves nothing.
            if client_info["token_endpoint_auth_method"] == "none" and not row["code_challenge"]:
                return None

            # Validate PKCE if code_challenge was provided
            if row["code_challenge"]:
                if not code_verifier:
                    return None
                # A method we don't check is a challenge we don't check: any
                # verifier used to pass when the method was neither of these.
                if row["code_challenge_method"] not in ("S256", "plain"):
                    return None
                # Validate code_verifier against code_challenge
                if row["code_challenge_method"] == "S256":
                    import base64
                    challenge = base64.urlsafe_b64encode(
                        hashlib.sha256(code_verifier.encode()).digest()
                    ).rstrip(b'=').decode()
                    if challenge != row["code_challenge"]:
                        return None
                elif row["code_challenge_method"] == "plain":
                    if code_verifier != row["code_challenge"]:
                        return None

            # Mark code as used
            conn.execute(
                "UPDATE oauth_authorization_codes SET used_at = ? WHERE code = ?",
                (datetime.now(timezone.utc).isoformat(), code)
            )
            conn.commit()

            return {
                "user_id": row["user_id"],
                "user_email": _email_for(row["user_id"]),
                "scope": row["scope"] or "mcp:read mcp:tools",
            }


# Global instance
token_manager = TokenManager()
