"""The demo's routes as a visitor and a cache see them (HUD-30).

  D-02  A demo response is the same bytes with a real session cookie, with a
        bearer token and with neither, and never carries Set-Cookie. No
        handler takes a Request, Cookie, Header or auth dependency.
  D-03  A cookie past the halfway point of its life is refreshed on a normal
        route (the control) and is NOT on a demo route. Demo responses are
        public with an ETag; real routes stay private, no-store.
  D-06  Every route under /api/demo/ is a GET; anything else is refused
        before a handler runs.
  D-07  Traversal, encoded traversal, absolute paths, NUL bytes and junk all
        get the same fixed 404. `days` is clamped and never echoed.
  D-15  X-Robots-Tag: noindex on every demo response, 404s included.

`python backend/routers/test_demo_routes.py`.
"""

import inspect
import logging
import os
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

logging.getLogger("httpx").setLevel(logging.WARNING)

from fastapi.testclient import TestClient  # noqa: E402
from jose import jwt  # noqa: E402

import backend.main as main  # noqa: E402
from backend.auth.config import auth_config  # noqa: E402
from backend.auth.token_manager import token_manager  # noqa: E402
from backend.routers import demo as demo_router  # noqa: E402

ROUTES = [
    "/api/demo/profile", "/api/demo/daily", "/api/demo/workouts", "/api/demo/blood/trends",
    "/api/demo/blood/reports", "/api/demo/pgx", "/api/demo/journal", "/api/demo/answers",
]
COOKIE = auth_config.cookie_name


def _client():
    return TestClient(main.app)


def _session(age_days: float) -> str:
    """A session token issued `age_days` ago, signed with the app's key."""
    now = datetime.now(timezone.utc)
    iat = now - timedelta(days=age_days)
    return jwt.encode({
        "sub": "visitor@example.com", "email": "visitor@example.com", "name": "V",
        "picture": "", "token_type": "session", "iat": iat,
        "exp": iat + timedelta(days=auth_config.session_expire_days), "jti": "hud30-test",
    }, token_manager.secret_key, algorithm=token_manager.algorithm)


def _set_cookies(r) -> list:
    return [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie"]


class _RefreshWouldHappen:
    """Make the rolling refresh's own checks pass without a database, so a
    control request proves the refresh is live and the demo's exemption is
    what stops it."""

    def __enter__(self):
        import backend.auth.dependencies as deps
        self.deps = deps
        self.saved = (auth_config.is_email_allowed, token_manager.session_is_revoked,
                      deps.resolve_person, deps.issued_before_account)
        person = types.SimpleNamespace(user_id=4242)
        auth_config.is_email_allowed = lambda *_a, **_k: True
        token_manager.session_is_revoked = lambda *_a, **_k: False
        deps.resolve_person = lambda *_a, **_k: person
        deps.issued_before_account = lambda *_a, **_k: False
        return self

    def __exit__(self, *exc):
        del auth_config.is_email_allowed
        token_manager.session_is_revoked = self.saved[1]
        self.deps.resolve_person = self.saved[2]
        self.deps.issued_before_account = self.saved[3]


# ── D-02 ───────────────────────────────────────────────────────────────────

def test_handlers_take_nothing_that_identifies_the_caller():
    from fastapi import Request
    from backend.routers.demo import router
    for route in router.routes:
        params = inspect.signature(route.endpoint).parameters
        for name, p in params.items():
            assert p.annotation is not Request, f"{route.path} takes a Request"
            assert name in ("days", "rest"), f"{route.path} takes {name!r}"
        deps = [d.call.__name__ for d in route.dependant.dependencies]
        assert not deps, f"{route.path} depends on {deps}"
    src = (ROOT / "backend/routers/demo.py").read_text()
    for word in ("Cookie(", "Header(", "Depends(", "bearer_scheme", "require_auth",
                 "get_current_user", "get_optional_user", "get_mcp_user", "set_cookie", "jwt"):
        assert word not in src, f"demo.py mentions {word}"


def test_same_bytes_whoever_asks_and_no_cookie_set():
    c = _client()
    fresh = _session(0)
    for path in ROUTES:
        anon = c.get(path)
        with_cookie = c.get(path, cookies={COOKIE: fresh})
        with_bearer = c.get(path, headers={"Authorization": "Bearer " + fresh})
        both = c.get(path, cookies={COOKIE: fresh}, headers={"Authorization": "Bearer x.y.z"})
        for r in (anon, with_cookie, with_bearer, both):
            assert r.status_code == 200, (path, r.status_code)
            assert r.content == anon.content, f"{path} differs by caller"
            assert not _set_cookies(r), f"{path} set a cookie"
        c.cookies.clear()


def _code_identifiers(path: Path) -> set:
    """Every name and attribute the file's code uses (docstrings and comments
    don't count), lowercased."""
    import ast
    out = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Name):
            out.add(node.id.lower())
        elif isinstance(node, ast.Attribute):
            out.add(node.attr.lower())
        elif isinstance(node, ast.alias):
            out.add((node.asname or node.name).lower())
        elif isinstance(node, ast.arg):
            out.add(node.arg.lower())
    return out


def test_no_auth_route_changed():
    """The demo adds nothing under /api/auth/ and its code touches no token,
    session, cookie or JWT."""
    from backend.test_route_auth import all_api_routes
    for r in all_api_routes():
        if r.path.startswith("/api/auth"):
            assert r.endpoint.__module__ != "backend.routers.demo", r.path
    for f in ("backend/routers/demo.py", "backend/services/demo_fixtures.py"):
        names = _code_identifiers(ROOT / f)
        bad = sorted(n for n in names if any(w in n for w in ("token", "session", "cookie", "jwt", "mcp", "auth", "request", "header")))
        assert not bad, f"{f} uses {bad}"


# ── D-03 ───────────────────────────────────────────────────────────────────

def test_an_old_cookie_is_refreshed_elsewhere_but_never_on_the_demo():
    old = _session(auth_config.session_expire_days * 0.75)
    assert token_manager.decode_token(old), "the forged session doesn't decode; the test is broken"
    with _RefreshWouldHappen():
        c = _client()
        control = c.get("/api/mood/phq9/questions", cookies={COOKIE: old})
        c.cookies.clear()
        assert control.status_code == 200, control.status_code
        assert any(v.startswith(COOKIE + "=") for v in _set_cookies(control)), \
            "control: the refresh didn't fire, so the demo half proves nothing"
        for path in ROUTES + ["/api/demo/nothing-here"]:
            r = c.get(path, cookies={COOKIE: old})
            c.cookies.clear()
            assert not _set_cookies(r), f"{path} refreshed a session on a public response"


def test_demo_is_public_with_an_etag_and_real_routes_stay_private():
    c = _client()
    for path in ROUTES:
        r = c.get(path)
        assert r.headers.get("cache-control") == "public, max-age=300", (path, r.headers.get("cache-control"))
        etag = r.headers.get("etag") or ""
        assert etag.startswith('"') and len(etag) == 34, (path, etag)
        assert "vary" not in {k.lower() for k in r.headers} or "cookie" not in r.headers["vary"].lower()
    # Real GET routes, refused or not, are never publicly cacheable.
    for path in ("/api/blood/trends", "/api/blood/reports", "/api/oura/daily", "/api/me/features",
                 "/api/genome/pharmcat", "/api/auth/status", "/api/mood/phq9/questions"):
        r = c.get(path)
        cc = r.headers.get("cache-control", "")
        assert cc == "private, no-store", (path, r.status_code, cc)


def test_the_cookie_strip_catches_a_later_middleware():
    """The outermost guard removes a Set-Cookie added on a demo path by
    anything inside it."""
    from starlette.responses import Response
    import asyncio

    class _Req:
        class url:
            path = "/api/demo/profile"

    async def call_next(_req):
        r = Response(b"{}")
        r.set_cookie(COOKIE, "leaked")
        r.set_cookie("other", "x")
        return r

    resp = asyncio.run(main.demo_sets_no_cookies(_Req(), call_next))
    assert "set-cookie" not in resp.headers, resp.headers


# ── D-06 ───────────────────────────────────────────────────────────────────

def test_only_get_under_the_prefix():
    from backend.test_route_auth import all_api_routes
    bad = [(sorted(r.methods), r.path) for r in all_api_routes()
           if r.path.startswith("/api/demo") and r.methods - {"GET", "HEAD", "OPTIONS"}]
    assert not bad, bad
    c = _client()
    for method in ("post", "put", "patch", "delete"):
        for path in ROUTES[:3] + ["/api/demo/anything"]:
            r = getattr(c, method)(path)
            assert r.status_code == 405, (method, path, r.status_code)
            assert not _set_cookies(r)


# ── D-07, D-15 ─────────────────────────────────────────────────────────────

def test_unknown_and_hostile_paths_get_the_same_fixed_404():
    c = _client()
    hostile = [
        "/api/demo/nope", "/api/demo/../demo/profile/x", "/api/demo/%2e%2e/%2e%2e/etc/passwd",
        "/api/demo/..%2f..%2fbackend%2fmain.py", "/api/demo//etc/passwd", "/api/demo/%00",
        "/api/demo/profile%00.json", "/api/demo/persona", "/api/demo/answers.json",
        "/api/demo/blood", "/api/demo/blood/trends/LDL", "/api/demo/" + "a" * 5000,
        "/api/demo/<script>alert(1)</script>",
    ]
    for path in hostile:
        r = c.get(path)
        assert r.status_code == 404, (path, r.status_code)
        assert r.content == b'{"detail":"Not Found"}', (path, r.content[:100])
        assert r.headers.get("x-robots-tag") == "noindex", path
        assert not _set_cookies(r)


def test_days_is_clamped_and_never_echoed():
    c = _client()
    import json
    cases = {"1": 7, "7": 7, "8": 30, "30": 30, "31": 90, "90": 90, "91": 365, "365": 365,
             "366": 365, "0": 7, "999999": 365, "9" * 400: 90, "-5": 90, "abc": 90, "1e3": 90,
             "30;drop": 90, "%00": 90, "<script>": 90, "": 90, "٣": 90}
    for raw, expect in cases.items():
        r = c.get("/api/demo/daily", params={"days": raw})
        assert r.status_code == 200, (raw[:20], r.status_code)
        body = r.json()
        assert body["days"] == expect, (raw[:20], body["days"])
        assert len(body["rows"]) == expect, (raw[:20], len(body["rows"]))
        if raw and not raw.isdigit():
            assert raw not in r.text, f"echoed {raw[:20]!r}"
        w = c.get("/api/demo/workouts", params={"days": raw})
        assert w.status_code == 200 and json.loads(w.content)["days"] == expect


def test_every_demo_response_is_noindex():
    c = _client()
    for path in ROUTES:
        assert c.get(path).headers.get("x-robots-tag") == "noindex", path


def test_responses_are_bounded():
    """D-13: each response under about 1 MB, the fixtures under about 5 MB."""
    c = _client()
    for path in ROUTES + ["/api/demo/daily?days=365", "/api/demo/workouts?days=365"]:
        n = len(c.get(path).content)
        assert n < 1_000_000, (path, n)
    total = sum(p.stat().st_size for p in (ROOT / "backend/data/demo").glob("*.json"))
    assert total < 5_000_000, total


def test_dates_follow_today():
    """The server shifts day offsets to dates; the last daily row is today."""
    from datetime import date
    from backend.services import demo_fixtures as fx
    body = __import__("json").loads(fx.payload("daily", date(2030, 1, 15), 7)[0])
    from backend.routers import demo as d
    from datetime import datetime, timedelta, timezone
    assert d._today() == datetime.now(timezone.utc).date() - timedelta(days=1)
    assert body["rows"][-1]["date"] == "2030-01-15"
    assert body["rows"][0]["date"] == "2030-01-09"
    assert fx.us_date(-5, date(2026, 8, 21)) == "Aug 16, 2026"


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
