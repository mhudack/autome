#!/usr/bin/env python3
"""What leaves for PostHog, and who the flags let in.

The record is health data. These pin the rules that keep it out of analytics
and keep the flagged pages from opening to everyone by accident:

  * nothing is sent unless POSTHOG_ENABLED=1 (tests and local runs);
  * an MCP tool call is described by its tool, its parameter NAMES, its size
    and its timing — never the values asked or the answer given;
  * a flag PostHog doesn't define, or can't be asked about, means operators
    only — never everyone, never no one.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("POSTHOG_PROJECT_TOKEN", "phc_test_placeholder_token")
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_nothing_is_sent_unless_enabled():
    from backend.services import analytics as a
    os.environ.pop("POSTHOG_ENABLED", None)
    before = a._q.qsize()
    a.capture("6f1c0b7e-0d7e-4e43-9d0b-6b0b1d1f2a3c", "e", {"k": 1})
    a.capture_user(7, "e", {"k": 1})
    a.capture_email("x@example.com", "e", {"k": 1})
    check("disabled capture queues nothing", a._q.qsize() == before)
    check("disabled flag falls back to operator", a.feature_enabled(7, "f", is_operator=True) is True)
    check("…and is closed to everyone else", a.feature_enabled(7, "f", is_operator=False) is False)


def test_a_tool_call_carries_no_values():
    import asyncio
    from backend.routers import mcp
    from backend.services import analytics as a
    sent: list[tuple] = []
    saved_capture, saved_tools = a.capture_user, dict(mcp.TOOLS)
    a.capture_user = lambda d, e, p=None: sent.append((d, e, p))
    secret = "BRCA2 c.5946delT and a private test note"
    mcp.TOOLS["__probe__"] = lambda **kw: {"answer": secret}
    try:
        asyncio.run(mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "__probe__", "arguments": {"query": secret, "limit": 5}}},
            "someone@example.com", 1))
    finally:
        a.capture_user = saved_capture
        mcp.TOOLS.clear(); mcp.TOOLS.update(saved_tools)
    calls = [s for s in sent if s[1] == "$mcp_tool_call"]
    check("one $mcp_tool_call", len(calls) == 1, str(sent))
    check("sent for the caller's user id, not their address (HUD-125)",
          all(s[0] == 1 for s in sent), str(sent))
    if calls:
        props = calls[0][2]
        flat = repr(props)
        check("tool named", props.get("$mcp_tool_name") == "__probe__")
        check("parameter names only", props.get("$mcp_parameter_names") == ["limit", "query"], str(props))
        check("no argument value", "BRCA2" not in flat and "mother" not in flat, flat)
        check("no response content", "answer" not in flat, flat)
        check("timing and size present", "$mcp_duration_ms" in props and "$mcp_response_bytes" in props)


def test_flag_fallbacks():
    from backend.services import analytics as a
    os.environ["POSTHOG_ENABLED"] = "1"
    saved = a._remote_flag
    # Accounts 1 (an operator) and 2, with their analytics ids known.
    a._ids.update({1: "11111111-1111-4111-8111-111111111111", 2: "22222222-2222-4222-8222-222222222222"})
    try:
        a._flag_cache.clear()
        a._remote_flag = lambda e, k, op: None              # flag not defined in PostHog
        check("undefined flag → operator yes", a.feature_enabled(1, "f", is_operator=True))
        check("undefined flag → others no", not a.feature_enabled(2, "f", is_operator=False))

        a._flag_cache.clear()
        def boom(e, k, op): raise RuntimeError("posthog down")
        a._remote_flag = boom
        check("outage → operator yes", a.feature_enabled(1, "f", is_operator=True))
        check("outage → others no", not a.feature_enabled(2, "f", is_operator=False))

        a._flag_cache.clear()
        a._remote_flag = lambda e, k, op: False             # defined, and off for this person
        check("PostHog's no wins, even for an operator", not a.feature_enabled(1, "f", is_operator=True))
        a._flag_cache.clear()
        a._remote_flag = lambda e, k, op: True
        check("PostHog's yes wins", a.feature_enabled(2, "f", is_operator=False))
        a._flag_cache.clear()
        asked = []
        a._remote_flag = lambda e, k, op: asked.append(e) or True
        check("no analytics id → operators only, PostHog not asked",
              not a.feature_enabled(None, "f", is_operator=False) and a.feature_enabled(None, "f", is_operator=True)
              and asked == [])
        a.feature_enabled(2, "f", is_operator=False)
        check("asked about the analytics id, not an address", asked == [a._ids[2]], str(asked))
    finally:
        a._remote_flag = saved
        a._flag_cache.clear()
        a._ids.pop(1, None); a._ids.pop(2, None)
        os.environ.pop("POSTHOG_ENABLED", None)


def test_the_flagged_pages_are_gated_on_the_server():
    src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
    for r in ("books_router", "wallets_router"):
        check(f"{r} behind Operator-Personal-Modules", f"app.include_router({r}, dependencies=_mike_only)" in src)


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
