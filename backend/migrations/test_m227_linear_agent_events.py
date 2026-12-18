"""m227 creates linear_agent_events (HUD-342).
`python backend/migrations/test_m227_linear_agent_events.py`. No database:
a recording connection."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m227_linear_agent_events as M  # noqa: E402


class _Rec:
    def __init__(self):
        self.sql, self.commits = [], 0

    def execute(self, sql, params=()):
        self.sql.append(" ".join(sql.split()))

    def commit(self):
        self.commits += 1


def test_version():
    assert M.MIGRATION_VERSION == 227


def test_table_is_idempotent_and_keyed_by_delivery():
    c = _Rec()
    M.migrate(c)
    joined = "\n".join(c.sql)
    assert "CREATE TABLE IF NOT EXISTS linear_agent_events" in joined
    assert "delivery_id TEXT PRIMARY KEY" in joined
    assert "status IN ('pending', 'claimed', 'done', 'failed')" in joined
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
