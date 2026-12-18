"""Regression tests for unmatched /api/* 404 routing and Books mike_only gate.

Verifies:
1. Unmatched /api/* and /.well-known/* paths return HTTP 404 across GET, POST,
   PUT, and DELETE — never SPA 200 or 405 — even when frontend/dist exists.
2. /api/books is mounted behind the mike_only feature gate so non-operator
   accounts receive HTTP 404.

`python backend/test_api_404_and_books_gate.py`.
"""

import atexit
import os
import shutil
import sys
import tempfile
import traceback
import types

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
# Always unreachable, even run on its own from a shell with a real DATABASE_URL:
# the flag-on Books request must never touch a real database.
os.environ["DATABASE_URL"] = "postgresql://unused:unused@127.0.0.1:1/unused"

# The SPA catch-all (_NonApiRoute) is registered only when the frontend build
# exists, so give the import a throwaway one; without it the 404 test would pass
# on routing that predates the catch-all.
_DIST = tempfile.mkdtemp(prefix="fulldna-dist-")
atexit.register(shutil.rmtree, _DIST, True)
os.makedirs(os.path.join(_DIST, "assets"))
with open(os.path.join(_DIST, "index.html"), "w") as fh:
    fh.write("<!doctype html><title>spa</title>")
os.environ["FRONTEND_DIST_DIR"] = _DIST

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from fastapi.testclient import TestClient  # noqa: E402

import backend.main as M  # noqa: E402
import backend.routers.features as F  # noqa: E402
import backend.services.analytics as A  # noqa: E402
from backend.auth.dependencies import User, require_auth  # noqa: E402

SOMEONE = User(email="someone@example.com", name="Someone", picture="", user_id=7)


def test_unmatched_api_and_well_known_return_404():
    """Unmatched /api/* and /.well-known/* must return 404 for every verb,
    while a non-API path still gets the SPA."""
    assert any(type(r).__name__ == "_NonApiRoute" for r in M.app.routes), (
        "the SPA catch-all wasn't registered; the 404 check would test nothing"
    )
    client = TestClient(M.app, raise_server_exceptions=False)
    for path in (
        "/api/definitely-does-not-exist",
        "/api/supplements/not-an-int",
        "/.well-known/nonexistent-endpoint",
    ):
        for method in ("GET", "POST", "PUT", "DELETE"):
            r = client.request(method, path)
            assert r.status_code == 404, f"{method} {path} returned {r.status_code}: {r.text[:200]}"
    r = client.get("/some/app/page")
    assert r.status_code == 200 and "spa" in r.text, f"SPA fallback returned {r.status_code}"
    # A real /.well-known route still answers, so the check can't pass by blocking everything.
    r = client.get("/.well-known/mcp.json")
    assert r.status_code == 200, f"/.well-known/mcp.json returned {r.status_code}"


def test_books_routes_gated_behind_mike_only():
    """books_router carries the mike_only dependency and /api/books returns 404
    when the flag is off. FastAPI >= ~0.140 keeps an included router as one
    route (original_router + include_context); older versions copy each route
    into app.routes with the dependency on route.dependencies. Accept both."""
    gate = M._mike_only[0]
    mounts = []
    for r in M.app.routes:
        if getattr(r, "original_router", None) is M.books_router:
            mounts.append(("books_router", r.include_context.dependencies or ()))
        elif getattr(r, "path", "").startswith("/api/books"):
            mounts.append((r.path, getattr(r, "dependencies", ()) or ()))
    assert mounts, "expected books_router to be mounted on app"
    for where, deps in mounts:
        assert any(d is gate or getattr(d, "dependency", None) is gate.dependency for d in deps), (
            f"{where} is missing the mike_only dependency"
        )

    saved = (F.feature_enabled, A.feature_enabled)
    saved_override = M.app.dependency_overrides.get(require_auth)
    try:
        F.feature_enabled = lambda *_a, **_k: False
        A.feature_enabled = lambda *_a, **_k: False
        M.app.dependency_overrides[require_auth] = lambda: SOMEONE
        client = TestClient(M.app, raise_server_exceptions=False)
        for path in ("/api/books", "/api/books/stats"):
            r = client.get(path)
            assert r.status_code == 404, f"GET {path} with mike_only off returned {r.status_code}"
        # Flag on: the gate lets the request through (it may then fail on the
        # unreachable test database, but it is no longer the gate's 404).
        F.feature_enabled = lambda *_a, **_k: True
        A.feature_enabled = lambda *_a, **_k: True
        for path in ("/api/books", "/api/books/stats"):
            r = client.get(path)
            assert r.status_code != 404, f"GET {path} with mike_only on returned 404"
    finally:
        F.feature_enabled, A.feature_enabled = saved
        if saved_override is None:
            M.app.dependency_overrides.pop(require_auth, None)
        else:
            M.app.dependency_overrides[require_auth] = saved_override


def main() -> int:
    tests = [test_unmatched_api_and_well_known_return_404, test_books_routes_gated_behind_mike_only]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"  ok   {fn.__name__}")
        except Exception:
            failed += 1
            print(f"  FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
