#!/usr/bin/env python3
"""Verify m238 preserves food logs and the legacy audit table on PostgreSQL.

`M238_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh provides one). It creates and drops one
database, `hh_m238_test`. Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("M238_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M238_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M238_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
import psycopg2.extras  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

from backend.migrations import m238_drinks_uk_units_fix as M  # noqa: E402

TEST_DB = "hh_m238_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1"):
    sys.exit("FAIL: M238_TEST_DATABASE_URL must be a local throwaway cluster.")

failures: list[str] = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class Conn:
    """The migration runner's shape: execute and commit."""

    def __init__(self, raw):
        self.raw = raw
        self.cur = raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def execute(self, sql, params=None):
        self.cur.execute(sql, params)
        return self.cur

    def commit(self):
        self.raw.commit()


def _run() -> int:
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    with admin.cursor() as c:
        c.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
        c.execute(f"CREATE DATABASE {TEST_DB}")
    db = dict(_dsn, dbname=TEST_DB)
    raw = psycopg2.connect(**db)
    try:
        conn = Conn(raw)
        conn.execute("""CREATE TABLE food_log (
            id INTEGER PRIMARY KEY, user_id INTEGER, food_name TEXT,
            calories REAL, carbs REAL, alcohol_drinks REAL, created_at TIMESTAMP,
            source TEXT, servings REAL)""")
        conn.execute("""INSERT INTO food_log (id, user_id, calories, carbs, alcohol_drinks, created_at, source)
                        VALUES (1, 7, 98, 0, 1.75, '2000-01-01', 'fulldna')""")
        M.migrate(conn)
        check("estimates remain unchanged", conn.execute(
            "SELECT alcohol_drinks FROM food_log WHERE id = 1").fetchone()["alcohol_drinks"] == 1.75)
        check("no history fabricated", conn.execute(
            "SELECT count(*) AS n FROM food_log_alcohol_fix_m238").fetchone()["n"] == 0)
        conn.execute("""INSERT INTO food_log_alcohol_fix_m238
                        (food_log_id, user_id, old_alcohol_drinks, new_alcohol_drinks)
                        VALUES (1, 7, 1.75, 1.0)""")
        M.migrate(conn)
        check("existing audit rows do not trigger edits", conn.execute(
            "SELECT alcohol_drinks FROM food_log WHERE id = 1").fetchone()["alcohol_drinks"] == 1.75)
        check("existing history retained", conn.execute(
            "SELECT count(*) AS n FROM food_log_alcohol_fix_m238").fetchone()["n"] == 1)
        conn.execute("DELETE FROM food_log WHERE id = 1")
        raw.commit()
        left = conn.execute("SELECT count(*) AS n FROM food_log_alcohol_fix_m238 "
                            "WHERE food_log_id = 1").fetchone()["n"]
        check("deleting an entry deletes its backup row", left == 0, left)
        check("version", M.MIGRATION_VERSION == 238)
    finally:
        raw.close()
        with admin.cursor() as c:
            c.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
        admin.close()
    print(f"\n{'FAIL' if failures else 'ok'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
