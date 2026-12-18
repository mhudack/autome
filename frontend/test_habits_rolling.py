#!/usr/bin/env python3
"""Weekly habits on a rolling 7 days, the frontend (HUD-481).

Compiles `src/lib/habits.ts` with esbuild and runs it under node, then
static checks that both grids use it and fetch far enough back.

`python frontend/test_habits_rolling.py`.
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


def run(cases, tz="UTC"):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(read("lib/habits.ts") + "\nconst out: any = {}\n")
            for name, expr in cases.items():
                fh.write(f"out[{json.dumps(name)}] = {expr}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-600:]
        res = subprocess.run(["node", built], capture_output=True, text=True, env={**os.environ, "TZ": tz})
        assert res.returncode == 0, res.stderr[-600:]
        return json.loads(res.stdout)


# Synthetic, shaped like the report: a 3x habit, Monday is Nov 16 2026.
REPORT = json.dumps({d: 1 for d in ("2026-11-12", "2026-11-13", "2026-11-15", "2026-11-16", "2026-11-18")})


def test_pure():
    print("\ntest_pure")
    cases = {
        "back": "shiftDay('2026-11-17', -6)",
        "month": "shiftDay('2026-03-01', -1)",
        "year": "shiftDay('2026-12-31', 1)",
        # US clocks go back Nov 1 2026 and forward Mar 8 2026.
        "fall": "shiftDay('2026-11-02', -1)",
        "spring": "shiftDay('2026-03-08', 1)",
        "tue": f"rollingCount({REPORT}, '2026-11-17')",
        "sat": f"rollingCount({REPORT}, '2026-11-14')",
        "edge_in": "rollingCount({'2026-11-11': 1}, '2026-11-17')",
        "edge_out": "rollingCount({'2026-11-10': 1}, '2026-11-17')",
        "tue_met": f"rollingTargetMet({REPORT}, '2026-11-17', 3)",
        "sat_met": f"rollingTargetMet({REPORT}, '2026-11-14', 3)",
        "none": "rollingTargetMet(undefined, '2026-11-17', 3)",
        "zero": f"rollingTargetMet({REPORT}, '2026-11-17', 0)",
        "start": "windowFetchStart('2026-11-12')",
        # Nov 15 holds exactly 3 (the 12th, 13th and 15th).
        "exact": f"[rollingCount({REPORT}, '2026-11-15'), rollingTargetMet({REPORT}, '2026-11-15', 3), rollingTargetMet({REPORT}, '2026-11-15', 4)]",
        "label": f"rollingLabel({REPORT}, '2026-11-17')",
        "label_none": "rollingLabel(undefined, '2026-03-01')",
    }
    for tz in ("UTC", "America/New_York", "Pacific/Auckland"):
        got = run(cases, tz)
        check(f"[{tz}] days shift across month, year and clock changes",
              got["back"] == "2026-11-11" and got["month"] == "2026-02-28" and got["year"] == "2027-01-01"
              and got["fall"] == "2026-11-01" and got["spring"] == "2026-03-09", str(got))
        check(f"[{tz}] Tuesday after a Monday still counts last week's days", got["tue"] == 4 and got["tue_met"] is True)
        check(f"[{tz}] a day holding 2 of 3 is unmet", got["sat"] == 2 and got["sat_met"] is False)
        check(f"[{tz}] the window is 7 days inclusive", got["edge_in"] == 1 and got["edge_out"] == 0)
        check(f"[{tz}] no data and a zero target are unmet", got["none"] is False and got["zero"] is False)
        check(f"[{tz}] fetch starts six days before the first day shown", got["start"] == "2026-11-06")
        check(f"[{tz}] exactly the target is met, one short is not", got["exact"] == [3, True, False], str(got["exact"]))
        check(f"[{tz}] the tooltip gives the count and the en-US day",
              got["label"] == "4 in the 7 days ending Nov 17" and got["label_none"] == "0 in the 7 days ending Mar 1",
              got["label"])


def test_both_grids_use_it():
    print("\ntest_both_grids_use_it")
    own = "completionsData?.[habit.id]"
    for rel, fmt, counts in (("pages/Dashboard.tsx", "formatDateStr", own), ("pages/Habits.tsx", "formatDate", "counts")):
        src = read(rel)
        call = f"habit.frequency_type === 'weekly' && rollingTargetMet({counts}, dateStr, habit.frequency_value)"
        label = f"rollingLabel({counts}, dateStr)"
        check(f"{rel} judges weekly habits with this habit's own counts", call in src, call)
        check(f"{rel} labels a gray day with the same counts", label in src, label)
        check(f"{rel} fetches six days further back", f"start: windowFetchStart({fmt}(weekDates[0]))" in src)
        check(f"{rel} has no Monday bucket left", "getWeekStart" not in src and "week target met" not in src)
    check("the Habits page hands each row its own habit's counts",
          "counts={completionsData?.[habit.id]}" in read("pages/Habits.tsx"))


def _run():
    for t in (test_pure, test_both_grids_use_it):
        t()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
