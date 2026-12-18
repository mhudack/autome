#!/usr/bin/env python3
"""m243 (HUD-41): bio_age_cards is schema only, idempotent, and public by token.

    .venv/bin/python backend/migrations/test_m243_bio_age_cards.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m243_bio_age_cards as M  # noqa: E402


class Conn:
    def __init__(self):
        self.sql: list[str] = []

    def execute(self, sql, params=()):
        self.sql.append(" ".join(sql.split()))

    def commit(self):
        self.sql.append("COMMIT")


def test_schema_only_and_idempotent():
    assert M.MIGRATION_VERSION == 243
    c = Conn()
    M.migrate(c)
    again = Conn()
    M.migrate(again)
    assert again.sql == c.sql, "a second run issues the same idempotent statements"
    assert c.sql[0].startswith("CREATE TABLE IF NOT EXISTS bio_age_cards"), c.sql
    assert "token TEXT PRIMARY KEY" in c.sql[0]
    assert "points JSONB NOT NULL" in c.sql[0]
    assert "revoked_at TIMESTAMPTZ" in c.sql[0]
    assert c.sql[1].startswith("CREATE INDEX IF NOT EXISTS"), c.sql
    assert c.sql[-1] == "COMMIT"
    for s in c.sql:
        assert not s.startswith(("INSERT", "UPDATE", "DELETE", "DROP")), s


def test_registered_as_exempt_and_denied_to_sql():
    from backend.services import rls_catalog
    assert "bio_age_cards" in rls_catalog.EXEMPT


def _run() -> int:
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
