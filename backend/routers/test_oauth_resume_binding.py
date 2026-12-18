#!/usr/bin/env python3
"""A resumed front-door authorization goes only to the person it was kept for.

The resume link (/api/auth/oauth/resume?nonce=) is unauthenticated and travels
in URLs. It now carries a short-lived signed `expect` claim naming the person;
/oauth/authorize and the consent screen's approve refuse anyone else, signed
in already or signed in on the way (security review, Oct 10 2026).
"""

import inspect
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

from backend.routers import auth as A  # noqa: E402
from backend.auth.dependencies import User  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_the_claim_admits_only_its_person():
    tok = A._expect_token("Person@Example.com")
    me = User(email="person@example.com", name="", picture="", user_id=7, login_email="person@example.com")
    other = User(email="someone@else.com", name="", picture="", user_id=8, login_email="someone@else.com")
    check("its person passes", A._expect_ok(tok, me))
    check("anyone else is refused", not A._expect_ok(tok, other))
    check("no session is refused", not A._expect_ok(tok, None))
    check("a garbage claim is refused", not A._expect_ok("nonsense", me))
    check("no claim means no constraint", A._expect_ok(None, other))
    from backend.auth.token_manager import token_manager
    session = token_manager.create_session_token("person@example.com", "", "")
    check("a session token isn't a claim", not A._expect_ok(session, me))


def test_every_path_carries_and_checks_it():
    authorize = inspect.getsource(A.oauth_authorize)
    approve = inspect.getsource(A.oauth_authorize_approve)
    resume = inspect.getsource(A.oauth_resume)
    check("authorize checks before issuing a code", authorize.find("_expect_ok") < authorize.find("create_authorization_code"))
    check("authorize keeps it through Google sign-in", '"expect": expect' in authorize)
    check("consent forms carry it", '"expect": expect or ""' in authorize)
    check("approve checks it", "_expect_ok" in approve)
    check("resume adds it", "_expect_token" in resume)
    callback = inspect.getsource(A)
    check("the Google callback round trip keeps it", '"expect": oauth_params.get("expect")' in callback)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
