"""FastAPI dependencies for authentication."""

from typing import Optional
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import logging

from fastapi import Request, HTTPException, Depends, Cookie
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from .config import auth_config
from ..services import db_context
from .token_manager import token_manager, TokenPayload, SessionCheckUnavailable

logger = logging.getLogger(__name__)


@dataclass
class User:
    """The authenticated person.

    `email` is CANONICAL — the address on their `users` row — not necessarily
    the one they signed in with. Sign in as user@example.org with that
    identity linked to user@example.com and this says user@example.com, because
    the person is the same and their data is one dataset. `login_email` keeps
    the address actually presented, for the checks that accept either
    address (typing it to confirm a deletion, agent-address gates). Logs name
    the person by `user_id`, never either address (HUD-443).

    `user_id` is what owned rows are keyed by. It is Optional only so a
    caller constructed outside the resolver (a test, a script) still builds;
    every request path fills it.
    """
    email: str
    name: str
    picture: str
    user_id: Optional[int] = None
    login_email: Optional[str] = None
    # When the account row was created, as an aware datetime. A credential
    # issued before it belongs to an earlier account at this address — one
    # that was deleted — and is refused (HUD-34).
    account_created_at: Optional["datetime"] = None
    # users.kind (m201): 'person', or 'agent' for one of the team's agents
    # (HUD-240). An agent is never admitted as a person (`_admitted`).
    kind: str = "person"



# Who an address belongs to, remembered for a minute. Every request resolves
# its person, and that was three round trips to Postgres (~12ms) done on the
# event loop — so the homepage's 25 parallel requests queued behind each
# other's sign-in check and all came back together after ~600ms. A linked
# identity or a renamed account takes effect within the minute.
_PERSON_TTL_S = 60.0
_person_cache: dict[str, tuple] = {}


def _forget_person(email: Optional[str] = None) -> None:
    """Drop the remembered resolution (all of them, or one address)."""
    if email is None:
        _person_cache.clear()
    else:
        _person_cache.pop(email.lower(), None)


class AuthUnavailable(Exception):
    """The database couldn't say who a credential belongs to. Not a verdict on
    the credential: the request answers 503, never 401 (HUD-433)."""


def resolve_person(email: str, name: str = "", picture: str = "",
                   strict: bool = False) -> User:
    """Turn a sign-in address into the person it belongs to.

    One indexed lookup per request. `user_identities` is consulted first so a
    linked second address resolves to the same person as the first; `users` is
    the fallback for an account that predates the identity backfill.

    Never raises unless `strict`. If the lookup fails the caller still gets a
    User with the address they presented and `user_id=None`. Request auth
    passes `strict`: there, `user_id=None` is refused as a 401, and a 401 is
    what the iOS app deletes its token on, so a busy pool signed people out
    (HUD-433). Strict raises AuthUnavailable instead.
    """
    import time as _time
    hit = _person_cache.get(email.lower())
    if hit and hit[0] > _time.time():
        _, uid, canon, cname, cpic, created, kind = hit
        return User(email=canon, name=name or cname, picture=picture or cpic,
                    user_id=uid, login_email=email, account_created_at=created, kind=kind)

    from ..database import get_db_context

    canonical, user_id, created, kind = email, None, None, "person"
    try:
        with get_db_context() as conn:
            row = conn.execute(
                "SELECT i.user_id, u.email AS canonical, u.name, u.picture, u.created_at, u.kind, "
                "current_setting('TimeZone') AS tz "
                "FROM user_identities i JOIN users u ON u.id = i.user_id "
                "WHERE lower(i.email) = lower(%s)",
                (email,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id AS user_id, email AS canonical, name, picture, created_at, kind, "
                    "current_setting('TimeZone') AS tz "
                    "FROM users WHERE lower(email) = lower(%s)",
                    (email,),
                ).fetchone()
            if row:
                user_id = row["user_id"]
                canonical = row["canonical"] or email
                name = name or (row["name"] or "")
                picture = picture or (row["picture"] or "")
                created = _aware(row.get("created_at"), row.get("tz"))
                kind = row.get("kind") or "person"
    except Exception as e:
        logger.error("resolve_person failed; continuing unresolved | type=%s", type(e).__name__)   # the type only: a unique-key error's text carries the address (HUD-105)
        if strict:
            raise AuthUnavailable() from None

    if user_id is not None:
        # Only a real resolution is remembered: an unresolved one must be
        # retried, not repeated for a minute.
        _person_cache[email.lower()] = (_time.time() + _PERSON_TTL_S, user_id,
                                        canonical, name, picture, created, kind)
    return User(email=canonical, name=name, picture=picture,
                user_id=user_id, login_email=email, account_created_at=created, kind=kind)


def _aware(value, tz_name=None) -> Optional[datetime]:
    """users.created_at as an aware datetime. The column is a plain
    TIMESTAMP, written in the database session's time zone, so it is read
    back in that zone rather than assumed to be UTC."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        return value
    try:
        from zoneinfo import ZoneInfo
        return value.replace(tzinfo=ZoneInfo(tz_name or "UTC"))
    except Exception:
        return value.replace(tzinfo=timezone.utc)


# Clock skew between this machine and the database's.
_ISSUED_GRACE = timedelta(minutes=2)


def issued_before_account(issued_at: Optional[datetime], user: "User") -> bool:
    """A credential minted before this account existed: it was issued to an
    earlier account at the same address, since deleted (HUD-34). Sessions
    are stateless, so other devices' cookies can't be revoked one by one;
    this is what ends them."""
    created = user.account_created_at
    if issued_at is None or created is None:
        return False
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    return issued_at < created - _ISSUED_GRACE


def _unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail="Couldn't check your sign-in. Try again.",
                         headers={"Retry-After": "2"})


async def _validate_bearer(token: str):
    """A bearer token's check reads (and stamps) mcp_tokens — a database call,
    so off the event loop like _resolve. The iOS app sends one on every
    request. A database failure here is a 503, not a verdict on the token."""
    from starlette.concurrency import run_in_threadpool
    try:
        return await run_in_threadpool(token_manager.validate_mcp_token, token)
    except Exception as e:  # noqa: BLE001
        logger.error("bearer check failed | type=%s", type(e).__name__)
        raise _unavailable() from None


async def _resolve(email: str, name: str = "", picture: str = "") -> User:
    """resolve_person from an async dependency: a cache miss is a database
    call, so it goes to a thread rather than stalling the event loop."""
    hit = _person_cache.get(email.lower())
    import time as _time
    if hit and hit[0] > _time.time():
        # Strict here too: the entry can lapse between this check and
        # resolve_person's, and then it reads the database (HUD-433).
        try:
            return resolve_person(email, name, picture, True)
        except AuthUnavailable:
            raise _unavailable() from None
    from starlette.concurrency import run_in_threadpool
    try:
        return await run_in_threadpool(resolve_person, email, name, picture, True)
    except AuthUnavailable:
        raise _unavailable() from None



def record_identity(email: str, subject: Optional[str] = None,
                    name: str = "", picture: str = "",
                    email_verified: bool = False) -> None:
    """Record a successful sign-in against the person it belongs to.

    Captures Google's `sub` — the identifier that survives an email change,
    which sign-in has never stored despite fetching it on every login
    (`google_id` on GoogleUser is exactly that claim, and it went in the bin).
    Storing it now is what makes it possible to key sign-in on the subject
    later, and to let an address change without becoming a different person.

    Deliberately additive: nothing reads provider_subject to decide identity
    yet. An address that arrives with a subject already recorded against a
    DIFFERENT person is left alone and logged loudly, because that is either
    an account being taken over or two people sharing a mailbox, and neither
    is something to resolve silently.
    """
    from ..database import get_db_context

    try:
        new_identity_for = None
        with get_db_context() as conn:
            row = conn.execute(
                "SELECT id, user_id, provider_subject FROM user_identities "
                "WHERE lower(email) = lower(%s)", (email,),
            ).fetchone()

            if row is None:
                # A person we have a users row for but no identity — an
                # account created before m098, or one just upserted.
                u = conn.execute(
                    "SELECT id FROM users WHERE lower(email) = lower(%s)", (email,),
                ).fetchone()
                if not u:
                    return
                new_identity_for = u["id"]

        if new_identity_for is not None:
            # As the person, not with the address's key: a keyed INSERT could
            # attach this address to anyone (the a2b gate).
            with db_context.maybe_as_user(new_identity_for), get_db_context() as conn:
                conn.execute(
                    "INSERT INTO user_identities "
                    "(user_id, provider, provider_subject, email, email_verified, "
                    " is_primary, last_login) "
                    "VALUES (%s, 'google', %s, %s, %s, TRUE, NOW())",
                    (new_identity_for, subject, email, email_verified),
                )
                conn.commit()
            return

        with get_db_context() as conn:
            if subject and row["provider_subject"] and row["provider_subject"] != subject:
                logger.error(
                    "identity: user_id=%s signed in with subject %s but is recorded as %s — "
                    "not overwriting", row["user_id"], subject, row["provider_subject"],
                )
                subject = None

            conn.execute(
                "UPDATE user_identities SET last_login = NOW(), "
                "provider_subject = COALESCE(%s, provider_subject), "
                "email_verified = email_verified OR %s "
                "WHERE id = %s",
                (subject, email_verified, row["id"]),
            )
            conn.commit()
    except Exception as e:
        # Sign-in must not fail because bookkeeping did.
        logger.error("record_identity failed | type=%s", type(e).__name__)   # the type only: a unique-key error's text carries the address (HUD-105)
    # A fresh sign-in re-reads who this address belongs to.
    _forget_person(email)


def _admitted(user: User) -> Optional[User]:
    """The gate every authenticated request passes, not only sign-in.

    The allowlist was checked once, at sign-in; after that a cookie, an MCP
    token or a refresh chain kept working for someone taken off the list, and
    a token minted for no person (a client_credentials client nobody approved)
    resolved to User(user_id=None) and was let through (tenancy audit, Oct
    2026). An operator is always admitted: OPERATORS is a stricter list."""
    if user.user_id is None:
        return None
    # HUD-448: single-user mode admits the one local account and nobody else,
    # whatever the allowlist or access_grants say.
    from ..services import single_user
    if single_user.enabled():
        return user if (user.kind == "person"
                        and single_user.is_owner(user.email, user.login_email)) else None
    # Refuse non-person principals and RFC 2606 .invalid addresses before
    # checking the allowlist (which ALLOW_ANY_GOOGLE_USER can open).
    if (user.kind != "person"
            or (user.email or "").strip().lower().rstrip(".").endswith(".invalid")
            or (user.login_email or "").strip().lower().rstrip(".").endswith(".invalid")):
        logger.warning("refusing a person credential for a non-person principal | user_id=%s", user.user_id)
        return None
    addresses = {user.email, user.login_email or user.email}
    if any(auth_config.is_operator(address) for address in addresses):
        return user
    if auth_config.open_signups and auth_config.revoked_emails() is not None:
        # Denylist mode: revoking either the canonical or a linked address
        # revokes the person (never let a linked address bypass a revocation).
        if all(auth_config.is_email_allowed(address) for address in addresses):
            return user
    else:
        if any(auth_config.is_email_allowed(address) for address in addresses):
            return user
    # access_grants has never been readable in this process, so the refusal
    # above came from the ALLOWED_USERS fallback alone. Someone admitted by a
    # grant would be refused for a database failure, and a 401 is what the
    # iOS app drops its token on (HUD-433).
    if auth_config.grants_unavailable():
        raise AuthUnavailable()
    logger.warning("refusing a valid token: not on ALLOWED_USERS | user_id=%s", user.user_id)
    return None


async def _admit(user: User) -> Optional[User]:
    """_admitted from an async dependency: when the grants cache needs a
    refresh that's a database read, so it goes to a thread rather than
    stalling the event loop (like resolve_person)."""
    try:
        if auth_config.grants_fresh():
            return _admitted(user)
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(_admitted, user)
    except AuthUnavailable:
        raise _unavailable() from None


def _bound(user, kind: str = "person"):
    """Bind the database principal to the user this dependency hands the route
    (HUD-438): set-once per request, so the same person again is a no-op and a
    second, different person (cookie A with bearer B) is refused with a 400.
    Not a 401: that is what the iOS app drops its token on (HUD-433). Called
    only by the dependencies routes receive their user from, never by the
    inner resolvers, so a dependency that looks at two credentials binds only
    the one it returns."""
    if user is None or getattr(user, "user_id", None) is None:
        return user
    try:
        db_context._bind_principal(user.user_id, kind)
    except db_context.PrincipalConflict:
        logger.warning("refusing a request carrying credentials for two people | user_id=%s", user.user_id)
        raise HTTPException(status_code=400, detail="Conflicting credentials") from None
    return user


async def _session_user(token: str) -> Optional[User]:
    """Who a session cookie belongs to. Its reads run as credential lookups,
    before any person is bound (db_context.pre_auth)."""
    with db_context.pre_auth():
        return await _session_user_lookup(token)


async def _session_user_lookup(token: str) -> Optional[User]:
    payload = token_manager.decode_token(token)
    if not payload or payload.token_type != "session":
        return None
    from starlette.concurrency import run_in_threadpool
    try:
        revoked = await run_in_threadpool(token_manager.session_is_revoked, payload.jti)
    except SessionCheckUnavailable:
        raise _unavailable() from None
    if revoked:
        return None
    with db_context.auth_bound(email=payload.email, source="jwt"):
        user = await _resolve(payload.email, payload.name, payload.picture)
    if issued_before_account(payload.iat, user):
        return None
    return await _admit(user)


async def _bearer_user(token: str) -> Optional[User]:
    """Who a bearer token belongs to; credential lookups, like _session_user."""
    with db_context.pre_auth():
        return await _bearer_user_lookup(token)


async def _bearer_user_lookup(token: str) -> Optional[User]:
    payload = await _validate_bearer(token)
    if not payload:
        return None
    with db_context.auth_bound(email=payload.email, source="jwt"):
        user = await _resolve(payload.email, payload.name, payload.picture)
    if issued_before_account(payload.iat, user):
        return None
    return await _admit(user)


# Security scheme for MCP bearer tokens
bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
) -> Optional[User]:
    """
    Extract current user from session cookie.

    Returns None if not authenticated (doesn't raise exception).
    """
    if not session_token:
        return None
    return _bound(await _session_user(session_token))


async def get_mcp_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Optional[User]:
    """
    Extract user from MCP bearer token.

    Returns None if not authenticated (doesn't raise exception).
    """
    if not credentials:
        return None
    return _bound(await _bearer_user(credentials.credentials))


async def require_auth(
    request: Request,
    session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> User:
    """
    Require authentication via either session cookie or bearer token.

    Raises HTTPException 401 if not authenticated.
    """
    # Try session cookie first
    if session_token:
        user = await _session_user(session_token)
        if user:
            return _bound(user)

    # Try bearer token
    if credentials:
        user = await _bearer_user(credentials.credentials)
        if user:
            return _bound(user)

    raise HTTPException(
        status_code=401,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_optional_user(
    request: Request,
    session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Optional[User]:
    """
    Get current user if authenticated, None otherwise.

    Useful for endpoints that work differently based on auth status.
    """
    # Try session cookie first
    if session_token:
        user = await _session_user(session_token)
        if user:
            return _bound(user)

    # Try bearer token
    if credentials:
        user = await _bearer_user(credentials.credentials)
        if user:
            return _bound(user)

    return None


async def require_operator(user: User = Depends(require_auth)) -> User:
    """Require an account on the OPERATORS list.

    The server-side Claude session is one session: it holds one identity's
    MCP tools, the plugin surface and the filesystem, and it answers whoever
    reaches it. The web chat (removed in HUD-136) even opened every turn with
    "the user sent this via the FullDNA web chat" no matter who sent it. Until a request's user can be
    threaded all the way into that session, the routes that reach it are
    restricted to the people who run the server (tenancy audit, findings 7
    and 8).
    """
    from .config import auth_config
    if not auth_config.is_operator(user.email):
        logger.warning("operator-only route refused | user_id=%s", user.user_id)
        raise HTTPException(
            status_code=403,
            detail="This endpoint is restricted to the server's operators.",
        )
    return _bound(user, "operator")


async def get_current_user_hidden(
    session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
) -> Optional[User]:
    """get_current_user for routes that must not say they exist: a database
    failure reads as "nobody", so the route answers 404 like any stranger,
    not a 503 that gives it away (HUD-434)."""
    if not session_token:
        return None
    try:
        return await _session_user(session_token)
    except HTTPException as e:
        if e.status_code == 503:
            return None
        raise


async def get_mcp_user_hidden(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Optional[User]:
    """get_mcp_user, with a database failure reading as "nobody" (see above)."""
    if not credentials:
        return None
    try:
        return await _bearer_user(credentials.credentials)
    except HTTPException as e:
        if e.status_code == 503:
            return None
        raise


async def require_operator_hidden(
    cookie_user: Optional[User] = Depends(get_current_user_hidden),
    bearer_user: Optional[User] = Depends(get_mcp_user_hidden),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> User:
    """An operator, or 404 — for routes whose existence is itself private
    (the support inbox, HUD-68, security review S7).

    `require_operator` answers 403, which tells a non-operator the route is
    there. This answers 404 to everyone else: signed out, signed in but not
    an operator, a token for no person. Fails closed on `is_operator`: an
    unset OPERATORS, or an address that doesn't match exactly, is 404.

    And only the operator's own app session: the web cookie, or the iOS
    app's native token (`native_app`, the rule account.require_account_owner
    uses). An MCP token or an OAuth connector's token belonging to an
    operator is 404 too — an AI client holding one must not reach other
    people's support threads or the granted reads (security review)."""
    from .config import auth_config
    user = None
    if cookie_user is not None:
        user = cookie_user
    elif bearer_user is not None and credentials is not None:
        try:
            from starlette.concurrency import run_in_threadpool
            from ..routers.account import _app_bearer
            if await run_in_threadpool(_app_bearer, credentials.credentials, bearer_user.user_id):
                user = bearer_user
        except Exception:  # noqa: BLE001
            user = None
    try:
        ok = bool(user and user.user_id is not None and auth_config.is_operator(user.email))
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise HTTPException(status_code=404, detail="Not Found")
    # The one user the route receives: the hidden resolvers above bind nothing.
    return _bound(user, "operator")


async def require_operator_personal_modules(user: User = Depends(require_operator_hidden)) -> User:
    """require_operator_hidden, and the Operator-Personal-Modules flag on for that operator;
    404 otherwise (HUD-240, security checklist B4). For the operator's views
    of the agents and their enrollments (HUD-245): never an MCP or connector
    token, never anyone else."""
    from starlette.concurrency import run_in_threadpool
    from ..services.analytics import MIKE_ONLY, feature_enabled
    try:
        on = await run_in_threadpool(feature_enabled, user.user_id, MIKE_ONLY,
                                     is_operator=auth_config.is_operator(user.email))
    except Exception:  # noqa: BLE001 — a flag lookup failure hides the route
        on = False
    if not on:
        raise HTTPException(status_code=404, detail="Not Found")
    return _bound(user, "operator")


async def require_cookie_session(
    request: Request,
    cookie_user: Optional[User] = Depends(get_current_user),
) -> User:
    """The person's browser session and nothing else: no bearer token, so
    nothing holding an MCP or app token can act through this route. For the
    one step that must be the person's own click (sending a support draft
    their AI wrote, HUD-68 S12). The caller also checks the request's
    origin (backend/routers/support.py)."""
    if not cookie_user:
        raise HTTPException(status_code=403, detail="This needs your signed-in browser session.")
    return _bound(cookie_user)
