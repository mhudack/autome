#!/usr/bin/env python3
"""HUD-525: frontend bundle-splitting, waterfall, query-hygiene & render perf guards.

Verifies:
  1. Non-chart routes/components import colors/labRange rather than Recharts-pulling
     panelKit.tsx / LabTrendChart.tsx (keeps 446 kB vendor-charts off /food, /blood,
     /workouts, /wiki, /supplements, and Dashboard critical path).
  2. AppRoutes / Layout / UploadContext stay free of heavy lib/glp1, lib/habits,
     and lib/dnaInsights imports and UploadContext stops idle 30s polling.
  3. Early boot chunk prefetching (`prefetchBoot.ts`) only imports static JS chunks
     and never fires authenticated API calls.
  4. `AuthedImage` uses IntersectionObserver + AbortController.
  5. `buildPrsClusterIndex` produces bit-identical results to unindexed
     `analyzePrsClusterContext` and eliminates O(N^2) cluster scans in GenomeMap.

Plain Python, no pytest: `python frontend/test_hud525_perf_guards.py`.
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
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def read(rel: str) -> str:
    return (SRC / rel).read_text()


def test_vendor_charts_isolation():
    print("\ntest_vendor_charts_isolation")
    no_panelkit = [
        "components/common/MacroBars.tsx",
        "components/common/CalorieMeter.tsx",
        "components/workouts/WorkoutsVisuals.tsx",
        "components/dashboard/WorkoutTrendBands.tsx",
        "components/wiki/AgentDiary.tsx",
        "components/wiki/PlaceVisits.tsx",
        "components/TidesModule.tsx",
        "pages/FoodGoals.tsx",
        "pages/Location.tsx",
        "pages/WikiGraph.tsx",
    ]
    for rel in no_panelkit:
        src = strip_comments(read(rel))
        check(f"{rel} stays free of panelKit/recharts",
              "panelKit" not in src and "'recharts'" not in src and '"recharts"' not in src)

    no_lab_trend = [
        "pages/BloodTests.tsx",
        "lib/labsBrief.ts",
        "components/labs/LabsVisuals.tsx",
        "components/labs/LabsDrawer.tsx",
        "components/supplements/SupplementImpactCard.tsx",
    ]
    for rel in no_lab_trend:
        src = strip_comments(read(rel))
        check(f"{rel} imports labRange instead of LabTrendChart",
              "LabTrendChart" not in src and "labRange" in src)

    embed = strip_comments(read("components/wiki/MetricEmbed.tsx"))
    wiki = strip_comments(read("pages/Wiki.tsx"))
    check("MetricEmbed.tsx stays free of recharts", "recharts" not in embed)
    check("Wiki.tsx lazy-loads MetricPanel",
          "lazy(" in wiki and "MetricPanel" in wiki and "import { MetricPanel" not in wiki)


def test_shell_and_polling_hygiene():
    print("\ntest_shell_and_polling_hygiene")
    layout = strip_comments(read("components/layout/Layout.tsx"))
    routes = strip_comments(read("AppRoutes.tsx"))
    upload = strip_comments(read("contexts/UploadContext.tsx"))
    check("Layout avoids heavy hooks/useGlp1 and hooks/useHabits",
          "hooks/useGlp1Enabled" in layout and "hooks/useHabitsEnabled" in layout
          and "'../../hooks/useGlp1'" not in layout and "'../../hooks/useHabits'" not in layout)
    check("Layout lazy-loads UniversalSearchResults",
          "lazy(" in layout and "UniversalSearchResults" in layout
          and "import { UniversalSearchResults }" not in layout)
    check("AppRoutes avoids heavy hooks/useHabits",
          "hooks/useHabitsEnabled" in routes and "'./hooks/useHabits'" not in routes)
    check("UploadContext imports queryKeys instead of lib/dnaInsights",
          "lib/queryKeys" in upload and "dnaInsights" not in upload)
    check("UploadContext stops idle polling when activeCount is 0",
          "return active > 0 ? 2_000 : false" in upload)
    daily = strip_comments(read("components/dashboard/DailyHealthSection.tsx"))
    check("DailyHealthSection shares 30d Oura scores query & avoids eager SetupChecklist",
          "useOuraScores(30)" in daily and "useSetupSteps(" not in daily)


def test_early_boot_security_and_authed_image():
    print("\ntest_early_boot_security_and_authed_image")
    prefetch = strip_comments(read("lib/prefetchBoot.ts"))
    check("prefetchBoot only loads static chunks and never calls fetch",
          "fetch(" not in prefetch and "import('../AppRoutes')" in prefetch)
    img = strip_comments(read("components/common/AuthedImage.tsx"))
    check("AuthedImage defers offscreen fetches with IntersectionObserver & AbortController",
          "IntersectionObserver" in img and "AbortController" in img and "controller.abort()" in img)
    vite_cfg = (ROOT / "vite.config.ts").read_text()
    check("vite.config preloads both geist-mono-latin and geist-latin fonts",
          "geist-mono-latin-wght-normal-" in vite_cfg and "geist-latin-wght-normal-" in vite_cfg)


def test_prs_cluster_index_equivalence_and_speed():
    print("\ntest_prs_cluster_index_equivalence_and_speed")
    if not ESBUILD.exists():
        check("esbuild available", False, "missing esbuild")
        return
    dna_brief = json.dumps(str(SRC / "lib" / "dnaBrief.ts"))
    script = f"import {{ analyzePrsClusterContext, buildPrsClusterIndex }} from {dna_brief}\n" + r"""
const traits = [
  'LDL cholesterol', 'Apolipoprotein B', 'Total cholesterol', 'HDL cholesterol',
  'Systolic blood pressure', 'Diastolic blood pressure', 'Hypertension',
  'Type 2 diabetes', 'HbA1c', 'Fasting glucose', 'Body mass index',
  'Coronary artery disease', 'Atrial fibrillation', 'Heart rate', 'QRS duration',
]
const groups = []
for (let i = 0; i < 300; i++) {
  const base = traits[i % traits.length]
  const id = `PGS${String(i + 1).padStart(6, '0')}`
  groups.push({
    key: `EFO_${i}`,
    scores: [{
      pgs_id: id,
      trait: `${base} ${i < traits.length ? '' : i}`.trim(),
      trait_efo: `EFO_${i}`,
      calibrated: true,
      percentile: (i * 17) % 100,
    }],
  })
}

const t0 = performance.now()
const slow = groups.map((g) => analyzePrsClusterContext(g.scores[0], g.scores, groups, g.key))
const slowMs = performance.now() - t0

const t1 = performance.now()
const idx = buildPrsClusterIndex(groups)
const fast = groups.map((g) => analyzePrsClusterContext(g.scores[0], g.scores, groups, g.key, idx))
const fastMs = performance.now() - t1

let mismatch = null
for (let i = 0; i < groups.length; i++) {
  if (JSON.stringify(slow[i]) !== JSON.stringify(fast[i])) {
    mismatch = { i, slow: slow[i], fast: fast[i] }
    break
  }
}
console.log(JSON.stringify({ mismatch, slowMs: Math.round(slowMs * 10) / 10, fastMs: Math.round(fastMs * 10) / 10 }))
"""
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "entry.ts"
        out = pathlib.Path(tmp) / "entry.cjs"
        entry.write_text(script)
        subprocess.run(
            [str(ESBUILD), str(entry), "--bundle", "--format=cjs", "--platform=node",
             "--log-level=error", f"--outfile={out}"],
            check=True, cwd=ROOT,
        )
        res = json.loads(subprocess.run(["node", str(out)], check=True, capture_output=True, text=True).stdout)
    check("indexed PRS cluster context matches unindexed output across 300 groups",
          res["mismatch"] is None, str(res["mismatch"]))
    check(f"indexed O(N) path is faster than O(N^2) ({res['fastMs']}ms vs {res['slowMs']}ms)",
          res["fastMs"] <= res["slowMs"], str(res))


def _run():
    test_vendor_charts_isolation()
    test_shell_and_polling_hygiene()
    test_early_boot_security_and_authed_image()
    test_prs_cluster_index_equivalence_and_speed()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
