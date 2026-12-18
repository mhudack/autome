#!/usr/bin/env python3
"""Guards for dashboard cleanup, mobile footer layout, habit long-term history,
and locally-cached supplement images.

`python frontend/test_dashboard_habits_supplements.py`.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(rel: str) -> str:
    return (SRC / rel).read_text()


def run_node(script: str) -> object:
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(read("lib/habits.ts") + "\n" + script + "\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run(
            [str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
             f"--outfile={built}", "--log-level=error"],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr[-600:]
        res = subprocess.run(["node", built], capture_output=True, text=True, env={**os.environ, "TZ": "UTC"})
        assert res.returncode == 0, res.stderr[-600:]
        return json.loads(res.stdout)


def test_dashboard_today_and_header_removed() -> None:
    print("\ntest_dashboard_today_and_header_removed")
    daily = read("components/dashboard/DailyHealthSection.tsx")
    layout = read("lib/dashboardLayout.ts")
    dash = read("pages/Dashboard.tsx")

    check("DailyHealthSection uses Today heading", ">Today</h2>" in daily and ">Today</span>" in daily)
    check("DailyHealthSection has no Daily heading left", ">Daily</h2>" not in daily and ">Daily</span>" not in daily)
    check("dashboardLayout labels daily module as Today", "{ id: 'daily', label: 'Today' }" in layout)
    check("Dashboard removes DateTimeLine and SearchBar",
          "<DateTimeLine" not in dash and "<SearchBar" not in dash)


def test_mobile_footer_inline_with_bullet() -> None:
    print("\ntest_mobile_footer_inline_with_bullet")
    for rel in ("components/layout/Layout.tsx", "pages/Login.tsx", "pages/Waitlist.tsx"):
        src = read(rel)
        footer = src[src.rindex("<footer"):]
        check(f"{rel} footer is horizontal on mobile with sm:hidden bullet and desktop split",
              "flex-row" in footer
              and "justify-center sm:justify-between" in footer
              and "flex-col sm:flex-row" not in footer
              and "sm:hidden" in footer
              and ">·<" in footer,
              rel)


def test_habit_history_logic() -> None:
    print("\ntest_habit_history_logic")
    got = run_node(r"""
const dailyHabit = {
  id: 1,
  frequency_type: 'daily' as const,
  frequency_value: 1,
  frequency_days: null,
  created_at: '2026-10-01T08:00:00Z',
  archived_at: null,
}
const weeklyHabit = {
  id: 2,
  frequency_type: 'weekly' as const,
  frequency_value: 3,
  frequency_days: null,
  created_at: '2026-10-01T08:00:00Z',
  archived_at: null,
}
const specificHabit = {
  id: 3,
  frequency_type: 'specific_days' as const,
  frequency_value: 1,
  frequency_days: '0,2,4', // Mon, Wed, Fri
  created_at: '2026-11-02T08:00:00Z',
  archived_at: null,
}
const archivedHabit = {
  id: 4,
  frequency_type: 'daily' as const,
  frequency_value: 1,
  frequency_days: null,
  created_at: '2026-10-01T08:00:00Z',
  archived_at: '2026-10-10T08:00:00Z',
}
const dailyCounts: Record<string, number> = {
  '2026-10-01': 1, '2026-10-02': 1, '2026-10-03': 1,
  '2026-11-10': 1, '2026-11-11': 1, '2026-11-12': 1,
  '2026-11-20': 1, // future date must be ignored
}
const weeklyCounts: Record<string, number> = {
  '2026-11-09': 1, '2026-11-10': 1, '2026-11-11': 1,
}
const stats = habitLongTermStats(dailyHabit, dailyCounts, '2026-11-12')
const archivedStats = habitLongTermStats(archivedHabit, { '2026-10-01': 1, '2026-10-02': 1 }, '2026-11-12')
const specStats = habitLongTermStats(specificHabit, { '2026-11-02': 1, '2026-11-04': 1 }, '2026-11-08')

const gridWeekly = buildCalendarWeeks(weeklyHabit, weeklyCounts, '2026-11-12', 4)
const lastWeek = gridWeekly.weeks[gridWeekly.weeks.length - 1]
const thursday = lastWeek.find(c => c.date === '2026-11-12')
const friday = lastWeek.find(c => c.date === '2026-11-13')

// Edge case 1: 1st of Nov falls inside week 0 (Mon Oct 26 .. Sun Nov 1)
const gridNov1InWeek0 = buildCalendarWeeks(dailyHabit, {}, '2026-11-12', 3)
// Edge case 2: 52w ending 2026-11-22 -> week 0 is Nov 24..30 2025, week 1 has Dec 1 2025 (no week 0/1 collision)
const grid52w = buildCalendarWeeks(dailyHabit, {}, '2026-11-22', 52)
// Edge case 3: specific_days off-day (Tue Nov 3) vs beforeStart (Oct 30)
const gridSpec = buildCalendarWeeks(specificHabit, {}, '2026-11-08', 2)
const flatSpec = gridSpec.weeks.flat()
const tueOff = flatSpec.find(c => c.date === '2026-11-03')
const friBefore = flatSpec.find(c => c.date === '2026-10-30')
const monScheduled = flatSpec.find(c => c.date === '2026-11-02')

console.log(JSON.stringify({
  stats, archivedStats, specStats,
  weeksLen: gridWeekly.weeks.length, thursday, friday,
  nov1Labels: gridNov1InWeek0.monthLabels,
  firstTwo52w: grid52w.monthLabels.slice(0, 3),
  tueOff, friBefore, monScheduled,
}))
""")
    stats = got["stats"]
    check("counts total completions ignoring future dates", stats["totalCompletions"] == 6, stats)
    check("computes exact 30d (3/30 = 10%) and all-time (6/43 = 14%) rates",
          stats["rate30d"] == 10 and stats["rateAllTime"] == 14, stats)
    check("firstDate matches creation/activity start", stats["firstDate"] == "2026-10-01", stats)
    check("monthly breakdown is newest-first across Oct and Nov",
          [m["month"] for m in stats["monthly"]] == ["2026-11", "2026-10"], stats["monthly"])
    check("November has 3/12 = 25%",
          stats["monthly"][0]["done"] == 3 and stats["monthly"][0]["expected"] == 12 and stats["monthly"][0]["pct"] == 25,
          stats["monthly"][0])
    check("archived habit stops denominator at archived_at (2/10 = 20%)",
          got["archivedStats"]["rateAllTime"] == 20 and len(got["archivedStats"]["monthly"]) == 1,
          got["archivedStats"])
    check("specific_days monthly expected counts Mon/Wed/Fri only (2/3 = 67%)",
          got["specStats"]["monthly"][0]["done"] == 2 and got["specStats"]["monthly"][0]["expected"] == 3,
          got["specStats"])
    check("weekly habit marks uncompleted day with met rolling target",
          got["thursday"]["completed"] is False and got["thursday"]["targetMet"] is True and got["thursday"]["isToday"] is True,
          got["thursday"])
    check("future day in current week is marked isFuture",
          got["friday"]["isFuture"] is True and got["friday"]["completed"] is False,
          got["friday"])
    check("month label is NOT dropped when 1st of month falls inside week 0",
          got["nov1Labels"] == [{"weekIndex": 0, "label": "Nov ’26"}], got["nov1Labels"])
    check("no colliding week-0/week-1 month labels + Dec->Jan year rollover",
          got["firstTwo52w"] == [
              {"weekIndex": 1, "label": "Dec ’25"},
              {"weekIndex": 5, "label": "Jan ’26"},
              {"weekIndex": 9, "label": "Feb"},
          ], got["firstTwo52w"])
    check("specific_days marks unscheduled off-day, beforeStart, and scheduled day distinctly",
          got["tueOff"]["unscheduled"] is True and got["tueOff"]["beforeStart"] is False
          and got["friBefore"]["beforeStart"] is True and got["friBefore"]["unscheduled"] is False
          and got["monScheduled"]["unscheduled"] is False and got["monScheduled"]["beforeStart"] is False,
          (got["tueOff"], got["friBefore"], got["monScheduled"]))


def test_habit_click_wiring_and_detail_route() -> None:
    print("\ntest_habit_click_wiring_and_detail_route")
    habits_page = read("pages/Habits.tsx")
    dash = read("pages/Dashboard.tsx")
    routes = read("AppRoutes.tsx")
    detail = read("pages/HabitDetail.tsx")
    hook = read("hooks/useHabits.ts")

    check("Habits page links each habit to /habits/:id", "to={`/habits/${habit.id}`}" in habits_page)
    check("Dashboard habits card links each habit to /habits/:id", "to={`/habits/${habit.id}`}" in dash)
    check("AppRoutes mounts /habits/:id inside HabitsGate",
          'path="/habits/:id"' in routes and "<HabitsGate><HabitDetail /></HabitsGate>" in routes)
    check("HabitDetail fetches full history, handles compError & toggleError, and uses back link",
          "useHabitCompletions(id, undefined, today, true)" in detail
          and "compError" in detail and "toggleError" in detail and "readBackLink(" in detail)
    check("useUpdateHabit and useDeleteHabit invalidate single-habit cache",
          "queryKey: ['habit', vars.id]" in hook and "queryKey: ['habit', habitId]" in hook)


def test_supplement_images_frontend_wiring() -> None:
    print("\ntest_supplement_images_frontend_wiring")
    img_comp = read("components/supplements/SupplementImage.tsx")
    authed = read("components/common/AuthedImage.tsx")
    supps = read("pages/Supplements.tsx")
    detail = read("pages/SupplementDetail.tsx")
    wikilink = read("components/wiki/WikiLink.tsx")
    popover = read("components/wiki/WikilinkPopover.tsx")

    check("AuthedImage supports placeholder prop and avoids wrapping element fallbacks in span",
          "placeholder = null" in authed and "typeof fallback === 'string'" in authed)
    check("SupplementImage routes /api/ through AuthedImage with placeholder and resets error on src change",
          "src.startsWith('/api/')" in img_comp and "<AuthedImage" in img_comp
          and "placeholder={placeholder}" in img_comp and "setError(false)" in img_comp)
    check("SupplementDetail uses SupplementImage and drops emoji placeholder",
          "<SupplementImage" in detail and "💊" not in detail)
    check("SupplementForm is keyed by editingSupplement.id and uses consistent Refresh from URL label",
          "key={editingSupplement.id}" in supps
          and "Refresh from URL" in supps and "Refresh from URL" in detail)
    check("WikiLink and WikilinkPopover route /api/ cover_url through AuthedImage",
          "data.cover_url.startsWith('/api/')" in wikilink and "<AuthedImage" in wikilink
          and "s.cover_url.startsWith('/api/')" in popover and "<AuthedImage" in popover)


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print()
    if failures:
        print(f"FAILED: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
