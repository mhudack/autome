"""Location tracking is Operator-Personal-Modules (HUD-90).

Most people would find a record of everywhere they've been creepy, so with
the flag off: every /api/location route except /today is a 404 (upload
included), and the location MCP tools are missing from tools/list and refused
on tools/call. /today stays open because it only resolves the local date the
Dashboard and Oura pages ask for.

The route check enumerates the router, so a new location route without the
flag fails here rather than shipping open.

`python backend/routers/test_location_flag.py`.
"""

import asyncio
import os
import sys
import traceback
import types

# Run as a script, this file's own directory is sys.path[0], and there
# `import mcp` (inside dna_server) finds backend/routers/mcp.py instead of the
# MCP package. Drop it; import everything through `backend.` instead.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from fastapi import FastAPI  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import backend.routers.features as F  # noqa: E402
import backend.routers.location as L  # noqa: E402
import backend.routers.mcp as M  # noqa: E402
import backend.services.analytics as A  # noqa: E402
from backend.auth.dependencies import User, require_auth  # noqa: E402

OPEN = {("GET", "/api/location/today")}
SOMEONE = User(email="someone@example.com", name="Someone", picture="", user_id=7)


class Flag:
    """Set the Operator-Personal-Modules answer for the duration of a block."""
    def __init__(self, on: bool):
        self.on = on

    def __enter__(self):
        self.saved = (F.feature_enabled, A.feature_enabled)
        answer = lambda *_a, **_k: self.on  # noqa: E731
        F.feature_enabled = answer
        A.feature_enabled = answer
        return self

    def __exit__(self, *exc):
        F.feature_enabled, A.feature_enabled = self.saved


def _client():
    app = FastAPI()
    app.include_router(L.router)
    app.dependency_overrides[require_auth] = lambda: SOMEONE
    return TestClient(app, raise_server_exceptions=False)


def _routes():
    for r in L.router.routes:
        if isinstance(r, APIRoute):
            for method in r.methods:
                yield method, r.path


def _concrete(path: str) -> str:
    return (path.replace("{day}", "2026-10-10").replace("{place_id}", "1"))


def test_every_route_but_today_carries_the_flag():
    missing = []
    for method, path in _routes():
        if (method, path) in OPEN:
            continue
        r = next(r for r in L.router.routes if isinstance(r, APIRoute) and r.path == path
                 and method in r.methods)
        if not any(d is L._TRACKING[0] for d in r.dependencies):
            missing.append(f"{method} {path}")
    assert not missing, f"location routes without the Operator-Personal-Modules flag: {missing}"


def test_flag_off_is_404_everywhere_but_today():
    c = _client()
    with Flag(False):
        for method, path in _routes():
            if (method, path) in OPEN:
                continue
            res = c.request(method, _concrete(path), params={"title": "x"}, json={})
            assert res.status_code == 404, f"{method} {path} → {res.status_code}"


def test_flag_on_gets_past_the_gate():
    c = _client()
    with Flag(True):
        # Past the gate the handler runs and wants a database it can't reach;
        # anything but the gate's 404 shows the gate let it through.
        res = c.get("/api/location/fixes")
        assert res.status_code != 404, res.text


def _list(email):
    out = asyncio.run(M.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, email, 7))
    return {t["name"] for t in out["result"]["tools"]}


def _call(email, name):
    body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    return asyncio.run(M.handle_request(body, email, 7))


def test_mcp_tools_hidden_and_refused_with_the_flag_off():
    with Flag(False):
        names = _list(SOMEONE.email)
        assert not (names & M.MIKE_ONLY_TOOLS), names & M.MIKE_ONLY_TOOLS
        assert "get_nutrition" in names or len(names) > 20, "the rest of the list is still there"
        for tool in sorted(M.MIKE_ONLY_TOOLS):
            out = _call(SOMEONE.email, tool)
            assert out.get("error", {}).get("code") == -32601, (tool, out)


def test_mcp_tools_listed_with_the_flag_on():
    with Flag(True):
        assert M.MIKE_ONLY_TOOLS <= _list("alice@example.com")


def test_location_tool_names_exist():
    assert M.MIKE_ONLY_TOOLS <= set(M.TOOLS), M.MIKE_ONLY_TOOLS - set(M.TOOLS)


def _run():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
