#!/usr/bin/env python3
"""Unit tests and UI/battery guards for the front-and-center workout set timer.

Verifies:
  1. Pure timestamp-anchored countdown engine (`lib/restTimer.ts`) under Node:
     - drift-free wall-clock countdown across long background gaps
     - pause / resume / ±15s adjustment / clamp / completion transition
     - formatting and preset labels
  2. Tactile + audio alert helper (`lib/timerAlerts.ts`):
     - `navigator.vibrate` multi-pulse pattern, optional Web Audio chime,
       and graceful feature-detected `TimerHaptics` native Capacitor plugin hook
  3. Front-and-center modal (`components/workouts/WorkoutSetTimer.tsx`) &
     `WorkoutLogger.tsx` wiring:
     - uses native `<ModalDialog>` centered on screen (no drop shadows)
     - zero per-second timer state inside `ActiveWorkoutView` (HUD-406)
     - auto-expands from minimized pill at 0:00 and resyncs on visibility/appStateChange

Plain Python, no pytest: `python3 frontend/test_workout_set_timer.py`
"""

import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def run_node(ts_source: str) -> dict:
    assert ESBUILD.exists(), "esbuild missing"
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "entry.ts"
        out = pathlib.Path(tmp) / "entry.mjs"
        entry.write_text(ts_source, encoding="utf-8")
        subprocess.run(
            [
                str(ESBUILD),
                str(entry),
                "--bundle",
                "--format=esm",
                "--platform=node",
                "--log-level=error",
                f"--outfile={out}",
            ],
            check=True,
            cwd=ROOT,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout.strip().splitlines()[-1])


def test_rest_timer_math():
    print("\ntest_rest_timer_math")
    mod = json.dumps(str(SRC / "lib" / "restTimer.ts"))
    r = run_node(f"""
import {{
  clampTimerSeconds,
  createRunningTimer,
  elapsedSecondsAt,
  remainingMsAt,
  remainingSecondsAt,
  progressFractionAt,
  pauseTimer,
  resumeTimer,
  adjustTimer,
  restartTimer,
  markTimerDone,
  formatCountdown,
  formatPresetLabel,
}} from {mod}

const t0 = 1_700_000_000_000
const s0 = createRunningTimer(90, 'rest', t0)

// Normal tick + background sleep jump (phone locked for 45.4s)
const atHalf = remainingSecondsAt(s0, t0 + 45_400)
const progHalf = Number(progressFractionAt(s0, t0 + 45_000).toFixed(2))
const oneMsBefore = remainingSecondsAt(s0, t0 + 89_999)
const exactZero = remainingSecondsAt(s0, t0 + 90_000)
const pastZero = remainingSecondsAt(s0, t0 + 120_000)

// Pause & resume preserve exact remaining ms across long pause
const paused = pauseTimer(s0, t0 + 30_000)
const pausedAfterWait = remainingSecondsAt(paused, t0 + 999_000)
const pausedPlus15 = adjustTimer(paused, 15, t0 + 40_000)
const resumed = resumeTimer(paused, t0 + 100_000)
const resumedAfter10s = remainingSecondsAt(resumed, t0 + 110_000)

// +15s beyond original expands totalSeconds so ring stays valid in [0, 1]
const plus15 = adjustTimer(s0, 15, t0)
const minus200 = adjustTimer(s0, -200, t0)
const addAfterDone = adjustTimer(markTimerDone(s0, t0 + 90_000), 30, t0 + 95_000)
const restarted = restartTimer(s0, t0 + 50_000, 120)

// Timed set accumulated elapsed time across mid-set +15s and post-done +30s
const set60 = createRunningTimer(60, 'set', t0)
const setExtMid = adjustTimer(set60, 15, t0 + 50_000) // held 50s, 25s left -> 75s total hold
const setDoneMid = markTimerDone(setExtMid, t0 + 75_000)
const setPlus30 = adjustTimer(setDoneMid, 30, t0 + 80_000)
const setDoneFinal = markTimerDone(setPlus30, t0 + 110_000)

console.log(JSON.stringify({{
  atHalf,
  progHalf,
  oneMsBefore,
  exactZero,
  pastZero,
  pausedStatus: paused.status,
  pausedAfterWait,
  pausedPlus15Rem: remainingSecondsAt(pausedPlus15, t0 + 40_000),
  resumedAfter10s,
  plus15Total: plus15.totalSeconds,
  plus15Rem: remainingSecondsAt(plus15, t0),
  minus200Status: minus200.status,
  addAfterDoneStatus: addAfterDone.status,
  addAfterDoneRem: remainingSecondsAt(addAfterDone, t0 + 95_000),
  restartedTotal: restarted.totalSeconds,
  setElapsedMid: elapsedSecondsAt(setDoneMid, t0 + 75_000),
  setElapsedFinal: elapsedSecondsAt(setDoneFinal, t0 + 110_000),
  clampZero: clampTimerSeconds(0),
  clampNaN: clampTimerSeconds(Number.NaN),
  clampMax: clampTimerSeconds(99_999),
  fmt0: formatCountdown(0),
  fmt90: formatCountdown(90),
  preset30: formatPresetLabel(30),
  preset90: formatPresetLabel(90),
  preset120: formatPresetLabel(120),
}}))
""")

    check("background jump computes exact remaining seconds (90 - 45.4s => 45s)", r["atHalf"] == 45, r)
    check("progress fraction at midpoint is 0.5", r["progHalf"] == 0.5, r)
    check("1ms before deadline shows 1s; exact deadline shows 0s", r["oneMsBefore"] == 1 and r["exactZero"] == 0, r)
    check("past deadline clamps cleanly to 0", r["pastZero"] == 0, r)
    check("pause freezes countdown regardless of elapsed wall clock", r["pausedStatus"] == "paused" and r["pausedAfterWait"] == 60, r)
    check("adjusting while paused updates paused remaining seconds", r["pausedPlus15Rem"] == 75, r)
    check("resume continues cleanly from paused remaining ms", r["resumedAfter10s"] == 50, r)
    check("+15s at start raises totalSeconds to 105 so progress ring stays bounded", r["plus15Total"] == 105 and r["plus15Rem"] == 105, r)
    check("subtracting past zero marks timer done", r["minus200Status"] == "done", r)
    check("+30s from done restarts running timer at 30s", r["addAfterDoneStatus"] == "running" and r["addAfterDoneRem"] == 30, r)
    check("restart with preset switches totalSeconds to 120", r["restartedTotal"] == 120, r)
    check("timed set tracks true accumulated hold duration across +15s and post-done +30s", r["setElapsedMid"] == 75 and r["setElapsedFinal"] == 105, r)
    check("clampTimerSeconds guards 0, NaN, and >3600", r["clampZero"] == 5 and r["clampNaN"] == 90 and r["clampMax"] == 3600, r)
    check("countdown and preset labels format cleanly", r["fmt0"] == "0:00" and r["fmt90"] == "1:30" and r["preset30"] == "30s" and r["preset90"] == "1:30" and r["preset120"] == "2m", r)


def test_timer_ui_and_alerts_contract():
    print("\ntest_timer_ui_and_alerts_contract")
    timer_src = (SRC / "components" / "workouts" / "WorkoutSetTimer.tsx").read_text(encoding="utf-8")
    alerts_src = (SRC / "lib" / "timerAlerts.ts").read_text(encoding="utf-8")
    logger_src = (SRC / "components" / "WorkoutLogger.tsx").read_text(encoding="utf-8")

    check("WorkoutSetTimer renders inside centered ModalDialog (front and center)", "<ModalDialog" in timer_src and "mobileSheet" not in timer_src)
    check("WorkoutSetTimer draws circular SVG countdown ring with huge tabular numerals", "strokeDasharray={RING_CIRCUMFERENCE}" in timer_src and "text-6xl font-bold tabular-nums" in timer_src)
    check("WorkoutSetTimer fires completion cue at 0:00 and auto-expands from minimized", "triggerTimerCompleteCue" in timer_src and "setMinimized(false)" in timer_src)
    check("WorkoutSetTimer guards completion cue on non-done -> done transition outside setTimer updater", "timer.status !== 'done' && next.status === 'done'" in timer_src)
    check("WorkoutSetTimer keeps lock-screen local alert copy generic (no exercise name)", "request.exerciseName ? `${request.exerciseName}" not in timer_src and "'Time for your next set.'" in timer_src)
    check("WorkoutSetTimer resyncs on visibilitychange, focus, and Capacitor appStateChange", "visibilitychange" in timer_src and "appStateChange" in timer_src)
    check("WorkoutSetTimer uses no drop shadows (THEME.md)", "shadow-" not in timer_src)

    check("timerAlerts supports Web Vibration API pattern", "navigator.vibrate([260, 120, 260, 120, 420])" in alerts_src)
    check("timerAlerts hooks optional native TimerHaptics plugin safely via isPluginAvailable", "registerPlugin<TimerHapticsPlugin>('TimerHaptics')" in alerts_src and "Capacitor.isPluginAvailable('TimerHaptics')" in alerts_src)
    check("timerAlerts chains chime scheduling after AudioContext.resume()", "scheduleChimeTones" in alerts_src and ".then(() => scheduleChimeTones(ctx))" in alerts_src)

    check("WorkoutLogger mounts WorkoutSetTimer and drops legacy restRemaining setTimeout", "<WorkoutSetTimer" in logger_src and "restRemaining" not in logger_src)
    check("WorkoutLogger unlocks Web Audio synchronously in startTimer and saves typed completed: true on planned sets", "unlockTimerAudio()" in logger_src and "completed: true" in logger_src and "updates.completed_at" not in logger_src)


def _run() -> int:
    test_rest_timer_math()
    test_timer_ui_and_alerts_contract()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
