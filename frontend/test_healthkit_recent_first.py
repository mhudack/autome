#!/usr/bin/env python3
"""Apple Health sync sends recent data before history (HUD-311).

iOS can suspend the app at any point in a sync. When `doSync` paged every
type's whole history before its recent window, and steps, active energy and
heart rate only after every other type, runs kept ending inside history: sleep
stopped at Oct 7 and the three totals were never sent at all. Workouts had the
same problem behind the push, so no ride came in from Apple Health for eight
weeks.

This compiles the real `src/lib/healthVitals.ts` with esbuild, next to stub
HealthKit and Preferences modules, and runs it under node: the order of the
reads, a run cut short partway through older history and then resumed, a
phone from before this change, and recent data landing while history hangs.
Then static checks on the workout sync order and the Settings copy.

`python frontend/test_healthkit_recent_first.py`.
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
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


STUBS = {
    "config.ts": "export const IS_NATIVE = true\n",
    "healthSync.ts": "export async function isWorkoutSyncEnabled() { return true }\n",
    "healthkit.ts": """
export type VitalsType = string
export type VitalsRead = any
export const HealthKit = {
  readVitals: (opts: any) => { (globalThis as any).__calls.push(opts); return (globalThis as any).__read(opts) },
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

# The fake HealthKit. `hang` names reads that never answer, standing in for
# iOS suspending the app mid-read.
HARNESS = r"""
const cfg = JSON.parse(process.argv[2])
const { syncVitals } = await import(cfg.fast ? './fast.mjs' : './bundle.mjs')
const realNow = Date.now
Date.now = () => realNow() + (cfg.shiftDays ?? 0) * 86400000
globalThis.__calls = []
globalThis.__posts = []
globalThis.__prefs = cfg.prefs
globalThis.fetch = async (url, init) => {
  globalThis.__posts.push(url)
  return { ok: !(cfg.failPost && url.endsWith(cfg.failPost)), status: 500 }
}
const AGG = ['steps', 'active_energy', 'heart_rate']
globalThis.__read = (o) => {
  const hangs = (cfg.hang || []).some((h) =>
    h.type === o.type && (h.kind === 'history' ? !o.window && o.chunkEndDaysAgo == null
      : h.kind === 'chunk' ? o.chunkEndDaysAgo >= h.from : false))
  if (hangs) return new Promise(() => {})
  const base = { available: true, timezone: 'Europe/London' }
  if (AGG.includes(o.type)) {
    if (o.chunkEndDaysAgo != null) {
      const empty = o.chunkEndDaysAgo >= (cfg.historyEndsAt ?? 450)
      return Promise.resolve({ ...base, from_day: '2020-01-01', to_day: '2020-06-01',
        from_ts: 1, to_ts: 2, days: empty ? [] : [{}], hours: empty ? [] : [{}] })
    }
    return Promise.resolve({ ...base, from_day: '2003-01-01', to_day: '2003-04-01',
      from_ts: 1, to_ts: 2, days: [{}], hours: [{}], anchor: 'A-' + o.type })
  }
  if (o.window) return Promise.resolve({ ...base, samples: [{}], segments: [{}] })
  return Promise.resolve({ ...base, samples: [{}], segments: [{}], more: false, anchor: 'A-' + o.type })
}
const result = await Promise.race([syncVitals(), new Promise((r) => setTimeout(() => r('cut short'), 200))])
console.log(JSON.stringify({ result, calls: globalThis.__calls, posts: globalThis.__posts, prefs: globalThis.__prefs }))
process.exit(0)  // a hung read's timeout timer would otherwise hold node open
"""


def build(tmp):
    for name, body in STUBS.items():
        pathlib.Path(tmp, name).write_text(body)
    shutil.copy(SRC / "lib" / "singleFlight.ts", tmp)
    shutil.copy(SRC / "lib" / "healthForeground.ts", tmp)
    real = (SRC / "lib" / "healthVitals.ts").read_text()
    # fast.mjs: the same module with a 20 ms read timeout, for the hung-read test.
    fast, n = re.subn(r"const READ_TIMEOUT_MS = [\d_]+", "const READ_TIMEOUT_MS = 20", real)
    if n != 1:
        raise RuntimeError("READ_TIMEOUT_MS not found in healthVitals.ts")
    for out, src in (("bundle.mjs", real), ("fast.mjs", fast)):
        pathlib.Path(tmp, "healthVitals.ts").write_text(src)
        subprocess.run(
            [str(ESBUILD), os.path.join(tmp, "healthVitals.ts"), "--bundle", "--format=esm",
             "--platform=node", f"--outfile={os.path.join(tmp, out)}",
             f"--alias:@capacitor/preferences={os.path.join(tmp, 'prefs.ts')}",
             f"--alias:@capacitor/app={os.path.join(tmp, 'app.ts')}"],
            check=True, capture_output=True)
    pathlib.Path(tmp, "run.mjs").write_text(HARNESS)


def run(tmp, cfg):
    p = subprocess.run(["node", os.path.join(tmp, "run.mjs"), json.dumps(cfg)],
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    return json.loads(p.stdout)


def kind(c):
    if c.get("window"):
        return "window"
    if c.get("chunkEndDaysAgo") is not None:
        return "chunk"
    if c["type"] in ("steps", "active_energy", "heart_rate"):
        return "recent"
    return "history"


def test_order(tmp):
    out = run(tmp, {"prefs": {"health_vitals_enabled": "true"}})
    kinds = [kind(c) for c in out["calls"]]
    last_recent = max(i for i, k in enumerate(kinds) if k in ("window", "recent"))
    first_old = min(i for i, k in enumerate(kinds) if k in ("history", "chunk"))
    check("every recent read comes before any history read", last_recent < first_old, kinds)
    check("all five window reads happen",
          sorted(c["type"] for c in out["calls"] if kind(c) == "window")
          == sorted(["resting_heart_rate", "hrv_sdnn", "vo2_max", "body_mass", "sleep"]))
    check("all three totals read recent days",
          sorted(c["type"] for c in out["calls"] if kind(c) == "recent")
          == ["active_energy", "heart_rate", "steps"])
    check("a first history read has no anchor",
          all(c.get("anchor") is None for c in out["calls"] if kind(c) == "history"))
    seeded = {t: "S-" + t for t in ("resting_heart_rate", "hrv_sdnn", "vo2_max", "body_mass", "sleep")}
    again = run(tmp, {"prefs": {"health_vitals_enabled": "true",
                                "health_vitals_anchors": json.dumps(seeded)}})
    check("history reads start from the saved anchor",
          {c["type"]: c.get("anchor") for c in again["calls"] if kind(c) == "history"} == seeded)
    check("window reads ignore the anchor",
          all(c.get("anchor") is None for c in again["calls"] if kind(c) == "window"))
    anchors = json.loads(out["prefs"]["health_vitals_anchors"])
    check("each total's older history is marked done",
          all(anchors.get(f"older:{t}") == "done" for t in ("steps", "active_energy", "heart_rate")),
          anchors)
    check("the run finishes and records success",
          isinstance(out["result"], dict) and out["result"]["ok"], out["result"])


def test_resume(tmp):
    # The steps chunks from 450 days back never answer: chunks 0 and 1 land.
    first = run(tmp, {"prefs": {"health_vitals_enabled": "true"},
                      "hang": [{"type": "steps", "kind": "chunk", "from": 450}],
                      "historyEndsAt": 2000})
    check("the cut-short run is cut short", first["result"] == "cut short", first["result"])
    anchors = json.loads(first["prefs"]["health_vitals_anchors"])
    check("progress through older steps is saved per chunk",
          re.fullmatch(r"2/0/\d+", anchors.get("older:steps", "")), anchors)
    check("the recent totals went up before the hang",
          any(p.endswith("daily-totals") for p in first["posts"])
          and any(p.endswith("heart-rate") for p in first["posts"]), first["posts"])

    second = run(tmp, {"prefs": first["prefs"], "historyEndsAt": 2000})
    steps_chunks = [c["chunkEndDaysAgo"] for c in second["calls"]
                    if c["type"] == "steps" and kind(c) == "chunk"]
    check("the next run resumes at the chunk it stopped on",
          steps_chunks[:1] == [450], steps_chunks)

    later = run(tmp, {"prefs": first["prefs"], "historyEndsAt": 2000, "shiftDays": 7})
    steps_chunks = [c["chunkEndDaysAgo"] for c in later["calls"]
                    if c["type"] == "steps" and kind(c) == "chunk"]
    check("a resume a week later lines up with the chunks already sent",
          steps_chunks[:1] == [457], steps_chunks)


def test_hung_read_times_out(tmp):
    out = run(tmp, {"fast": True, "prefs": {"health_vitals_enabled": "true"},
                    "hang": [{"type": "sleep", "kind": "history"}]})
    check("a read Apple Health never answers ends the run", isinstance(out["result"], dict),
          out["result"])
    check("and is reported as a sleep problem",
          isinstance(out["result"], dict) and "sleep: Apple Health did not answer"
          in out["result"]["detail"], out["result"])


def test_failed_type_skips_its_history(tmp):
    out = run(tmp, {"prefs": {"health_vitals_enabled": "true"}, "failPost": "/sleep"})
    check("a type whose recent upload failed skips its history this run",
          not any(c["type"] == "sleep" and kind(c) == "history" for c in out["calls"]))
    check("the other types still go up",
          any(p.endswith("/samples") for p in out["posts"])
          and any(p.endswith("daily-totals") for p in out["posts"]), out["posts"])
    check("the problem names sleep",
          out["result"]["detail"] == "sleep: upload failed (HTTP 500)", out["result"])


def test_cut_before_older_history(tmp):
    # A fresh connect cut short after the recent totals saved their anchors
    # but before any older chunk answered. The next run must still owe them.
    first = run(tmp, {"prefs": {"health_vitals_enabled": "true"},
                      "hang": [{"type": "steps", "kind": "chunk", "from": 0}]})
    anchors = json.loads(first["prefs"]["health_vitals_anchors"])
    check("a total with a fresh anchor is marked as owing its older history",
          anchors.get("steps") and re.fullmatch(r"0/0/\d+", anchors.get("older:steps", "")),
          anchors)
    second = run(tmp, {"prefs": first["prefs"], "shiftDays": 5})
    steps_chunks = [c["chunkEndDaysAgo"] for c in second["calls"]
                    if c["type"] == "steps" and kind(c) == "chunk"]
    check("the next run, five days later, backfills from where the recent days ended",
          steps_chunks[:1] == [95], steps_chunks)


def test_legacy_phone(tmp):
    # A phone that finished the old flow has aggregate anchors but no
    # `older:` markers. It must not upload thirty years of steps again.
    prefs = {"health_vitals_enabled": "true",
             "health_vitals_anchors": json.dumps(
                 {"steps": "S", "active_energy": "E", "heart_rate": "H"})}
    out = run(tmp, {"prefs": prefs})
    check("no older-history chunks for totals that already had an anchor",
          not any(kind(c) == "chunk" for c in out["calls"]),
          [c for c in out["calls"] if kind(c) == "chunk"])
    check("their recent read uses the saved anchor",
          {c["type"]: c.get("anchor") for c in out["calls"] if kind(c) == "recent"}
          == {"steps": "S", "active_energy": "E", "heart_rate": "H"})


def test_hanging_history(tmp):
    # Simulate a sleep history sync that never finishes.
    out = run(tmp, {"prefs": {"health_vitals_enabled": "true",
                              "health_vitals_anchors": json.dumps({"sleep": "old"})},
                    "hang": [{"type": "sleep", "kind": "history"}]})
    posts = out["posts"]
    check("last nights' sleep goes up while sleep history hangs",
          any(p.endswith("/sleep") for p in posts), posts)
    check("steps and active energy go up while sleep history hangs",
          sum(p.endswith("daily-totals") for p in posts) == 2, posts)
    check("heart rate goes up while sleep history hangs",
          any(p.endswith("heart-rate") for p in posts), posts)


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def test_static():
    sync = strip_comments((SRC / "lib" / "healthSync.ts").read_text())
    body = sync[sync.index("export function syncWorkoutsBothWays"):]
    body = body[:body.index("export function startWorkoutForegroundSync")]
    check("workouts are pulled from Apple Health before ours are pushed",
          0 <= body.find("importWorkouts(") < body.find("syncWorkouts()"), body)
    settings = (SRC / "pages" / "Settings.tsx").read_text()
    check("Settings no longer says the first read goes back 90 days",
          "first read goes back 90 days" not in settings)


def _run():
    if not ESBUILD.exists() or not shutil.which("node"):
        print("  FAIL needs frontend/node_modules (esbuild) and node")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp)
        test_order(tmp)
        test_resume(tmp)
        test_cut_before_older_history(tmp)
        test_hung_read_times_out(tmp)
        test_failed_type_skips_its_history(tmp)
        test_legacy_phone(tmp)
        test_hanging_history(tmp)
    test_static()
    print(f"\n{'FAIL' if failures else 'ok'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
