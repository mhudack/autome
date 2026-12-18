#!/usr/bin/env python3
"""The lab chart's axes (HUD-123).

Four faults on the Blood tests and demo lab charts:

  * the y ticks were uneven: recharts split a [0, 7] domain into 0, 1.75,
    3.5, 5.25, 7;
  * a tick sat on top of the labelled "max 3" rule, the same number twice;
  * "Nov 25" read as the 25th of November, not November 2025;
  * a ceiling-only range ("keep under 3") was given a floor of 0, so the
    caption said "Range 0–3" and a rule was drawn at 0 the lab never gave;
  * two rules in the same half of the plot put their labels on the same
    side of their lines, where they could collide.

labAxis.ts is compiled with esbuild and run under node, so this tests the
real functions rather than a Python copy of them.

`python frontend/test_lab_axis.py`.
"""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHARTS = os.path.join(ROOT, "frontend", "src", "components", "charts")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def run(axis_cases, dates, label_cases=()):
    with tempfile.TemporaryDirectory() as tmp:
        entry = os.path.join(tmp, "entry.ts")
        with open(entry, "w") as fh:
            fh.write(f"import {{ labAxis, monthYear, ruleLabelPositions }} from {json.dumps(os.path.join(CHARTS, 'labAxis.ts'))}\n")
            fh.write("const [cases, dates, labels] = JSON.parse(process.argv[2])\n")
            fh.write("console.log(JSON.stringify({ axes: cases.map((c: any) => labAxis(c.values, c.rules)),"
                     " months: dates.map(monthYear),"
                     " labels: labels.map((c: any) => ruleLabelPositions(c.domain, c.low, c.high)) }))\n")
        out = os.path.join(tmp, "entry.js")
        r = subprocess.run([ESBUILD, entry, "--bundle", "--platform=node", "--format=cjs", f"--outfile={out}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        p = subprocess.run(["node", out, json.dumps([axis_cases, dates, list(label_cases)])], capture_output=True, text=True)
        if p.returncode != 0:
            raise AssertionError(f"node failed: {p.stderr[-400:]}")
        return json.loads(p.stdout)


CASES = [
    {"name": "under a ceiling of 3", "values": [1.2, 2.4, 0.8, 1.9], "rules": [3]},
    {"name": "far above a ceiling of 3", "values": [8.1, 9.4, 10.2], "rules": [3]},
    {"name": "between two rules", "values": [4.1, 4.6, 5.3], "rules": [3.9, 5.6]},
    {"name": "large values", "values": [142, 138, 121, 104], "rules": [100]},
    {"name": "small values", "values": [0.02, 0.05, 0.11], "rules": [0.1]},
    {"name": "no range", "values": [14, 14, 14], "rules": []},
]


def round_step(step):
    import math
    mag = 10 ** math.floor(math.log10(step))
    return any(abs(step - u * mag) < 1e-9 * mag for u in (1, 2, 2.5, 5, 10))


def test_axes():
    res = run(CASES, ["2025-11-03", "2026-01-28", "2024-07-01T09:30:00Z"])
    for case, ax in zip(CASES, res["axes"]):
        lo, hi = ax["domain"]
        ticks = ax["ticks"]
        n = case["name"]
        everything = case["values"] + case["rules"]
        check(f"{n}: domain covers values and rules", lo <= min(everything) and hi >= max(everything), ax)
        check(f"{n}: never below zero", lo >= 0, ax)
        # Evenly spaced on one round step, allowing for ticks dropped beside a rule.
        full = [t for t in ticks]
        diffs = [round(b - a, 9) for a, b in zip(full, full[1:])]
        step = min(diffs) if diffs else None
        check(f"{n}: at least two ticks", len(ticks) >= 2, ax)
        check(f"{n}: step is round", step is not None and round_step(step), ax)
        check(f"{n}: ticks are whole steps apart",
              step is not None and all(abs(d / step - round(d / step)) < 1e-6 for d in diffs), ax)
        check(f"{n}: domain edges are on the step",
              step is not None and abs((lo - ticks[0]) / step - round((lo - ticks[0]) / step)) < 1e-6, ax)
        near = (hi - lo) * 0.05
        check(f"{n}: no tick beside a rule", all(abs(t - r) >= near for t in ticks for r in case["rules"]), ax)
    check("months read as month and year, typographic apostrophe",
          res["months"] == ["Nov \u201925", "Jan \u201926", "Jul \u201924"], res["months"])


LABEL_CASES = [
    {"name": "both rules in the upper half", "domain": [0, 10], "low": 6, "high": 7},
    {"name": "both rules in the lower half", "domain": [0, 10], "low": 1, "high": 2},
    {"name": "rules either side of the middle", "domain": [0, 10], "low": 2, "high": 8},
    {"name": "ceiling only, near the floor", "domain": [0, 10], "low": None, "high": 1},
    {"name": "ceiling only, near the top", "domain": [0, 10], "low": None, "high": 9},
]


def test_rule_labels():
    res = run([], [], LABEL_CASES)["labels"]
    for case, pos in zip(LABEL_CASES, res):
        n = case["name"]
        mid = sum(case["domain"]) / 2
        for key in ("low", "high"):
            v = case[key]
            if v is None:
                check(f"{n}: no {key} label without a {key} rule", key not in pos, pos)
                continue
            # insideTop draws under the line: right for a rule above the middle.
            want = "insideTop" if v > mid else "insideBottom"
            check(f"{n}: {key} label on its roomier side", pos.get(key, "").startswith(want), pos)
        if case["low"] is not None and case["high"] is not None:
            check(f"{n}: the two labels are at opposite ends",
                  pos["low"].endswith("Left") and pos["high"].endswith("Right"), pos)


def test_no_invented_floor():
    with open(os.path.join(CHARTS, "labRange.ts")) as fh:
        range_src = fh.read()
    with open(os.path.join(CHARTS, "LabTrendChart.tsx")) as fh:
        chart_src = fh.read()
    check("deriveRange gives no floor of 0", "low: 0" not in range_src)
    # '<' is the default; '≤' / '≥' only when the point's range_comparator says
    # the lab printed them (HUD-134).
    check("a ceiling-only range defaults to '<'", "comparator === '<=' ? '≤' : '<'" in range_src)
    check("a floor-only range defaults to '>'", "comparator === '>=' ? '≥' : '>'" in range_src)
    check("dates go through monthYear", "monthYear(dp.date)" in chart_src)


def _run():
    test_axes()
    test_rule_labels()
    test_no_invented_floor()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
