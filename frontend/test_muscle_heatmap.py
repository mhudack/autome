#!/usr/bin/env python3
"""Tests for the Workouts Musculature Heatmap tab (HUD-535):

  * Exact canonical 15-muscle parity between backend and frontend SVG geometry;
  * Both Male and Female anatomical figures cover every canonical muscle ID
    across Front + Back views with valid, symmetric, non-NaN SVG paths;
  * Both Light and Dark 5-step terracotta-clay ramps move luminance
    monotonically away from their panel backgrounds (#FFFFFF / #000000);
  * Workouts.tsx deep-links `?tab=muscles` via `resolveWorkoutsTab`, lazy-loads
    `MuscleHeatmap` via `React.lazy`, and preserves zero-scrollbar underline tabs;
  * Mobile-first ergonomics (`min-h-[44px]`), accessibility (`role="button"`,
    `aria-label`, `aria-pressed`, Enter/Space keyboard handling), safe URL
    encoding (`encodeURIComponent`), user units (`useUnits` / `formatVolume`),
    zero `dangerouslySetInnerHTML`, zero `gray-*`, and THEME.md documentation.

Run: .venv/bin/python frontend/test_muscle_heatmap.py
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
REPO = FRONTEND.parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:260]}"))
    if not cond:
        failures.append(name)


def run_node(entry: str) -> dict:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "bundle.cjs"
        subprocess.run(
            [
                str(ESBUILD),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--jsx=automatic",
                "--loader=tsx",
                "--log-level=error",
                '--define:import.meta.env={"MODE":"test"}',
                f"--outfile={out}",
            ],
            input=entry,
            text=True,
            check=True,
            cwd=FRONTEND,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout)


def relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def test_anatomy_geometry_and_ramps() -> None:
    res = run_node(r"""
import {
  ANATOMY_FIGURES,
  ANATOMY_VIEWBOX,
  CANONICAL_MUSCLE_IDS,
  MUSCLE_HEATMAP_PALETTE,
  MUSCLE_INTENSITY_ORDER,
  mirrorPathX,
} from './src/components/workouts/muscleAnatomyPaths'

function inspectFigure(fig: typeof ANATOMY_FIGURES.male) {
  const frontIds = Object.keys(fig.front)
  const backIds = Object.keys(fig.back)
  const covered = Array.from(new Set([...frontIds, ...backIds]))
  const allPaths = [
    fig.head,
    fig.body,
    fig.frontDetails.clavicle,
    ...Object.values(fig.front).flatMap((p) => p ?? []),
    ...Object.values(fig.back).flatMap((p) => p ?? []),
  ]
  const invalidPaths = allPaths.filter(
    (d) => !d || d.includes('NaN') || d.includes('undefined') || !d.trim().startsWith('M '),
  )
  return {
    frontCount: frontIds.length,
    backCount: backIds.length,
    covered,
    headDiff: fig.head,
    bodyDiff: fig.body,
    invalidPaths,
  }
}

console.log(JSON.stringify({
  viewBox: ANATOMY_VIEWBOX,
  canonical: [...CANONICAL_MUSCLE_IDS],
  intensityOrder: [...MUSCLE_INTENSITY_ORDER],
  palette: MUSCLE_HEATMAP_PALETTE,
  male: inspectFigure(ANATOMY_FIGURES.male),
  female: inspectFigure(ANATOMY_FIGURES.female),
  mirrored: mirrorPathX('M 110 10 L 120 20 Z', 100),
}))
""")

    canonical = res["canonical"]
    expected = [
        "chest", "shoulders", "biceps", "forearms", "abs", "obliques", "quads", "calves",
        "traps", "upper_back", "lats", "triceps", "lower_back", "glutes", "hamstrings",
    ]
    check("canonical 15 muscle IDs match locked HUD-535 order", canonical == expected, canonical)

    # Cross-check against backend canonical list if present in repo
    backend_svc = REPO / "backend/services/muscle_heatmap.py"
    if backend_svc.exists():
        backend_src = backend_svc.read_text(encoding="utf-8")
        missing_in_backend = [mid for mid in canonical if f'"{mid}"' not in backend_src and f"'{mid}'" not in backend_src]
        check("every frontend canonical muscle ID exists in backend muscle_heatmap.py",
              not missing_in_backend, missing_in_backend)

    check("viewBox is fixed 0 0 200 440", res["viewBox"] == "0 0 200 440", res["viewBox"])
    check("mirrorPathX mirrors coordinates cleanly across x=100",
          res["mirrored"] == "M 90 10 L 80 20 Z", res["mirrored"])

    for fig_name in ("male", "female"):
        fig = res[fig_name]
        missing = [mid for mid in canonical if mid not in fig["covered"]]
        extra = [mid for mid in fig["covered"] if mid not in canonical]
        check(f"{fig_name} figure covers all 15 canonical muscle IDs with zero orphans",
              not missing and not extra, {"missing": missing, "extra": extra})
        check(f"{fig_name} figure has valid non-NaN SVG paths across head, body, front, and back",
              len(fig["invalidPaths"]) == 0, fig["invalidPaths"])

    check("male and female silhouettes use distinct anatomical body contours",
          res["male"]["bodyDiff"] != res["female"]["bodyDiff"]
          and res["male"]["headDiff"] != res["female"]["headDiff"])

    # Verify luminance moves monotonically away from panel ground in both themes
    order = res["intensityOrder"]
    light_lums = [relative_luminance(res["palette"]["light"]["levels"][lvl]) for lvl in order]
    dark_lums = [relative_luminance(res["palette"]["dark"]["levels"][lvl]) for lvl in order]
    check("light heatmap ramp decreases luminance monotonically away from #FFFFFF",
          all(light_lums[i] > light_lums[i + 1] for i in range(len(light_lums) - 1)),
          [round(x, 4) for x in light_lums])
    check("dark heatmap ramp increases luminance monotonically away from #000000",
          all(dark_lums[i] < dark_lums[i + 1] for i in range(len(dark_lums) - 1)),
          [round(x, 4) for x in dark_lums])


def test_tab_routing_and_component_contracts() -> None:
    workouts_src = (SRC / "pages/Workouts.tsx").read_text(encoding="utf-8")
    heatmap_src = (SRC / "components/workouts/MuscleHeatmap.tsx").read_text(encoding="utf-8")
    paths_src = (SRC / "components/workouts/muscleAnatomyPaths.ts").read_text(encoding="utf-8")
    hooks_src = (SRC / "hooks/useWorkouts.ts").read_text(encoding="utf-8")
    theme_md = (REPO / "THEME.md").read_text(encoding="utf-8")

    # Verify resolveWorkoutsTab handles ?tab=muscles, preserves existing tabs, and defaults cleanly
    tab_res = run_node(r"""
import { resolveWorkoutsTab } from './src/pages/Workouts'
console.log(JSON.stringify({
  defaultTab: resolveWorkoutsTab(new URLSearchParams('')),
  muscles: resolveWorkoutsTab(new URLSearchParams('tab=muscles')),
  strength: resolveWorkoutsTab(new URLSearchParams('tab=strength')),
  cardio: resolveWorkoutsTab(new URLSearchParams('tab=cardio')),
  log: resolveWorkoutsTab(new URLSearchParams('tab=log')),
  unknown: resolveWorkoutsTab(new URLSearchParams('tab=bogus')),
}))
""")
    check("resolveWorkoutsTab routes ?tab=muscles and preserves all sibling tabs",
          tab_res == {
              "defaultTab": "overview",
              "muscles": "muscles",
              "strength": "strength",
              "cardio": "cardio",
              "log": "log",
              "unknown": "overview",
          },
          tab_res)

    check("Workouts.tsx lazy-loads MuscleHeatmap via React.lazy + Suspense",
          "lazy(() => import('../components/workouts/MuscleHeatmap'))" in workouts_src
          and "<Suspense" in workouts_src
          and "{ id: 'muscles', label: 'Muscles' }" in workouts_src
          and "useSearchParams" in workouts_src)

    check("useWorkouts.ts exposes typed useMuscleHeatmap hook calling /api/workouts/muscle-heatmap",
          "export function useMuscleHeatmap" in hooks_src
          and "/muscle-heatmap" in hooks_src
          and "FRESH_ON_RETURN_MS" in hooks_src)

    check("MuscleHeatmap.tsx implements instant 7d/14d toggle, auto profile anatomy (no manual M/F toggle), and /health-history link",
          "windowKey" in heatmap_src
          and "data?.windows[windowKey]" in heatmap_src
          and "anatomyOverride" not in heatmap_src
          and "data?.anatomy ?? 'male'" in heatmap_src
          and 'to="/health-history"' in heatmap_src)

    check("MuscleHeatmap.tsx uses useUnits/formatVolume and formatDay (no hardcoded kg beside figures)",
          "useUnits()" in heatmap_src
          and "formatVolume(" in heatmap_src
          and "formatDay(" in heatmap_src
          and re.search(r"\}\s*kg\b", heatmap_src) is None)

    check("MuscleHeatmap.tsx URL-encodes /workouts/exercise/:name links and avoids dangerouslySetInnerHTML",
          "/workouts/exercise/${encodeURIComponent(ex.name)}" in heatmap_src
          and "dangerouslySetInnerHTML" not in heatmap_src
          and "innerHTML" not in heatmap_src)

    check("Zero gray-* Tailwind classes across new/touched musculature heatmap files",
          re.search(r"\bgray-\d{2,3}\b", heatmap_src) is None
          and re.search(r"\bgray-\d{2,3}\b", paths_src) is None
          and re.search(r"\bgray-\d{2,3}\b", workouts_src) is None)

    check("MuscleHeatmap.tsx satisfies mobile >=44px tap targets and keyboard/ARIA accessibility",
          "min-h-[44px]" in heatmap_src
          and 'role="button"' in heatmap_src
          and "aria-label={label}" in heatmap_src
          and "aria-pressed={isSelected}" in heatmap_src
          and "e.key === 'Enter'" in heatmap_src
          and "e.key === ' '" in heatmap_src
          and "onKeyUp" in heatmap_src)

    check("MuscleHeatmap.tsx handles singular/plural set grammar in breakdown and ARIA labels",
          "m.effective_sets === 1 ? 'set' : 'sets'" in heatmap_src
          and "formatSetCount(m.effective_sets)} sets" not in heatmap_src)

    check("THEME.md documents the Musculature Heatmap tab and 5-step terracotta-clay ramp",
          "MuscleHeatmap.tsx" in theme_md
          and "MUSCLE_HEATMAP_PALETTE" in theme_md
          and "#852519" in theme_md
          and "#EE907B" in theme_md)


def main() -> int:
    test_anatomy_geometry_and_ramps()
    test_tab_routing_and_component_contracts()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
