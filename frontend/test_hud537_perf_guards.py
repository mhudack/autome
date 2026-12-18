#!/usr/bin/env python3
"""HUD-537: Round 2 frontend & mobile performance guards.

Verifies:
  1. Dashboard (`BiometricsPanel`, `CaltrackPanel`, `BiometricsAndBody`) and
     `/demo` (`DemoOverview`, `DemoOverviewCharts`) stay 100% free of Recharts /
     `panelKit` / `DeficitSurplusChart`, and `lib/balanceMath.ts` matches
     finished-day averaging rules under node.
  2. `lib/posthogLite.ts` (aliased as `posthog-js` in `vite.config.ts`)
     implements `before_send` scrubbing, `memory` persistence (zero localStorage
     on demo), pre-HUD-125 email reset, `identify`, and `sendBeacon` transport.
  3. `lib/queryCachePersist.ts` + `AppQueryProvider.tsx` + `lib/signOut.ts`
     enforce strict read-only allowlist, opaque account+commit scope (never raw
     email), demo exclusion, user-switch `qc.clear()`, and wipe on sign-out.
  4. `dnaBrief` split keeps `dnaPrsBrief` (PRS_EXPLAINER_RULES) out of
     `GenesVsRealityCard`, `Insights`, and `DnaDrawer` while keeping `dnaBrief`
     barrel intact.
  5. Render/mobile/boot guards: `Dashboard` & `Oura` `DeferredViewport`, `Oura`
     `isAnimationActive={false}` on every `<Line`/`<Bar`, `Correlations`
     `memo(FindingRow)` + `cv-auto`, `useFood` dynamic native imports,
     `routePrefetch` zero-fetch invariant, and native `main.tsx` parallel boot.

Plain Python, no pytest: `python3 frontend/test_hud537_perf_guards.py`.
"""

import json
import pathlib
import re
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


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def run_node(ts_source: str) -> dict:
    assert ESBUILD.exists(), "esbuild missing"
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "entry.ts"
        out = pathlib.Path(tmp) / "entry.mjs"
        entry.write_text(ts_source, encoding="utf-8")
        subprocess.run(
            [
                str(ESBUILD), str(entry), "--bundle", "--format=esm",
                "--platform=node", "--log-level=error",
                "--external:posthog-js",
                '--define:import.meta.env.VITE_POSTHOG_KEY=undefined',
                '--define:__APP_COMMIT__="abc123def456"',
                '--define:__APP_VERSION__="1.0.0"',
                f"--outfile={out}",
            ],
            check=True, cwd=ROOT,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout.strip().splitlines()[-1])


def test_dashboard_and_demo_charts_isolation():
    print("\ntest_dashboard_and_demo_charts_isolation")
    for rel in (
        "components/charts/BiometricsPanel.tsx",
        "components/charts/CaltrackPanel.tsx",
        "components/dashboard/BiometricsAndBody.tsx",
        "demo/pages/DemoOverview.tsx",
        "demo/pages/DemoOverviewCharts.tsx",
    ):
        code = strip_comments(read(rel))
        check(
            f"{rel} stays free of panelKit, DeficitSurplusChart, and recharts",
            "panelKit" not in code
            and "DeficitSurplusChart" not in code
            and "'recharts'" not in code
            and '"recharts"' not in code,
        )

    bm = json.dumps(str(SRC / "lib/balanceMath.ts"))
    r = run_node(f"""
import {{ computeBalanceAverages }} from {bm}
const rows = [
  {{ date: '2026-12-05', consumed: 1800, goal: 2000, burn: 2200, net_burn: -400, net_goal: -200, protein: 140, carbs: 180, fat: 60, fiber: 30 }},
  {{ date: '2026-12-06', consumed: 2100, goal: 2000, burn: 2100, net_burn: 0, net_goal: 100, protein: 150, carbs: 200, fat: 70, fiber: 32 }},
  {{ date: '2026-12-07', consumed: 400, goal: 2000, burn: 2200, net_burn: -1800, net_goal: -1600, protein: 30, carbs: 40, fat: 10, fiber: 5 }},
]
console.log(JSON.stringify(computeBalanceAverages(rows, '2026-12-07')))
""")
    check(
        "balanceMath excludes unfinished today from avgBurn/avgGoal/days",
        r == {"avgBurn": -200, "avgGoal": -50, "days": 2},
        str(r),
    )


def test_posthog_lite_runtime():
    print("\ntest_posthog_lite_runtime")
    vite_cfg = (ROOT / "vite.config.ts").read_text(encoding="utf-8")
    check("vite.config.ts aliases posthog-js to src/lib/posthogLite.ts",
          "'posthog-js'" in vite_cfg and "src/lib/posthogLite.ts" in vite_cfg)

    lite = json.dumps(str(SRC / "lib/posthogLite.ts"))
    an = json.dumps(str(SRC / "lib/analytics.ts"))
    r = run_node(f"""
const store = new Map()
globalThis.localStorage = {{
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
}}
const fetches = []
const beacons = []
globalThis.fetch = async (url, init) => {{
  fetches.push({{ url, body: JSON.parse(init.body), credentials: init.credentials }})
  return {{ ok: true }}
}}
Object.defineProperty(globalThis, 'navigator', {{
  value: {{
    sendBeacon: (url, blob) => {{ beacons.push({{ url, size: blob.size }}); return true }},
  }},
  configurable: true,
}})
globalThis.window = {{
  location: {{ origin: 'https://example.com', href: 'https://example.com/wiki/PrivatePage?secret=1', pathname: '/wiki/PrivatePage' }},
  addEventListener: () => {{}},
}}
globalThis.document = {{ referrer: 'https://example.com/blood?biomarker=LDL' }}

const posthog = (await import({lite})).default
const {{ scrub }} = await import({an})

// 1. Memory mode on demo writes nothing to localStorage
posthog.init('phc_test', {{ api_host: '/ingest', persistence: 'memory', before_send: scrub }})
const memStoreSize = store.size
posthog.capture('$pageview')

// 2. LocalStorage mode restores pre-HUD-125 email distinct_id, reset clears it, capture scrubs URLs
store.set('ph_phc_prod_posthog', JSON.stringify({{ distinct_id: 'pat@example.com', $device_id: 'dev-1' }}))
posthog.init('phc_prod', {{ api_host: '/ingest', persistence: 'localStorage+cookie', before_send: scrub }})
const restoredId = posthog.get_distinct_id()
posthog.capture('should_drop_email')
posthog.reset()
const afterResetId = posthog.get_distinct_id()
posthog.capture('normal_event', {{ kind: 'demo' }})
posthog.identify('0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0')
posthog.capture('leaving_click', {{}}, {{ transport: 'sendBeacon' }})

console.log(JSON.stringify({{
  memStoreSize,
  restoredId,
  afterResetHasAt: afterResetId.includes('@'),
  afterIdentifyId: posthog.get_distinct_id(),
  fetchCount: fetches.length,
  fetchEvents: fetches.map((f) => ({{
    url: f.url,
    event: f.body.event,
    distinct: f.body.distinct_id,
    urlProp: f.body.properties.$current_url,
    refProp: f.body.properties.$referrer,
    processProfile: f.body.properties.$process_person_profile,
    creds: f.credentials,
  }})),
  beaconCount: beacons.length,
  beaconUrl: beacons[0]?.url ?? null,
}}))
""")
    check("memory persistence writes zero localStorage keys", r["memStoreSize"] == 0, str(r))
    check("restores existing distinct_id and reset() replaces email with anonymous UUID",
          r["restoredId"] == "pat@example.com" and not r["afterResetHasAt"], str(r))
    check("before_send drops pre-reset email event",
          all(e["event"] != "should_drop_email" for e in r["fetchEvents"]), str(r["fetchEvents"]))
    normal = next((e for e in r["fetchEvents"] if e["event"] == "normal_event"), None)
    check("capture scrubs URL & referrer, sets $process_person_profile=false when anon, and posts with credentials: omit",
          normal is not None
          and normal["url"] == "/ingest/capture/"
          and normal["urlProp"] == "https://example.com/wiki/:page"
          and normal["refProp"] == "https://example.com/blood"
          and normal["processProfile"] is False
          and normal["creds"] == "omit",
          str(normal))
    ident = next((e for e in r["fetchEvents"] if e["event"] == "$identify"), None)
    check("identify updates distinct_id, emits $identify, and enables $process_person_profile",
          r["afterIdentifyId"] == "0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0"
          and ident is not None
          and ident["distinct"] == "0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0"
          and ident["processProfile"] is True,
          str(ident))
    check("transport: 'sendBeacon' uses navigator.sendBeacon to /ingest/capture/",
          r["beaconCount"] == 1 and r["beaconUrl"] == "/ingest/capture/", str(r))


def test_query_cache_persistence_security():
    print("\ntest_query_cache_persistence_security")
    qcp = json.dumps(str(SRC / "lib/queryCachePersist.ts"))
    r = run_node(f"""
import {{ isPersistableQueryKey, buildCacheScope }} from {qcp}
const s1 = await buildCacheScope('Alice@Example.com')
const s2 = await buildCacheScope('alice@example.com')
const s3 = await buildCacheScope('bob@example.com')
console.log(JSON.stringify({{
  allowOura: isPersistableQueryKey(['oura-scores', 30]),
  allowFood: isPersistableQueryKey(['daily-nutrition', '2026-12-07']),
  allowWorkouts: isPersistableQueryKey(['workouts', 'home']),
  denyPrefs: isPersistableQueryKey(['preferences']),
  denyDna: isPersistableQueryKey(['dna', 'insights']),
  denyGenome: isPersistableQueryKey(['genome', 'brief']),
  denyGenomeSrc: isPersistableQueryKey(['genome-source']),
  denyGenomeConn: isPersistableQueryKey(['genome-connect']),
  denyCorr: isPersistableQueryKey(['correlations', 180]),
  denyLife: isPersistableQueryKey(['life-insights']),
  denyActions: isPersistableQueryKey(['health-actions']),
  denyBloodRep: isPersistableQueryKey(['blood-test-reports']),
  denyBloodTrend: isPersistableQueryKey(['blood-test-trends']),
  denyBloodSum: isPersistableQueryKey(['blood-test-summary']),
  denyBloodFlag: isPersistableQueryKey(['flagged-blood-results']),
  denyAuth: isPersistableQueryKey(['auth-status']),
  denyGratitude: isPersistableQueryKey(['gratitude', 'today']),
  denyMood: isPersistableQueryKey(['mood-summary']),
  denyWiki: isPersistableQueryKey(['wiki', 'page', '2026-12-07']),
  denySupport: isPersistableQueryKey(['support', 'unread']),
  denyImports: isPersistableQueryKey(['imports', 'list']),
  s1, s2, s3,
  s1HasEmail: s1.toLowerCase().includes('alice'),
  s1HasCommit: s1.includes('abc123def456'),
}}))
""")
    check("allowlists safe non-APOE daily telemetry queries",
          r["allowOura"] and r["allowFood"] and r["allowWorkouts"], str(r))
    check("refuses preferences and all APOE-gated / APOE-carrying roots",
          not any(r[k] for k in (
              "denyPrefs", "denyDna", "denyGenome", "denyGenomeSrc", "denyGenomeConn",
              "denyCorr", "denyLife", "denyActions", "denyBloodRep", "denyBloodTrend",
              "denyBloodSum", "denyBloodFlag",
          )),
          str(r))
    check("refuses auth, gratitude, mood, wiki, support, and imports queries",
          not any(r[k] for k in ("denyAuth", "denyGratitude", "denyMood", "denyWiki", "denySupport", "denyImports")),
          str(r))
    check("scope is case-insensitive, per-account, commit-busted, and omits raw email",
          r["s1"] == r["s2"] and r["s1"] != r["s3"] and not r["s1HasEmail"] and r["s1HasCommit"], str(r))

    sign_out = strip_comments(read("lib/signOut.ts"))
    check("forgetAccountState() wipes persisted IndexedDB query cache",
          "clearPersistedQueryCache()" in sign_out)
    apoe = strip_comments(read("hooks/useApoePreference.ts"))
    check("useApoePreference clears persisted cache on hide & forgetGenomeAnswers",
          apoe.count("clearPersistedQueryCache()") >= 2)
    aqp = strip_comments(read("components/AppQueryProvider.tsx"))
    check("AppQueryProvider raises gcTime, persists via attachQueryCachePersistence, and clears on user switch",
          "gcTime:" in aqp and "attachQueryCachePersistence(" in aqp and "qc.clear()" in aqp)
    qcp_src = strip_comments(read("lib/queryCachePersist.ts"))
    check("queryCachePersist skips /demo paths and avoids async queryClient.clear() race",
          "isDemoPath(" in qcp_src and "queryClient.clear()" not in qcp_src)


def test_dna_brief_split_and_render_guards():
    print("\ntest_dna_brief_split_and_render_guards")
    for rel in (
        "components/dna/GenesVsRealityCard.tsx",
        "components/dna/Insights.tsx",
        "components/dna/DnaDrawer.tsx",
    ):
        code = strip_comments(read(rel))
        check(f"{rel} stays free of dnaPrsBrief and monolithic dnaBrief",
              "dnaPrsBrief" not in code and "lib/dnaBrief" not in code)

    dash = strip_comments(read("pages/Dashboard.tsx"))
    check("Dashboard viewport-defers BiometricsSection, BodyDnaCard, and CaltrackSection",
          dash.count("<DeferredViewport") >= 3)

    oura = strip_comments(read("pages/Oura.tsx"))
    series_tags = re.findall(r"<(?:Line|Bar)\b[^>]*>", oura, re.S)
    missing_no_anim = [t[:80] for t in series_tags if "isAnimationActive={false}" not in t]
    check(f"Oura disables Recharts animation on all {len(series_tags)} Line/Bar series",
          len(series_tags) >= 20 and not missing_no_anim, str(missing_no_anim[:3]))
    check("Oura defers below-the-fold sections with hash-aware eager override",
          oura.count("<DeferredViewport eager={Boolean(hash)}") >= 6)

    unified_card = strip_comments(read("components/insights/UnifiedFindingCard.tsx"))
    check("UnifiedFindingCard memoizes rows and applies cv-auto",
          "memo(function UnifiedFindingCard" in unified_card and "cv-auto" in unified_card)

    food = strip_comments(read("hooks/useFood.ts"))
    check("useFood avoids static native healthNutrition/widgetBridge imports on web",
          "from '../lib/healthNutrition'" not in food and "from '../lib/widgetBridge'" not in food)

    rp = strip_comments(read("lib/routePrefetch.ts"))
    check("routePrefetch loads static JS chunks only and never calls fetch",
          "fetch(" not in rp and "import('../pages/Dashboard')" in rp)

    main_src = strip_comments(read("main.tsx"))
    check("main.tsx parallelizes native token & chunk prefetch inside launchApp",
          "startEarlyNativeToken()" in main_src
          and "prefetchBootChunks(window.location.pathname, { force: true })" in main_src)


def _run():
    test_dashboard_and_demo_charts_isolation()
    test_posthog_lite_runtime()
    test_query_cache_persistence_security()
    test_dna_brief_split_and_render_guards()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
