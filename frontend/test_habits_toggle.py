#!/usr/bin/env python3
"""Habits on/off, the frontend (HUD-435).

Compiles `src/lib/habits.ts` with esbuild and runs it under node, then
static checks that every place Habits shows is gated and the switch exists.

`python frontend/test_habits_toggle.py`.
"""

import json
import os
import pathlib
import re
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


def run(cases):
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
        res = subprocess.run(["node", built], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr[-600:]
        return json.loads(res.stdout)


def test_pure():
    print("\ntest_pure")
    got = run({
        "unset": "isHabitsEnabled({})", "null": "isHabitsEnabled(null)",
        "true": "isHabitsEnabled({'habits.enabled': true})",
        "false": "isHabitsEnabled({'habits.enabled': false})",
        "str": "isHabitsEnabled({'habits.enabled': 'false'})",
    })
    check("off only for exactly false", got["false"] is False and got["unset"] and got["null"]
          and got["true"] and got["str"])


def test_gated_everywhere():
    print("\ntest_gated_everywhere")
    layout = read("components/layout/Layout.tsx")
    check("menu filters Habits when off", "useHabitsEnabled() !== false" in layout and "HABITS_PATH" in layout)
    dash = read("pages/Dashboard.tsx")
    check("dashboard module draws only when on",
          "useHabitsEnabled() === true ? <HabitsSection />" in dash and "case 'habits': return <HabitsModule />" in dash)
    routes = read("AppRoutes.tsx")
    check("/habits route gated and redirects home",
          "<HabitsGate><Habits /></HabitsGate>" in routes and 'Navigate to="/" replace' in routes)
    check("settings has the switch", "<HabitsSection />" in read("pages/Settings.tsx"))
    sec = read("components/settings/HabitsSection.tsx")
    check("switch writes habits.enabled through the hook", "useSetHabitsEnabled" in sec)
    hook = read("hooks/useHabits.ts")
    check("hook invalidates preferences", "[HABITS_PREF_KEY]: on" in hook and "queryKey: ['preferences']" in hook)
    check("module customizer drops Habits while off",
          "habits," in read("components/settings/DashboardModulesSection.tsx")
          and "useHabitsEnabled() !== false" in read("components/settings/DashboardModulesSection.tsx"))
    check("search hides the Habits filter", "s.key !== 'habits' || habitsOn" in read("pages/Search.tsx"))


for t in (test_pure, test_gated_everywhere):
    t()
print()
if failures:
    print(f"{len(failures)} failed: {', '.join(failures)}")
    sys.exit(1)
print("all passed")
