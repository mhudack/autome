#!/usr/bin/env python3
"""m191 (HUD-109 phase B1), offline: the column and the key on each table.

The real-Postgres half runs in CI: the bootstrap job reaches m191, and
backend/services/test_sql_reader_rls.py checks the prs_scores key and both
versions through the reader.

    .venv/bin/python backend/migrations/test_m191_prs_apoe_excluded.py
"""

from __future__ import annotations

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m191_prs_apoe_excluded as M  # noqa: E402

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


class Rec:
    def __init__(self, keyed: bool):
        self.sql: list[str] = []
        self.keyed = keyed

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        if "pg_constraint" in sql:
            table = params[0]
            key = M.KEYS[table] + (("apoe_excluded",) if self.keyed else ())
            row = {"conname": f"{table}_pkey", "def": f"PRIMARY KEY ({', '.join(key)})"}
            return types.SimpleNamespace(fetchone=lambda: row)
        return types.SimpleNamespace(fetchone=lambda: None)

    def commit(self):
        pass


def test_statements():
    r = Rec(keyed=False)
    M.migrate(r)
    check("version 191", M.MIGRATION_VERSION == 191)
    for table, key in M.KEYS.items():
        check(f"{table}: apoe_excluded boolean, not null, default false",
              f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE" in r.sql)
        check(f"{table}: the old key dropped and the new one includes apoe_excluded",
              f"ALTER TABLE {table} DROP CONSTRAINT {table}_pkey" in r.sql
              and f"ALTER TABLE {table} ADD CONSTRAINT {table}_pkey PRIMARY KEY ({', '.join(key + ('apoe_excluded',))})"
              in r.sql)
    check("each table's transaction sets a lock timeout first",
          sum(1 for s in r.sql if s == M.LOCK_TIMEOUT) == len(M.KEYS) and r.sql[0] == M.LOCK_TIMEOUT)
    check("nothing is recomputed or deleted", not any(s.startswith(("DELETE", "UPDATE", "INSERT")) for s in r.sql))
    r2 = Rec(keyed=True)
    M.migrate(r2)
    check("rerun on the new keys: no constraint changed", not any("CONSTRAINT" in s for s in r2.sql))


def _run() -> int:
    test_statements()
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed'}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
