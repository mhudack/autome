#!/usr/bin/env python3
"""The database principal is the user the route receives, bound once (HUD-438 a1).

`python backend/auth/test_principal_binding.py`. No database: the credential
lookups are stubbed, the real auth dependencies run in a real FastAPI app.

Security's probe (finding 9): with binding in an inner resolver,
require_operator_hidden handed the route the cookie's person while the
database was bound to the bearer's. Now only the dependency that returns the
user binds, set-once: the same person again is a no-op, a different one is a
400 (never a 401, which signs the iOS app out, HUD-433).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth import dependencies as D  # noqa: E402
from backend.services import db_context  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


A = D.User(email="a@bind.test", name="", picture="", user_id=101)
B = D.User(email="b@bind.test", name="", picture="", user_id=202)
BY_TOKEN = {"cookie-a": A, "cookie-b": B, "bearer-a": A, "bearer-b": B}
seen_inside_lookup = []


async def _fake_session(token):
    seen_inside_lookup.append(db_context.current())
    return BY_TOKEN.get(token)


async def _fake_bearer(token):
    seen_inside_lookup.append(db_context.current())
    return BY_TOKEN.get(token)


D._session_user_lookup = _fake_session
D._bearer_user_lookup = _fake_bearer
D.auth_config.operators = ["a@bind.test", "b@bind.test"]

import backend.routers.account as _account  # noqa: E402
_account._app_bearer = lambda token, user_id: True   # treat every bearer as the native app's


def _bound():
    p = db_context.current()
    return None if p is None else {"user_id": p.user_id, "kind": p.kind}


app = FastAPI()


@app.get("/hidden")
async def hidden(user=Depends(D.require_operator_hidden)):
    return {"route": user.user_id, "bound": _bound()}


@app.get("/two")
async def two(cookie_user=Depends(D.get_current_user), bearer_user=Depends(D.get_mcp_user)):
    return {"route": [getattr(cookie_user, "user_id", None), getattr(bearer_user, "user_id", None)],
            "bound": _bound()}


@app.get("/auth")
async def auth(user=Depends(D.require_auth)):
    return {"route": user.user_id, "bound": _bound()}


@app.get("/auth-sync")
def auth_sync(user=Depends(D.require_auth)):
    return {"route": user.user_id, "bound": _bound()}


@app.get("/op")
async def op(user=Depends(D.require_operator)):
    return {"route": user.user_id, "bound": _bound()}


@app.get("/optional")
async def optional(user=Depends(D.get_optional_user)):
    return {"route": getattr(user, "user_id", None), "bound": _bound()}


@app.get("/nobody")
async def nobody():
    return {"bound": _bound()}


def _get(client, path, cookie=None, bearer=None):
    client.cookies.clear()
    if cookie:
        client.cookies.set("fulldna_session", cookie)
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    return client.get(path, headers=headers)


def _run() -> int:
    D.auth_config.allowed_users = ["a@bind.test", "b@bind.test"]
    D.auth_config.grants_loader = lambda: list(D.auth_config.allowed_users)
    D.auth_config.forget_grants()
    with TestClient(app) as client:
        r = _get(client, "/hidden", cookie="cookie-a", bearer="bearer-b")
        j = r.json()
        check("require_operator_hidden, cookie A + bearer B: the route gets A and the database is bound to A",
              r.status_code == 200 and j["route"] == A.user_id and j["bound"] == {"user_id": A.user_id, "kind": "operator"},
              (r.status_code, j))
        r = _get(client, "/hidden", bearer="bearer-b")
        j = r.json()
        check("require_operator_hidden, bearer B alone: bound to B, the user the route gets",
              r.status_code == 200 and j["route"] == B.user_id and j["bound"]["user_id"] == B.user_id, (r.status_code, j))
        r = _get(client, "/two", cookie="cookie-a", bearer="bearer-b")
        check("a route that takes cookie A and bearer B as two users is refused with 400, not 401",
              r.status_code == 400, (r.status_code, r.text))
        r = _get(client, "/two", cookie="cookie-a", bearer="bearer-a")
        j = r.json()
        check("cookie A + bearer A on that route: one person, bound once",
              r.status_code == 200 and j["bound"]["user_id"] == A.user_id, (r.status_code, j))
        r = _get(client, "/auth", cookie="cookie-a", bearer="bearer-b")
        j = r.json()
        check("require_auth, cookie A + bearer B: cookie wins, bound to A",
              r.status_code == 200 and j["route"] == A.user_id and j["bound"]["user_id"] == A.user_id, (r.status_code, j))
        r = _get(client, "/auth-sync", bearer="bearer-b")
        j = r.json()
        check("a sync route sees the binding (threadpool copies the context)",
              r.status_code == 200 and j["bound"]["user_id"] == B.user_id, (r.status_code, j))
        r = _get(client, "/op", cookie="cookie-b")
        j = r.json()
        check("require_operator binds the kind operator over require_auth's person",
              j.get("bound") == {"user_id": B.user_id, "kind": "operator"}, j)
        r = _get(client, "/optional")
        check("get_optional_user with nothing binds nothing", r.json() == {"route": None, "bound": None}, r.json())
        r = _get(client, "/nobody")
        check("the next request on the same client starts with no person (no carry-over)",
              r.json() == {"bound": None}, r.json())
    check("credential lookups run under pre_auth, not as anybody",
          seen_inside_lookup and all(p is db_context.PRE_AUTH for p in seen_inside_lookup),
          set(map(repr, seen_inside_lookup)))
    check("_bind_principal is private: db_context has no public bind",
          not hasattr(db_context, "bind") and not hasattr(db_context, "bind_principal"))
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
