#!/usr/bin/env python3
"""A database failure during the sign-in check is a 503, never a 401 (HUD-433).

The iOS app opens with ~40 parallel requests. psycopg2's pool raised
PoolError the moment its 20 connections were out, resolve_person swallowed
that into User(user_id=None), the gate refused it, and require_auth answered
401 for a valid token. The app drops its token on a 401, so it signed itself
out about once a day. Pinned here:

  * resolve_person(strict=True) raises AuthUnavailable on a database error;
    without strict it still returns an unresolved User (sign-in callers).
  * require_auth with a valid bearer answers 503 when the person lookup or
    the token lookup fails, and still 401 for a token that resolves to nobody.
  * someone admitted only by access_grants gets 503, not 401, when the
    table has never been readable in this process;
  * the cached-person path is strict too;
  * the pool waits for a connection to come back instead of raising (in a
    worker thread, against psycopg2's real pool), still raises once
    POOL_WAIT_S has passed, and never waits on the event loop.

`python backend/auth/test_auth_unavailable.py`.
"""

import asyncio
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import psycopg2.pool  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.security import HTTPAuthorizationCredentials  # noqa: E402

from backend import database  # noqa: E402
from backend.auth import dependencies as D  # noqa: E402
from backend.auth.token_manager import TokenPayload  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


D.auth_config.allowed_users = ["alice@example.com"]


def _payload(email="alice@example.com"):
    now = datetime.now(timezone.utc)
    return TokenPayload(sub=email, email=email, name="", picture="", token_type="mcp",
                        exp=now + timedelta(days=1), iat=now, jti="j1")


class _Boom:
    """get_db_context that fails the way an exhausted pool does."""
    def __enter__(self):
        raise psycopg2.pool.PoolError("connection pool exhausted")

    def __exit__(self, *a):
        return False


def _status(coro):
    try:
        asyncio.run(coro)
        return 200
    except HTTPException as e:
        return e.status_code


def _require(token="tok"):
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    return D.require_auth(request=None, session_token=None, credentials=creds)


def test_resolve_person_strict():
    saved = database.get_db_context
    database.get_db_context = lambda: _Boom()
    D._person_cache.clear()
    try:
        u = D.resolve_person("alice@example.com")
        check("lenient: an unresolved User, as before", u.user_id is None, u)
        try:
            D.resolve_person("alice@example.com", strict=True)
            check("strict raises AuthUnavailable", False)
        except D.AuthUnavailable:
            check("strict raises AuthUnavailable", True)
    finally:
        database.get_db_context = saved


def test_require_auth_answers_503_not_401():
    saved = (D.token_manager.validate_mcp_token, D.resolve_person)
    try:
        D.token_manager.validate_mcp_token = lambda t: _payload()
        D._person_cache.clear()

        def failing(email, name="", picture="", strict=False):
            if strict:
                raise D.AuthUnavailable()
            return D.User(email=email, name=name, picture=picture)
        D.resolve_person = failing
        check("person lookup fails: 503", _status(_require()) == 503, _status(_require()))

        D.resolve_person = lambda email, name="", picture="", strict=False: D.User(
            email=email, name="", picture="", user_id=None, login_email=email)
        check("a token for nobody: still 401", _status(_require()) == 401)

        D.resolve_person = lambda email, name="", picture="", strict=False: D.User(
            email=email, name="", picture="", user_id=1, login_email=email)
        check("a good token: admitted", _status(_require()) == 200)

        def token_lookup_fails(t):
            raise psycopg2.pool.PoolError("connection pool exhausted")
        D.token_manager.validate_mcp_token = token_lookup_fails
        check("token lookup fails: 503", _status(_require()) == 503, _status(_require()))

        D.token_manager.validate_mcp_token = lambda t: None
        check("a bad token: still 401", _status(_require()) == 401)
    finally:
        D.token_manager.validate_mcp_token, D.resolve_person = saved
        D._person_cache.clear()


def test_grants_unreadable_is_503():
    saved = (D.token_manager.validate_mcp_token, D.resolve_person, D.auth_config.grants_loader,
             D.auth_config.allowed_users)
    try:
        D.token_manager.validate_mcp_token = lambda t: _payload("granted@example.com")
        D.resolve_person = lambda email, name="", picture="", strict=False: D.User(
            email=email, name="", picture="", user_id=7, login_email=email)
        D.auth_config.allowed_users = ["alice@example.com"]

        def unreadable():
            raise psycopg2.pool.PoolError("connection pool exhausted")
        D.auth_config.grants_loader = unreadable
        D.auth_config.forget_grants()
        check("grants never read: 503 for a granted person", _status(_require()) == 503,
              _status(_require()))

        D.auth_config.grants_loader = lambda: ["granted@example.com"]
        D.auth_config.forget_grants()
        check("grants readable again: admitted", _status(_require()) == 200)

        # Same guarantee under OPEN_SIGNUPS: unreadable revoked table must
        # answer 503 (never 401) for a signed-in user not on ALLOWED_USERS.
        saved_open = D.auth_config.open_signups
        saved_rev = D.auth_config.revoked_loader
        try:
            D.auth_config.open_signups = True
            D.auth_config.revoked_loader = unreadable
            D.auth_config.forget_grants()
            check("OPEN_SIGNUPS + grants unreadable: 503 not 401", _status(_require()) == 503,
                  _status(_require()))
            D.auth_config.revoked_loader = lambda: set()
            D.auth_config.forget_grants()
            check("OPEN_SIGNUPS + grants readable: admitted", _status(_require()) == 200)
        finally:
            D.auth_config.open_signups = saved_open
            D.auth_config.revoked_loader = saved_rev
            D.auth_config.forget_grants()
        check("grants readable: admitted", _status(_require()) == 200)
        D.auth_config.grants_loader = lambda: []
        D.auth_config.forget_grants()
        check("grants readable, no grant: 401", _status(_require()) == 401)
    finally:
        (D.token_manager.validate_mcp_token, D.resolve_person, D.auth_config.grants_loader,
         D.auth_config.allowed_users) = saved
        D.auth_config.forget_grants()


def test_cached_person_path_is_strict():
    saved = (D.token_manager.validate_mcp_token, D.resolve_person)
    try:
        D.token_manager.validate_mcp_token = lambda t: _payload()
        D._person_cache["alice@example.com"] = (time.time() + 60, 1, "alice@example.com", "", "", None, "person")
        seen = []

        def lapsed(email, name="", picture="", strict=False):
            seen.append(strict)
            raise D.AuthUnavailable() if strict else AssertionError("lenient call")
        D.resolve_person = lapsed
        check("cache hit that lapses: 503", _status(_require()) == 503 and seen == [True], seen)
    finally:
        D.token_manager.validate_mcp_token, D.resolve_person = saved
        D._person_cache.clear()


class _RealPool(psycopg2.pool.ThreadedConnectionPool):
    """psycopg2's own pool and its getconn/putconn, with dummy connections."""
    def _connect(self, key=None):
        import types
        import psycopg2.extensions as ext
        conn = types.SimpleNamespace(closed=0, close=lambda: None,
                                     info=types.SimpleNamespace(transaction_status=ext.TRANSACTION_STATUS_IDLE))
        if key is not None:
            self._used[key] = conn
            self._rused[id(conn)] = key
        else:
            self._pool.append(conn)
        return conn


def test_real_pool_waits():
    pool = _RealPool(1, 1)
    held = pool.getconn()
    threading.Timer(0.2, pool.putconn, args=(held,)).start()
    t0 = time.monotonic()
    got = database._getconn(pool)
    check("psycopg2's pool: waits for the returned connection",
          got is held and 0.15 <= time.monotonic() - t0 < 2.5)

    async def on_loop():
        t1 = time.monotonic()
        try:
            database._getconn(pool)
            return "got one", 0
        except psycopg2.pool.PoolError:
            return "raised", time.monotonic() - t1
    what, took = asyncio.run(on_loop())
    check("on the event loop: raises at once, no wait", what == "raised" and took < 0.05, (what, took))


class _TinyPool:
    """One connection; getconn raises PoolError while it's out, like psycopg2."""
    def __init__(self):
        self.out = False
        self.lock = threading.Lock()

    def getconn(self):
        with self.lock:
            if self.out:
                raise psycopg2.pool.PoolError("connection pool exhausted")
            self.out = True
            return "conn"

    def putconn(self, conn, close=False):
        with self.lock:
            self.out = False


def test_pool_waits_for_a_connection():
    pool = _TinyPool()
    pool.getconn()
    threading.Timer(0.2, pool.putconn, args=("conn",)).start()
    t0 = time.monotonic()
    got = database._getconn(pool)
    waited = time.monotonic() - t0
    check("waits for a returned connection", got == "conn" and 0.15 <= waited < 2, waited)

    saved = database.POOL_WAIT_S
    database.POOL_WAIT_S = 0.1
    try:
        database._getconn(pool)
        check("gives up after POOL_WAIT_S", False)
    except psycopg2.pool.PoolError:
        check("gives up after POOL_WAIT_S", True)
    finally:
        database.POOL_WAIT_S = saved

    check("get_raw_connection goes through the wait",
          "_getconn(pool)" in __import__("inspect").getsource(database.get_raw_connection))


def _run():
    for t in (test_resolve_person_strict, test_require_auth_answers_503_not_401,
              test_grants_unreadable_is_503, test_cached_person_path_is_strict,
              test_real_pool_waits,
              test_pool_waits_for_a_connection):
        print(t.__name__)
        try:
            t()
        except Exception as e:
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
            failures.append(t.__name__)
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
