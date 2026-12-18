"""m232 creates linear_agent_apps (HUD-379).
`python backend/migrations/test_m232_linear_agent_apps.py`. No database:
a recording connection."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m232_linear_agent_apps as M  # noqa: E402


class _Rec:
    def __init__(self):
        self.sql, self.commits = [], 0

    def execute(self, sql, params=()):
        self.sql.append(" ".join(sql.split()))

    def commit(self):
        self.commits += 1


def test_version():
    assert M.MIGRATION_VERSION == 232


def test_table_is_idempotent_and_keyed_by_role():
    c = _Rec()
    M.migrate(c)
    joined = "\n".join(c.sql)
    assert "CREATE TABLE IF NOT EXISTS linear_agent_apps" in joined
    assert "role TEXT PRIMARY KEY" in joined
    for col in ("application_id TEXT NOT NULL", "client_id TEXT NOT NULL", "client_secret TEXT,",
                "webhook_secret TEXT,", "access_token TEXT", "refresh_token TEXT",
                "token_expires_at TIMESTAMPTZ", "created_at TIMESTAMPTZ NOT NULL DEFAULT now()",
                "installed_at TIMESTAMPTZ", "generation INTEGER NOT NULL DEFAULT 1"):
        assert col in joined, col
    assert "status IN ('created', 'installed', 'removed')" in joined
    assert c.commits == 1


def test_operator_table_has_no_owner_column():
    c = _Rec()
    M.migrate(c)
    assert "user_id" not in "\n".join(c.sql), "operator infrastructure, not a person's data"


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
