#!/usr/bin/env python3
"""The Apple Health workout pull finishes, and a stuck run doesn't block the
next one (HUD-316).

From Aug 25 to Oct 19 `queryWorkouts` ran a nested HKStatisticsQuery per
workout inside its results handler and waited on a semaphore for it. The
nested callback can't arrive while the handler blocks, so each workout took
the full 5 s; a month of them outlasted what iOS lets the app run, the pull
never finished, and the vitals reads stalled behind it. Pull now and Read now
then shared that dead run and sat at "..." until the app was killed.

Static checks on the Swift (no nested query, no blocking, own writes left
out by the server's rule) and the backend (average and max filled from the
series). Then the real `healthSync.ts` and `healthVitals.ts`, compiled with
esbuild next to stub HealthKit and Preferences modules, run under node: a
workout read that never answers is reported, and a run that stops moving
stops blocking new ones while a live one still does.

`python frontend/test_healthkit_workout_pull.py`.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT.parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
SWIFT = (ROOT / "ios" / "App" / "App" / "HealthKitPlugin.swift").read_text()

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def _between(src, start, end):
    i = src.index(start)
    return src[i:src.index(end, i)]


def _swift_code(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(line.split("//")[0] for line in src.splitlines())


# --- Swift ------------------------------------------------------------------

def test_no_nested_query_or_blocking_in_query_workouts():
    body = _swift_code(_between(SWIFT, "@objc func queryWorkouts", "/// Every heart-rate sample in a time range."))
    for bad in ("DispatchSemaphore", "HKStatisticsQuery(", ".wait(", "store.execute(q)"):
        check(f"queryWorkouts and its helpers have no {bad}", bad not in body)
    check("exactly one HealthKit query is executed", body.count("store.execute(") == 1,
          body.count("store.execute("))
    hr = _between(SWIFT, "private func workoutHeartRate", "/// Every heart-rate sample")
    check("heart rate comes from the statistics on the workout", "w.statistics(for: hrType)" in hr)


def test_no_semaphore_anywhere_in_the_plugin():
    check("HealthKitPlugin.swift has no DispatchSemaphore",
          "DispatchSemaphore" not in _swift_code(SWIFT))


def test_own_writes_skipped_by_the_servers_rule():
    body = _between(SWIFT, "@objc func queryWorkouts", "private func workoutEnergy")
    check("own workouts are matched on Bundle.main.bundleIdentifier",
          "Bundle.main.bundleIdentifier" in body)
    check("by prefix, as the server does", ".hasPrefix(own)" in body)
    check("and counted back to JS", '"own_skipped": ownSkipped' in body)
    rules = (REPO / "backend" / "services" / "healthkit_workouts.py").read_text()
    check("the server still skips com.example.autome by prefix",
          '"com.example.autome"' in rules)
    pbx = (ROOT / "ios" / "App" / "App.xcodeproj" / "project.pbxproj").read_text()
    ids = set(re.findall(r"PRODUCT_BUNDLE_IDENTIFIER = ([\w.]+);", pbx))
    check("the app's bundle id is the server's prefix, so both skip the same set",
          "com.example.autome" in ids, ids)


def test_backend_fills_summary_from_series():
    src = (REPO / "backend" / "routers" / "workouts_logging.py").read_text()
    body = _between(src, "def import_workout_heart_rate", "return {\"uid\": body.uid, \"stored\": stored}")
    check("the series endpoint fills average_heart_rate when absent",
          re.search(r"average_heart_rate = COALESCE\(w\.average_heart_rate,\s*\(SELECT CAST\(ROUND\(AVG\(s\.bpm\)\)",
                    body) is not None)
    check("and max_heart_rate",
          re.search(r"max_heart_rate = COALESCE\(w\.max_heart_rate,\s*\(SELECT MAX\(s\.bpm\)", body) is not None)
    check("scoped to the person", "WHERE w.id = %s AND w.user_id = %s" in body)
    check("both sample subqueries are scoped to the person",
          "WHERE s.workout_id = %s AND s.user_id = %s" in body and "{in_workout}" in body
          and body.count("{in_workout}") == 2)
    check("only samples inside the workout count", "s.ts_utc BETWEEN w.start_time" in body)
    check("sample instants are bounded", "t: int = Field(..., ge=0, le=" in src)
    check("a real-Postgres test covers the fill",
          "def test_healthkit_hr_fill" in (REPO / "backend" / "routers" / "test_workouts_home_pg.py").read_text())


# --- JS, compiled and run ---------------------------------------------------

STUBS = {
    "config.ts": "export const IS_NATIVE = true\n",
    "healthkit.ts": """
export type VitalsType = string
export type VitalsRead = any
export type SyncResult = any
export type HealthKitWorkout = any
const g = globalThis as any
export const HealthKit = {
  queryWorkouts: (o: any) => { g.__calls.push('queryWorkouts'); return g.__workouts(o) },
  queryHeartRateSeries: (o: any) => { g.__calls.push('series'); return g.__series(o) },
  syncWorkouts: async () => { g.__calls.push('push'); return { synced: 0 } },
  readVitals: (o: any) => { g.__calls.push('readVitals'); return g.__read(o) },
  requestWorkoutAuthorization: async () => ({}),
  requestVitalsAuthorization: async () => ({ available: true }),
}
""",
    "prefs.ts": """
export const Preferences = {
  get: async ({ key }: any) => ({ value: (globalThis as any).__prefs[key] ?? null }),
  set: async ({ key, value }: any) => { (globalThis as any).__prefs[key] = value },
  remove: async ({ key }: any) => { delete (globalThis as any).__prefs[key] },
}
""",
    "app.ts": "export const App = { addListener: async () => ({}) }\n",
}

HARNESS = r"""
const cfg = JSON.parse(process.argv[2])
const sync = await import('./' + (cfg.fast ? 'sync_fast.mjs' : 'sync.mjs'))
const vitals = await import('./vitals.mjs')
const { singleFlight } = await import('./flight.mjs')
let shift = 0
const realNow = Date.now
Date.now = () => realNow() + shift
const g = globalThis
g.__calls = []
g.__prefs = { health_sync_workouts: 'true', health_vitals_enabled: 'true' }
g.__importOut = { imported: 1, need_heart_rate: [] }
g.__series = async () => ({ available: true, samples: [] })
g.fetch = async () => ({ ok: true, status: 200, json: async () => g.__importOut, text: async () => '' })
const hang = () => new Promise(() => {})
const tick = () => new Promise((r) => setTimeout(r, 30))
const out = {}

if (cfg.scenario === 'pull_hangs') {
  g.__workouts = hang
  out.result = await sync.resyncWorkouts().then(() => 'done')
  out.last = JSON.parse(g.__prefs.health_workout_import_last)
}

if (cfg.scenario === 'only_own') {
  g.__workouts = async () => ({ available: true, workouts: [], own_skipped: 72 })
  await sync.importWorkouts()
  out.last = JSON.parse(g.__prefs.health_workout_import_last)
}

if (cfg.scenario === 'workout_flight') {
  // A run whose read never answers.
  const gates = []
  g.__workouts = () => new Promise((r) => gates.push(r))
  const a = sync.syncWorkoutsBothWays()
  const b = sync.syncWorkoutsBothWays()
  out.live_shared = a === b
  shift = 4 * 60_000
  out.still_shared_at_4min = sync.syncWorkoutsBothWays() === a
  shift = 6 * 60_000
  const c = sync.syncWorkoutsBothWays()
  out.stale_replaced = c !== a
  await tick()
  out.reads = g.__calls.filter((x) => x === 'queryWorkouts').length
  // The abandoned run finishes late; it must not clear the fresh one.
  gates[0]({ available: true, workouts: [] })
  await a
  out.fresh_still_shared = sync.syncWorkoutsBothWays() === c
  gates[1]({ available: true, workouts: [] })
  await c
  out.next_is_new = sync.syncWorkoutsBothWays() !== c
}

if (cfg.scenario === 'vitals_flight') {
  g.__read = hang
  const a = vitals.syncVitals()
  out.live_shared = vitals.syncVitals() === a
  shift = 6 * 60_000
  out.stale_replaced = vitals.syncVitals() !== a
}

if (cfg.scenario === 'vitals_healthy') {
  // Every read answers, three minutes apart: twelve minutes in all, past
  // STALE_RUN_MS, and the run is alive throughout.
  const gates = []
  g.__read = () => new Promise((r) => gates.push(r))
  const a = vitals.syncVitals()
  out.shared = []
  for (let i = 0; i < 4; i++) {
    await tick()
    shift += 3 * 60_000
    gates.splice(0).forEach((r) => r({ available: true, timezone: 'UTC' }))
    await tick()
    out.shared.push(vitals.syncVitals() === a)
  }
}

if (cfg.scenario === 'workouts_healthy') {
  // The heart-rate series reads answer three minutes apart.
  const ws = [1, 2, 3, 4, 5, 6].map((i) => ({ uid: 'w' + i, start_time: '2026-10-01T10:00:00Z',
                                        end_time: '2026-10-01T11:00:00Z' }))
  g.__workouts = async () => ({ available: true, workouts: ws })
  g.__importOut = { imported: 6, need_heart_rate: ws.map((w) => w.uid) }
  const gates = []
  g.__series = () => new Promise((r) => gates.push(r))
  const a = sync.syncWorkoutsBothWays()
  out.shared = []
  for (let i = 0; i < 4; i++) {
    await tick()
    shift += 3 * 60_000
    gates.splice(0).forEach((r) => r({ available: true, samples: [] }))
    await tick()
    out.shared.push(sync.syncWorkoutsBothWays() === a)
  }
}

if (cfg.scenario === 'series_hangs') {
  g.__workouts = async () => ({ available: true, workouts: [{ uid: 'w1',
    start_time: '2026-10-01T10:00:00Z', end_time: '2026-10-01T11:00:00Z' }] })
  g.__importOut = { imported: 1, need_heart_rate: ['w1'] }
  g.__series = hang
  out.result = await sync.importWorkouts().then((r) => r)
  out.last = JSON.parse(g.__prefs.health_workout_import_last)
}

if (cfg.scenario === 'flight') {
  const f = singleFlight(1000)
  // A run that rejects clears the slot.
  const r1 = f.run(() => Promise.reject(new Error('boom')))
  await r1.catch(() => {})
  let started = 0
  const r2 = f.run(() => { started++; return hang() })
  out.after_reject_fresh = r2 !== r1 && started === 1
  // An abandoned run's touch doesn't keep the fresh run alive.
  let oldTouch
  const f2 = singleFlight(1000)
  const x = f2.run((t) => { oldTouch = t; return hang() })
  shift += 2000
  const y = f2.run(() => hang())
  out.replaced = x !== y
  shift += 2000
  oldTouch()
  out.old_touch_ignored = f2.run(() => hang()) !== y
}

console.log(JSON.stringify(out))
process.exit(0)
"""


def build(tmp):
    for name, body in STUBS.items():
        pathlib.Path(tmp, name).write_text(body)
    shutil.copy(SRC / "lib" / "singleFlight.ts", tmp)
    shutil.copy(SRC / "lib" / "healthForeground.ts", tmp)
    sync = (SRC / "lib" / "healthSync.ts").read_text()
    fast, n = re.subn(r"const QUERY_TIMEOUT_MS = [\d_]+", "const QUERY_TIMEOUT_MS = 20", sync)
    if n != 1:
        raise RuntimeError("QUERY_TIMEOUT_MS not found in healthSync.ts")
    vit = (SRC / "lib" / "healthVitals.ts").read_text()
    aliases = [f"--alias:@capacitor/preferences={os.path.join(tmp, 'prefs.ts')}",
               f"--alias:@capacitor/app={os.path.join(tmp, 'app.ts')}"]
    jobs = (("healthSync.ts", sync, "sync.mjs"), ("healthSync.ts", fast, "sync_fast.mjs"))
    for name, src, out in jobs:
        pathlib.Path(tmp, name).write_text(src)
        subprocess.run([str(ESBUILD), os.path.join(tmp, name), "--bundle", "--format=esm",
                        "--platform=node", f"--outfile={os.path.join(tmp, out)}", *aliases],
                       check=True, capture_output=True)
    # healthVitals imports healthSync; the real one (with its normal timeout) is in tmp now.
    pathlib.Path(tmp, "healthSync.ts").write_text(sync)
    pathlib.Path(tmp, "healthVitals.ts").write_text(vit)
    subprocess.run([str(ESBUILD), os.path.join(tmp, "healthVitals.ts"), "--bundle", "--format=esm",
                    "--platform=node", f"--outfile={os.path.join(tmp, 'vitals.mjs')}", *aliases],
                   check=True, capture_output=True)
    subprocess.run([str(ESBUILD), os.path.join(tmp, "singleFlight.ts"), "--format=esm",
                    "--platform=node", f"--outfile={os.path.join(tmp, 'flight.mjs')}"],
                   check=True, capture_output=True)
    pathlib.Path(tmp, "run.mjs").write_text(HARNESS)


def run(tmp, cfg):
    p = subprocess.run(["node", os.path.join(tmp, "run.mjs"), json.dumps(cfg)],
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    # The last line: the push logs its result to the console.
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_pull_now_times_out(tmp):
    out = run(tmp, {"scenario": "pull_hangs", "fast": True})
    check("Pull now ends when Apple Health never answers", out.get("result") == "done", out)
    check("and the Last pull line says so",
          out.get("last", {}).get("detail") == "Apple Health did not answer"
          and out["last"]["ok"] is False, out.get("last"))


def test_only_own_workouts_is_not_the_permission_message(tmp):
    out = run(tmp, {"scenario": "only_own"})
    detail = out["last"]["detail"]
    check("a month of only our own workouts says so", "72 written by this app" in detail, detail)
    check("and doesn't blame read permission", "allowed" not in detail, detail)


def test_workout_run_stale_after_no_progress(tmp):
    out = run(tmp, {"scenario": "workout_flight"})
    check("a live run is shared", out["live_shared"], out)
    check("still shared after four minutes", out["still_shared_at_4min"], out)
    check("a run with no progress for six minutes is replaced", out["stale_replaced"], out)
    check("and the fresh run reads Apple Health again", out["reads"] == 2, out)
    check("the abandoned run finishing late doesn't drop the fresh one", out["fresh_still_shared"], out)
    check("once the fresh run ends, the next call starts anew", out["next_is_new"], out)


def test_vitals_run_stale_after_no_progress(tmp):
    out = run(tmp, {"scenario": "vitals_flight"})
    check("a live vitals run is shared", out["live_shared"], out)
    check("a stuck vitals run is replaced", out["stale_replaced"], out)


def test_healthy_runs_stay_shared(tmp):
    out = run(tmp, {"scenario": "vitals_healthy"})
    check("a vitals run whose reads keep answering stays shared past STALE_RUN_MS",
          out["shared"] == [True] * 4, out)
    out = run(tmp, {"scenario": "workouts_healthy"})
    check("a workout run whose series reads keep answering stays shared past STALE_RUN_MS",
          out["shared"] == [True] * 4, out)


def test_series_hang_still_records(tmp):
    out = run(tmp, {"scenario": "series_hangs", "fast": True})
    check("a series read that never answers still lets the import finish",
          out.get("result") == {"imported": 1}, out)
    check("and record its line", out["last"]["ok"] and out["last"]["detail"].startswith("1 found"),
          out["last"])


def test_flight_slot(tmp):
    out = run(tmp, {"scenario": "flight"})
    check("a run that rejects clears the slot; the next call starts fresh", out["after_reject_fresh"], out)
    check("a stale run is replaced", out["replaced"], out)
    check("an abandoned run's touch doesn't keep the fresh run alive", out["old_touch_ignored"], out)


def test_touch_follows_every_read():
    sync = (SRC / "lib" / "healthSync.ts").read_text()
    reads = re.findall(r"HealthKit\.(queryWorkouts|queryHeartRateSeries)\(", sync)
    touched = re.findall(r"withTimeout\(HealthKit\.(queryWorkouts|queryHeartRateSeries)\(.*?NO_ANSWER\)"
                         r"(?:\.finally\(touch\)|\s*\n\s*touch\(\))", sync, flags=re.S)
    check("every HealthKit read in healthSync.ts is followed by touch",
          sorted(reads) == sorted(touched) and len(reads) == 2, (reads, touched))
    check("the run hands its touch to the import",
          "await importWorkouts(touch)" in _between(sync, "export function syncWorkoutsBothWays", "export function startWorkoutForegroundSync"))
    vit = (SRC / "lib" / "healthVitals.ts").read_text()
    check("readVitals touches when each read settles",
          ".finally(touch)" in _between(vit, "function readVitals(", "async function post"))
    calls = vit.count("await readVitals({")
    passed = len(re.findall(r"await readVitals\(\{.*?\}, touch\)", vit, flags=re.S))
    check("every readVitals call passes the run's touch", calls >= 2 and calls == passed, (calls, passed))
    check("no module-wide touch left", "flight.touch" not in sync + vit)


def test_static_js():
    sync = (SRC / "lib" / "healthSync.ts").read_text()
    check("queryWorkouts is wrapped in the timeout",
          "withTimeout(HealthKit.queryWorkouts(" in sync)
    check("so is the heart-rate series read", "withTimeout(HealthKit.queryHeartRateSeries(" in sync)
    check("Pull now goes through importWorkouts",
          "await importWorkouts()" in _between(sync, "export async function resyncWorkouts", "}"))
    check("no bare in-flight promise is left in healthSync.ts", "let running" not in sync)
    vit = (SRC / "lib" / "healthVitals.ts").read_text()
    check("no bare in-flight promise is left in healthVitals.ts", "let running" not in vit)


def _run():
    test_no_nested_query_or_blocking_in_query_workouts()
    test_no_semaphore_anywhere_in_the_plugin()
    test_own_writes_skipped_by_the_servers_rule()
    test_backend_fills_summary_from_series()
    test_static_js()
    test_touch_follows_every_read()
    if not ESBUILD.exists() or not shutil.which("node"):
        print("  FAIL needs frontend/node_modules (esbuild) and node")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp)
        for t in (test_pull_now_times_out, test_only_own_workouts_is_not_the_permission_message,
                  test_workout_run_stale_after_no_progress, test_vitals_run_stale_after_no_progress,
                  test_healthy_runs_stay_shared, test_series_hang_still_records, test_flight_slot):
            print(t.__name__)
            try:
                t(tmp)
            except Exception as e:  # a crash is a failure, not a skip
                failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
                print(f"  FAIL raised {e!r}")
    print(f"\n{'FAIL' if failures else 'ok'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
