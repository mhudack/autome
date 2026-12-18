#!/usr/bin/env python3
"""Every request is admitted, not only sign-in; signing out ends the session.

The allowlist was checked once, at sign-in. After that a cookie, an MCP token
or a refresh chain kept working for someone taken off the list; a token minted
for no person resolved to User(user_id=None) and was let through; and logging
out only deleted the cookie, while the rolling refresh kept the session alive
for ever (tenancy audit, Oct 2026).

`python backend/auth/test_session_gate.py`.
"""

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.auth import dependencies as D  # noqa: E402
from backend.auth.token_manager import TokenManager, TokenPayload  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


D.auth_config.allowed_users = ["alice@example.com", "alice@example.com"]
D.auth_config.operators = ["ops@example.com"]
# The allowlist as access_grants, so the gate never reads a database here: an
# unreadable table answers 503 now, not the ALLOWED_USERS fallback (HUD-433).
D.auth_config.grants_loader = lambda: list(D.auth_config.allowed_users)
D.auth_config.forget_grants()
PEOPLE = {"alice@example.com": 1, "alice@example.com": 2, "gone@example.com": 3, "ops@example.com": 4}


async def fake_resolve(email, name="", picture=""):
    return D.User(email=email, name=name, picture=picture, user_id=PEOPLE.get(email), login_email=email)

D._resolve = fake_resolve


def payload(email, jti="j1", kind="session"):
    now = datetime.now(timezone.utc)
    return TokenPayload(sub=email, email=email, name="", picture="", token_type=kind,
                        exp=now + timedelta(days=1), iat=now, jti=jti)


def test_admission():
    adm = D._admitted
    check("allowlisted person admitted", adm(D.User("alice@example.com", "", "", 1, "alice@example.com")))
    check("someone taken off the list refused", adm(D.User("gone@example.com", "", "", 3, "gone@example.com")) is None)
    check("a token for nobody refused", adm(D.User("", "", "", None, "")) is None)
    check("an operator admitted", adm(D.User("ops@example.com", "", "", 4, "ops@example.com")))
    check("a linked address admitted by its canonical one",
          adm(D.User("alice@example.com", "", "", 1, "other@example.com")))


def test_sessions_and_revocation():
    tm = D.token_manager
    revoked = set()
    tm.decode_token = lambda token: payload(*token.split("|"))
    TokenManager.session_is_revoked = lambda self, jti: jti in revoked
    s = lambda tok: asyncio.run(D._session_user(tok))  # noqa: E731
    check("a valid session resolves", s("alice@example.com|j1") is not None)
    check("a removed person's session doesn't", s("gone@example.com|j2") is None)
    revoked.add("j1")
    check("a signed-out session doesn't", s("alice@example.com|j1") is None)
    check("an MCP token is not a session", s("alice@example.com|j3|mcp") is None)


def test_a_revoked_grant_ends_admission():
    """HUD-16: revoking a row in access_grants refuses the next request once
    the cache window passes (or at once, in the process that revoked it)."""
    grants = {"alice@example.com", "alice@example.com"}
    saved = D.auth_config.grants_loader
    D.auth_config.grants_loader = lambda: set(grants)
    D.auth_config.forget_grants()
    try:
        u = D.User("alice@example.com", "", "", 2, "alice@example.com")
        check("granted person admitted", D._admitted(u) is not None)
        grants.discard("alice@example.com")
        D.auth_config.forget_grants()
        check("revoked person refused", D._admitted(u) is None)
    finally:
        D.auth_config.grants_loader = saved
        D.auth_config.forget_grants()


def test_bearer_goes_through_the_gate():
    async def fake_validate(token):
        return payload(token, kind="mcp")
    D._validate_bearer = fake_validate
    b = lambda tok: asyncio.run(D._bearer_user(tok))  # noqa: E731
    check("allowlisted bearer admitted", b("alice@example.com") is not None)
    check("removed person's bearer refused", b("gone@example.com") is None)
    check("bearer for nobody refused", b("") is None)


def test_new_sessions_carry_a_jti():
    tm = TokenManager.__new__(TokenManager)
    tm.secret_key, tm.algorithm = "s", "HS256"
    from jose import jwt
    tok = TokenManager.create_session_token(tm, "alice@example.com", "", "")
    check("session token has a jti", bool(jwt.get_unverified_claims(tok).get("jti")))


def _run():
    for t in (test_admission, test_sessions_and_revocation, test_bearer_goes_through_the_gate,
              test_new_sessions_carry_a_jti):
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
