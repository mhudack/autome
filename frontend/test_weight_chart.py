#!/usr/bin/env python3
"""The weight chart stops where the readings stop.

Scale readings are sparse and irregular, which pulls two ways.

Gaps BETWEEN readings have to stay: on a categorical axis, dropping the empty
days would space every reading evenly, so a six-day gap would look exactly
like a one-day gap and the shape of the line would be a lie.

Blank days at the ENDS have to go. The window ran from `days` ago to today
regardless of the data, so a fortnight away from the scale drew a fortnight of
empty chart — the line stopping a third of the way across while the axis
marched on without it.

`mergeWeightFat` is TypeScript, so this compiles it with esbuild and runs the
real function under node rather than reimplementing its logic in Python and
testing the reimplementation.
"""

import json
import os
import subprocess
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "frontend", "src", "components", "charts", "WeightBodyFatChart.tsx")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def run_cases(cases):
    """Compile mergeWeightFat alone and run it over each case."""
    with open(SRC) as fh:
        src = fh.read()

    # Take just the function and its type, so the module's React/recharts
    # imports never have to resolve.
    start = src.index("export interface WeightFatPoint")
    end = src.index("/** Net change across the window")
    body = src[start:end]

    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write("interface TrendPoint { date: string; value: number | null }\n")
            fh.write(body)
            fh.write("""
const cases = JSON.parse(process.argv[2])
const out = cases.map((c: any) => mergeWeightFat(c.weight, c.fat, c.days))
console.log(JSON.stringify(out))
""")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([ESBUILD, mod, "--bundle", "--platform=node",
                            "--format=cjs", f"--outfile={built}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        run = subprocess.run(["node", built, json.dumps(cases)],
                             capture_output=True, text=True)
        if run.returncode != 0:
            raise AssertionError(f"node failed: {run.stderr[-400:]}")
        return json.loads(run.stdout)


def day(offset_from_today):
    """A YYYY-MM-DD `offset` days from today, matching how the function walks
    the window from `new Date()`."""
    import datetime
    return (datetime.date.today() + datetime.timedelta(days=offset_from_today)).isoformat()


def main():
    if not os.path.exists(ESBUILD):
        print("  \033[33mNOT RUN\033[0m  needs frontend/node_modules (npm ci)")
        return 0

    cases = [
        # 0: the reported bug — readings stop well before today.
        {"days": 30,
         "weight": [{"date": day(-30), "value": 96.0}, {"date": day(-24), "value": 96.5},
                    {"date": day(-20), "value": 96.2}],
         "fat": []},
        # 1: a reading today — nothing should be trimmed off the end.
        {"days": 30,
         "weight": [{"date": day(-10), "value": 96.0}, {"date": day(0), "value": 95.0}],
         "fat": []},
        # 2: nothing at all.
        {"days": 30, "weight": [], "fat": []},
        # 3: fat-only readings still anchor the window.
        {"days": 30, "weight": [], "fat": [{"date": day(-12), "value": 20.5}]},
        # 4: two readings six days apart — the interior gap must survive.
        {"days": 30,
         "weight": [{"date": day(-20), "value": 96.0}, {"date": day(-14), "value": 95.0}],
         "fat": []},
    ]
    got = run_cases(cases)

    stale, current, empty, fat_only, gapped = got

    print("\ntest_trailing_blank_days_are_trimmed")
    check("series ends on the last reading", stale[-1]["date"] == day(-20),
          f"ends {stale[-1]['date']}, last reading {day(-20)}")
    check("series starts on the first reading", stale[0]["date"] == day(-30))
    check("no trailing nulls", stale[-1]["weight"] is not None)

    print("\ntest_a_reading_today_is_kept")
    check("today survives", current[-1]["date"] == day(0))
    check("and carries its value", current[-1]["weight"] == 95.0)

    print("\ntest_interior_gaps_are_preserved")
    check("six-day gap spans seven rows", len(gapped) == 7, f"{len(gapped)} rows")
    check("the days between are blank",
          all(r["weight"] is None for r in gapped[1:-1]))

    print("\ntest_empty_input")
    check("no readings gives no rows", empty == [])

    print("\ntest_fat_only_anchors_the_window")
    check("a fat reading alone bounds the series", len(fat_only) == 1, f"{len(fat_only)}")
    check("and it is that day", fat_only and fat_only[0]["date"] == day(-12))

    print("\ntest_baseline_is_the_first_reading_after_trimming")
    check("first delta is zero", stale[0]["weightDelta"] == 0.0,
          f"{stale[0]['weightDelta']}")
    check("later deltas are relative to it", stale[-1]["weightDelta"] == 0.2,
          f"{stale[-1]['weightDelta']}")

    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
