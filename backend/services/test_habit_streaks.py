#!/usr/bin/env python3
"""Weekly habits on a rolling 7 days (HUD-481).

  window     the 7 days ending on a day, inclusive; day 8 back is out
  monday     a Monday doesn't reset the count (the reported case)
  streak     days, back from today; an open today doesn't break it
  best       the longest run, not the largest weekly count
  keys       ISO-string dates (SQLite, the MCP server) work like dates
  callers    the API and both MCP copies use this function, and nothing
             buckets habits by Monday any more
  api        calculate_streak_from_completions and "this week" follow it

    .venv/bin/python backend/services/test_habit_streaks.py
"""

from __future__ import annotations

import os
import sys
import types
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from backend.services import habit_streaks as S  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def days(*isos):
    return {date.fromisoformat(d): 1 for d in isos}


# Synthetic, shaped like the report: a 3x habit, Monday is Nov 16 2026.
REPORT = days("2026-11-12", "2026-11-13", "2026-11-15", "2026-11-16", "2026-11-18")
TUE, WED = date(2026, 11, 17), date(2026, 11, 18)


def test_window():
    print("\ntest_window")
    done = days("2026-11-10", "2026-11-17")
    check("both ends are inside", S.rolling_count(done, date(2026, 11, 16)) == 1
          and S.rolling_count(done, TUE) == 1 and S.rolling_count(done, date(2026, 11, 23)) == 1)
    check("the 8th day back is outside", S.rolling_count(done, date(2026, 11, 24)) == 0)
    check("counts add up, not days", S.rolling_count({TUE: 3}, TUE) == 3)
    check("nothing logged is zero", S.rolling_count({}, TUE) == 0)


def test_monday_does_not_reset():
    print("\ntest_monday_does_not_reset")
    # Monday to Sunday, Tuesday Nov 17 held 1 (Monday only): unmet at 3x.
    check("Tuesday after a Monday counts last week's days", S.rolling_count(REPORT, TUE) == 4)
    check("every day Sun-Wed meets 3x", all(
        S.rolling_count(REPORT, date(2026, 11, d)) >= 3 for d in (15, 16, 17, 18)))
    check("Saturday Nov 14 holds only 2", S.rolling_count(REPORT, date(2026, 11, 14)) == 2)


def test_streak():
    print("\ntest_streak")
    cur, best = S.weekly_streak(REPORT, 3, WED)
    check("streak is days back from today (Sun..Wed)", cur == 4, f"got {cur}")
    check("best is at least current", best >= cur)
    # Today not met yet, yesterday met: the streak holds.
    done = days("2026-11-10", "2026-11-11", "2026-11-12")
    met_through = date(2026, 11, 16)  # the 10th falls out on the 17th
    cur, _ = S.weekly_streak(done, 3, met_through + timedelta(days=1))
    check("an open today doesn't break it", cur == 5, f"got {cur}")
    cur, _ = S.weekly_streak(done, 3, met_through + timedelta(days=2))
    check("two unmet days do", cur == 0, f"got {cur}")
    check("no completions", S.weekly_streak({}, 3, WED) == (0, 0))
    check("a zero target never counts", S.weekly_streak(REPORT, 0, WED) == (0, 0))
    check("nor a missing one (the column is nullable)", S.weekly_streak(REPORT, None, WED) == (0, 0))


def test_best_is_a_run():
    print("\ntest_best_is_a_run")
    # 1x a week: one check carries 7 days. Two checks 7 days apart: 14.
    done = days("2026-09-01", "2026-09-08", "2026-11-18")
    cur, best = S.weekly_streak(done, 1, WED)
    check("current run is today's", cur == 1, f"got {cur}")
    check("best is the longest run of days", best == 14, f"got {best}")
    # The old code returned the largest weekly count here (5).
    burst = {date(2026, 9, 1) + timedelta(days=i): 1 for i in range(5)}
    _, best = S.weekly_streak(burst, 5, WED)
    check("best isn't the largest weekly count", best == 3, f"got {best}")


def test_string_keys():
    print("\ntest_string_keys")
    as_str = {d.isoformat(): c for d, c in REPORT.items()}
    check("ISO keys give the same answer", S.weekly_streak(as_str, 3, WED) == S.weekly_streak(REPORT, 3, WED))
    check("a timestamp key is cut to its day", S.by_date({"2026-11-18T07:30:00": 2}) == {WED: 2})


def test_callers():
    print("\ntest_callers")
    api = (ROOT / "backend/routers/habits.py").read_text()
    mcp = (ROOT / "mcp_server/dna_server.py").read_text()
    check("API streak calls weekly_streak", "weekly_streak(completions, frequency_value, today)" in api)
    check("both MCP copies call it", mcp.count("_weekly_streak(completions, h['frequency_value'], _local_today())") == 2)
    for name, src in (("API", api), ("MCP", mcp)):
        check(f"{name} keeps no Monday bucket for habits", "week_counts" not in src)
    check("API 'this week' is the trailing window", "week_start = today - timedelta(days=WINDOW_DAYS - 1)" in api)
    check("MCP 'this week' is the trailing window",
          "week_start = (_local_today() - timedelta(days=_HABIT_WINDOW_DAYS - 1)).isoformat()" in mcp)


def test_api():
    print("\ntest_api")
    import backend.routers.habits as R

    check("weekly goes through the rolling window",
          R.calculate_streak_from_completions(REPORT, "weekly", 3, None, 1, WED)
          == S.weekly_streak(REPORT, 3, WED))
    cur, _ = R.calculate_streak_from_completions(REPORT, "daily", 1, None, 1, WED)
    check("daily is unchanged (today only)", cur == 1, f"got {cur}")

    class Conn:
        def execute(self, sql, params):
            rows = [{"habit_id": 7, "completion_date": d, "completed_count": c} for d, c in REPORT.items() if d <= TUE]
            # The first day inside the window, counted twice, and the last day outside it.
            rows += [{"habit_id": 7, "completion_date": date(2026, 11, 11), "completed_count": 2},
                     {"habit_id": 7, "completion_date": date(2026, 11, 10), "completed_count": 1}]
            return types.SimpleNamespace(fetchall=lambda: rows)

    real = R.today_for
    R.today_for = lambda conn, user_id: TUE
    try:
        stats = R.batch_fetch_habit_stats(Conn(), [7], 1)
    finally:
        R.today_for = real
    # Nov 11-17 holds the 11th (twice), 12th, 13th, 15th and 16th; the 10th
    # is out. Monday-based it was 1.
    check("completions_this_week is the 7 days ending today, summing counts",
          stats["completions_this_week"][7] == 6, f"got {stats['completions_this_week']}")


def _run():
    for t in (test_window, test_monday_does_not_reset, test_streak, test_best_is_a_run,
              test_string_keys, test_callers, test_api):
        t()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
