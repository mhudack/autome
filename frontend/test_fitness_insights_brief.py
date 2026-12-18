#!/usr/bin/env python3
"""Tests for HUD-540 / HUD-545: Fitness Brief (`FitnessBriefCard.tsx`) inside `/insights?tab=fitness`:

  * `resolveWorkoutsTab` preserves all 5 native `/workouts` tabs and falls back to `overview`
    for legacy `tab=insights` or unknown values; `buildWorkoutsInsightsRedirect` redirects
    legacy `/workouts?tab=insights` to literal `/insights?tab=fitness`;
  * `Insights.tsx` places `Fitness Brief` right after `Genome & Labs Brief`, lazy-loads
    `FitnessBriefCard` via `React.lazy` + `Suspense`, uses `min-h-[44px] sm:min-h-0` mobile
    tab targets, and links `role="tabpanel"` via `aria-labelledby="insights-tab-fitness"`;
  * `Workouts.tsx` renders 5 tabs (`Overview | Strength | Muscles | Cardio & Aging | Log`),
    removes `FitnessBriefCard`, and redirects legacy `?tab=insights` via `Navigate replace`;
  * `useWorkouts.ts` exposes `useFitnessInsightsBrief` (3s polling while generating) and
    `useGenerateFitnessInsightsBrief` (`X-Requested-With: fetch`) matching the locked API contract;
  * `FitnessBriefCard` renders structured editorial prose, inline clickable `#insight:<slug>`
    triggers opening `BriefInsightDialog` with fitness disclaimer, `Key Takeaways` grid,
    `safeHref`-validated quick-jump links (stripping unsafe schemes), 4-domain coverage footer
    with graceful missing-domain links, empty/generating/error states, and NO engine pill;
  * Zero `dangerouslySetInnerHTML` / `innerHTML`, zero `gray-*`, mobile `>=44px` tap targets,
    and `THEME.md` documentation.

Run: `python3 frontend/test_fitness_insights_brief.py`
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


def test_runtime_and_ssr() -> None:
    res = run_node(r"""
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { resolveWorkoutsTab } from './src/pages/Workouts'
import { buildWorkoutsInsightsRedirect, resolveBriefSection, resolveInsightsTab } from './src/lib/insightsNav'
import {
  FitnessBriefCardView,
  FITNESS_BRIEF_DISCLAIMER,
  buildCoverageItems,
  safeFitnessErrorCopy,
} from './src/components/workouts/FitnessBriefCard'
import type { FitnessInsightsBriefResponse } from './src/hooks/useWorkouts'

const tabRouting = {
  defaultTab: resolveWorkoutsTab(new URLSearchParams('')),
  legacyInsights: resolveWorkoutsTab(new URLSearchParams('tab=insights')),
  strength: resolveWorkoutsTab(new URLSearchParams('tab=strength')),
  muscles: resolveWorkoutsTab(new URLSearchParams('tab=muscles')),
  cardio: resolveWorkoutsTab(new URLSearchParams('tab=cardio')),
  log: resolveWorkoutsTab(new URLSearchParams('tab=log')),
  unknown: resolveWorkoutsTab(new URLSearchParams('tab=javascript:alert(1)')),
  insightsFitnessTab: resolveInsightsTab(new URLSearchParams('tab=fitness')),
  insightsFitnessSection: resolveBriefSection(new URLSearchParams('tab=fitness')),
  redirectLegacy: buildWorkoutsInsightsRedirect(new URLSearchParams('tab=insights')),
  redirectWithExtra: buildWorkoutsInsightsRedirect(new URLSearchParams('tab=insights&next=//evil.example')),
  redirectOverview: buildWorkoutsInsightsRedirect(new URLSearchParams('')),
  redirectStrength: buildWorkoutsInsightsRedirect(new URLSearchParams('tab=strength')),
}

const fullCoverage = {
  workouts_90d: 34,
  strength_sessions_90d: 22,
  muscles_worked_14d: 12,
  body_comp_points_90d: 19,
  dexa_scans: 1,
  nutrition_days_30d: 26,
  cardio_weeks_12w: 11,
  recovery_days_14d: 14,
  has_any_data: true,
}

const partialCoverage = {
  workouts_90d: 10,
  strength_sessions_90d: 8,
  muscles_worked_14d: 9,
  body_comp_points_90d: 0,
  dexa_scans: 0,
  nutrition_days_30d: 0,
  cardio_weeks_12w: 0,
  recovery_days_14d: 0,
  has_any_data: true,
}

const populatedResp: FitnessInsightsBriefResponse = {
  status: 'ready',
  stale: true,
  agy_available: true,
  can_generate: true,
  error: null,
  coverage: fullCoverage,
  brief: {
    id: 1,
    engine: 'agy',
    model: 'synthetic-model',
    title: 'Your Fitness Brief',
    generated_at: '2026-12-06T12:00:00Z',
    status: 'ready',
    coverage: partialCoverage,
    summary_md: [
      '### Where You Stand',
      'Strength volume is steady across three sessions per week while **[posterior-chain volume](#insight:posterior-chain-gap)** lags pressing work.',
      '',
      '### What\'s Working',
      '- Compound pushing lifts gained 5% over 90 days.',
      '- Zone 2 aerobic base averaged 145 min/week.',
      '',
      '### Gaps & Friction',
      'Body composition and nutrition logs are sparse over the last 30 days, limiting calorie and protein synthesis.',
      '',
      '### Ideas for the Next 2–4 Weeks',
      '1. Add two weekly hip-hinge exercises totaling 8–10 hard sets.',
      '2. Log 10 days of protein intake to verify at least 1.6 g/kg.',
    ].join('\n'),
    highlights: [
      {
        category: 'Strength',
        headline: 'Upper-body push up 5% in 90 days',
        detail: 'Consistent weekly bench and overhead work drove steady e1RM gains.',
      },
      {
        category: 'Muscle Balance',
        headline: 'Posterior chain under-dosed',
        detail: 'Hamstrings and glutes logged 4 hard sets/wk versus an 8–12 set target.',
      },
    ],
    explanations: [
      {
        id: 'posterior-chain-gap',
        category: 'Muscle Balance',
        title: 'Posterior chain lags pressing volume',
        summary: 'Your hinge and hamstring sets averaged half your chest and shoulder volume over the past 28 days.',
        paragraphs: [
          'Balancing horizontal pulls and hip hinges protects lower-back resilience and supports deadlift progression.',
        ],
        metrics: [
          { label: 'Posterior chain (28d)', value: '4 sets/wk', note: 'Target 8–12 sets/wk' },
          { label: 'Push volume (28d)', value: '12 sets/wk', note: 'Within 8–14 target' },
        ],
        what_to_do: 'Slot 3 sets of Romanian deadlifts and 3 sets of hamstring curls into your next two lower sessions.',
        link: { label: 'Open Muscle Heatmap', url: '/workouts?tab=muscles' },
      },
      {
        id: 'unlinked-protein',
        category: 'Nutrition',
        title: 'Protein target for lean mass',
        summary: 'Consistent daily protein supports strength adaptation.',
        paragraphs: ['Aim for 1.6–2.0 g/kg per day when training 3–4 times per week.'],
        link: { label: 'Open Food Log', url: '/food' },
      },
    ],
    citations: [
      { label: 'Strength trends', url: '/workouts?tab=strength', kind: 'strength' },
      { label: 'Muscle balance', url: '/workouts?tab=muscles', kind: 'muscles' },
      { label: 'Body composition', url: '/scales', kind: 'body' },
      { label: 'Nutrition log', url: '/food', kind: 'nutrition' },
      { label: 'Evil JS', url: 'javascript:alert(1)', kind: 'bad' },
      { label: 'Evil ProtoRel', url: '//evil.example/x', kind: 'bad' },
      { label: 'Evil Data', url: 'data:text/html,<svg/onload=alert(1)>', kind: 'bad' },
    ],
  },
}

const populatedHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(FitnessBriefCardView, { data: populatedResp }),
  ),
)

const dialogOpenHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(FitnessBriefCardView, {
      data: populatedResp,
      initialActiveExplanationId: 'posterior-chain-gap',
    }),
  ),
)

const emptyReadyHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(FitnessBriefCardView, {
      data: {
        brief: null,
        status: 'none',
        error: null,
        stale: false,
        agy_available: true,
        can_generate: true,
        coverage: fullCoverage,
      },
    }),
  ),
)

const emptyNoDataHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(FitnessBriefCardView, {
      data: {
        brief: null,
        status: 'none',
        error: null,
        stale: false,
        agy_available: true,
        can_generate: true,
        coverage: {
          workouts_90d: 0,
          strength_sessions_90d: 0,
          muscles_worked_14d: 0,
          body_comp_points_90d: 0,
          dexa_scans: 0,
          nutrition_days_30d: 0,
          cardio_weeks_12w: 0,
          recovery_days_14d: 0,
          has_any_data: false,
        },
      },
    }),
  ),
)

const generatingHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(FitnessBriefCardView, {
      data: {
        brief: null,
        status: 'generating',
        error: null,
        stale: false,
        agy_available: true,
        can_generate: true,
        coverage: fullCoverage,
      },
    }),
  ),
)

const errorHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(FitnessBriefCardView, {
      data: {
        brief: null,
        status: 'error',
        error: 'Traceback: sensitive internal secret 12345',
        stale: false,
        agy_available: true,
        can_generate: true,
        coverage: fullCoverage,
      },
    }),
  ),
)

process.stdout.write(JSON.stringify({
  tabRouting,
  populatedHtml,
  dialogOpenHtml,
  emptyReadyHtml,
  emptyNoDataHtml,
  generatingHtml,
  errorHtml,
  coverageFull: buildCoverageItems(fullCoverage),
  coveragePartial: buildCoverageItems(partialCoverage),
  errNoData: safeFitnessErrorCopy('no_data'),
  errNoEngine: safeFitnessErrorCopy('no_engine_configured'),
  errUnknown: safeFitnessErrorCopy('raw_secret_traceback'),
  disclaimer: FITNESS_BRIEF_DISCLAIMER,
}))
""")

    check(
        "resolveWorkoutsTab preserves all 5 native tabs, rejects legacy/malicious values, and buildWorkoutsInsightsRedirect routes ?tab=insights -> /insights?tab=fitness",
        res["tabRouting"] == {
            "defaultTab": "overview",
            "legacyInsights": "overview",
            "strength": "strength",
            "muscles": "muscles",
            "cardio": "cardio",
            "log": "log",
            "unknown": "overview",
            "insightsFitnessTab": "narrative",
            "insightsFitnessSection": "training",
            "redirectLegacy": "/insights?tab=fitness",
            "redirectWithExtra": "/insights?tab=fitness",
            "redirectOverview": None,
            "redirectStrength": None,
        },
        res["tabRouting"],
    )

    pop = res["populatedHtml"]
    check(
        "populated FitnessBriefCard renders Fitness Brief eyebrow, Update available pill, editorial headings, and no engine/model badge",
        "Fitness Brief" in pop
        and "Your Fitness Brief" in pop
        and "Update available" in pop
        and "Where You Stand" in pop
        and "What&#x27;s Working" in pop
        and "Gaps &amp; Friction" in pop
        and "Ideas for the Next 2–4 Weeks" in pop
        and "synthetic-model" not in pop
        and ">agy<" not in pop.lower(),
        pop[:400],
    )
    check(
        "populated brief renders inline #insight:<slug> dialog trigger, unlinked Explain fallback, and Key Takeaways grid",
        'data-insight-id="posterior-chain-gap"' in pop
        and 'aria-haspopup="dialog"' in pop
        and 'data-insight-id="unlinked-protein"' in pop
        and "Key Takeaways" in pop
        and "Upper-body push up 5% in 90 days" in pop,
        pop[:400],
    )
    check(
        "populated brief renders safe internal quick-jump links and strips javascript:, //, and data: URLs",
        'href="/workouts?tab=strength"' in pop
        and 'href="/workouts?tab=muscles"' in pop
        and 'href="/scales"' in pop
        and 'href="/food"' in pop
        and "Evil JS" not in pop
        and "Evil ProtoRel" not in pop
        and "Evil Data" not in pop
        and "javascript:" not in pop
        and "data:text/html" not in pop,
        pop,
    )
    check(
        "populated brief coverage strip gracefully flags missing domains with quiet internal links",
        "Data synthesized" in pop
        and "10 sessions (90d) · 9 muscles (14d)" in pop
        and "No recent readings" in pop
        and "Add scale" in pop
        and "No recent food logs" in pop
        and "Log food" in pop,
        pop,
    )

    dlg = res["dialogOpenHtml"]
    check(
        "opening an inline insight renders native BriefInsightDialog with fitness disclaimer (not genetics copy)",
        "<dialog " in dlg
        and "<h1 " in dlg
        and "Posterior chain lags pressing volume" in dlg
        and "4 sets/wk" in dlg
        and "What to do" in dlg
        and 'href="/workouts?tab=muscles"' in dlg
        and "not medical or clinical coaching advice" in dlg
        and "Discuss genetic findings" not in dlg,
        dlg[-600:],
    )

    check(
        "empty state with data renders Generate Fitness Brief CTA and domain coverage",
        "Generate Fitness Brief" in res["emptyReadyHtml"]
        and "workouts, muscle balance, cardio, body composition, and nutrition" in res["emptyReadyHtml"]
        and "34 sessions (90d)" in res["emptyReadyHtml"]
        and "1 DEXA" in res["emptyReadyHtml"],
        res["emptyReadyHtml"][:400],
    )
    check(
        "empty state with no data guides user cleanly to log a workout without Generate CTA",
        "New workout" in res["emptyNoDataHtml"]
        and "Generate Fitness Brief" not in res["emptyNoDataHtml"],
        res["emptyNoDataHtml"][:400],
    )
    check(
        "generating state renders aria-live status banner and disabled Generating button",
        'role="status"' in res["generatingHtml"]
        and "Generating…" in res["generatingHtml"]
        and "Synthesizing your workouts, body composition, and nutrition brief" in res["generatingHtml"],
        res["generatingHtml"][:400],
    )
    check(
        "error state never leaks raw backend exception strings and renders Retry button",
        'role="alert"' in res["errorHtml"]
        and "sensitive internal secret" not in res["errorHtml"]
        and "Traceback" not in res["errorHtml"]
        and ">Retry<" in res["errorHtml"],
        res["errorHtml"][:400],
    )
    check(
        "safeFitnessErrorCopy maps known codes cleanly and masks unknown errors",
        "Log at least one workout" in res["errNoData"]
        and "not configured" in res["errNoEngine"]
        and "raw_secret_traceback" not in res["errUnknown"],
        (res["errNoData"], res["errNoEngine"], res["errUnknown"]),
    )


def test_source_contracts() -> None:
    workouts_src = (SRC / "pages/Workouts.tsx").read_text(encoding="utf-8")
    insights_src = (SRC / "pages/Insights.tsx").read_text(encoding="utf-8")
    card_src = (SRC / "components/workouts/FitnessBriefCard.tsx").read_text(encoding="utf-8")
    hooks_src = (SRC / "hooks/useWorkouts.ts").read_text(encoding="utf-8")
    dialog_src = (SRC / "components/dna/BriefInsightDialog.tsx").read_text(encoding="utf-8")
    theme_md = (REPO / "THEME.md").read_text(encoding="utf-8")

    # Workouts tab ordering: Overview -> Strength -> Muscles -> Cardio & Aging -> Log (5 tabs, no Insights)
    idx_overview = workouts_src.index("{ id: 'overview', label: 'Overview' }")
    idx_strength = workouts_src.index("{ id: 'strength',")
    idx_muscles = workouts_src.index("{ id: 'muscles', label: 'Muscles' }")
    idx_cardio = workouts_src.index("{ id: 'cardio', label: 'Cardio & Aging' }")
    idx_log = workouts_src.index("{ id: 'log', label: 'Log' }")
    check(
        "Workouts.tsx removes Insights tab (5 tabs) and redirects legacy ?tab=insights via buildWorkoutsInsightsRedirect",
        idx_overview < idx_strength < idx_muscles < idx_cardio < idx_log
        and "{ id: 'insights'" not in workouts_src
        and "FitnessBriefCard" not in workouts_src
        and "buildWorkoutsInsightsRedirect(searchParams)" in workouts_src
        and "<Navigate to={insightsRedirect} replace />" in workouts_src,
    )

    # HUD-548: the Fitness Brief is the Training section of the Daily Brief tab,
    # right after the narrative and before Genome & Labs, lazy-loaded on approach.
    sections_src = (SRC / "components/insights/DailyBriefSections.tsx").read_text(encoding="utf-8")
    check(
        "Daily Brief tab hosts Training (FitnessBriefCard) before Genome & Labs, lazy-loaded",
        "{ id: 'narrative', label: 'Daily Brief' }" in insights_src
        and "{ id: 'fitness'" not in insights_src
        and "<DailyBriefSections section={briefSection} scrollKey={locationKey} />" in insights_src
        and "import('../workouts/FitnessBriefCard')" in sections_src
        and sections_src.index("<FitnessBriefCard />") < sections_src.index("<GenomeLabsBriefCard ")
        and 'id="training"' in sections_src
        and "id={id}" in sections_src
        and "min-h-[44px] sm:min-h-0" in insights_src,
    )

    check(
        "useWorkouts.ts wires /api/workouts/insights-brief with 3s generating poll and CSRF header on POST",
        "/insights-brief" in hooks_src
        and "/insights-brief/generate" in hooks_src
        and "status === 'generating' ? 3000 : false" in hooks_src
        and "'X-Requested-With': 'fetch'" in hooks_src
        and "useFitnessInsightsBrief" in hooks_src
        and "useGenerateFitnessInsightsBrief" in hooks_src,
    )

    workout_log_hooks_src = (SRC / "hooks/useWorkoutLog.ts").read_text(encoding="utf-8")
    check(
        "useWorkoutLog.ts invalidates ['workouts', 'insights-brief'] on finish",
        "queryKey: ['workouts', 'insights-brief']" in workout_log_hooks_src,
    )

    check(
        "FitnessBriefCard.tsx has zero dangerouslySetInnerHTML/innerHTML, no engine pill, and >=44px mobile targets",
        "dangerouslySetInnerHTML" not in card_src
        and "innerHTML" not in card_src
        and "brief?.engine" not in card_src
        and "brief!.engine" not in card_src
        and "brief?.model" not in card_src
        and "engineLabel" not in card_src
        and "Antigravity" not in card_src
        and card_src.count("min-h-[44px] sm:") >= 5
        and 'rel="noopener noreferrer"' in card_src,
    )

    check(
        "Zero gray-* Tailwind classes across all touched HUD-540/HUD-545 frontend files",
        re.search(r"\bgray-\d{2,3}\b", card_src) is None
        and re.search(r"\bgray-\d{2,3}\b", workouts_src) is None
        and re.search(r"\bgray-\d{2,3}\b", insights_src) is None
        and re.search(r"\bgray-\d{2,3}\b", dialog_src) is None,
    )

    check(
        "THEME.md documents Fitness Brief on /insights?tab=fitness and FitnessBriefCard",
        "FitnessBriefCard.tsx" in theme_md
        and "/insights?tab=fitness" in theme_md
        and "Key Takeaways" in theme_md,
    )


def main() -> int:
    test_runtime_and_ssr()
    test_source_contracts()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
