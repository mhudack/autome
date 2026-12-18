#!/usr/bin/env python3
"""The web layer stays quiet when nobody is looking (HUD-406).

Location capture's background wakes relaunch the iOS app, which boots the
webview and this bundle. Each wake used to run the whole launch: features,
analytics, push, the widget session, the HealthKit syncs and a Dashboard
render. This compiles the real modules with esbuild next to stub Capacitor
plugins and runs them under node:

  * the foreground gate waits for the app to be active, and can't miss the
    event that says so;
  * the three Apple Health foreground syncs run as one batch, 30 minutes apart;
  * a device sync's status polls every 2 s for a run's first 5 minutes, then
    every 30 s until it ends, with a new window for each `started_at`;
  * the workout clock's arithmetic;
  * the push token is posted once per token and account, again after 7 days,
    and retried if the post failed.

Then source checks for what can't run outside a phone: the boot order in
main.tsx, React Query's focus wiring and default staleTime, the workout clock
and poll, and the deleted auto-sync loops.

`python frontend/test_hud406_battery.py`.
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


# A stub @capacitor/app. Tests drive it through globalThis.__app: `active` is
# what getState answers, `log` records the order of calls, `fire` delivers an
# appStateChange to every listener.
APP_STUB = """
const g = globalThis as any
g.__app = g.__app ?? { active: false, fail: false, log: [], listeners: [] }
export const App = {
  addListener: async (event: string, fn: any) => {
    g.__app.log.push('addListener:' + event)
    const entry = { event, fn }
    g.__app.listeners.push(entry)
    return { remove: async () => { g.__app.listeners = g.__app.listeners.filter((l: any) => l !== entry) } }
  },
  getState: async () => {
    g.__app.log.push('getState')
    if (g.__app.fail) throw new Error('no plugin')
    return { isActive: g.__app.active }
  },
}
export function fire(isActive: boolean) {
  for (const l of [...g.__app.listeners]) if (l.event === 'appStateChange') l.fn({ isActive })
}
"""

STUBS = {
    "config.ts": "export const IS_NATIVE = true\n",
    "app.ts": APP_STUB,
    "prefs.ts": """
const g = globalThis as any
g.__prefs = g.__prefs ?? {}
export const Preferences = {
  get: async ({ key }: any) => ({ value: g.__prefs[key] ?? null }),
  set: async ({ key, value }: any) => { g.__prefs[key] = value },
  remove: async ({ key }: any) => { delete g.__prefs[key] },
}
""",
    "pushStub.ts": """
const g = globalThis as any
g.__push = g.__push ?? { listeners: {} }
export const PushNotifications = {
  addListener: (event: string, fn: any) => { g.__push.listeners[event] = fn; return Promise.resolve({ remove: async () => {} }) },
  checkPermissions: async () => ({ receive: 'granted' }),
  requestPermissions: async () => ({ receive: 'granted' }),
  register: async () => {},
}
""",
    "mobileAuth.ts": """
export async function getToken() { return (globalThis as any).__bearer ?? null }
export function decodeToken(t: string) { return t.startsWith('nosub') ? { email: t } : { sub: t, email: t } }
""",
    "webPush.ts": """
export type WebPushResult = string
export async function disableWebPush() {}
export async function enableWebPush() { return 'granted' }
export async function refreshWebPush() {}
export function webPushPermission() { return 'default' }
""",
}

HARNESS = r"""
const cfg = JSON.parse(process.argv[2])
const out = {}
const tick = () => new Promise((r) => setTimeout(r, 5))

if (cfg.case === 'gate') {
  globalThis.__app = { active: cfg.active, fail: !!cfg.fail, log: [], listeners: [] }
  const { whenAppActive } = await import('./appActive.mjs')
  const { fire } = await import('./appStub.mjs')
  let resolved = false
  let second = false
  whenAppActive().then(() => { resolved = true })
  whenAppActive().then(() => { second = true })
  await tick()
  out.before = resolved
  out.order = globalThis.__app.log.slice()
  out.listenersWhileWaiting = globalThis.__app.listeners.length
  fire(false)
  await tick()
  out.afterInactive = resolved
  fire(true)
  await tick()
  out.afterActive = resolved
  out.secondResolved = second
  out.listenersLeft = globalThis.__app.listeners.length
  let again = false
  whenAppActive().then(() => { again = true })
  await tick()
  out.again = again
}

if (cfg.case === 'batch') {
  globalThis.__app = { active: true, fail: false, log: [], listeners: [] }
  const realNow = Date.now
  let now = 1_000_000_000_000
  Date.now = () => now
  const fg = await import('./healthForeground.mjs')
  const { fire } = await import('./appStub.mjs')
  const ran = []
  fg.markHealthSynced()
  fg.onHealthForeground('workouts', () => ran.push('workouts'))
  fg.onHealthForeground('nutrition', () => ran.push('nutrition'))
  fg.onHealthForeground('vitals', () => ran.push('vitals'))
  fg.onHealthForeground('vitals', () => ran.push('vitals'))  // registered twice: still once
  await tick()
  out.listeners = globalThis.__app.listeners.length
  now += 10 * 60_000; fire(true); out.at10 = ran.slice()
  now += 19 * 60_000; fire(true); out.at29 = ran.slice()
  now += 2 * 60_000; fire(true); out.at31 = ran.slice()
  now += 1 * 60_000; fire(true); out.at32 = ran.slice()
  now += 40 * 60_000; fire(false); out.inactive = ran.slice()
  Date.now = realNow
}

if (cfg.case === 'poll') {
  const { syncPollInterval, SYNC_POLL_FAST_FOR_MS: FAST } = await import('./syncPoll.mjs')
  const t0 = 1_000_000
  const runA = { running: true, started_at: '2026-10-26T08:00:00Z' }
  const runB = { running: true, started_at: '2026-10-26T09:00:00Z' }
  out.idle = syncPollInterval('oura', { running: false }, t0)
  out.missing = syncPollInterval('oura', undefined, t0)
  out.first = syncPollInterval('oura', runA, t0)
  out.other = syncPollInterval('oura', runA, t0 + 1000)
  out.before = syncPollInterval('oura', runA, t0 + FAST - 1)
  out.after = syncPollInterval('oura', runA, t0 + FAST)
  out.longAfter = syncPollInterval('oura', runA, t0 + 60 * FAST)
  out.withingsOwn = syncPollInterval('withings', runA, t0 + 60 * FAST)
  out.newRun = syncPollInterval('oura', runB, t0 + 61 * FAST)
  out.newRunLater = syncPollInterval('oura', runB, t0 + 61 * FAST + 1000)
  out.done = syncPollInterval('oura', { running: false, started_at: runB.started_at }, t0 + 62 * FAST)
  out.reopened = syncPollInterval('oura', runB, t0 + 63 * FAST)
}

if (cfg.case === 'clock') {
  const { elapsedSeconds } = await import('./workoutClock.mjs')
  const start = '2026-10-26T08:00:00Z'
  const end = '2026-10-26T09:15:30Z'
  const now = Date.parse('2026-10-26T08:42:07Z')
  out.planned = elapsedSeconds(null, null, true, now)
  out.plannedDone = elapsedSeconds(undefined, end, false, now)
  out.running = elapsedSeconds(start, null, true, now)
  out.runningIgnoresEnd = elapsedSeconds(start, end, true, now)
  out.completed = elapsedSeconds(start, end, false, now)
  out.completedNoEnd = elapsedSeconds(start, null, false, now)
  out.clockBehind = elapsedSeconds(start, null, true, Date.parse('2026-10-26T07:59:00Z'))
}

if (cfg.case === 'push') {
  globalThis.__prefs = {}
  globalThis.__bearer = 'a@example.com'
  const realNow = Date.now
  let now = 1_000_000_000_000
  Date.now = () => now
  const DAY = 86_400_000
  const posts = []
  let failNext = false
  globalThis.fetch = async (url, init) => {
    posts.push({ url, body: init && init.body })
    if (failNext) { failNext = false; return { ok: false, status: 500 } }
    return { ok: true, status: 200 }
  }
  const push = await import('./push.mjs')
  await push.refreshPushIfGranted()
  const listener = globalThis.__push.listeners['registration']
  const reg = async (t) => { listener(t); await push.registrationSettled() }
  const registers = () => posts.filter((p) => p.url === '/api/push/register').length
  failNext = true
  await reg({ value: 'tok1' })
  out.afterFailed = registers()
  await reg({ value: 'tok1' })
  out.afterRetry = registers()
  await reg({ value: 'tok1' })
  await reg({ value: 'tok1' })
  out.afterRepeats = registers()
  await reg({ value: 'tok2' })
  out.afterNewToken = registers()
  globalThis.__bearer = 'b@example.com'
  await reg({ value: 'tok2' })
  out.afterNewAccount = registers()
  now += 6 * DAY
  await reg({ value: 'tok2' })
  out.at6days = registers()
  now += 2 * DAY
  await reg({ value: 'tok2' })
  out.at8days = registers()
  await reg({ value: 'tok2' })
  out.after8days = registers()
  await push.unregisterPush()
  out.unregistered = posts.some((p) => p.url === '/api/push/unregister')
  out.registeredCleared = !('push_registered' in globalThis.__prefs)
  await reg({ value: 'tok2' })
  out.afterSignBackIn = registers()
  const last = posts.filter((p) => p.url === '/api/push/register').pop()
  out.lastBody = JSON.parse(last.body)
  out.storedRecord = globalThis.__prefs['push_registered'] ?? null
  globalThis.__bearer = 'nosub-c@example.com'
  reg({ value: 'tok3' }); await tick()
  reg({ value: 'tok3' }); await tick()
  out.noSubPosts = registers()
  out.noSubStored = 'push_registered' in globalThis.__prefs
  Date.now = realNow
}

console.log(JSON.stringify(out))
process.exit(0)
"""


def build(tmp):
    for name, body in STUBS.items():
        pathlib.Path(tmp, name).write_text(body)
    for name in ("appActive.ts", "healthForeground.ts", "syncPoll.ts", "push.ts", "workoutClock.ts"):
        shutil.copy(SRC / "lib" / name, tmp)
    aliases = [
        f"--alias:@capacitor/app={os.path.join(tmp, 'app.ts')}",
        f"--alias:@capacitor/preferences={os.path.join(tmp, 'prefs.ts')}",
        f"--alias:@capacitor/push-notifications={os.path.join(tmp, 'pushStub.ts')}",
    ]
    # One bundle per module. Each inlines its own copy of the app stub, which
    # keeps its listeners on globalThis, so the harness and every module
    # share one registry.
    jobs = [("app.ts", "appStub.mjs"), ("appActive.ts", "appActive.mjs"),
            ("healthForeground.ts", "healthForeground.mjs"), ("syncPoll.ts", "syncPoll.mjs"),
            ("push.ts", "push.mjs"), ("workoutClock.ts", "workoutClock.mjs")]
    for src, out in jobs:
        subprocess.run([str(ESBUILD), os.path.join(tmp, src), "--bundle", "--format=esm",
                        "--platform=node", f"--outfile={os.path.join(tmp, out)}", *aliases],
                       check=True, capture_output=True)
    pathlib.Path(tmp, "run.mjs").write_text(HARNESS)


def run(tmp, cfg):
    p = subprocess.run(["node", os.path.join(tmp, "run.mjs"), json.dumps(cfg)],
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_gate(tmp):
    r = run(tmp, {"case": "gate", "active": False})
    check("background boot: the gate holds", r["before"] is False, r)
    check("the listener goes on before the state is read",
          r["order"][:2] == ["addListener:appStateChange", "getState"], r["order"])
    check("going inactive doesn't open it", r["afterInactive"] is False, r)
    check("becoming active opens it", r["afterActive"] is True, r)
    check("two waiting calls share one listener", r["listenersWhileWaiting"] == 1
          and r["order"].count("addListener:appStateChange") == 1, r)
    check("both waiting calls resolve", r["secondResolved"] is True, r)
    check("its listener is removed once open", r["listenersLeft"] == 0, r)
    check("a later call resolves at once", r["again"] is True, r)
    r = run(tmp, {"case": "gate", "active": True})
    check("foreground boot: open at once", r["before"] is True, r)
    r = run(tmp, {"case": "gate", "active": False, "fail": True})
    check("a plugin that can't answer doesn't hold the launch forever", r["before"] is True, r)


def test_batch(tmp):
    r = run(tmp, {"case": "batch"})
    check("one listener for all three syncs", r["listeners"] == 1, r)
    check("10 min after launch: nothing runs", r["at10"] == [], r)
    check("29 min: still nothing", r["at29"] == [], r)
    check("31 min: all three run together, once each",
          sorted(r["at31"]) == ["nutrition", "vitals", "workouts"], r["at31"])
    check("a minute later: nothing more", len(r["at32"]) == 3, r)
    check("going inactive never runs it", len(r["inactive"]) == 3, r)


def test_poll(tmp):
    r = run(tmp, {"case": "poll"})
    check("not running: no polling", r["idle"] is False and r["missing"] is False, r)
    check("first five minutes: every 2 s",
          r["first"] == 2000 and r["other"] == 2000 and r["before"] == 2000, r)
    check("still running after five minutes: every 30 s, not stopped",
          r["after"] == 30000 and r["longAfter"] == 30000, r)
    check("each device has its own window", r["withingsOwn"] == 2000, r)
    check("a new started_at reopens the fast window",
          r["newRun"] == 2000 and r["newRunLater"] == 2000, r)
    check("stops when the status says it ended, and reopens after",
          r["done"] is False and r["reopened"] == 2000, r)


def test_clock(tmp):
    r = run(tmp, {"case": "clock"})
    check("planned (no start): 0", r["planned"] == 0 and r["plannedDone"] == 0, r)
    check("running: now - start", r["running"] == 42 * 60 + 7, r)
    check("running ignores an end time", r["runningIgnoresEnd"] == 42 * 60 + 7, r)
    check("completed: end - start", r["completed"] == 75 * 60 + 30, r)
    check("completed with no end: now - start", r["completedNoEnd"] == 42 * 60 + 7, r)
    check("never negative", r["clockBehind"] == 0, r)


def test_push(tmp):
    r = run(tmp, {"case": "push"})
    check("a failed post is retried", r["afterFailed"] == 1 and r["afterRetry"] == 2, r)
    check("the same token again: no post", r["afterRepeats"] == 2, r)
    check("a new token: posted", r["afterNewToken"] == 3, r)
    check("the same token for another account: posted", r["afterNewAccount"] == 4, r)
    check("the same token 6 days later: no post", r["at6days"] == 4, r)
    check("the same token 8 days later: posted again, then not", r["at8days"] == 5 and r["after8days"] == 5, r)
    check("sign-out unregisters and forgets the record",
          r["unregistered"] and r["registeredCleared"], r)
    check("after sign-out the token is posted again", r["afterSignBackIn"] == 6, r)
    check("the register body carries the token and platform",
          r["lastBody"] == {"token": "tok2", "platform": "ios"}, r["lastBody"])
    check("the stored record holds no email or raw token",
          r["storedRecord"] and "example.com" not in r["storedRecord"]
          and "tok2" not in r["storedRecord"], r["storedRecord"])
    check("no sub: no cache, every registration posts, nothing stored",
          r["noSubPosts"] == 8 and r["noSubStored"] is False, r)


def _strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def test_static():
    main = _strip_comments((SRC / "main.tsx").read_text())
    start = main[main.index("function startApp()"):main.index("function launchApp()")]
    launch = main[main.index("function launchApp()"):]
    check("startApp hands location its token, then waits for the foreground on native",
          "syncLocationSession()" in start and "whenAppActive().then(launchApp)" in start, start)
    check("startApp does nothing else before the gate",
          not any(x in start for x in ("beginLaunch", "initAnalytics", "enforceLocationFlag",
                                         "render(", "installNativeFetch")), start)
    check("beginLaunch and launchSucceeded run only after it",
          "beginLaunch()" in launch and "launchSucceeded()" in launch
          and main.count("beginLaunch()") == 1 and main.count("launchSucceeded()") == 1)
    qp = _strip_comments((SRC / "components" / "AppQueryProvider.tsx").read_text())
    check("React Query's focus is the app's foreground on native",
          "focusManager.setEventListener" in qp and "'appStateChange'" in qp
          and "h.remove()" in qp)
    check("default staleTime is STALE_DEFAULT_MS", "staleTime: STALE_DEFAULT_MS" in qp)
    fresh = (SRC / "lib" / "queryFreshness.ts").read_text()
    check("STALE_DEFAULT_MS is five minutes", "STALE_DEFAULT_MS = 5 * 60_000" in fresh)
    food = (SRC / "hooks" / "useFood.ts").read_text()
    for key in ("'food-log', date", "'weekly-nutrition', date", "'daily-nutrition', date", "'energy-balance', date",
                "'calorie-balance', days", "'caffeine', date", "'alcohol', date"):
        block = food[food.index(f"queryKey: [{key}]"):][:300]
        check(f"[{key}] stays fresh on return", "staleTime: FRESH_ON_RETURN_MS" in block)
    habits = (SRC / "hooks" / "useHabits.ts").read_text()
    for key in ("'allCompletions'", "['habits', includeArchived]", "['habitsSummary']"):
        check(f"habits {key} stay fresh on return",
              "staleTime: FRESH_ON_RETURN_MS" in habits[habits.index(key):][:200])
    check("useToday still refetches on focus",
          "refetchOnWindowFocus: true" in (SRC / "hooks" / "useToday.ts").read_text())

    auth = _strip_comments((SRC / "contexts" / "AuthContext.tsx").read_text())
    check("push, widget and HealthKit wait for the foreground in AuthContext",
          "whenAppActive().then(startForegroundWork)" in auth)
    fg_work = auth[auth.index("function startForegroundWork()"):auth.index("async function checkAuthStatus()")]
    check("the launch syncs start the foreground gap",
          "markHealthSynced()" in fg_work
          and fg_work.index("markHealthSynced()") < fg_work.index("syncWorkoutsBothWays()"), fg_work)

    for dev in ("Oura", "Withings"):
        src = _strip_comments((SRC / "hooks" / f"use{dev}.ts").read_text())
        auto = src[src.index(f"export function use{dev}AutoSync"):]
        auto = auto[:auto.index("\n}\n")]
        check(f"{dev} auto-sync has no hand-rolled poll loop",
              "setTimeout" not in auto and "checkComplete" not in auto, auto)
        check(f"{dev} status polls through syncPollInterval",
              f"syncPollInterval('{dev.lower()}', q.state.data)" in src)
        check(f"{dev} status never polls in the background",
              "refetchIntervalInBackground" not in src)

    logger = _strip_comments((SRC / "components" / "WorkoutLogger.tsx").read_text())
    view = logger[logger.index("function ActiveWorkoutView"):]
    view = view[:view.index("\nfunction ", 1) if "\nfunction " in view[1:] else len(view)]
    check("the logger view holds no per-second clock state",
          "setElapsedTime" not in logger and "setInterval" not in view, view[:200])
    check("the clock is its own component, on elapsedSeconds",
          "function Elapsed(" in logger and "<Elapsed " in view
          and "elapsedSeconds(start, end, running, now)" in logger)
    check("the live clock runs while the workout isn't completed",
          "running={!isCompleted}" in view)
    check("the live logger polls the active workout; editing doesn't",
          "useActiveWorkout({ poll: !isEditing })" in logger)
    wl = (SRC / "hooks" / "useWorkoutLog.ts").read_text()
    check("useActiveWorkout polls only when asked",
          "refetchInterval: poll ? 30_000 : false" in wl and "poll = false" in wl)

    for mod in ("healthSync.ts", "healthVitals.ts", "healthNutrition.ts"):
        src = _strip_comments((SRC / "lib" / mod).read_text())
        check(f"{mod} has no foreground listener of its own",
              "appStateChange" not in src and "FOREGROUND_GAP_MS" not in src
              and "onHealthForeground(" in src)
    fg = (SRC / "lib" / "healthForeground.ts").read_text()
    check("the foreground gap is 30 minutes", "FOREGROUND_GAP_MS = 30 * 60_000" in fg)


def _run():
    if not ESBUILD.exists():
        print(f"FAIL esbuild not found at {ESBUILD}")
        return 1
    tmp = tempfile.mkdtemp()
    try:
        build(tmp)
        for fn in (test_gate, test_batch, test_poll, test_clock, test_push):
            try:
                fn(tmp)
            except Exception as e:  # noqa: BLE001
                check(fn.__name__, False, repr(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        test_static()
    except Exception as e:  # noqa: BLE001
        check("test_static", False, repr(e))
    print(f"{len(failures)} failure(s)" if failures else "all passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
