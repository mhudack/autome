#!/usr/bin/env python3
"""Auth on a database failure fails closed, and answers the right thing (HUD-434).

  * the revocation list: a cold process (never loaded) or a stale one can't
    say a cookie is not revoked, so session_is_revoked raises; a recently
    loaded list keeps serving through a failed re-read;
  * _session_user turns that into a 503;
  * the hidden routes' wrappers read a 503 as "nobody", so
    require_operator_hidden answers 404, never a 503 that shows the route;
  * revoking a sign-in token deletes the push tokens it registered.

`python backend/auth/test_db_failure_closed.py`.
"""
import asyncio
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402
from fastapi.security import HTTPAuthorizationCredentials  # noqa: E402

from backend.auth import dependencies as D  # noqa: E402
from backend.auth import token_manager as TM  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


@contextmanager
def _broken():
    raise RuntimeError("db down")
    yield  # pragma: no cover


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, revoked=()):
        self.revoked = revoked
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append((" ".join(sql.split()), params))
        if sql.lstrip().startswith("SELECT jti"):
            return _Rows([{"jti": j} for j in self.revoked])
        return _Rows([])

    def commit(self):
        pass


def _reset():
    TM.TokenManager._revoked = set()
    TM.TokenManager._revoked_until = 0.0
    TM.TokenManager._revoked_loaded_at = None


def test_revocation_list_fails_closed():
    tm = TM.token_manager
    saved = TM.get_db_context
    try:
        _reset()
        TM.get_db_context = _broken
        try:
            tm.session_is_revoked("j1")
            check("a cold process with a failing read raises", False)
        except TM.SessionCheckUnavailable:
            check("a cold process with a failing read raises", True)
        TM.TokenManager._revoked_until = 0.0   # past the 5 s back-off
        check("no jti is not revoked, no read", tm.session_is_revoked(None) is False)

        conn = _Conn(revoked=["dead"])
        TM.get_db_context = lambda: _ctx(conn)
        check("a loaded list says revoked", tm.session_is_revoked("dead") is True)
        check("and not revoked", tm.session_is_revoked("alive") is False)

        # Expired TTL, failing read, fresh copy: keep serving it.
        TM.TokenManager._revoked_until = 0.0
        TM.get_db_context = _broken
        check("a recent copy serves through a failed re-read",
              tm.session_is_revoked("dead") is True and tm.session_is_revoked("alive") is False)
        # Same, but the copy is older than the limit.
        TM.TokenManager._revoked_loaded_at = time.time() - TM.TokenManager._revoked_max_age_s - 5
        try:
            tm.session_is_revoked("alive")
            check("a stale copy raises", False)
        except TM.SessionCheckUnavailable:
            check("a stale copy raises", True)
    finally:
        TM.get_db_context = saved
        _reset()


@contextmanager
def _ctx(conn):
    yield conn


def test_session_user_is_503_when_unknowable():
    saved = D.token_manager.session_is_revoked
    savedd = D.token_manager.decode_token

    def boom(jti):
        raise TM.SessionCheckUnavailable()
    now = datetime.now(timezone.utc)
    D.token_manager.decode_token = lambda t: TM.TokenPayload(
        sub="x", email="x@g.test", name="", picture="", token_type="session",
        exp=now + timedelta(days=1), iat=now, jti="j")
    D.token_manager.session_is_revoked = boom
    try:
        try:
            asyncio.run(D._session_user("tok"))
            check("_session_user: 503", False)
        except HTTPException as e:
            check("_session_user: 503 with Retry-After",
                  e.status_code == 503 and e.headers.get("Retry-After"), e.status_code)
        # The hidden twin reads it as nobody; require_operator_hidden then 404s.
        check("get_current_user_hidden: nobody", asyncio.run(D.get_current_user_hidden("tok")) is None)
        try:
            asyncio.run(D.require_operator_hidden(None, None, None))
            check("require_operator_hidden: 404", False)
        except HTTPException as e:
            check("require_operator_hidden: 404", e.status_code == 404)
    finally:
        D.token_manager.session_is_revoked = saved
        D.token_manager.decode_token = savedd


def test_hidden_bearer_twin():
    saved = D._bearer_user

    async def unavailable(token):
        raise D._unavailable()
    D._bearer_user = unavailable
    try:
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="t")
        check("get_mcp_user_hidden: nobody on a 503", asyncio.run(D.get_mcp_user_hidden(creds)) is None)
        try:
            asyncio.run(D.get_mcp_user(creds))
            check("get_mcp_user still 503s", False)
        except HTTPException as e:
            check("get_mcp_user still 503s", e.status_code == 503)
    finally:
        D._bearer_user = saved


def test_revoking_a_token_drops_its_push_tokens():
    saved = TM.get_db_context

    class Cur:
        rowcount = 1

    class C(_Conn):
        def execute(self, sql, params=()):
            self.sql.append((" ".join(sql.split()), params))
            r = _Rows([])
            r._cursor = Cur()
            return r
    conn = C()
    TM.get_db_context = lambda: _ctx(conn)
    try:
        ok = TM.token_manager.revoke_mcp_token("tok-1", 7)
        deletes = [s for s in conn.sql if s[0].startswith("DELETE FROM push_device_tokens")]
        check("revoke deletes the device rows it registered",
              ok and len(deletes) == 1 and deletes[0][1] == ("tok-1", 7)
              and "mcp_token_id" in deletes[0][0], conn.sql)
        Cur.rowcount = 0
        conn.sql.clear()
        ok = TM.token_manager.revoke_mcp_token("tok-1", 8)
        check("a wrong owner revokes and deletes nothing",
              not ok and not any(s[0].startswith("DELETE") for s in conn.sql), conn.sql)
    finally:
        TM.get_db_context = saved


def test_failed_read_backs_off_and_stays_closed():
    tm = TM.token_manager
    saved = TM.get_db_context
    calls = []

    @contextmanager
    def counting():
        calls.append(1)
        raise RuntimeError("db down")
        yield  # pragma: no cover
    try:
        _reset()
        TM.get_db_context = counting
        for _ in range(3):
            try:
                tm.session_is_revoked("j")
                check("cold + backed off still raises", False)
            except TM.SessionCheckUnavailable:
                pass
        check("cold + backed off still raises, one read in the window", len(calls) == 1, len(calls))
    finally:
        TM.get_db_context = saved
        _reset()


def test_other_callers_fail_closed():
    import backend.routers.account as A
    import backend.routers.auth as RA
    now = datetime.now(timezone.utc)
    pay = TM.TokenPayload(sub="x", email="x@g.test", name="", picture="", token_type="session",
                          exp=now + timedelta(days=1), iat=now, jti="j")
    tm = TM.token_manager
    saved = (tm.session_is_revoked, tm.decode_token)

    def boom(jti):
        raise TM.SessionCheckUnavailable()
    tm.session_is_revoked = boom
    tm.decode_token = lambda t: pay
    try:
        user = D.User(email="x@g.test", name="", picture="", user_id=1)
        check("owner_credential: unknown is not 'web'",
              asyncio.run(A.owner_credential(user, "cookie", None)) is None)
        from types import SimpleNamespace
        req = SimpleNamespace(cookies={RA.auth_config.cookie_name: "cookie"})
        try:
            asyncio.run(RA.create_mcp_token(req, user, "Claude"))
            check("create_mcp_token: 503", False)
        except HTTPException as e:
            check("create_mcp_token: 503", e.status_code == 503, e.status_code)
    finally:
        tm.session_is_revoked, tm.decode_token = saved


def test_hidden_route_is_404_through_the_app():
    from fastapi import FastAPI, Depends
    from fastapi.testclient import TestClient
    app = FastAPI()

    @app.get("/h")
    async def h(user=Depends(D.require_operator_hidden)):
        return {"ok": True}

    @app.get("/p")
    async def p(user=Depends(D.require_auth)):
        return {"ok": True}
    tm = TM.token_manager
    saved = tm.session_is_revoked, tm.decode_token
    now = datetime.now(timezone.utc)

    def boom(jti):
        raise TM.SessionCheckUnavailable()
    tm.session_is_revoked = boom
    tm.decode_token = lambda t: TM.TokenPayload(
        sub="x", email="x@g.test", name="", picture="", token_type="session",
        exp=now + timedelta(days=1), iat=now, jti="j")
    try:
        c = TestClient(app)
        c.cookies.set("fulldna_session", "tok")
        check("hidden route: 404 on a database failure", c.get("/h").status_code == 404)
        check("ordinary route: still 503", c.get("/p").status_code == 503)
    finally:
        tm.session_is_revoked, tm.decode_token = saved


def _run():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        print(name)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            check(f"{name} raised", False, repr(e))
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
