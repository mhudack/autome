#!/usr/bin/env python3
"""run_sql_query while another transaction holds owned tables (HUD-91).

The sequence that broke it (found in HUD-89): a narrative run read owned
tables and sat idle in its transaction; the server reloaded; the model's
first run_sql_query in the new process ran policy setup, which wanted ACCESS
EXCLUSIVE on every owned table under a 5s lock_timeout — so every query, even
`SELECT 1`, came back "canceling statement due to lock timeout".

Here the database is backend/services/test_sql_reader.FakeDB: a catalog
whose owned tables are all held, as by that open transaction.

  * policies already right → the query runs;
  * a policy missing and its table held → the query is refused, never run
    as the reader without the policy.

`python mcp_server/test_sql_reader_locks.py`.
"""

import json
import os
import sys
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import psycopg2  # noqa: E402

import dna_server as D  # noqa: E402
from backend.services import sql_reader as R  # noqa: E402
from backend.services import test_sql_reader as T  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


D.DATABASE_URL = "postgresql://unused:unused@127.0.0.1:1/unused"
D.set_caller_email("alice@example.com", 1)
# The tool's own table lists, cut down to the fake catalog's.
D._SQL_OWNED_TABLES = T.OWNED
D._SQL_PARENT_OWNED = T.PARENT
D._SQL_SHARED_TABLES = T.SHARED
D._SQL_CARRIED_TABLES = T.CARRIED
# The fake catalog has no APOE gating; that is test_apoe_preference.py's and
# test_sql_reader_rls.py's (HUD-66).
D._SQL_GATED = {}


class AdminConn(T.FakeConn):
    def close(self):
        pass


class ReaderCursor:
    """The reader's connection: answers SELECT 1, and records whether the
    policies were in place at the moment a query actually ran."""

    def __init__(self, db, ran):
        self.db, self.ran, self.description = db, ran, None

    def execute(self, sql, params=None):
        self.ran.append((sql, T._diff(self.db)[0]))
        self.description = [("?column?",)]

    def fetchall(self):
        return [{"?column?": 1}]


def wire(db):
    ran = []
    psycopg2.connect = lambda *a, **k: AdminConn(db)

    @contextmanager
    def reader_connection(url, user_id):
        class Raw:
            def cursor(self, cursor_factory=None):
                return ReaderCursor(db, ran)

            def rollback(self):
                pass
        yield Raw()

    R.reader_connection = reader_connection
    return ran


def test_open_transaction_then_first_query_in_a_fresh_process():
    db = T.FakeDB()
    db.correct()
    db.held = set(T.CATALOG)          # the idle-in-transaction narrative run
    R.forget_schema()                 # the reload
    ran = wire(db)
    out = D.run_sql_query("SELECT 1")
    check("SELECT 1 answers", out.startswith("{") and json.loads(out)["rows"] == [{"?column?": 1}], out[:200])
    check("ran on correct policies", ran and ran[-1][1] == {}, str(ran))
    tables = [s for s in T.ddl(db.log) if "public." in s]   # ensure_role's GRANT hh_readers is not a table
    check("no table was altered", tables == [], str(tables))


def test_missing_policy_with_a_held_table_is_refused():
    db = T.FakeDB()
    db.correct()
    db.committed["policies"]["food_log"] = []
    db.held = set(T.CATALOG)
    R.forget_schema()
    ran = wire(db)
    out = D.run_sql_query("SELECT 1")
    check("refused", out.startswith("SQL Error:") and "not in place" in out, out[:200])
    check("never reached the reader connection", ran == [], str(ran))


def _run():
    for t in (test_open_transaction_then_first_query_in_a_fresh_process,
              test_missing_policy_with_a_held_table_is_refused):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
