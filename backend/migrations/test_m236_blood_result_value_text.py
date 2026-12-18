#!/usr/bin/env python3
"""m236 (HUD-389): blood_test_results.value_text keeps the words a lab printed
for a result with no number, and only for such a result.

    .venv/bin/python backend/migrations/test_m236_blood_result_value_text.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m236_blood_result_value_text as M  # noqa: E402
from backend.routers.upload import _printed_result_text as T  # noqa: E402


def test_text_kept_only_without_a_number():
    assert T({"value_text": "Non  Reactive "}, None) == "Non Reactive"
    assert T({"value": "Reactive"}, None) == "Reactive"
    assert T({"value": "Reactive", "value_text": "Detected"}, None) == "Detected"
    assert T({"value_text": "<0.30"}, 0.3) is None
    assert T({"value": None}, None) is None
    assert T({"value_text": "   "}, None) is None
    assert T({"value_text": "x" * 500}, None) == "x" * 200


def test_migration_adds_the_column():
    assert M.MIGRATION_VERSION == 236

    class Conn:
        sql: list[str] = []

        def execute(self, sql):
            self.sql.append(" ".join(sql.split()))

        def commit(self):
            self.sql.append("COMMIT")

    c = Conn()
    M.migrate(c)
    assert c.sql == ["ALTER TABLE IF EXISTS blood_test_results ADD COLUMN IF NOT EXISTS value_text TEXT",
                     "COMMIT"], c.sql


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
