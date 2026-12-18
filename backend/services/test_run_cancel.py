#!/usr/bin/env python3
"""Cancelling a life-insights run.

Before this there was no way to stop one. A run is a daemon thread inside
uvicorn, so cancelling on 2026-09-01 meant restarting the uvicorn worker over
SSH to kill the thread and then writing the run's status by hand — and in that
order, because a thread killed after the status was written would finish its
step and overwrite it.

The mechanism is a flag on the run row that the run reads between steps. The
details worth pinning are the ones that fail quietly:

  * the flag must live in its OWN column. Progress is written to that row every
    few seconds with status = 'generating', so a cancel encoded in `status` is
    clobbered by the next step.
  * it must be CLEARED when a run starts, or a cancel that arrived after the
    last run ended silently kills the next one.
  * cancelling must not read as a crash, and must not throw away findings that
    were already committed.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.life_insights import RunCancelled  # noqa: E402

SERVICE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "life_insights.py")
ROUTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "routers", "life_insights.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def cancelled_handler(src):
    """The body of the `except RunCancelled` block.

    Sliced by searching FORWARD from the handler, not with a bare
    `src.index("except Exception")` — there are several of those earlier in the
    file (one per write batch), so the naive version produced an empty slice
    and four confident failures against correct code.
    """
    start = src.index("    except RunCancelled:")
    end = src.index("    except Exception as e:", start)
    return src[start:end]


def service():
    with open(SERVICE) as fh:
        return fh.read()


def func(src, name):
    start = src.index(f"def {name}(")
    return src[start:src.index("\ndef ", start + 10)]


# ─── The flag ─────────────────────────────────────────────────────────────

def test_cancel_is_its_own_column():
    """Not encoded in `status`, which progress updates overwrite."""
    body = func(service(), "request_cancel")
    check("request_cancel sets cancel_requested", "cancel_requested = TRUE" in body)
    check("it does not overload status",
          "status = 'cancelling'" not in service(),
          "a cancel in `status` is clobbered by the next progress write")


def test_cancel_only_targets_a_live_run():
    """Flagging a finished run would arm a trap for the next one."""
    body = func(service(), "request_cancel")
    check("only a generating run can be cancelled",
          "status = 'generating'" in body)
    check("it reports whether anything was actually running",
          "RETURNING" in body and "return bool(row)" in body)


def test_the_flag_is_cleared_when_a_run_starts():
    """The trap this closes: cancel arrives late, run ends, next run dies."""
    src = service()
    gen = src[src.index("def _generate("):]
    check("_generate clears the flag before working", "_clear_cancel(user_id)" in gen)
    clear_before_work = gen.index("_clear_cancel(user_id)") < gen.index("build_orientation")
    check("and clears it before the first real step", clear_before_work)


def test_the_flag_is_cleared_when_a_run_ends():
    """Otherwise a cancelled run leaves the flag set for its successor."""
    src = service()
    check("cleared on the cancelled path",
          "_clear_cancel(user_id)" in cancelled_handler(src))
    start = src.index("    except RunCancelled:")
    generic = src[src.index("    except Exception as e:", start):]
    check("cleared on the failure path too", "_clear_cancel(user_id)" in generic)


# ─── Where it is checked ──────────────────────────────────────────────────

def test_checked_at_every_step_boundary():
    """One check would make the button's promise depend on where the run was."""
    src = service()
    gen = src[src.index("def _generate("):]
    n = gen.count("_stop_if_cancelled(user_id)")
    check("checked more than once", n >= 3, f"only {n} check(s)")

    # The three that matter: after orientation, per batch, before the narrative.
    check("checked before the write batches",
          "_stop_if_cancelled(user_id)\n            _set_run(" in gen,
          "a run mid-batches would otherwise ignore the cancel")
    check("checked before the narrative",
          re.search(r"_stop_if_cancelled\(user_id\)\s*\n\s*(summary|prev) = ", gen) is not None,
          "the narrative is the longest step to be stuck behind")


def test_cancel_raises_rather_than_returns():
    """A return value would have to be threaded through every caller, and one
    of them would forget."""
    body = func(service(), "_stop_if_cancelled")
    check("_stop_if_cancelled raises", "raise RunCancelled()" in body)
    check("RunCancelled is an Exception", issubclass(RunCancelled, Exception))


# ─── How it ends ──────────────────────────────────────────────────────────

def test_cancelled_is_not_reported_as_a_crash():
    src = service()
    tail = cancelled_handler(src)
    check("cancelled has its own handler", "RunCancelled" in src)
    # HUD-367: the prefix is a constant run_error_code keys "cancelled" on.
    check("the message says cancelled", 'f"{CANCELLED_PREFIX} ' in tail)
    from backend.services.insight_run_errors import CANCELLED_PREFIX
    check("the prefix is 'Cancelled.'", CANCELLED_PREFIX == "Cancelled.")
    check("it does not say failed or error",
          "failed:" not in tail.lower() and "error occurred" not in tail.lower())
    check("it is logged as information, not an exception",
          "logger.info" in tail and "logger.exception" not in tail)


def test_cancelling_keeps_what_was_written():
    """Findings are committed per batch. A cancel ends the run; it must not
    unravel it — and the message has to say so, or the reader assumes the
    worst and regenerates from scratch."""
    src = service()
    tail = cancelled_handler(src)
    check("the message says work was kept", "kept" in tail.lower())
    check("nothing is deleted on the cancelled path",
          "DELETE" not in tail.upper())


def test_the_endpoint_exists_and_is_guarded():
    with open(ROUTER) as fh:
        src = fh.read()
    check("there is a cancel endpoint", '@router.post("/cancel")' in src)
    check("it requires an operator", "require_operator" in src)
    check("it reports whether anything was running", '"cancelling"' in src)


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
