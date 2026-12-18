"""m229 creates web_push_subscriptions and notification_sends (HUD-320).
`python backend/migrations/test_m229_web_push_and_notification_sends.py`. No
database: a recording connection."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m229_web_push_and_notification_sends as M  # noqa: E402


class _Rec:
    def __init__(self):
        self.sql, self.commits = [], 0

    def execute(self, sql, params=()):
        self.sql.append(" ".join(sql.split()))

    def commit(self):
        self.commits += 1


def test_version():
    assert M.MIGRATION_VERSION == 229


def test_subscriptions_are_unique_by_endpoint_and_owned():
    c = _Rec()
    M.migrate(c)
    joined = "\n".join(c.sql)
    assert "CREATE TABLE IF NOT EXISTS web_push_subscriptions" in joined
    assert "endpoint TEXT NOT NULL UNIQUE" in joined
    assert "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE" in joined
    for col in ("p256dh TEXT NOT NULL", "auth TEXT NOT NULL", "last_success_at TIMESTAMPTZ",
                "updated_at TIMESTAMPTZ NOT NULL DEFAULT now()"):
        assert col in joined, col


def test_ledger_is_keyed_by_person_kind_and_local_date():
    c = _Rec()
    M.migrate(c)
    joined = "\n".join(c.sql)
    assert "CREATE TABLE IF NOT EXISTS notification_sends" in joined
    assert "PRIMARY KEY (user_id, kind, local_date)" in joined
    assert "local_date DATE NOT NULL" in joined
    assert c.commits == 1


def test_failure_counter_and_time_zones():
    c = _Rec()
    M.migrate(c)
    joined = "\n".join(c.sql)
    assert "failure_count INTEGER NOT NULL DEFAULT 0" in joined
    assert "CREATE TABLE IF NOT EXISTS user_time_zones" in joined
    assert "user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE" in joined
    # The same shape utils/request_tz.py accepts: no dots, so no path traversal.
    assert "CHECK (tz ~ '^[A-Za-z][A-Za-z0-9_+/-]{0,63}$')" in joined


def test_idempotent_shapes_only():
    c = _Rec()
    M.migrate(c)
    for s in c.sql:
        assert s.startswith(("SET LOCAL", "CREATE TABLE IF NOT EXISTS", "CREATE INDEX IF NOT EXISTS")), s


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
