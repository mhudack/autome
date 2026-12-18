#!/usr/bin/env python3
"""Percentage-based weekly habit adherence and Habits page alignment checks.

Compiles `src/lib/habits.ts` with esbuild and runs it under node, then checks
Habits.tsx layout alignment, removal of the confusing "Check-ins" label, and
percentage Y-axis wiring on the adherence graph.

`python frontend/test_habits_adherence.py`.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


def run_node(script: str):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(read("lib/habits.ts") + "\n" + script + "\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-600:]
        res = subprocess.run(["node", built], capture_output=True, text=True, env={**os.environ, "TZ": "UTC"})
        assert res.returncode == 0, res.stderr[-600:]
        return json.loads(res.stdout)


def test_adherence_math():
    print("\ntest_adherence_math")
    got = run_node(r"""
const habits = [
  // Daily habit active across all 3 weeks (Mon Nov 2 -> Wed Nov 18 2026)
  { id: 1, frequency_type: 'daily', frequency_value: 1, frequency_days: null, created_at: '2026-11-02T08:00:00Z', archived_at: null },
  // 3x/week habit active across all 3 weeks
  { id: 2, frequency_type: 'weekly', frequency_value: 3, frequency_days: null, created_at: '2026-11-02T08:00:00Z', archived_at: null },
  // Archived daily habit active only in week 1 (Nov 2..8)
  { id: 3, frequency_type: 'daily', frequency_value: 1, frequency_days: null, created_at: '2026-11-02T08:00:00Z', archived_at: '2026-11-08T20:00:00Z' },
  // Specific-days habit (Mon/Wed/Fri = 0,2,4) created later but backfilled in week 1
  { id: 4, frequency_type: 'specific_days', frequency_value: 1, frequency_days: '0,2,4', created_at: '2026-11-10T08:00:00Z', archived_at: null },
] as const

const completions: Record<number, Record<string, number>> = {
  // Week 1 (Nov 2-8): daily 7/7; Week 2 (Nov 9-15): 0/7 (missed week); Week 3 (Nov 16-18, 3 days): 3/3
  1: {
    '2026-11-02': 1, '2026-11-03': 1, '2026-11-04': 1, '2026-11-05': 1, '2026-11-06': 1, '2026-11-07': 1, '2026-11-08': 1,
    '2026-11-16': 1, '2026-11-17': 1, '2026-11-18': 1,
  },
  // Week 1: 5 completions on a 3x/week habit -> capped at 3/3! Week 2: 0/3; Week 3 (3 days, target round(9/7)=1): 1/1
  2: {
    '2026-11-02': 1, '2026-11-03': 1, '2026-11-04': 1, '2026-11-05': 1, '2026-11-06': 1,
    '2026-11-16': 1,
  },
  // Archived habit: 4/7 in Week 1, should NOT count in Week 2 or Week 3
  3: { '2026-11-02': 1, '2026-11-03': 1, '2026-11-04': 1, '2026-11-05': 1 },
  // Specific days Mon/Wed/Fri: backfilled Nov 2 -> active from Nov 2 (3 expected in W1, 3 in W2, 2 in W3 Mon+Wed)
  4: { '2026-11-02': 1, '2026-11-16': 1, '2026-11-18': 1 },
}

const series = weeklyAdherenceSeries([...habits], completions, '2026-11-18')
const rolling = windowAdherencePct(
  habits.filter(h => !h.archived_at),
  completions,
  '2026-11-12',
  '2026-11-18',
)
console.log(JSON.stringify({ series, rolling }))
""")
    s = got["series"]
    check("3 weekly points from first activity through current week", len(s) == 3, s)
    # Week 1: h1 7/7 + h2 3/3 (capped from 5) + h3 4/7 + h4 1/3 = 15/20 = 75%
    check("week 1 caps weekly over-completion and includes archived + backfilled",
          s[0] == {"week": "2026-11-02", "date": "2026-11-02", "pct": 75, "done": 15, "expected": 20}, s[0])
    # Week 2: h1 0/7 + h2 0/3 + h4 0/3 = 0/13 = 0% (archived h3 excluded)
    check("week 2 excludes archived habit and reports 0% for missed week",
          s[1] == {"week": "2026-11-09", "date": "2026-11-09", "pct": 0, "done": 0, "expected": 13}, s[1])
    # Week 3 (Mon Nov 16..Wed Nov 18, 3 days): h1 3/3 + h2 1/1 + h4 2/2 = 6/6 = 100%
    check("week 3 pro-rates partial current week cleanly to 100%",
          s[2] == {"week": "2026-11-16", "date": "2026-11-16", "pct": 100, "done": 6, "expected": 6}, s[2])
    # Rolling 7 days Nov 12..18 (active habits h1, h2, h4):
    # h1: 3/7, h2: 1/3, h4 (Fri Nov 13, Mon Nov 16, Wed Nov 18 = 3 scheduled, 2 done): 2/3 -> 6/13 = 46%
    check("rolling 7-day adherence computes 6/13 = 46%", got["rolling"] == 46, got["rolling"])


def test_habits_page_source():
    print("\ntest_habits_page_source")
    src = read("pages/Habits.tsx")
    check("no confusing 'Check-ins' metric left", 'label="Check-ins"' not in src)
    check("summary strip shows 7-day percentage rate", 'label="This week"' in src and 'sub="7-day rate"' in src)
    check("day header shares HabitRow horizontal padding, flex-1 nav, gap-3, and 52px actions spacer",
          'className="px-2 sm:px-4 flex flex-wrap sm:flex-nowrap items-center gap-x-2 gap-y-2 sm:gap-3 mb-3"' in src
          and 'sm:w-[52px]' in src and 'w-[52px] flex-shrink-0' in src)
    check("adherence graph uses percentage BarChart with 0-100% Y-axis",
          '<BarChart' in src and '<Bar' in src and 'dataKey="pct"' in src
          and 'domain={[0, 100]}' in src and 'tickFormatter={(v: number) => `${v}%`}' in src)
    check("adherence graph includes archived habits for historical denominators",
          'useHabits(true)' in src)


def _run():
    for t in (test_adherence_math, test_habits_page_source):
        t()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
