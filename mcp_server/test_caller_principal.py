#!/usr/bin/env python3
"""set_caller_email binds the MCP caller as the database principal (HUD-438 a1).

`python mcp_server/test_caller_principal.py`. No database. Pins:
  * a request bound to A, then set_caller_email(B): PrincipalConflict;
  * the same person again: no-op, and reset leaves the request's binding;
  * a caller switch over stdio (one set_caller_email after another, no reset)
    replaces the caller this function set;
  * reset restores the principal that was there before;
  * no user id binds nothing.
"""

import contextvars
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import dna_server as D  # noqa: E402
from backend.services import db_context  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


A, B = 11, 22


def fresh(fn):
    return contextvars.Context().run(fn)


def conflict():
    db_context._bind_principal(A)
    try:
        D.set_caller_email("b@caller.test", B)
    except db_context.PrincipalConflict:
        return "raised", db_context.current()
    return "no", db_context.current()


def same_person():
    db_context._bind_principal(A)
    token = D.set_caller_email("a@caller.test", A)
    inside = db_context.current()
    D.reset_caller_email(token)
    return inside, db_context.current()


def stdio_switch():
    D.set_caller_email("a@caller.test", A)
    first = db_context.current()
    D.set_caller_email("b@caller.test", B)
    return first, db_context.current(), D.current_user_id()


def reset_restores():
    before = db_context.current()
    token = D.set_caller_email("b@caller.test", B)
    inside = db_context.current()
    D.reset_caller_email(token)
    return before, inside, db_context.current()


def no_id():
    D.set_caller_email("x@caller.test")
    return db_context.current()


def _run() -> int:
    outcome, after = fresh(conflict)
    check("request bound to A, then set_caller_email(B): PrincipalConflict, A still bound",
          outcome == "raised" and after == db_context.Person(A), (outcome, after))
    inside, after = fresh(same_person)
    check("the same person again is a no-op, and reset leaves the request's A",
          inside == db_context.Person(A) and after == db_context.Person(A), (inside, after))
    first, second, uid = fresh(stdio_switch)
    check("a caller switch (no reset between) replaces the caller it set",
          first == db_context.Person(A) and second == db_context.Person(B) and uid == B, (first, second, uid))
    before, inside, after = fresh(reset_restores)
    check("reset restores what was there before", before is None and inside == db_context.Person(B)
          and after is None, (before, inside, after))
    check("no user id binds no database principal", fresh(no_id) is None)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
