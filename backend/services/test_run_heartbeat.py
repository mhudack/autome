#!/usr/bin/env python3
"""A long insights step must not be declared dead while it is working.

`heal_stale_run` marks a run failed once `updated_at` is older than
RUN_STALE_SECONDS, and progress is only written at step boundaries. The
narrative step sets progress=92 and then blocks on one channel call that is
allowed 600s, retries once after a 60s drain, and can therefore legitimately
run for ~21 minutes without touching the row — against a 600s window.

The healer won that race on 2026-09-01: a run reached 92% "Writing the
story…", kept working, and was reported to the user as "Generation stopped
without finishing — usually a deploy restarting the machine mid-run". Nothing
had restarted. The message was confidently wrong, which is worse than no
message.

`_ask` now heartbeats while it waits. These check the arithmetic that makes
that sufficient, and that the heartbeat cannot resurrect a run that really did
fail.
"""

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.life_insights import (  # noqa: E402
    HEARTBEAT_SECONDS,
    RUN_STALE_SECONDS,
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# The longest single call in a run. The narrative is 420s now that it no
# longer queries the database; the insight batches keep the default retry and
# are the longer worst case at 900s x 2 + a 60s drain.
NARRATIVE_TIMEOUT_S = 420
WORST_CASE_ASK_S = 900 * 2 + 60


def test_heartbeat_beats_the_staleness_window():
    """The whole point: a beat must land well inside the window."""
    check("heartbeat is more frequent than the staleness window",
          HEARTBEAT_SECONDS < RUN_STALE_SECONDS,
          f"beat {HEARTBEAT_SECONDS}s vs window {RUN_STALE_SECONDS}s")
    # Several beats per window, so losing one to a transient database error
    # does not immediately hand the race back to the healer.
    check("several beats fit in one window",
          RUN_STALE_SECONDS / HEARTBEAT_SECONDS >= 5,
          f"only {RUN_STALE_SECONDS / HEARTBEAT_SECONDS:.1f} beats per window")


def test_the_race_this_fixes_was_real():
    """Without a heartbeat the narrative step outlives the window several times
    over. Pinned so nobody 'simplifies' the heartbeat away as unnecessary."""
    check("a step can outlast the window",
          WORST_CASE_ASK_S > RUN_STALE_SECONDS,
          f"{WORST_CASE_ASK_S}s vs {RUN_STALE_SECONDS}s")
    check("by a wide margin",
          WORST_CASE_ASK_S >= RUN_STALE_SECONDS * 2,
          f"{WORST_CASE_ASK_S}s vs {RUN_STALE_SECONDS}s")


def test_ask_starts_and_stops_the_beater():
    """The thread must fire while waiting and stop afterwards — a heartbeat
    that outlives its call would keep a dead run looking alive forever."""
    from backend.services import life_insights as li

    beats = []
    original = li.HEARTBEAT_SECONDS
    li.HEARTBEAT_SECONDS = 0.05
    try:
        def fake_ask_claude(prompt, system_hint=None, timeout_ms=None):
            time.sleep(0.3)
            return "done"

        import backend.services.claude_extract as cc
        real = cc.extract_text

        async def _shim(prompt, data=None, **kw):
            return fake_ask_claude(prompt)

        cc.extract_text = _shim
        try:
            out = li._ask("hello", timeout_ms=1000, heartbeat=lambda: beats.append(1), user_id=1)
        finally:
            cc.extract_text = real

        check("the call returned", out == "done", f"got {out!r}")
        check("it beat while waiting", len(beats) >= 2, f"{len(beats)} beats")

        before = len(beats)
        time.sleep(0.3)
        check("it stopped beating after returning", len(beats) == before,
              f"{len(beats) - before} beats after return")
    finally:
        li.HEARTBEAT_SECONDS = original


def test_no_heartbeat_is_allowed():
    """Callers outside a run pass nothing and must not crash."""
    from backend.services import life_insights as li
    import backend.services.claude_extract as cc

    real = cc.extract_text

    async def _shim(prompt, data=None, **kw):
        return "fine"

    cc.extract_text = _shim
    try:
        check("works with no heartbeat", li._ask("x", timeout_ms=1000, user_id=1) == "fine")
    finally:
        cc.extract_text = real


def test_a_raising_heartbeat_cannot_kill_the_call():
    """A database blip during a beat must cost the beat, not the run."""
    from backend.services import life_insights as li
    import backend.services.claude_extract as cc

    original = li.HEARTBEAT_SECONDS
    li.HEARTBEAT_SECONDS = 0.05
    real = cc.extract_text

    async def _shim(prompt, data=None, **kw):
        time.sleep(0.25)
        return "survived"

    cc.extract_text = _shim
    try:
        def boom():
            raise RuntimeError("database went away")
        check("a throwing heartbeat does not break the call",
              li._ask("x", timeout_ms=1000, heartbeat=boom, user_id=1) == "survived")
    finally:
        cc.extract_text = real
        li.HEARTBEAT_SECONDS = original


def test_touch_only_targets_generating_runs():
    """Read the statement: it must be guarded on status, or a straggler beat
    could revive a run the user cancelled."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "life_insights.py")
    with open(path) as fh:
        src = fh.read()
    start = src.index("def _touch_run")
    body = src[start:src.index("\ndef ", start + 10)]
    check("_touch_run only updates updated_at",
          "SET updated_at = CURRENT_TIMESTAMP" in body)
    check("_touch_run is guarded on status = 'generating'",
          "status = 'generating'" in body,
          "without this a late beat can resurrect a failed run")


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
