#!/usr/bin/env python3
"""Workouts trends page: cadence-aware daily/weekly/monthly bar charts
and configurable focus lifts.

Run: python3 frontend/test_workouts_trends.py
"""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "frontend", "src", "lib", "workouts.ts")
PAGE = os.path.join(ROOT, "frontend", "src", "pages", "Workouts.tsx")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")

failures = []
checked = []


def check(name, cond, detail=""):
    checked.append(name)
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


DRIVER = """
import {
  DEFAULT_FOCUS_LIFTS,
  FOCUS_LIFTS_KEY,
  MAX_FOCUS_LIFTS,
  granularityForMonths,
  resolveFocusLifts,
  focusLiftDisplayName,
  buildDailyWorkoutSeries,
  buildWeeklyWorkoutSeries,
  buildMonthlyWorkoutSeries,
} from %s

const out = {
  key: FOCUS_LIFTS_KEY,
  defaults: [...DEFAULT_FOCUS_LIFTS],
  granularities: {
    m3: granularityForMonths(3),
    m6: granularityForMonths(6),
    m12: granularityForMonths(12),
    m24: granularityForMonths(24),
    m120: granularityForMonths(120),
  },
  fromNull: resolveFocusLifts(null),
  fromUnset: resolveFocusLifts({}),
  fromNullKey: resolveFocusLifts({ [FOCUS_LIFTS_KEY]: null }),
  fromEmpty: resolveFocusLifts({ [FOCUS_LIFTS_KEY]: [] }),
  fromCustom: resolveFocusLifts({
    [FOCUS_LIFTS_KEY]: ['  Overhead Press (Barbell) ', 'Pull Up', 'Pull Up', '', 42],
  }),
  capped: resolveFocusLifts({
    [FOCUS_LIFTS_KEY]: Array.from({ length: MAX_FOCUS_LIFTS + 5 }, (_, i) => `Lift ${i}`),
  }),
  displayUnique: focusLiftDisplayName('Bench Press (Barbell)', [
    'Bench Press (Barbell)',
    'Squat (Barbell)',
  ]),
  displayClash: [
    focusLiftDisplayName('Bench Press (Barbell)', [
      'Bench Press (Barbell)',
      'Bench Press (Dumbbell)',
    ]),
    focusLiftDisplayName('Bench Press (Dumbbell)', [
      'Bench Press (Barbell)',
      'Bench Press (Dumbbell)',
    ]),
  ],
  dailyEmpty: buildDailyWorkoutSeries([], 'kg', '2026-03-18'),
  dailyFilled: buildDailyWorkoutSeries(
    [
      {
        day: '2026-03-17',
        strong_count: 1,
        oura_count: 1,
        manual_count: 0,
        total_count: 2,
        total_minutes: 75,
        total_volume: 8500,
        total_calories: 420.4,
      },
      {
        day: '2026-03-15',
        strong_count: 1,
        oura_count: 0,
        manual_count: 0,
        total_count: 1,
        total_minutes: 50,
        total_volume: 10000,
        total_calories: 0,
      },
    ],
    'kg',
    '2026-03-18',
  ),
  weeklyEmpty: buildWeeklyWorkoutSeries([], 'kg', '2026-03-18'),
  weeklyFilled: buildWeeklyWorkoutSeries(
    [
      {
        week: '2026-W11',
        week_start: '2026-03-11',
        strong_count: 2,
        oura_count: 1,
        manual_count: 0,
        total_count: 3,
        total_minutes: 120,
        total_volume: 10000,
        total_calories: 600,
      },
      {
        week: '2026-W09',
        week_start: '2026-02-25',
        strong_count: 3,
        oura_count: 0,
        manual_count: 0,
        total_count: 3,
        total_minutes: 150,
        total_volume: 15000,
        total_calories: 0,
      },
    ],
    'kg',
    '2026-03-18',
  ),
  monthlyFilled: buildMonthlyWorkoutSeries(
    [
      {
        month: '2026-02',
        strong_count: 10,
        oura_count: 4,
        manual_count: 0,
        total_count: 14,
        total_minutes: 600,
        total_volume: 42000,
        total_sets: 120,
        total_calories: 3200,
      },
      {
        month: '2025-12',
        strong_count: 8,
        oura_count: 2,
        manual_count: 0,
        total_count: 10,
        total_minutes: 500,
        total_volume: 30000,
        total_sets: 90,
        total_calories: 1800,
      },
    ],
    'kg',
    '2026-03-18',
  ),
}
console.log(JSON.stringify(out))
"""


def run_ts():
    with tempfile.TemporaryDirectory() as tmp:
        driver = os.path.join(tmp, "driver.ts")
        with open(driver, "w") as fh:
            fh.write(DRIVER % json.dumps(LIB[:-3]))
        built = os.path.join(tmp, "driver.js")
        r = subprocess.run(
            [ESBUILD, driver, "--bundle", "--platform=node", "--format=cjs", f"--outfile={built}"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        out = subprocess.run(["node", built], capture_output=True, text=True)
        if out.returncode != 0:
            raise AssertionError(f"node failed: {out.stderr[-400:]}")
        return json.loads(out.stdout)


def main():
    if not os.path.exists(ESBUILD):
        print("needs frontend/node_modules (npm ci)")
        return 0 if os.environ.get("FULLDNA_TEST_SUITE") == "1" else 1

    got = run_ts()

    print("\ntest_granularity_mapping")
    g = got["granularities"]
    check("3 mths is daily", g["m3"] == "day", g)
    check("6 mths is weekly", g["m6"] == "week", g)
    check("12 mths is weekly", g["m12"] == "week", g)
    check("24 mths is monthly", g["m24"] == "month", g)
    check("All (120 mths) is monthly", g["m120"] == "month", g)

    print("\ntest_focus_lifts_resolution")
    check("preference key matches backend allowlist", got["key"] == "workouts.focus_lifts", got["key"])
    check("null prefs falls back to defaults", got["fromNull"] == got["defaults"], got["fromNull"])
    check("missing key falls back to defaults", got["fromUnset"] == got["defaults"], got["fromUnset"])
    check("explicit null key falls back to defaults", got["fromNullKey"] == got["defaults"], got["fromNullKey"])
    check("explicit empty list is respected", got["fromEmpty"] == [], got["fromEmpty"])
    check("custom list trims, deduplicates, drops invalid",
          got["fromCustom"] == ["Overhead Press (Barbell)", "Pull Up"], got["fromCustom"])
    check("list is capped at 12", len(got["capped"]) == 12, len(got["capped"]))
    check("unique base name strips equipment suffix",
          got["displayUnique"] == "Bench Press", got["displayUnique"])
    check("clashing base names keep full equipment qualifier",
          got["displayClash"] == ["Bench Press (Barbell)", "Bench Press (Dumbbell)"], got["displayClash"])

    print("\ntest_daily_series")
    check("empty daily stats returns empty series", got["dailyEmpty"] == [], got["dailyEmpty"])
    daily = got["dailyFilled"]
    check("spans 4 contiguous days through today",
          [r["date"] for r in daily] == ["2026-03-15", "2026-03-16", "2026-03-17", "2026-03-18"],
          daily)
    check("fills rest days with zeros",
          daily[1] == {"date": "2026-03-16", "strength": 0, "oura": 0, "total": 0, "volume": 0, "calories": 0}
          and daily[3] == {"date": "2026-03-18", "strength": 0, "oura": 0, "total": 0, "volume": 0, "calories": 0},
          daily)
    check("scales volume to tonnes and rounds calories",
          daily[2] == {"date": "2026-03-17", "strength": 1, "oura": 1, "total": 2, "volume": 8.5, "calories": 420},
          daily[2])

    print("\ntest_weekly_series")
    check("empty stats returns empty series", got["weeklyEmpty"] == [], got["weeklyEmpty"])
    filled = got["weeklyFilled"]
    check("spans 4 Monday-aligned weeks through current week",
          [r["date"] for r in filled] == ["2026-02-23", "2026-03-02", "2026-03-09", "2026-03-16"],
          filled)
    check("fills missing intermediate and trailing weeks with zeros",
          filled[1] == {"date": "2026-03-02", "strength": 0, "oura": 0, "total": 0, "volume": 0, "calories": 0}
          and filled[3] == {"date": "2026-03-16", "strength": 0, "oura": 0, "total": 0, "volume": 0, "calories": 0},
          filled)
    check("preserves strength, other, volume, and calories on logged weeks",
          filled[0] == {"date": "2026-02-23", "strength": 3, "oura": 0, "total": 3, "volume": 15, "calories": 0}
          and filled[2] == {"date": "2026-03-09", "strength": 2, "oura": 1, "total": 3, "volume": 10, "calories": 600},
          filled)

    print("\ntest_monthly_series")
    monthly = got["monthlyFilled"]
    check("fills missing intermediate and trailing months across year boundary",
          [r["date"] for r in monthly] == ["2025-12", "2026-01", "2026-02", "2026-03"],
          monthly)
    check("empty intermediate month is all zeros",
          monthly[1] == {"date": "2026-01", "strength": 0, "oura": 0, "total": 0, "volume": 0, "calories": 0},
          monthly[1])
    check("logged month preserves counts, volume, and calories",
          monthly[2] == {"date": "2026-02", "strength": 10, "oura": 4, "total": 14, "volume": 42, "calories": 3200},
          monthly[2])

    print("\ntest_workouts_page_structure")
    page = open(PAGE).read()
    check("Workouts Fitness Brief uses Geist Sans heading and zero-scrollbar underline tabs",
          'className="font-body text-2xl' in page and 'role="tablist"' in page
          and "overflow-y-hidden" in page and "-mb-px" not in page)
    check("Workouts Fitness Brief includes Overview verdict, Strength lifts/balance, Cardio & Aging, and Log",
          'data-workouts-section="verdict"' in page and 'data-workouts-section="strength-lifts"' in page
          and 'data-workouts-section="muscle-balance"' in page and 'data-workouts-section="aging-curve"' in page)
    check("Focus lifts modal picker is wired on Strength tab",
          "<FocusLiftsModal" in page and "useUpdatePreferences()" in page)
    check("No leftover Recharts bar-chart stack on Workouts page",
          "<BarChart" not in page and "ResponsiveContainer" not in page)

    total = len(checked)
    print(f"\n{total - len(failures)}/{total} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
