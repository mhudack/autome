#!/usr/bin/env python3
"""HUD-544: Loading layout-stability (CLS) guards & Playwright staggered-latency probe.

Default (`python3 frontend/test_layout_stability.py`, used by `./scripts/test.sh`):
  Runs fast static layout-stability guards over shared chrome, Dashboard, and
  Daily pages so height-reserved skeletons, left-anchored nav, min-height main,
  and atomic SetupChecklist/Backlinks/Mood loading invariants cannot regress.

Playwright mode (`python3 frontend/test_layout_stability.py --playwright`):
  Builds frontend into a temporary directory (leaving `frontend/dist` clean),
  runs a real Chromium PerformanceObserver({ type: 'layout-shift', buffered: true })
  audit with staggered API latencies (slow upper/summary/brief endpoints 330-430ms
  vs fast lower endpoints 45ms) on desktop (1280x800) and mobile (390x844), and
  fails if any route exceeds --threshold (default 0.02) or has horizontal overflow.
"""

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT.parent
SRC = ROOT / "src"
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


def test_static_layout_stability() -> None:
    print("\ntest_static_layout_stability")
    skel = strip_comments(read("components/common/ModuleSkeleton.tsx"))
    check("ModuleSkeleton exports ModuleSkeleton and SkeletonBlock",
          "export function ModuleSkeleton(" in skel and "export function SkeletonBlock(" in skel)

    layout = strip_comments(read("components/layout/Layout.tsx"))
    check("Layout keeps desktop utilities in a flex-1 justify-end container so ImportActivityTray causes 0px shift",
          "hidden md:flex flex-1 items-center justify-end" in layout)
    check("Layout reserves min-h-[100dvh] on <main> and min-h-[85dvh] on Suspense fallback so footer never jumps",
          'main className="flex-1 min-h-[100dvh]"' in layout and "min-h-[85dvh]" in layout)

    dash = strip_comments(read("pages/Dashboard.tsx"))
    check("Dashboard gates modules on setupReady & renders skeletons while SetupChecklist settles",
          "setupReady && loaded && layout.order.filter(id => !layout.hidden.includes(id))" in dash
          and "markSetupSettled" in dash
          and "<ModuleSkeleton" in dash)
    check("Dashboard FoodLogSection reserves card height while loading and loaded",
          dash.count("min-h-[196px] sm:min-h-[154px]") >= 2)
    check("Dashboard lazy Suspense wrappers use height-matched ModuleSkeleton fallbacks",
          'fallback={<ModuleSkeleton title="GLP-1"' in dash
          and 'fallback={<ModuleSkeleton title="Gratitude"' in dash)

    setup = strip_comments(read("components/dashboard/SetupChecklist.tsx"))
    check("SetupChecklist notifies onSettled via useLayoutEffect before paint and respects visible prop",
          "useLayoutEffect(" in setup and "onSettled?.()" in setup and "if (!visible ||" in setup)

    daily = strip_comments(read("components/dashboard/DailyHealthSection.tsx"))
    check("DailyHealthSection reserves Today MetricSlab height while device status/scores load",
          "connectionLoading" in daily and daily.count("min-h-[214px] lg:min-h-[172px]") >= 2)
    check("DailyHealthSection reserves min-h-[33px] for InsightsLine + ActionsLine footer row",
          "min-h-[33px]" in daily)

    wiki = strip_comments(read("pages/Wiki.tsx"))
    check("Wiki BacklinksPanel waits for conceptLoading alongside isLoading with ModuleSkeleton",
          "isLoading || conceptLoading" in wiki and 'title="Linked references"' in wiki)
    check("Wiki daily page reserves subtitle height for DayLocation/WeatherLine",
          'min-h-[22px]' in wiki)

    mood = strip_comments(read("pages/Mood.tsx"))
    check("Mood AssessmentScoreCards renders MetricSlab skeleton while loading (not null)",
          "if (isLoading) {\n    return (\n      <MetricSlab" in mood
          and "pagesLoading || summaryLoading" in mood)

    habits = strip_comments(read("pages/Habits.tsx"))
    check("Habits reserves 4-cell MetricSlab skeleton while summary loads",
          "['Done today', 'Avg streak', 'Streaks', 'This week']" in habits)

    insights = strip_comments(read("pages/Insights.tsx"))
    life = strip_comments(read("pages/LifeInsights.tsx"))
    gratitude = strip_comments(read("pages/Gratitude.tsx"))
    check("Insights, LifeInsights, and Gratitude use ModuleSkeleton fallbacks",
          "<ModuleSkeleton" in insights and "<ModuleSkeleton" in life and "<ModuleSkeleton" in gratitude)


PLAYWRIGHT_PROBE = r"""
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import http from 'node:http'
import os from 'node:os'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_PATH,
    '/home/example-org/Work/CleanFrame/node_modules/playwright',
    path.join(os.homedir(), '.local/share/mise/installs/playwright/latest/node_modules/playwright'),
    'playwright',
  ].filter(Boolean)
  for (const c of candidates) {
    try { return require(c) } catch {}
  }
  throw new Error('Playwright not found. Set PLAYWRIGHT_PATH.')
}

function loadSnapUiHelpers(repoDir) {
  const raw = fs.readFileSync(path.join(repoDir, 'scripts', 'snap-ui.mjs'), 'utf8')
  const mainIdx = raw.indexOf('async function main()')
  const body = raw
    .slice(0, mainIdx)
    .replace(/^#!.*\n/, '')
    .replace(/^import\s+.*$/gm, '')
    .replace(/const __dirname = .*\n/, '')
    .replace(/const REPO = .*\n/, '')
    .replace(/const require = .*\n/, '')
  const factory = vm.runInThisContext(
    `(function(fs, http, os, path, URL) { ${body}; return { startStaticServer, buildMockFixtures, attachMockRoutes }; })`,
  )
  return factory(fs, http, os, path, URL)
}

function delayForUrl(urlStr) {
  let pathname = ''
  try { pathname = new URL(urlStr).pathname } catch { pathname = urlStr }
  if (
    pathname.startsWith('/api/auth/') ||
    pathname === '/api/me/features' ||
    pathname === '/api/features' ||
    pathname.startsWith('/api/preferences')
  ) return 20

  const slowRules = [
    ['/api/imports', 340], ['/api/upload/status', 380], ['/api/onboarding', 400], ['/api/setup', 390],
    ['/api/insights/life/summary', 420], ['/api/genome/brief', 430], ['/api/genome/source', 350],
    ['/api/genome/apoe', 370], ['/api/genome/qc', 390], ['/api/genome/connect', 380],
    ['/api/actions', 360], ['/api/blood/summary', 360], ['/api/blood-tests/calm-brief', 410],
    ['/api/blood-tests/summary', 360], ['/api/blood-tests/latest', 390],
    ['/api/workouts/fitness-brief', 420], ['/api/workouts/log/active', 360],
    ['/api/food/summary', 390], ['/api/food/goals', 340], ['/api/food/energy-balance', 420],
    ['/api/food/caffeine', 360], ['/api/food/alcohol', 380],
    ['/api/oura/summary', 370], ['/api/oura/daily', 340], ['/api/oura/scores', 360],
    ['/api/oura/cardiovascular-age', 410], ['/api/oura/vo2-max', 390], ['/api/oura/zone2', 360], ['/api/oura/spo2', 430],
    ['/api/withings/summary', 370], ['/api/withings/latest', 350], ['/api/health/phenoage', 410],
    ['/api/apple-health/', 380], ['/api/supplements/list', 360], ['/api/supplements/context', 420],
    ['/api/habits/list', 350], ['/api/wiki/today', 380], ['/api/wiki/page/', 360],
    ['/api/wiki/concept-context/', 420], ['/api/wiki/resolve-batch', 390],
    ['/api/mood/', 360], ['/api/gratitude', 360],
  ]
  for (const [prefix, ms] of slowRules) {
    if (pathname.startsWith(prefix)) return ms
  }
  return 45
}

async function main() {
  const cfg = JSON.parse(process.argv[2])
  const { chromium } = loadPlaywright()
  const helpers = loadSnapUiHelpers(cfg.repo)
  const staticHandle = await helpers.startStaticServer(cfg.dist)
  const baseUrl = `http://127.0.0.1:${staticHandle.port}`
  const fx = helpers.buildMockFixtures()
  const browser = await chromium.launch({
    executablePath: fs.existsSync('/opt/google/chrome/chrome') ? '/opt/google/chrome/chrome' : undefined,
  })
  const viewports = [
    { name: 'desktop-1280', width: 1280, height: 800, isMobile: false, hasTouch: false },
    { name: 'mobile-390', width: 390, height: 844, isMobile: true, hasTouch: true },
  ]
  const rows = []
  try {
    for (const r of cfg.routes) {
      for (const vp of viewports) {
        const context = await browser.newContext({
          viewport: { width: vp.width, height: vp.height },
          isMobile: vp.isMobile,
          hasTouch: vp.hasTouch,
          colorScheme: 'light',
        })
        const page = await context.newPage()
        await page.addInitScript(() => {
          try { localStorage.setItem('theme', 'light') } catch {}
          window.__clsEntries = []
          window.__clsTotal = 0
          const obs = new PerformanceObserver((list) => {
            for (const entry of list.getEntries()) {
              if (entry.hadRecentInput) continue
              window.__clsTotal += entry.value
              const sources = (entry.sources || []).map((s) => {
                const el = s.node
                const tag = el && el.nodeName ? el.nodeName.toLowerCase() : 'unknown'
                const cls = el && typeof el.className === 'string' ? el.className.split(/\s+/).slice(0, 4).join('.') : ''
                const text = el && el.textContent ? el.textContent.trim().replace(/\s+/g, ' ').slice(0, 48) : ''
                return {
                  node: cls ? `${tag}.${cls}` : tag,
                  text,
                  dy: Math.round((s.currentRect?.y ?? 0) - (s.previousRect?.y ?? 0)),
                  dx: Math.round((s.currentRect?.x ?? 0) - (s.previousRect?.x ?? 0)),
                }
              })
              window.__clsEntries.push({
                t: Math.round(entry.startTime),
                value: Number(entry.value.toFixed(5)),
                sources,
              })
            }
          })
          obs.observe({ type: 'layout-shift', buffered: true })
        })
        await helpers.attachMockRoutes(page, fx)
        await page.route('**/api/**', async (route) => {
          const url = route.request().url()
          const ms = delayForUrl(url)
          if (ms > 0) await new Promise((res) => setTimeout(res, ms))
          if (url.includes('/api/me/features')) {
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ mike_only: false, order_genome: false }) })
          }
          if (url.includes('/api/blood-tests/trends')) {
            return route.fulfill({
              status: 200, contentType: 'application/json',
              body: JSON.stringify({
                biomarkers: [
                  { name: 'LDL Cholesterol', unit: 'mg/dL', latest: 148, ref_low: 0, ref_high: 100, status: 'high', history: [{ date: '2026-02-15', value: 126 }, { date: '2026-06-10', value: 148 }] },
                  { name: 'HbA1c', unit: '%', latest: 5.1, ref_low: 4.0, ref_high: 5.6, status: 'normal', history: [{ date: '2026-02-15', value: 5.2 }, { date: '2026-06-10', value: 5.1 }] },
                ],
              }),
            })
          }
          if (url.includes('/api/blood-tests/reports')) {
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([{ id: 1, test_date: '2026-06-10', lab_name: 'Quest Diagnostics', biomarker_count: 42 }]) })
          }
          if (url.includes('/api/mood/summary')) {
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ total_checkins: 24, latest_scores: { phq9: { score: 3, date: fx.today } }, streak_days: 6 }) })
          }
          if (url.includes('/api/mood/state-of-mind') || url.includes('/api/mood/history') || url.includes('/api/mood/checkins')) {
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], entries: [], checkins: [] }) })
          }
          return route.fallback()
        })
        await page.goto(`${baseUrl}${r}`, { waitUntil: 'networkidle' })
        await page.waitForTimeout(700)
        const res = await page.evaluate(() => {
          const entries = (window.__clsEntries || []).slice().sort((a, b) => b.value - a.value)
          return {
            cls: Number((window.__clsTotal || 0).toFixed(4)),
            shiftCount: entries.length,
            overflowPx: Math.max(0, Math.round(document.documentElement.scrollWidth - window.innerWidth)),
            topShifts: entries.slice(0, 3),
          }
        })
        rows.push({ route: r, viewport: vp.name, ...res })
        await context.close()
      }
    }
  } finally {
    await browser.close()
    staticHandle.server.close()
  }
  console.log(JSON.stringify(rows))
}

main().catch((err) => { console.error(err); process.exit(1) })
"""


def run_playwright_probe(routes: list[str], threshold: float) -> None:
    print(f"\ntest_playwright_staggered_cls (threshold <= {threshold:.3f})")
    with tempfile.TemporaryDirectory() as tmp:
        dist_dir = os.path.join(tmp, "dist")
        probe_path = os.path.join(tmp, "probe.mjs")
        pathlib.Path(probe_path).write_text(PLAYWRIGHT_PROBE, encoding="utf-8")
        subprocess.run(
            ["npx", "vite", "build", "--outDir", dist_dir, "--emptyOutDir"],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )
        cfg = json.dumps({"repo": str(REPO), "dist": dist_dir, "routes": routes})
        proc = subprocess.run(
            ["node", probe_path, cfg],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            check("playwright probe exited cleanly", False, proc.stderr[-1000:])
            return
        rows = json.loads(proc.stdout.strip().splitlines()[-1])
        for row in rows:
            top = ""
            if row["topShifts"]:
                ts = row["topShifts"][0]
                s = ts["sources"][0] if ts["sources"] else {}
                top = f"top={ts['value']:.4f} @{ts['t']}ms dy={s.get('dy', 0):+d} dx={s.get('dx', 0):+d} {s.get('node', '')}"
            ok = row["cls"] <= threshold and row["overflowPx"] == 0
            check(
                f"{row['route']:<12} {row['viewport']:<12} CLS={row['cls']:.4f} overflow={row['overflowPx']}px",
                ok,
                top,
            )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--playwright", action="store_true", help="Run live staggered-latency Playwright CLS probe")
    parser.add_argument(
        "--routes",
        default="/,/insights,/wiki,/habits,/mood,/workouts,/food,/oura,/blood,/dna,/supplements",
        help="Comma-separated routes for --playwright mode",
    )
    parser.add_argument("--threshold", type=float, default=0.02, help="Max allowed CLS per route/viewport")
    args = parser.parse_args()

    test_static_layout_stability()
    if args.playwright:
        routes = [r.strip() for r in args.routes.split(",") if r.strip()]
        run_playwright_probe(routes, args.threshold)

    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
