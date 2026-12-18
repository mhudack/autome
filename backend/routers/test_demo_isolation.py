"""The demo backend touches no database, no Claude and no network (HUD-30, D-01).

The demo is reachable by anyone on the internet without signing in. The only
thing such a route can safely read is a file committed to the repo, so this
file proves two things about backend/routers/demo.py:

  1. Statically: neither it nor anything it imports from `backend` imports a
     module that can reach a person's data, Claude, email, analytics or the
     network. The walk follows every `backend` import transitively, so a
     helper that quietly imports the database fails here too.
  2. Behaviorally: with the database functions, every socket connect and
     both database drivers made to raise, and the Claude broker socket
     pointed at nothing, every demo route still answers 200 with the same
     bytes. If a demo handler ever reached any of them, it would fail.

`python backend/routers/test_demo_isolation.py`.
"""

import ast
import os
import socket
import sys
import types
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

import logging  # noqa: E402
logging.getLogger("httpx").setLevel(logging.WARNING)

DEMO_MODULE = "backend.routers.demo"

# A `backend` module the demo may not import, by exact name or as a parent.
FORBIDDEN_BACKEND = (
    "backend.database",
    "backend.services.claude_channel",
    "backend.services.claude_tenants",
    "backend.services.claude_extract",
    "backend.services.sql_reader",
    "backend.services.mail",
    "backend.services.funnel",
    "backend.services.analytics",
    "backend.auth",
)
# Anything outside `backend` that reaches data, a process or the network.
FORBIDDEN_OTHER = (
    "mcp_server", "sqlite3", "psycopg", "psycopg2", "httpx", "requests",
    "urllib", "socket", "subprocess", "anthropic", "posthog", "asyncpg",
)
# The demo router itself lives in backend.routers; any *other* router is out.
ROUTERS_PREFIX = "backend.routers."
ALLOWED_ROUTERS = {DEMO_MODULE, "backend.routers.models"}


def _module_file(name: str) -> Path | None:
    rel = Path(*name.split("."))
    for cand in (ROOT / rel.with_suffix(".py"), ROOT / rel / "__init__.py"):
        if cand.exists():
            return cand
    return None


def _imports_of(name: str, path: Path) -> set[str]:
    """Absolute module names imported by one file, relative imports resolved."""
    tree = ast.parse(path.read_text(), filename=str(path))
    pkg = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg.split(".")
                base = base[: len(base) - (node.level - 1)]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            out.add(mod)
            # `from ..services import demo_fixtures` names a submodule.
            for a in node.names:
                if _module_file(f"{mod}.{a.name}"):
                    out.add(f"{mod}.{a.name}")
    return out


def demo_import_closure() -> dict[str, set[str]]:
    """Every backend module reachable from the demo router, with its imports."""
    seen: dict[str, set[str]] = {}
    todo = [DEMO_MODULE]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        path = _module_file(name)
        if path is None:
            seen[name] = set()
            continue
        imps = _imports_of(name, path)
        seen[name] = imps
        todo.extend(i for i in imps if i.startswith("backend.") and i not in seen)
    return seen


def _forbidden(mod: str) -> bool:
    for f in FORBIDDEN_BACKEND:
        if mod == f or mod.startswith(f + "."):
            return True
    top = mod.split(".")[0]
    if top in FORBIDDEN_OTHER or mod in FORBIDDEN_OTHER:
        return True
    if mod.startswith(ROUTERS_PREFIX) and mod not in ALLOWED_ROUTERS:
        return True
    return False


def test_the_closure_is_what_we_think_it_is():
    """A scan that saw nothing would pass everything."""
    closure = demo_import_closure()
    assert DEMO_MODULE in closure
    assert "backend.services.demo_fixtures" in closure, sorted(closure)


def test_no_forbidden_import_anywhere_in_the_closure():
    bad = []
    for mod, imps in demo_import_closure().items():
        for i in imps:
            if _forbidden(i):
                bad.append(f"{mod} imports {i}")
    assert not bad, "the demo reaches something it must not:\n  " + "\n  ".join(sorted(bad))


def test_the_scan_catches_what_it_should():
    for mod in ("backend.database", "backend.services.mail.outbox", "backend.routers.blood_tests",
                "backend.auth.dependencies", "sqlite3", "urllib.request", "mcp_server.dna_server"):
        assert _forbidden(mod), mod
    for mod in ("json", "hashlib", "fastapi", "backend.services.demo_fixtures"):
        assert not _forbidden(mod), mod


def test_no_open_with_a_computed_path():
    """D-07: files are opened by name from a fixed tuple, never from input.
    The only `open(` in the fixtures module is inside _load()."""
    src = (ROOT / "backend/services/demo_fixtures.py").read_text()
    tree = ast.parse(src)
    opens = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and getattr(sub.func, "id", "") == "open":
                    opens.append(node.name)
    assert opens == ["_load"], opens
    router = (ROOT / "backend/routers/demo.py").read_text()
    assert "open(" not in router and "Path(" not in router


# ── Behavioral ─────────────────────────────────────────────────────────────

ROUTES = [
    "/api/demo/profile", "/api/demo/daily", "/api/demo/daily?days=365",
    "/api/demo/workouts", "/api/demo/workouts?days=30", "/api/demo/blood/trends",
    "/api/demo/blood/reports", "/api/demo/pgx", "/api/demo/journal", "/api/demo/answers",
]


class _Refuse(Exception):
    pass


def _raise(*_a, **_k):
    raise _Refuse("the demo reached something it must not")


def test_every_route_answers_with_the_database_claude_and_network_gone():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import backend.database as db
    from backend.services import demo_fixtures as fx

    # Responses first, under normal conditions, to compare against.
    from backend.main import app
    before = {}
    client = TestClient(app)
    for path in ROUTES:
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
        before[path] = r.content

    saved = {}

    def patch(obj, name, value):
        saved[(obj, name)] = getattr(obj, name, None)
        setattr(obj, name, value)

    os_env = os.environ.get("TENANT_BROKER_SOCKET")
    os.environ["TENANT_BROKER_SOCKET"] = "/nonexistent/hud30-demo-broker.sock"
    try:
        for name in ("get_db", "get_db_context", "get_connection", "get_pg_connection"):
            if hasattr(db, name):
                patch(db, name, _raise)
        import sqlite3
        patch(sqlite3, "connect", _raise)
        try:
            import psycopg2
            patch(psycopg2, "connect", _raise)
        except ImportError:
            pass
        patch(socket.socket, "connect", _raise)
        patch(socket.socket, "connect_ex", _raise)
        patch(socket, "create_connection", _raise)
        fx.payload.cache_clear()          # the builders run again, under the patches

        # Through the whole app, middleware and all.
        for path in ROUTES:
            r = client.get(path)
            assert r.status_code == 200, (path, r.status_code, r.text[:200])
            assert r.content == before[path], f"{path} changed with the database gone"

        # And on its own: the router needs nothing else in the app to work.
        from backend.routers.demo import router
        bare = FastAPI()
        bare.include_router(router)
        bc = TestClient(bare)
        for path in ROUTES:
            r = bc.get(path)
            assert r.status_code == 200, (path, r.status_code)
            assert r.content == before[path], path
    finally:
        for (obj, name), value in saved.items():
            setattr(obj, name, value)
        if os_env is None:
            os.environ.pop("TENANT_BROKER_SOCKET", None)
        else:
            os.environ["TENANT_BROKER_SOCKET"] = os_env
        fx.payload.cache_clear()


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
