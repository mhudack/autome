#!/usr/bin/env python3
"""MCP tool calls and their bookkeeping run off the event loop (HUD-56).

Pins:
  * a tool runs on the single tool thread, never the loop's thread, and a
    slow one doesn't stop the loop serving anything else;
  * two tool calls never overlap (dna_server shares one Postgres
    connection, so overlapping calls could share a transaction);
  * the caller is bound inside the worker for the call and unbound after,
    so nothing carries over to the next call or back to the request;
  * record_call (the after-hook) and ai_client_seen run off the loop too.

`python backend/routers/test_mcp_off_loop.py`. No database.
"""

import asyncio
import os
import sys
import threading
import time

# Run as a script, this directory is sys.path[0], where `import mcp` (inside
# dna_server) would find backend/routers/mcp.py instead of the MCP package.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = os.path.dirname(os.path.dirname(_HERE))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import mcp as M  # noqa: E402
import dna_server as D  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _call(name, args=None, email="ann@example.com", uid=7):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}
    return M.handle_request(body, email, uid, ctx={})


class _Patched:
    """Swap one tool and activation.record_call for the test's own."""

    def __init__(self, tool):
        self.tool = tool

    def __enter__(self):
        from backend.services import activation
        self.had_tool = "get_health_briefing" in M.TOOLS
        self.saved_tool = M.TOOLS.get("get_health_briefing")
        self.saved_record = activation.record_call
        self.records = []
        M.TOOLS["get_health_briefing"] = self.tool
        activation.record_call = lambda uid, tool, args, result, **kw: (
            self.records.append((uid, tool, threading.current_thread().name)) or None)
        return self

    def __exit__(self, *exc):
        from backend.services import activation
        if self.had_tool:
            M.TOOLS["get_health_briefing"] = self.saved_tool
        else:
            M.TOOLS.pop("get_health_briefing", None)
        activation.record_call = self.saved_record


def test_a_tool_runs_on_the_tool_thread_as_its_caller():
    seen = {}

    def tool():
        seen["thread"] = threading.current_thread().name
        seen["who"] = (D.current_user_email(), D.current_user_id())
        return {"ok": True}

    async def go():
        loop_thread = threading.current_thread().name
        r = await _call("get_health_briefing")
        return loop_thread, r

    with _Patched(tool) as p:
        loop_thread, r = asyncio.run(go())
    check("answered", "result" in r, r)
    check("not on the loop's thread", seen.get("thread") != loop_thread, seen)
    check("on the tool thread", str(seen.get("thread", "")).startswith("mcp-tool"), seen)
    check("as the caller", seen.get("who") == ("ann@example.com", 7), seen)
    check("record_call ran, off the loop", p.records and p.records[0][:2] == (7, "get_health_briefing")
          and p.records[0][2].startswith("mcp-tool"), p.records)


def test_the_caller_does_not_outlive_the_call():
    async def go():
        await _call("get_health_briefing", email="ann@example.com", uid=7)
        # The request's own context never had the caller bound.
        bound_here = D._caller_email.get()

        # And the worker thread's context is clean for whoever comes next.
        def peek():
            return D._caller_email.get(), D._caller_user_id.get()
        after = await asyncio.get_running_loop().run_in_executor(M._TOOL_WORKER, peek)
        return bound_here, after

    with _Patched(lambda: {"ok": True}):
        bound_here, after = asyncio.run(go())
    check("not bound in the request's context", bound_here is None, bound_here)
    check("not left bound on the worker", after == (None, None), after)


def test_a_slow_tool_leaves_the_loop_free_and_calls_do_not_overlap():
    active = {"n": 0, "max": 0}
    lock = threading.Lock()

    def slow():
        with lock:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
        time.sleep(0.3)
        with lock:
            active["n"] -= 1
        return {"ok": True}

    async def go():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        t = asyncio.create_task(ticker())
        start = time.monotonic()
        await asyncio.gather(_call("get_health_briefing"), _call("get_health_briefing", email="bo@example.com", uid=8))
        elapsed = time.monotonic() - start
        t.cancel()
        return ticks, elapsed

    with _Patched(slow):
        ticks, elapsed = asyncio.run(go())
    check("the loop kept running during the tool", ticks >= 20, ticks)
    check("two calls never overlapped (one shared connection)", active["max"] == 1, active)
    check("so they ran one after the other", elapsed >= 0.55, elapsed)


def test_initialize_records_the_client_off_the_loop():
    from backend.services import activation, funnel
    saved = (funnel.ai_client_seen, activation.client_for)
    where = []
    try:
        activation.client_for = lambda jti, name: "claude"
        funnel.ai_client_seen = lambda uid, client: where.append((uid, client, threading.current_thread().name))

        async def go():
            body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-ai"}}}
            return threading.current_thread().name, await M.handle_request(body, "ann@example.com", 7, ctx={})
        loop_thread, r = asyncio.run(go())
    finally:
        funnel.ai_client_seen, activation.client_for = saved
    check("initialize answered", r.get("result", {}).get("protocolVersion") == "2025-06-18", r)
    check("ai_client_seen recorded for the caller", where and where[0][:2] == (7, "claude"), where)
    check("not on the loop's thread", where and where[0][2] != loop_thread, where)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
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
