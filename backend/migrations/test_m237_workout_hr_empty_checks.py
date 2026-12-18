#!/usr/bin/env python3
"""m237 (HUD-408): the two columns that remember an empty heart-rate answer.

    .venv/bin/python backend/migrations/test_m237_workout_hr_empty_checks.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m237_workout_hr_empty_checks as M  # noqa: E402


def test_migration_adds_the_columns():
    assert M.MIGRATION_VERSION == 237

    class Conn:
        sql: list[str] = []

        def execute(self, sql):
            self.sql.append(" ".join(sql.split()))

        def commit(self):
            self.sql.append("COMMIT")

    c = Conn()
    M.migrate(c)
    assert len(c.sql) == 3 and "hr_empty_checks INTEGER NOT NULL DEFAULT 0" in c.sql[0], c.sql
    assert "hr_checked_at TIMESTAMPTZ" in c.sql[1], c.sql


def _run() -> int:
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:
                failed += 1
                print(f"  FAIL {name}: {e!r}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
