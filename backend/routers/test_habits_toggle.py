#!/usr/bin/env python3
"""Habits on/off (HUD-435): the preference, the MCP tools and universal search.

  default      habits.enabled is true; PUT takes only a bool
  rule         off ONLY for JSON false (unset, true, junk, a failed read: on)
  MCP          habit tools leave tools/list and are refused on call while off,
               and stay when on; other tools are untouched
  search       habits source is dropped while off

    .venv/bin/python backend/routers/test_habits_toggle.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import types
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from fastapi import HTTPException  # noqa: E402

import backend.routers.mcp as M  # noqa: E402
import backend.routers.preferences as P  # noqa: E402
import backend.services.analytics as A  # noqa: E402
from backend.services import gratitude as G  # noqa: E402
from backend.services import habits_pref as H  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


@contextmanager
def patched(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def test_default_and_validation():
    check("defaults to on", P.DEFAULTS["habits.enabled"] is True)
    check("is a boolean key", "habits.enabled" in P.BOOLEAN_KEYS)


def test_only_false_is_off():
    for stored, off in [(False, True), (True, False), (None, False), ("false", False), (0, False), ("no", False)]:
        with patched(G, "_pref", lambda c, u, k, v=stored: v):
            check(f"{stored!r} -> off={off}", H.habits_off(object(), 7) is off)
    check("no user: on", H.habits_off(object(), None) is False)


def _async(v):
    async def f(*a, **k):
        return v
    return f


def _mcp(body, off: bool):
    with patched(M, "_habits_off", _async(off)), patched(M, "_gratitude_on", _async(False)), \
            patched(M, "_glp1_on", _async(False)), patched(M, "_mike_only_on", _async(False)), \
            patched(A, "_enqueue", lambda *a, **k: None):
        return asyncio.run(M.handle_request(body, "someone@example.com", 7))


def test_mcp_gating():
    lst = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    off = {t["name"] for t in _mcp(lst, True)["result"]["tools"]}
    on = {t["name"] for t in _mcp(lst, False)["result"]["tools"]}
    check("off: no habit tool listed", not (M.HABITS_TOOLS & off), M.HABITS_TOOLS & off)
    check("on: all habit tools listed", M.HABITS_TOOLS <= on)
    check("other tools untouched", on - M.HABITS_TOOLS == off, on ^ off)
    check("the set names real tools", M.HABITS_TOOLS <= set(M.TOOLS) and M.HABITS_TOOLS <= set(M.TOOL_DESCRIPTIONS))
    called = []
    fake = {n: (lambda **k: called.append(k) or "{}") for n in M.HABITS_TOOLS}
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "get_habits", "arguments": {}}}
    with patched(M, "TOOLS", dict(M.TOOLS, **fake)):
        out = _mcp(call, True)
    check("off: refused as unknown and not run", out.get("error", {}).get("code") == -32601 and not called, out)
    with patched(M, "TOOLS", dict(M.TOOLS, **fake)):
        _mcp(call, False)
    check("on: runs", bool(called))


def test_search_drops_habits_when_off():
    import backend.routers.search as S
    from backend.auth.dependencies import User
    seen = []

    class Conn:
        pass

    class Ctx:
        def __enter__(self):
            return Conn()

        def __exit__(self, *a):
            return False

    def run(off):
        seen.clear()
        stubs = {n: (lambda *a, n=n, **k: seen.append(n) or []) for n in
                 ["_search_insights", "_search_dna_variants", "_search_blood_tests", "_search_habits",
                  "_search_diary", "_search_wiki", "_search_notes", "_search_supplements",
                  "_search_imaging", "_search_workouts", "_search_medical_history"]}
        saved = {n: getattr(S, n) for n in stubs}
        try:
            for n, f in stubs.items():
                setattr(S, n, f)
            with patched(S, "get_db_context", lambda: Ctx()), \
                    patched(H, "habits_off", lambda c, u: off):
                import backend.services.disclosure as D
                with patched(D, "apoe_hidden", lambda c, u: False):
                    S.universal_search(q="run", sources=None, limit=5, user=User(user_id=7, email="x@example.com", name="X", picture=None))
        finally:
            for n, f in saved.items():
                setattr(S, n, f)
        return list(seen)

    check("on: habits searched", "_search_habits" in run(False))
    check("off: habits not searched", "_search_habits" not in run(True))
    check("off: the rest still are", "_search_diary" in run(True))


def test_put_takes_only_a_bool():
    from backend.routers import test_preferences_allowlist as T
    for bad in ("false", 0, "no", None):
        status, _, stored = T.put({"habits.enabled": bad})
        check(f"{bad!r} refused, nothing stored", status == 400 and stored == {}, (status, stored))
    for ok in (True, False):
        status, _, stored = T.put({"habits.enabled": ok})
        check(f"{ok!r} stored", status == 200 and "habits.enabled" in stored, (status, stored))


def test_life_insights_skips_habits_when_off():
    import backend.services.life_insights as LI

    class Conn:
        def execute(self, *a, **k):
            raise AssertionError("queried habits while off")
    with patched(G, "_pref", lambda c, u, k: False):
        check("routine gather returns nothing", LI._gather_routine(Conn(), 7) == {})


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
