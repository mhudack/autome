"""m162 adds value_comparator (with its check) and unit_inferred (HUD-28).
`python backend/migrations/test_m162_blood_result_comparator.py`. No database:
a recording connection."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m162_blood_result_comparator as M  # noqa: E402


class _Rec:
    def __init__(self):
        self.sql, self.commits = [], 0

    def execute(self, sql, params=()):
        self.sql.append(" ".join(sql.split()))

    def commit(self):
        self.commits += 1


def test_version():
    assert M.MIGRATION_VERSION == 162


def test_columns_and_check():
    c = _Rec()
    M.migrate(c)
    joined = "\n".join(c.sql)
    assert "ADD COLUMN IF NOT EXISTS value_comparator TEXT" in joined
    assert "ADD COLUMN IF NOT EXISTS unit_inferred BOOLEAN" in joined
    assert "value_comparator IN ('<', '<=', '>', '>=')" in joined
    assert "duplicate_object" in joined, "re-running must not fail on the constraint"
    assert c.commits == 1


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
