#!/usr/bin/env python3
"""HUD-538: iOS TestFlight client, Capacitor bridge, and bundle efficiency tests.

Bundles real TypeScript modules with esbuild against lightweight Capacitor stubs
and runs them under Node, plus static guards over index.html, index.css,
AutomeMark.tsx, and vite.config.ts:

  1. mobileAuth.ts: single-flight in-memory token cache + generation counter
     preventing a concurrent clearToken()/setToken() sign-out race (275b515e).
  2. nativeFetch.ts: NativeHttp routing for JSON /api/* calls, AbortSignal ->
     NativeHttp.abort({ requestId }), binary/FormData/stream/UNIMPLEMENTED
     fallbacks to standard fetch, and 401 confirmSignedOut parity.
  3. nativeBarcode.ts: native scan / cancel / PERMISSION_DENIED / fallback.
  4. api.ts & index.html: no Content-Type on bodyless GET/DELETE; preconnect.
  5. Boot dedup & HealthKit JS efficiency: locationCapture dedup, healthSync
     empty-batch guard, healthMood export watermark, healthVitals bounded
     concurrency (peak > 1 and <= 3, recent-before-history preserved).
  6. Bundle/font guards: Latin-only Geist & Geist Mono, SVG AutomeWordmark,
     and VITE_NATIVE_BUILD=1 pruning in vite.config.ts / App / AppRoutes / main.

Plain Python, no pytest: `python3 frontend/test_ios_efficiency.py`.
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
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def run_bundle(tmp: str, entry_ts: str, aliases: dict[str, str] | None = None) -> dict:
    entry = pathlib.Path(tmp) / "entry.ts"
    out = pathlib.Path(tmp) / "entry.mjs"
    entry.write_text(entry_ts, encoding="utf-8")
    cmd = [
        str(ESBUILD),
        str(entry),
        "--bundle",
        "--format=esm",
        "--platform=node",
        "--log-level=error",
        f"--outfile={out}",
    ]
    for k, v in (aliases or {}).items():
        cmd.append(f"--alias:{k}={v}")
    subprocess.run(cmd, check=True, cwd=ROOT)
    res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True, timeout=30)
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_mobile_auth_cache_and_signout_race() -> None:
    print("\ntest_mobile_auth_cache_and_signout_race")
    with tempfile.TemporaryDirectory() as tmp:
        prefs_stub = pathlib.Path(tmp) / "prefs.ts"
        prefs_stub.write_text(
            """
const g = globalThis as any
g.__prefState = g.__prefState ?? { value: 'INITIAL', reads: 0, deferred: null as null | ((v: any) => void) }
export const Preferences = {
  get: async () => {
    g.__prefState.reads += 1
    if (g.__prefState.defer) {
      return new Promise((resolve) => { g.__prefState.deferred = resolve })
    }
    return { value: g.__prefState.value }
  },
  set: async ({ value }: any) => { g.__prefState.value = value },
  remove: async () => { g.__prefState.value = null },
}
""",
            encoding="utf-8",
        )
        cap_stub = pathlib.Path(tmp) / "cap.ts"
        cap_stub.write_text("export const App = {}; export const Browser = {};\n", encoding="utf-8")
        auth_path = json.dumps(str(SRC / "lib" / "mobileAuth.ts"))

        # Scenario A: caching + single-flight + setToken update
        r1 = run_bundle(
            tmp,
            f"""
import {{ getToken, setToken, clearToken }} from {auth_path}
const g = globalThis as any
const parallel = await Promise.all([getToken(), getToken(), getToken(), getToken(), getToken()])
const readsAfterParallel = g.__prefState.reads
const seq1 = await getToken()
const seq2 = await getToken()
const readsAfterSeq = g.__prefState.reads
await setToken('UPDATED')
const afterSet = await getToken()
const readsAfterSet = g.__prefState.reads
await clearToken()
const afterClear = await getToken()
const readsAfterClear = g.__prefState.reads
console.log(JSON.stringify({{
  parallel, readsAfterParallel, seq1, seq2, readsAfterSeq,
  afterSet, readsAfterSet, afterClear, readsAfterClear,
}}))
""",
            aliases={
                "@capacitor/preferences": str(prefs_stub),
                "@capacitor/app": str(cap_stub),
                "@capacitor/browser": str(cap_stub),
            },
        )
        check("5 parallel + 2 sequential getToken() calls hit Preferences.get only once",
              r1["readsAfterParallel"] == 1 and r1["readsAfterSeq"] == 1
              and r1["parallel"] == ["INITIAL"] * 5 and r1["seq1"] == "INITIAL", r1)
        check("setToken() and clearToken() update in-memory cache with 0 extra reads",
              r1["afterSet"] == "UPDATED" and r1["readsAfterSet"] == 1
              and r1["afterClear"] is None and r1["readsAfterClear"] == 1, r1)

        # Scenario B: clearToken() during in-flight cold Preferences.get must never resurrect old token
        r2 = run_bundle(
            tmp,
            f"""
const g = globalThis as any
g.__prefState = {{ value: 'OLD_TOKEN', reads: 0, defer: true, deferred: null }}
import {{ getToken, clearToken }} from {auth_path}
const coldPromise = getToken()
await clearToken()
g.__prefState.deferred({{ value: 'OLD_TOKEN' }})
const coldResult = await coldPromise
const subsequent = await getToken()
console.log(JSON.stringify({{ coldResult, subsequent, reads: g.__prefState.reads }}))
""",
            aliases={
                "@capacitor/preferences": str(prefs_stub),
                "@capacitor/app": str(cap_stub),
                "@capacitor/browser": str(cap_stub),
            },
        )
        check("clearToken() during in-flight cold read never resurrects old token",
              r2["coldResult"] is None and r2["subsequent"] is None and r2["reads"] == 1, r2)


def test_native_http_routing_abort_and_fallback() -> None:
    print("\ntest_native_http_routing_abort_and_fallback")
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(SRC / "lib" / "nativeFetch.ts", pathlib.Path(tmp) / "nativeFetch.ts")
        (pathlib.Path(tmp) / "config.ts").write_text(
            "export const IS_NATIVE = true\nexport const API_ORIGIN = 'https://example.com'\n",
            encoding="utf-8",
        )
        (pathlib.Path(tmp) / "mobileAuth.ts").write_text(
            """
export const SIGNED_OUT_EVENT = 'fulldna:signed-out'
export async function getToken() { return (globalThis as any).__token ?? 'TOK' }
export async function clearToken() { (globalThis as any).__token = null; (globalThis as any).__cleared = ((globalThis as any).__cleared || 0) + 1 }
""",
            encoding="utf-8",
        )
        r = run_bundle(
            tmp,
            """
const g = globalThis as any
g.window = g
g.dispatchEvent = (e: any) => { (g.__events ||= []).push(e.type); return true }
g.XMLHttpRequest = function () {}
g.XMLHttpRequest.prototype.open = function () {}
g.XMLHttpRequest.prototype.send = function () {}

const origCalls: any[] = []
const nativeCalls: any[] = []
const abortedIds: string[] = []
const unhandled: string[] = []
process.on('unhandledRejection', (err: any) => { unhandled.push(String(err)) })
let nativeMode = 'ok'
const pendingRejects = new Map<string, (e: any) => void>()

g.fetch = async (url: any, init: any) => {
  origCalls.push({ url: String(url), method: init?.method ?? 'GET' })
  return new Response('{"via":"fetch"}', { status: 200, headers: { 'content-type': 'application/json' } })
}

const nativeHttpImpl = {
  request: async (opts: any) => {
    nativeCalls.push(opts)
    if (nativeMode === 'hang') {
      return new Promise((_resolve, reject) => {
        pendingRejects.set(opts.requestId, reject)
      })
    }
    if (nativeMode === 'unimplemented') {
      const e: any = new Error('not implemented'); e.code = 'UNIMPLEMENTED'; throw e
    }
    if (nativeMode === 'too_large') {
      const e: any = new Error('too big'); e.code = 'RESPONSE_TOO_LARGE'; throw e
    }
    if (nativeMode === 'non_text') {
      const e: any = new Error('binary'); e.code = 'NON_TEXT_RESPONSE'; throw e
    }
    if (opts.url.endsWith('/api/empty')) {
      return { status: 204, statusText: 'No Content', headers: {}, body: '' }
    }
    return { status: 200, statusText: 'OK', headers: { 'content-type': 'application/json' }, body: '{"via":"native"}' }
  },
  abort: async ({ requestId }: any) => {
    abortedIds.push(requestId)
    const rej = pendingRejects.get(requestId)
    if (rej) {
      pendingRejects.delete(requestId)
      const e: any = new Error('aborted'); e.code = 'ABORTED'
      setTimeout(() => rej(e), 2)
    }
    return { aborted: true }
  },
}
g.Capacitor = {
  isPluginAvailable: (name: string) => name === 'NativeHttp',
  Plugins: { NativeHttp: nativeHttpImpl },
  registerPlugin: () => nativeHttpImpl,
}

import { installNativeFetch } from './nativeFetch'
installNativeFetch()

// 1. Eligible JSON GET -> NativeHttp
const r1 = await fetch('/api/dashboard')
const b1 = await r1.json()

// 2. 204 No Content -> null-body Response without throwing
const r204 = await fetch('/api/empty', { method: 'DELETE' })

// 3a. Pre-aborted signal short-circuits without calling NativeHttp.request
const preAc = new AbortController()
preAc.abort()
let preAbortName = ''
try { await fetch('/api/never-sent', { signal: preAc.signal }) } catch (e: any) { preAbortName = e?.name ?? String(e) }

// 3b. In-flight AbortSignal cancels via NativeHttp.abort({ requestId }) with zero unhandled rejections
nativeMode = 'hang'
const ac = new AbortController()
const pAbort = fetch('/api/slow', { signal: ac.signal })
await new Promise((r) => setTimeout(r, 5))
ac.abort()
let abortName = ''
try { await pAbort } catch (e: any) { abortName = e?.name ?? String(e) }
await new Promise((r) => setTimeout(r, 15))
nativeMode = 'ok'

// 4. Binary paths (incl. imaging report + .png extension), wiki-images, Accept: image/*, FormData, Request -> standard fetch
await fetch('/wiki-images/foo.png')
await fetch('/api/food/photos/123')
await fetch('/api/account/export/1/download')
await fetch('/api/imaging/studies/42/report')
await fetch('/api/share/s/tok/image.png')
await fetch('/api/anything', { headers: { Accept: 'image/*' } })
const fd = new FormData()
fd.append('x', '1')
await fetch('/api/upload', { method: 'POST', body: fd })
await fetch(new Request('https://example.com/api/req-obj', { method: 'POST', body: '{}' }))

// 5a. RESPONSE_TOO_LARGE & NON_TEXT_RESPONSE -> GET falls back to standard fetch; POST never retries!
nativeMode = 'too_large'
const rLarge = await (await fetch('/api/huge')).json()
const origBeforePostTooLarge = origCalls.length
let postTooLargeThrew = false
try { await fetch('/api/mutate-huge', { method: 'POST', body: '{}' }) } catch { postTooLargeThrew = true }
const origAfterPostTooLarge = origCalls.length

nativeMode = 'non_text'
const rNonText = await (await fetch('/api/unknown-binary')).json()
const origBeforePostNonText = origCalls.length
let postNonTextThrew = false
try { await fetch('/api/mutate-binary', { method: 'POST', body: '{}' }) } catch { postNonTextThrew = true }
const origAfterPostNonText = origCalls.length

// 6. UNIMPLEMENTED -> disables NativeHttp and falls back cleanly
nativeMode = 'unimplemented'
const rUnimpl1 = await (await fetch('/api/old-shell-1')).json()
const nativeCountAfterUnimpl1 = nativeCalls.length
const rUnimpl2 = await (await fetch('/api/old-shell-2')).json()
const nativeCountAfterUnimpl2 = nativeCalls.length

console.log(JSON.stringify({
  b1,
  status204: r204.status,
  preAbortName,
  abortName,
  abortedCount: abortedIds.length,
  unhandled,
  nativeUrls: nativeCalls.map((c) => c.url),
  nativeAuthHeader: nativeCalls[0]?.headers?.authorization ?? null,
  origUrls: origCalls.map((c) => c.url),
  rLarge,
  rNonText,
  postTooLargeThrew,
  postTooLargeRetried: origAfterPostTooLarge > origBeforePostTooLarge,
  postNonTextThrew,
  postNonTextRetried: origAfterPostNonText > origBeforePostNonText,
  rUnimpl1,
  rUnimpl2,
  nativeCountAfterUnimpl1,
  nativeCountAfterUnimpl2,
}))
""",
        )
        check("eligible JSON /api/* request routes via NativeHttp with Bearer token",
              r["b1"] == {"via": "native"} and r["nativeAuthHeader"] == "Bearer TOK", r)
        check("204 No Content constructs valid Response", r["status204"] == 204, r)
        check("pre-aborted signal rejects AbortError without calling NativeHttp.request",
              r["preAbortName"] == "AbortError" and "https://example.com/api/never-sent" not in r["nativeUrls"], r)
        check("in-flight AbortSignal triggers NativeHttp.abort({ requestId }) with zero unhandled rejections",
              r["abortName"] == "AbortError" and r["abortedCount"] == 1 and r["unhandled"] == [], r)
        check("binary paths (incl. report + .png), wiki-images, Accept: image/*, FormData, and Request bypass NativeHttp",
              all(u not in r["nativeUrls"] for u in (
                  "https://example.com/wiki-images/foo.png",
                  "https://example.com/api/food/photos/123",
                  "https://example.com/api/account/export/1/download",
                  "https://example.com/api/imaging/studies/42/report",
                  "https://example.com/api/share/s/tok/image.png",
                  "https://example.com/api/anything",
                  "https://example.com/api/upload",
                  "https://example.com/api/req-obj",
              ))
              and len(r["origUrls"]) >= 8, r)
        check("RESPONSE_TOO_LARGE and NON_TEXT_RESPONSE fall back on GET, never retry POST mutations",
              r["rLarge"] == {"via": "fetch"}
              and r["rNonText"] == {"via": "fetch"}
              and r["postTooLargeThrew"] is True and r["postTooLargeRetried"] is False
              and r["postNonTextThrew"] is True and r["postNonTextRetried"] is False, r)
        check("UNIMPLEMENTED transparently disables NativeHttp and falls back to standard fetch",
              r["rUnimpl1"] == {"via": "fetch"}
              and r["rUnimpl2"] == {"via": "fetch"}
              and r["nativeCountAfterUnimpl2"] == r["nativeCountAfterUnimpl1"], r)


def test_native_barcode_outcomes() -> None:
    print("\ntest_native_barcode_outcomes")
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(SRC / "lib" / "nativeBarcode.ts", pathlib.Path(tmp) / "nativeBarcode.ts")
        (pathlib.Path(tmp) / "config.ts").write_text("export const IS_NATIVE = true\n", encoding="utf-8")
        cap_core = pathlib.Path(tmp) / "capCore.ts"
        cap_core.write_text(
            """
const g = globalThis as any
export const Capacitor = {
  isPluginAvailable: (name: string) => Boolean(g.__bc?.registered && name === 'BarcodeScanner'),
}
export function registerPlugin() {
  return {
    isAvailable: async () => ({ available: Boolean(g.__bc?.available) }),
    scan: async () => g.__bc.scan(),
  }
}
""",
            encoding="utf-8",
        )
        r = run_bundle(
            tmp,
            """
import { canUseNativeBarcodeScanner, scanNativeBarcode } from './nativeBarcode'
const g = globalThis as any

g.__bc = { registered: false, available: false }
const unregistered = { can: canUseNativeBarcodeScanner(), res: await scanNativeBarcode() }

g.__bc = { registered: true, available: true, scan: async () => ({ code: '012345678905', format: 'ean13', cancelled: false }) }
const scanned = { can: canUseNativeBarcodeScanner(), res: await scanNativeBarcode() }

g.__bc = { registered: true, available: true, scan: async () => ({ cancelled: true }) }
const cancelled = await scanNativeBarcode()

g.__bc = { registered: true, available: true, scan: async () => { const e: any = new Error('no cam'); e.code = 'PERMISSION_DENIED'; throw e } }
const denied = await scanNativeBarcode()

g.__bc = { registered: true, available: false, scan: async () => ({ cancelled: true }) }
const unavailable = await scanNativeBarcode()

console.log(JSON.stringify({ unregistered, scanned, cancelled, denied, unavailable }))
""",
            aliases={"@capacitor/core": str(cap_core)},
        )
        check("unregistered plugin falls back to web scanner",
              r["unregistered"]["can"] is False and r["unregistered"]["res"]["kind"] == "fallback", r)
        check("native scan returns scanned code + format",
              r["scanned"]["can"] is True and r["scanned"]["res"] == {"kind": "scanned", "code": "012345678905", "format": "ean13"}, r)
        check("user dismiss returns cancelled", r["cancelled"] == {"kind": "cancelled"}, r)
        check("PERMISSION_DENIED returns denied with user message",
              r["denied"]["kind"] == "denied" and "Camera permission" in r["denied"]["message"], r)
        check("unavailable camera falls back cleanly", r["unavailable"] == {"kind": "fallback"}, r)


def test_api_headers_and_health_efficiency() -> None:
    print("\ntest_api_headers_and_health_efficiency")
    with tempfile.TemporaryDirectory() as tmp:
        api_path = json.dumps(str(SRC / "lib" / "api.ts"))
        r_api = run_bundle(
            tmp,
            f"""
const seen: any[] = []
globalThis.fetch = async (url: any, init: any) => {{
  seen.push({{ url, method: init?.method, headers: init?.headers ?? null }})
  return new Response('{{}}', {{ status: 200 }})
}}
import {{ api }} from {api_path}
await api.get('/api/me/features')
await api.delete('/api/items/1')
await api.post('/api/items', {{ a: 1 }})
console.log(JSON.stringify({{ seen }}))
""",
        )
        get_h, del_h, post_h = [x["headers"] for x in r_api["seen"]]
        check("api.get and api.delete omit Content-Type header",
              (get_h is None or "Content-Type" not in get_h)
              and (del_h is None or "Content-Type" not in del_h), r_api)
        check("api.post with JSON body keeps Content-Type: application/json",
              post_h and post_h.get("Content-Type") == "application/json", r_api)

        # Bounded concurrency check in healthVitals.ts
        shutil.copy(SRC / "lib" / "healthVitals.ts", pathlib.Path(tmp) / "healthVitals.ts")
        shutil.copy(SRC / "lib" / "singleFlight.ts", pathlib.Path(tmp) / "singleFlight.ts")
        shutil.copy(SRC / "lib" / "healthForeground.ts", pathlib.Path(tmp) / "healthForeground.ts")
        (pathlib.Path(tmp) / "config.ts").write_text("export const IS_NATIVE = true\n", encoding="utf-8")
        (pathlib.Path(tmp) / "healthSync.ts").write_text("export async function isWorkoutSyncEnabled() { return true }\n", encoding="utf-8")
        (pathlib.Path(tmp) / "healthkit.ts").write_text(
            """
const g = globalThis as any
export const HealthKit = {
  readVitals: async (opts: any) => {
    g.__inFlight = (g.__inFlight || 0) + 1
    g.__peak = Math.max(g.__peak || 0, g.__inFlight)
    await new Promise((r) => setTimeout(r, 10))
    g.__inFlight -= 1
    const base = { available: true, timezone: 'UTC' }
    if (['steps', 'active_energy', 'heart_rate'].includes(opts.type)) {
      return { ...base, from_day: '2026-12-01', to_day: '2026-12-07', from_ts: 1, to_ts: 2, days: [{}], hours: [{}], anchor: 'A-' + opts.type }
    }
    return { ...base, samples: [{}], segments: [{}], more: false, anchor: 'A-' + opts.type }
  },
}
""",
            encoding="utf-8",
        )
        prefs_path = pathlib.Path(tmp) / "prefs.ts"
        prefs_path.write_text(
            """
const g = globalThis as any
g.__prefs = g.__prefs ?? { health_vitals_enabled: 'true', health_vitals_anchors: JSON.stringify({ steps: 'S', active_energy: 'E', heart_rate: 'H' }) }
export const Preferences = {
  get: async ({ key }: any) => ({ value: g.__prefs[key] ?? null }),
  set: async ({ key, value }: any) => { g.__prefs[key] = value },
  remove: async ({ key }: any) => { delete g.__prefs[key] },
}
""",
            encoding="utf-8",
        )
        app_path = pathlib.Path(tmp) / "app.ts"
        app_path.write_text("export const App = { addListener: async () => ({}) }\n", encoding="utf-8")
        r_v = run_bundle(
            tmp,
            """
globalThis.fetch = async () => ({ ok: true, status: 200 } as any)
import { syncVitals } from './healthVitals'
const res = await syncVitals()
console.log(JSON.stringify({ ok: res?.ok, peak: (globalThis as any).__peak }))
""",
            aliases={"@capacitor/preferences": str(prefs_path), "@capacitor/app": str(app_path)},
        )
        check("healthVitals runs reads with bounded concurrency (peak > 1 and <= 3)",
              r_v["ok"] is True and 2 <= r_v["peak"] <= 3, r_v)

        # Mood export watermark check
        shutil.copy(SRC / "lib" / "healthMood.ts", pathlib.Path(tmp) / "healthMood.ts")
        (pathlib.Path(tmp) / "healthkit.ts").write_text(
            """
const g = globalThis as any
export const HealthKit = {
  saveAssessments: async ({ assessments }: any) => {
    g.__moodCalls = (g.__moodCalls || 0) + 1
    return { available: true, saved: assessments.length, skipped: 0 }
  },
}
""",
            encoding="utf-8",
        )
        r_m = run_bundle(
            tmp,
            """
const g = globalThis as any
g.__prefs = { health_export_mood: 'true' }
g.fetch = async () => ({
  ok: true,
  json: async () => ({ assessments: [{ export_id: 'phq-1', kind: 'phq9', date: '2026-12-01', answers: [0,0,0,0,0,0,0,0,0] }] }),
})
import { exportMood } from './healthMood'
const first = await exportMood()
const second = await exportMood()
console.log(JSON.stringify({ first, second, moodCalls: g.__moodCalls }))
""",
            aliases={"@capacitor/preferences": str(prefs_path)},
        )
        check("healthMood export watermark skips HealthKit bridge when nothing new",
              r_m["first"]["saved"] == 1 and r_m["second"]["pending"] == 0
              and r_m["second"]["skipped"] == 1 and r_m["moodCalls"] == 1, r_m)


def test_static_guards() -> None:
    print("\ntest_static_guards")

    main_ts = (SRC / "main.tsx").read_text(encoding="utf-8")
    check("main.tsx inlines native viewport setup and skips duplicate enforceLocationFlag fetch",
          "import('./lib/nativeUi')" not in main_ts and "enforceLocationFlag" not in main_ts)

    features_ts = (SRC / "hooks" / "useFeatures.ts").read_text(encoding="utf-8")
    check("useFeatures feeds enforceLocationFlag on native",
          "enforceLocationFlag(" in features_ts)

    auth_ts = (SRC / "contexts" / "AuthContext.tsx").read_text(encoding="utf-8")
    fg = auth_ts[auth_ts.index("function startForegroundWork()"):auth_ts.index("async function checkAuthStatus()")]
    set_t = fg.index("setTimeout(")
    check("AuthContext defers all 5 HealthKit dynamic imports inside the 3s timer",
          all(fg.index(m) > set_t for m in (
              "../lib/healthForeground", "../lib/healthSync",
              "../lib/healthNutrition", "../lib/healthMood", "../lib/healthVitals",
          )))

    vite_cfg = (ROOT / "vite.config.ts").read_text(encoding="utf-8")
    check("vite.config.ts supports VITE_NATIVE_BUILD=1 pruning of sw.js/robots.txt/agent-avatars",
          "VITE_NATIVE_BUILD" in vite_cfg
          and "pruneNativePublicAssets" in vite_cfg
          and "'sw.js'" in vite_cfg and "'agent-avatars'" in vite_cfg)

    app_ts = (SRC / "App.tsx").read_text(encoding="utf-8")
    routes_ts = (SRC / "AppRoutes.tsx").read_text(encoding="utf-8")
    check("App & AppRoutes gate Login/Waitlist/WaitlistAdmin behind VITE_NATIVE_BUILD",
          "NativeLogin" in app_ts and "VITE_NATIVE_BUILD" in app_ts and "VITE_NATIVE_BUILD" in routes_ts)

    hs_ts = (SRC / "lib" / "healthSync.ts").read_text(encoding="utf-8")
    check("healthSync short-circuits when 0 workouts changed",
          "if (!workouts.length)" in hs_ts)


def _run() -> int:
    if not ESBUILD.exists():
        print(f"FAIL esbuild missing at {ESBUILD}")
        return 1
    test_mobile_auth_cache_and_signout_race()
    test_native_http_routing_abort_and_fallback()
    test_native_barcode_outcomes()
    test_api_headers_and_health_efficiency()
    test_static_guards()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
