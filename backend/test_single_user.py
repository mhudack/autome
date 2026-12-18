#!/usr/bin/env python3
"""Single-user mode (HUD-448): off by default; one local login; hosted
surfaces 404; refuses to start on Fly or with a weak secret; nothing is
reachable without the login.

`python backend/test_single_user.py`.
"""

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
for _k in ("FULLDNA_SINGLE_USER", "FULLDNA_ADMIN_TOKEN", "FULLDNA_OWNER_EMAIL",
           "FLY_APP_NAME", "FLY_MACHINE_ID"):
    os.environ.pop(_k, None)

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake
    for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                 "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
        mod = types.ModuleType(name)
        for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
            setattr(mod, attr, lambda *a, **k: None)
        sys.modules[name] = mod

from fastapi.testclient import TestClient  # noqa: E402

from backend.main import app  # noqa: E402
from backend.services import single_user  # noqa: E402
from backend.auth.token_manager import token_manager  # noqa: E402
from backend.auth.dependencies import User, _admitted  # noqa: E402
import backend.test_route_auth as route_auth  # noqa: E402

failures = []
SECRET = "correct-horse-battery-staple-0123456789"


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class mode:
    _real_ensure = single_user.ensure_account

    """Single-user mode on (or with the given environment), then restored."""
    def __init__(self, **env):
        self.env = {"FULLDNA_SINGLE_USER": "1", "FULLDNA_ADMIN_TOKEN": SECRET, **env}

    def __enter__(self):
        from backend.middleware import rate_limit
        rate_limit._counter._hits.clear()   # each test starts with an empty per-caller window
        single_user.reset_failed_logins()
        self.old = {k: os.environ.get(k) for k in self.env}
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._ensure = single_user.ensure_account
        single_user.ensure_account = lambda: None   # no database here
        return self

    def __exit__(self, *exc):
        single_user.ensure_account = self._ensure
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def raises_config(**env):
    with mode(**env):
        try:
            single_user.check_startup()
        except single_user.SingleUserConfigError:
            return True
        return False


def test_off_by_default():
    check("disabled with nothing set", not single_user.enabled())
    for v in ("", "0", "false", "no", "off", "2"):
        os.environ["FULLDNA_SINGLE_USER"] = v
        check(f"disabled for {v!r}", not single_user.enabled())
    os.environ.pop("FULLDNA_SINGLE_USER")
    check("no secret matches while off", not single_user.secret_matches(SECRET))
    client = TestClient(app)
    os.environ["FULLDNA_ADMIN_TOKEN"] = SECRET
    r = client.post("/api/auth/local/login", json={"token": SECRET})
    os.environ.pop("FULLDNA_ADMIN_TOKEN")
    check("the login route is a 404 while off", r.status_code == 404 and "set-cookie" not in r.headers, r.status_code)
    check("hosted paths are not hidden while off", not single_user.enabled())
    check("startup check is silent while off", not raises_config(FULLDNA_SINGLE_USER="", FLY_APP_NAME="x"))


def test_enabled_values():
    for v in ("1", "true", "TRUE", "yes", " 1 "):
        os.environ["FULLDNA_SINGLE_USER"] = v
        check(f"enabled for {v!r}", single_user.enabled())
    os.environ.pop("FULLDNA_SINGLE_USER")


def test_startup_wiring():
    """main.py must run the check at import: a server that would start open
    must not start."""
    import subprocess
    base = {k: v for k, v in os.environ.items()
            if k not in ("FLY_APP_NAME", "FLY_MACHINE_ID", "FULLDNA_SINGLE_USER", "FULLDNA_ADMIN_TOKEN")}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import types,sys\n"
            "try:\n import sentry_sdk\nexcept ImportError:\n"
            " f=types.ModuleType('sentry_sdk'); f.init=lambda *a,**k:None; sys.modules['sentry_sdk']=f\n"
            " for n in ('sentry_sdk.integrations','sentry_sdk.integrations.fastapi','sentry_sdk.integrations.starlette','sentry_sdk.integrations.logging'):\n"
            "  m=types.ModuleType(n)\n"
            "  for a in ('FastApiIntegration','StarletteIntegration','LoggingIntegration'): setattr(m,a,lambda *a,**k:None)\n"
            "  sys.modules[n]=m\n"
            "import backend.main")
    def run(**env):
        r = subprocess.run([sys.executable, "-c", code], cwd=root, env={**base, **env},
                           capture_output=True, text=True, timeout=120)
        return r.returncode, r.stderr
    rc, err = run(FULLDNA_SINGLE_USER="1", FULLDNA_ADMIN_TOKEN=SECRET, FLY_APP_NAME="x")
    check("import fails on Fly", rc != 0 and "SingleUserConfigError" in err, err[-200:])
    rc, err = run(FULLDNA_SINGLE_USER="1", FULLDNA_ADMIN_TOKEN="short")
    check("import fails with a short secret", rc != 0 and "SingleUserConfigError" in err, err[-200:])
    rc, err = run(FULLDNA_SINGLE_USER="1", FULLDNA_ADMIN_TOKEN=SECRET)
    check("import works with a good secret", rc == 0, err[-200:])
    handlers = [h.__name__ for h in app.router.on_startup]
    check("the account is created at startup", "single_user_account" in handlers, handlers)


def test_ensure_account():
    import backend.database as database
    import backend.auth.dependencies as deps
    sql, identities = [], []

    class Conn:
        def execute(self, q, args=()):
            sql.append((q, args))

        def commit(self):
            pass

    class Ctx:
        def __enter__(self):
            return Conn()

        def __exit__(self, *a):
            return False

    old_ctx, old_rec = database.get_db_context, deps.record_identity
    database.get_db_context = lambda: Ctx()
    deps.record_identity = lambda email, **k: identities.append(email)
    try:
        os.environ.update(FULLDNA_SINGLE_USER="1", FULLDNA_ADMIN_TOKEN=SECRET)
        # `mode` swaps ensure_account for a no-op elsewhere; call the real one.
        fn = mode._real_ensure
        fn()
        fn()
        inserts = [q for q, _ in sql if q.startswith("INSERT INTO users")]
        check("it inserts the one account", len(inserts) == 2 and all("ON CONFLICT (email) DO NOTHING" in q for q in inserts))
        check("it records the identity", identities == [single_user.DEFAULT_OWNER_EMAIL] * 2, identities)
        os.environ.pop("FULLDNA_SINGLE_USER")
        sql.clear()
        fn()
        check("it does nothing while off", not sql)
    finally:
        database.get_db_context, deps.record_identity = old_ctx, old_rec
        os.environ.pop("FULLDNA_SINGLE_USER", None)
        os.environ.pop("FULLDNA_ADMIN_TOKEN", None)


def test_wrong_guess_lockout():
    with mode():
        single_user.reset_failed_logins()
        client = TestClient(app)
        # A different forwarded address each time: the per-caller limit can't
        # help when the caller picks the header, so the global cap must hold.
        codes = [client.post("/api/auth/local/login", json={"token": f"wrong-{i}"},
                             headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code
                 for i in range(single_user.FAILED_LOGIN_LIMIT)]
        check("wrong guesses are 401 up to the cap", set(codes) == {401}, codes)
        r = client.post("/api/auth/local/login", json={"token": "wrong-again"},
                        headers={"X-Forwarded-For": "10.9.9.9"})
        check("then 429", r.status_code == 429, r.status_code)
        r = client.post("/api/auth/local/login", json={"token": SECRET},
                        headers={"X-Forwarded-For": "10.9.9.8"})
        check("and the right token waits too", r.status_code == 429 and "set-cookie" not in r.headers, r.status_code)
        single_user.reset_failed_logins()
        r = client.post("/api/auth/local/login", json={"token": SECRET},
                        headers={"X-Forwarded-For": "10.9.9.7"})
        check("after the window it works", r.status_code == 200, r.status_code)
        single_user.reset_failed_logins()
        check("the per-caller limit is registered",
              ("POST", "/api/auth/local/login") in __import__("backend.middleware.rate_limit", fromlist=["LIMITS"]).LIMITS)


def test_startup_refusals():
    check("refuses on Fly", raises_config(FLY_APP_NAME="autome-app"))
    check("refuses on a Fly machine", raises_config(FLY_MACHINE_ID="abc"))
    check("refuses an empty secret", raises_config(FULLDNA_ADMIN_TOKEN=""))
    check("refuses a missing secret", raises_config(FULLDNA_ADMIN_TOKEN=None))
    check("refuses a short secret", raises_config(FULLDNA_ADMIN_TOKEN="short"))
    check("refuses a blank secret", raises_config(FULLDNA_ADMIN_TOKEN=" " * 20))
    check("accepts a long one", not raises_config())


def test_secret_comparison():
    with mode():
        check("right secret", single_user.secret_matches(SECRET))
        check("wrong secret", not single_user.secret_matches(SECRET + "x"))
        check("empty candidate", not single_user.secret_matches(""))
        check("none candidate", not single_user.secret_matches(None))
    with mode(FULLDNA_ADMIN_TOKEN="short"):
        check("a short configured secret matches nothing", not single_user.secret_matches("short"))
    with mode(FULLDNA_ADMIN_TOKEN="  " + SECRET + "  "):
        check("padding around the secret is ignored on both sides", single_user.secret_matches(SECRET)
              and single_user.secret_matches(" " + SECRET))
    with mode():
        check("same length, different value", not single_user.secret_matches("x" * len(SECRET)))


def test_login():
    with mode():
        client = TestClient(app)
        r = client.post("/api/auth/local/login", json={"token": "nope" * 8})
        check("wrong token is a 401 with no cookie", r.status_code == 401 and "set-cookie" not in r.headers, r.status_code)
        r = client.post("/api/auth/local/login", json={})
        check("missing token is refused", r.status_code == 422 and "set-cookie" not in r.headers, r.status_code)
        r = client.post("/api/auth/local/login", json={"token": SECRET})
        check("right token is a 200", r.status_code == 200, r.status_code)
        cookie = r.cookies.get("fulldna_session")
        check("and sets the session cookie", bool(cookie))
        payload = token_manager.decode_token(cookie) if cookie else None
        check("for the one account", payload is not None and payload.email == single_user.owner_email()
              and payload.token_type == "session")
        check("httponly", "httponly" in r.headers.get("set-cookie", "").lower())


def test_admission():
    owner = single_user.DEFAULT_OWNER_EMAIL
    with mode():
        mk = lambda e, **k: User(email=e, name="x", picture="", user_id=7, login_email=e, **k)
        check("the owner is admitted", _admitted(mk(owner)) is not None)
        check("anyone else is refused", _admitted(mk("someone@example.com")) is None)
        check("a linked address that isn't the owner is refused",
              _admitted(User(email=owner, name="x", picture="", user_id=7, login_email="x@example.com")) is None)
        check("an agent row is refused", _admitted(mk(owner, kind="agent")) is None)
        check("no person is refused", _admitted(User(email=owner, name="x", picture="")) is None)
    with mode(FULLDNA_OWNER_EMAIL="Me@Home.Example"):
        check("a configured owner address", _admitted(mk("me@home.example")) is not None
              and _admitted(mk(owner)) is None)


def test_hosted_surfaces_404():
    with mode():
        client = TestClient(app)
        hidden = sorted({(m, r.path) for r in route_auth.all_api_routes() for m in (r.methods or [])
                         if single_user.is_hidden(r.path.split("{")[0].rstrip("/") or "/")})
        check("there are hosted routes to hide", len(hidden) > 50, len(hidden))
        bad = []
        for method, path in hidden:
            url = path.replace("{request_id}", "1").replace("{", "x").replace("}", "")
            r = client.request(method, url)
            if r.status_code != 404:
                bad.append((method, url, r.status_code))
        check("every hosted route is a 404", not bad, bad[:5])
        for p in ("/api/waitlist", "/api/invites", "/api/invites/lookup", "/api/operator/support",
                  "/api/auth/login", "/api/auth/callback",
                  "/api/auth/mobile/login", "/api/internal/email/dispatch"):
            check(f"{p} is hidden", single_user.is_hidden(p))
        check("a lookalike prefix is not hidden", not single_user.is_hidden("/api/waitlisting"))
        check("the local login stays", not single_user.is_hidden("/api/auth/local/login"))
        check("the app's own routes stay", not single_user.is_hidden("/api/auth/me"))


def test_nothing_reachable_without_the_login():
    with mode():
        client = TestClient(app)
        open_routes = route_auth.unauthenticated_routes()
        # Answers without a person, by design: status says "not signed in", and
        # authorize checks its parameters before it ever looks for a session.
        by_design = {("GET", "/api/auth/status"), ("GET", "/api/auth/oauth/authorize")}
        bad = []
        n = 0
        for r in route_auth.all_api_routes():
            for method in (r.methods or []):
                if (method, r.path) in open_routes | by_design or method in ("HEAD", "OPTIONS"):
                    continue
                url = r.path.replace("{", "x").replace("}", "")
                resp = client.request(method, url)
                n += 1
                if resp.status_code not in (401, 403, 404):
                    bad.append((method, r.path, resp.status_code))
        check("many routes were probed", n > 150, n)
        check("each answers 401/403/404 with no cookie", not bad, bad[:5])
        resp = client.get("/api/auth/me", cookies={"fulldna_session": "garbage"})
        check("a forged cookie is refused", resp.status_code == 401, resp.status_code)
        forged = token_manager.create_session_token(email=single_user.DEFAULT_OWNER_EMAIL, name="x", picture="")
        # A cookie signed with some other key is not the login.
        import jwt as _jwt
        bogus = _jwt.encode({"email": single_user.DEFAULT_OWNER_EMAIL, "token_type": "session"}, "other-key", algorithm="HS256")
        resp = client.get("/api/auth/me", cookies={"fulldna_session": bogus})
        check("a cookie signed with another key is refused", resp.status_code == 401, resp.status_code)
        check("our own token decodes (control)", token_manager.decode_token(forged) is not None)


def _run():
    for t in (test_off_by_default, test_enabled_values, test_startup_wiring, test_ensure_account,
              test_wrong_guess_lockout, test_startup_refusals, test_secret_comparison, test_login,
              test_admission, test_hosted_surfaces_404, test_nothing_reachable_without_the_login):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
