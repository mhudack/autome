#!/usr/bin/env python3
"""HUD-548: m266 adds `focus` to the narrative tables, idempotently.

Hand-rolled, no pytest: `python backend/migrations/test_m266_narrative_focus.py`.
"""

import os
import sqlite3
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))

from backend.migrations import m266_narrative_focus as M  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else str(detail)[:200]}")
    if not cond:
        failures.append(name)


def _cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_adds_focus_column_idempotently():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE life_narrative (user_id INTEGER PRIMARY KEY, content TEXT, generated_at TEXT)")
    conn.execute("CREATE TABLE life_narrative_history (id INTEGER PRIMARY KEY, user_id INTEGER, "
                 "content TEXT, generated_at TEXT)")
    conn.execute("INSERT INTO life_narrative VALUES (1, 'old', '2026-12-01')")
    M.migrate(conn)
    M.migrate(conn)
    check("life_narrative gains focus", "focus" in _cols(conn, "life_narrative"))
    check("life_narrative_history gains focus", "focus" in _cols(conn, "life_narrative_history"))
    row = conn.execute("SELECT content, focus FROM life_narrative").fetchone()
    check("existing rows keep content and read NULL focus", row == ("old", None), row)
    check("version is 266", M.MIGRATION_VERSION == 266)


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
