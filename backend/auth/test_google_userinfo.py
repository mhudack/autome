"""Google's verified_email flag at sign-in (HUD-468), against a stubbed
userinfo response. `python backend/auth/test_google_userinfo.py`."""

import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.auth import google_oauth as G  # noqa: E402

failures: list[str] = []


def check(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
    if not ok:
        failures.append(name)


class _Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def _client_returning(data):
    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            return _Response(data)
    return Client


def _sign_in(**fields):
    data = {"email": "person@example.test", "name": "Person", "picture": "", "id": "g-1", **fields}
    old = G.httpx.AsyncClient
    G.httpx.AsyncClient = _client_returning(data)
    try:
        return asyncio.run(G.google_oauth.get_user_info("token"))
    finally:
        G.httpx.AsyncClient = old


def test_verified_true_signs_in():
    user = _sign_in(verified_email=True)
    check("a verified address signs in", user.email == "person@example.test" and user.google_id == "g-1", user)


def test_field_missing_still_signs_in():
    user = _sign_in()
    check("a response without the field isn't refused", user.email == "person@example.test", user)


def test_explicit_false_refused():
    try:
        _sign_in(verified_email=False)
    except ValueError as e:
        check("an explicit false is refused", True)
        check("the error doesn't carry the address", "person@example.test" not in str(e), str(e))
    else:
        check("an explicit false is refused", False)


def test_falsy_but_not_false_still_signs_in():
    for value in (None, 0, ""):
        user = _sign_in(verified_email=value)
        check(f"verified_email={value!r} isn't treated as false", user.email == "person@example.test", user)


def test_the_endpoint_is_the_one_that_sends_this_field():
    check("USERINFO_URL is v2, where the field is verified_email (OIDC names it email_verified)",
          G.GoogleOAuth.USERINFO_URL == "https://www.googleapis.com/oauth2/v2/userinfo", G.GoogleOAuth.USERINFO_URL)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(name, False, f"{type(e).__name__}: {e}")
    print("\n" + ("FAILED: " + ", ".join(failures) if failures else "all passed"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
