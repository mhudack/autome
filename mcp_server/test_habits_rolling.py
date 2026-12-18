#!/usr/bin/env python3
"""The MCP habit tools on a rolling 7 days (HUD-481).

  get_habits           completions_this_week is the 7 days ending today,
                       inclusive at both ends; a weekly streak is in days
  get_habits_summary   counts that streak
  tenancy              someone else's habit stays out of both

Synthetic data on in-memory SQLite, today pinned to Tuesday Nov 17 2026.

    .venv/bin/python mcp_server/test_habits_rolling.py
"""

import json
import os
import sqlite3
import sys
from datetime import date

os.environ.setdefault("FULLDNA_SQL_ALLOW_SQLITE", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

ME, ME_ID = "someone@example.com", 1
TODAY = date(2026, 11, 17)
failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def _seed(days, counts=None):
    """A 3x-a-week habit of mine checked on `days`, and one of someone else's."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE habits (
            id INTEGER PRIMARY KEY, user_id INTEGER, user_email TEXT, name TEXT,
            description TEXT, color TEXT, icon TEXT, frequency_type TEXT,
            frequency_value INTEGER, frequency_days TEXT, target_count INTEGER,
            created_at TEXT, archived_at TEXT, position INTEGER);
        CREATE TABLE habit_completions (
            id INTEGER PRIMARY KEY, habit_id INTEGER, completion_date TEXT,
            completed_count INTEGER, notes TEXT, created_at TEXT);
        INSERT INTO habits VALUES
            (1, 1, 'someone@example.com', 'Mine', NULL, NULL, NULL, 'weekly', 3, NULL, 1, '2026-01-01', NULL, 0),
            (2, 99, 'other@example.com', 'Theirs', NULL, NULL, NULL, 'weekly', 1, NULL, 1, '2026-01-01', NULL, 0);
        INSERT INTO habit_completions (habit_id, completion_date, completed_count)
            VALUES (2, '2026-11-17', 1);
        """
    )
    for d in days:
        conn.execute("INSERT INTO habit_completions (habit_id, completion_date, completed_count) VALUES (1, ?, ?)",
                     (d, (counts or {}).get(d, 1)))
    return conn


def _call(tool, days, counts=None):
    # Each tool closes its connection, so every call gets a fresh one.
    D.get_db = lambda: _seed(days, counts)  # noqa: E731
    D._local_today = lambda: TODAY  # noqa: E731
    D.set_caller_email(ME, ME_ID)
    return json.loads(tool())


def test_this_week_is_the_trailing_seven():
    print("\ntest_this_week_is_the_trailing_seven")
    out = _call(D.get_habits, ["2026-11-10", "2026-11-11", "2026-11-13", "2026-11-16"])
    check("only my habit comes back", [h["name"] for h in out["habits"]] == ["Mine"], str(out)[:200])
    mine = out["habits"][0]
    # Nov 11-17: the 11th is the first day in, the 10th the last day out.
    # Monday to Sunday it was 1 (the 16th).
    check("the 11th is in, the 10th is out", mine["completions_this_week"] == 3, str(mine["completions_this_week"]))
    out = _call(D.get_habits, ["2026-11-11", "2026-11-17"], {"2026-11-11": 2})
    check("counts are summed, and today is in", out["habits"][0]["completions_this_week"] == 3)


def test_weekly_streak_is_days():
    print("\ntest_weekly_streak_is_days")
    days = ["2026-11-12", "2026-11-13", "2026-11-15", "2026-11-16"]
    mine = _call(D.get_habits, days)["habits"][0]
    # Sun 15, Mon 16 and Tue 17 each hold 3 or more; Sat 14 holds 2.
    # Monday to Sunday the streak was 0: this week held only the 16th.
    check("three days, Sunday to Tuesday", mine["current_streak"] == 3, str(mine["current_streak"]))
    summary = _call(D.get_habits_summary, days)
    check("the summary counts it as an active streak", summary["habits_with_active_streaks"] == 1, str(summary))
    summary = _call(D.get_habits_summary, ["2026-11-16"])
    check("one day of three is no streak", summary["habits_with_active_streaks"] == 0, str(summary))


def _run():
    for t in (test_this_week_is_the_trailing_seven, test_weekly_streak_is_days):
        t()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
