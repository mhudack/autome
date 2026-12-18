#!/usr/bin/env python3
"""A narrative run must not hold a transaction while it waits on the model.

`_generate` reads every stream to build the orientation, on a connection that
is not autocommit, and then waits minutes for the model, which queries the
database through run_sql_query. The first such query in a fresh process sets
up the reader policies, which takes each owned table exclusively with a 5s
lock timeout. With the run's own transaction still open it holds a share lock
on those tables, so every query failed (even SELECT 1), the model answered
"[]" rather than invent findings, and every run on Oct 10 2026 ended "the plan
came back empty" (HUD-89).

`_ask` now ends the run's transaction before it waits. These check that it
does, and that every `_ask` in `_generate` hands it the connection.
"""

import ast
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class _Conn:
    def __init__(self, events):
        self.events = events

    def commit(self):
        self.events.append("commit")


def test_ask_ends_the_transaction_before_the_wait():
    from backend.services import life_insights as li
    import backend.services.claude_extract as cc

    events = []
    real = cc.extract_text

    async def _shim(prompt, data=None, **kw):
        events.append("ask")
        return "[]"

    cc.extract_text = _shim
    try:
        li._ask("x", timeout_ms=1000, user_id=1, conn=_Conn(events))
    finally:
        cc.extract_text = real
    check("the transaction ends before the model is asked",
          events[:2] == ["commit", "ask"], f"got {events}")


def test_every_ask_in_generate_passes_the_connection():
    """A new call site that forgets `conn=` brings the lock back."""
    from backend.services import life_insights as li

    tree = ast.parse(inspect.getsource(li._generate).lstrip())
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_ask"]
    check("_generate asks the model at least three times", len(calls) >= 3,
          f"found {len(calls)}")
    missing = [c.lineno for c in calls
               if not any(k.arg == "conn" for k in c.keywords)]
    check("every _ask in _generate passes conn", not missing,
          f"lines (relative) {missing}")


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:
                check(name, False, f"raised {type(e).__name__}: {e}")
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
