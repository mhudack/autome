#!/usr/bin/env python3
"""Workout logger set rules (HUD-355): the real functions in
`src/lib/workoutSetEdits.ts`, compiled with esbuild and run under node.

`python frontend/test_workout_set_edits.py`.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

SCRIPT = r"""
const S = (o: any) => ({ completed_at: null, weight_kg: null, reps: null, rpe: null,
  duration_seconds: null, distance_meters: null, ...o })
const out: any = {}
out.timed_plan = isTimedSet({isTimeBased:false, hasPlan:true, targetDurationSeconds:60, targetReps:null, reps:null})
out.timed_plan_reps_target = isTimedSet({isTimeBased:false, hasPlan:true, targetDurationSeconds:60, targetReps:5, reps:null})
out.timed_plan_typed_reps = isTimedSet({isTimeBased:false, hasPlan:true, targetDurationSeconds:60, targetReps:null, reps:5})
out.timed_no_plan = isTimedSet({isTimeBased:false, hasPlan:false, targetDurationSeconds:60, targetReps:null, reps:null})
out.timed_flag = isTimedSet({isTimeBased:true, hasPlan:false, targetDurationSeconds:null, targetReps:null, reps:null})
out.check = checkboxUpdate({weight_kg: 50, reps: 8}, false)
out.check_bare = checkboxUpdate({}, false)
out.uncheck = checkboxUpdate({}, true)
out.blur_plan_unchecked = blurUpdate({reps: 8}, true, false)
out.blur_plan_checked = blurUpdate({reps: 8}, true, true)
out.blur_no_plan = blurUpdate({reps: 8}, false, false)
out.blur_empty = blurUpdate({}, true, false)
out.lost = uncheckedSetsWithNumbers([S({reps: 5}), S({rpe: 8}), S({}), S({reps: 5, completed_at: 'x'}), S({distance_meters: 100}), S({duration_seconds: 30}), S({weight_kg: 20})])
out.lost_none = uncheckedSetsWithNumbers([S({}), S({reps: 5, completed_at: 'x'})])
out.p1 = finishLossPrompt(1)
out.p3 = finishLossPrompt(3)
console.log(JSON.stringify(out))
"""

failures = []


def check(name, got, want):
    if got == want:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}: got {got!r}, want {want!r}")
        failures.append(name)


def main():
    lib = (ROOT / "src" / "lib" / "workoutSetEdits.ts").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(lib + "\n" + SCRIPT)
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            print("esbuild failed:", r.stderr[-600:])
            return 1
        res = subprocess.run(["node", built], capture_output=True, text=True)
        if res.returncode != 0:
            print("node failed:", res.stderr[-600:])
            return 1
        o = json.loads(res.stdout)
    check("timed plan", o["timed_plan"], True)
    check("reps target is not timed", o["timed_plan_reps_target"], False)
    check("typed reps is not timed", o["timed_plan_typed_reps"], False)
    check("no plan, not flagged: not timed", o["timed_no_plan"], False)
    check("flagged time-based", o["timed_flag"], True)
    check("check sends edits + completed true", o["check"], {"weight_kg": 50, "reps": 8, "completed": True})
    check("check bare", o["check_bare"], {"completed": True})
    check("uncheck", o["uncheck"], {"completed": False})
    check("blur on unchecked plan set stays unchecked", o["blur_plan_unchecked"], {"reps": 8, "completed": False})
    check("blur on checked plan set sends values only", o["blur_plan_checked"], {"reps": 8})
    check("blur without plan sends values only", o["blur_no_plan"], {"reps": 8})
    check("blur with nothing typed sends nothing", o["blur_empty"], None)
    check("unchecked sets with numbers", o["lost"], 5)
    check("nothing to lose", o["lost_none"], 0)
    check("prompt singular", o["p1"], "1 set has numbers but isn’t checked. Finish and delete it?")
    check("prompt plural", o["p3"], "3 sets have numbers but aren’t checked. Finish and delete them?")
    if failures:
        print(f"{len(failures)} failed")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
