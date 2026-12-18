#!/usr/bin/env python3
"""m231 (HUD-355) adds the planned-workout columns, additively.
No database: a recording connection.

    .venv/bin/python backend/migrations/test_m231_planned_workouts.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m231_planned_workouts as M  # noqa: E402

failures: list[str] = []


def check(name, ok):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        failures.append(name)


class _Rec:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append(" ".join(sql.split()))


def test_columns_and_shape():
    c = _Rec()
    M.migrate(c)
    j = "\n".join(c.sql)
    check("version", M.MIGRATION_VERSION == 231)
    check("plan_json jsonb", "ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS plan_json JSONB" in j)
    check("plan_date date", "ADD COLUMN IF NOT EXISTS plan_date DATE" in j)
    for col in ("target_weight_kg", "target_reps", "target_rpe", "target_duration_seconds",
                "target_distance_meters"):
        check(col, f"manual_sets ADD COLUMN IF NOT EXISTS {col} " in j)
    check("start_time left alone", "start_time" not in j.replace("idx_manual_workouts_planned", ""))
    check("every statement rerun-safe",
          all("IF NOT EXISTS" in s or s.startswith("SET LOCAL") for s in c.sql))
    check("never drops or retypes", not any(w in j for w in ("DROP ", "ALTER COLUMN", "NOT NULL")))


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                failures.append(f"{name}: {e}")
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
