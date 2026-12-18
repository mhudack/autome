#!/usr/bin/env python3
"""The hourly credential sweep's own shape (HUD-438). Pure.

`python backend/services/test_credential_purge.py`. Each table is one
transaction under its own timeouts, and one failing doesn't stop the rest.
The real deletes are in backend/test_hh_auth_real_queries_pg.py.
"""

import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend import database as DB  # noqa: E402
from backend.auth import token_manager as TM  # noqa: E402
from backend.services import credential_purge as P  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


class Cur:
    rowcount = 0


class Conn:
    def __init__(self, log):
        self.log = log
        self.statements = []
        self.committed = False

    def execute(self, sql, params=None):
        self.statements.append(" ".join(str(sql).split()))
        return Cur()

    def commit(self):
        self.committed = True


def sweep_isolates_a_failing_step():
    conns = []

    @contextmanager
    def ctx():
        c = Conn(conns)
        conns.append(c)
        yield c

    def bad_grants(conn):
        raise RuntimeError("held")

    saved = DB.get_db_context, TM._purge_spent_grants
    DB.get_db_context, TM._purge_spent_grants = ctx, bad_grants
    try:
        P.sweep()
    finally:
        DB.get_db_context, TM._purge_spent_grants = saved
    check("every step gets its own connection", len(conns) == 3, len(conns))
    check("a failing step doesn't stop the ones after it",
          any("revoked_sessions" in " ".join(c.statements) for c in conns))
    check("the failing step isn't committed, the others are",
          [c.committed for c in conns] == [True, False, True], [c.committed for c in conns])
    for c in conns:
        check("each step sets its lock and statement timeouts first",
              "lock_timeout" in c.statements[0] and "statement_timeout" in c.statements[1], c.statements[:2])


def _run() -> int:
    sweep_isolates_a_failing_step()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
