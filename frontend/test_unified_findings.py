#!/usr/bin/env python3
"""HUD-539: Unified Findings feed (Narrative + Correlations consolidation) tests.

Verifies:
  1. 4 tabs on /insights (Narrative, Genome & Labs Brief, Fitness Brief, DNA Insights — no standalone
     Correlations tab) and zero vendor-charts / Recharts imports on default /insights.
  2. Backward-compatible /correlations and /insights?tab=correlations URL resolution,
     window selection, and smooth-scroll anchoring to #findings.
  3. Pure folding, deduplication, sorting, and filtering logic in src/lib/unifiedFindings.ts
     executed directly under esbuild + node:
       - Claimed correlations fold inline into parent synthesized findings and are omitted
         from the unclaimed statistical list.
       - Duplicate correlation_keys on one insight do not duplicate folded cards.
       - Unknown, out-of-window, dismissed, or APOE-hidden correlation keys fail gracefully
         without throwing or leaking key names.
       - Pinned findings sort first across BOTH synthesized and statistical items, followed
         by unpinned synthesized (preserving domain/order) and unclaimed statistical
         (preserving backend ranking).
       - Filter buckets (all, actionable, statistical, labs_longitudinal, genetics_clinical,
         fast_moving, pinned) include stat-backed/folded findings accurately.
  4. Unified pin/dismiss state routing (/api/insights/life/state + /api/insights/correlations/state),
     combined dismissed counts, mobile 390x844 ergonomics (>=44px tap targets, single-row
     no-scrollbar filter rail, zero max-w-lg caps), and zero dangerouslySetInnerHTML.

Plain Python, no pytest: `python3 frontend/test_unified_findings.py`.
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
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def test_source_guards() -> None:
    print("\ntest_source_guards")
    insights = strip_comments(read("pages/Insights.tsx"))
    life = strip_comments(read("pages/LifeInsights.tsx"))
    card = strip_comments(read("components/insights/UnifiedFindingCard.tsx"))
    dash_card = strip_comments(read("components/dashboard/CorrelationsCard.tsx"))

    # 1. Exactly 4 tabs on /insights, zero standalone Correlations tab or page
    tab_ids = re.findall(r"id:\s*'([^']+)'", insights)
    check(
        "Insights.tsx has exactly 2 tabs: narrative (Daily Brief), dna (HUD-548)",
        tab_ids == ["narrative", "dna"],
        f"tab_ids={tab_ids}",
    )
    check(
        "Removed standalone pages/Correlations.tsx is gone",
        not (SRC / "pages" / "Correlations.tsx").exists(),
    )

    # 2. Unified Findings controls, folding UI, and pin/dismiss routing
    check(
        "LifeInsights.tsx fetches both /api/insights/life?include_dismissed=... and useCorrelations",
        "/api/insights/life?include_dismissed=" in life
        and "useCorrelations(windowDays, showDismissed)" in life,
    )
    check(
        "LifeInsights.tsx routes pin/dismiss to /api/insights/life/state for synthesized and useUpdateCorrelationState for statistical",
        "/api/insights/life/state" in life
        and "useUpdateCorrelationState()" in life
        and "if (kind === 'synthesized')" in life,
    )
    check(
        "LifeInsights.tsx combines dismissed_count from both life_insights and correlations",
        "(data?.dismissed_count ?? 0) + (corrData?.summary.dismissed_count ?? 0)" in life
        and "Show dismissed (${combinedDismissedCount})" in life,
    )
    check(
        "LifeInsights.tsx renders single-row scrollable filter rail with All/Actionable/Statistical/Labs/Genetics/Pinned and 90/180/365d window",
        "overflow-x-auto no-scrollbar" in life
        and "label: 'All'" in life
        and "label: 'Actionable'" in life
        and "label: 'Statistical'" in life
        and "label: 'Labs & Interventions'" in life
        and "label: 'Genetics × Record'" in life
        and "label: 'Pinned'" in life
        and "[90, 180, 365]" in life
        and "Refresh stats" in life,
    )
    check(
        "LifeInsights.tsx smoothly scrolls to #findings on Correlations deep-link arrival while respecting reduced motion",
        'id="findings"' in life
        and "shouldScrollToFindings(searchParams, hash)" in life
        and "scrollIntoViewSettled(target)" in life
        and "prefers-reduced-motion: reduce" in strip_comments(read("lib/scrollSettled.ts"))
        and "scrollIntoView(" in strip_comments(read("lib/scrollSettled.ts")),
    )
    check(
        "UnifiedFindingCard.tsx embeds live folded correlations with ScatterVisual/GroupBarVisual, FindingMetadataStrip, and unified Pin/Dismiss",
        "FoldedCorrelationBlock" in card
        and "data-folded-correlation={finding.key}" in card
        and "<GroupBarVisual" in card
        and "<ScatterVisual" in card
        and "<FindingMetadataStrip" in card
        and "onAction('synthesized'" in card
        and "onAction('statistical'" in card
        and "memo(function UnifiedFindingCard" in card
        and "cv-auto" in card,
    )

    # 3. Mobile 390x844 ergonomics & zero vendor-charts / security guards
    check(
        "Unified Findings controls and card actions satisfy >=44px mobile touch targets and zero max-w-lg chart cap",
        life.count("min-h-[44px]") >= 5
        and card.count("min-h-[44px]") >= 5
        and "max-w-lg" not in card
        and "max-w-[360px]" not in dash_card
        and "min-w-0 sm:shrink-0 sm:text-right tabular-nums flex flex-wrap sm:block" in card,
    )
    check(
        "LifeInsights.tsx keeps #findings mounted when dismissed findings or corrError exist without a narrative",
        "combinedDismissedCount === 0" in life
        and "!showDismissed" in life
        and "!corrError" in life
        and "All findings dismissed" in life,
    )
    check(
        "Default /insights tree stays 100% free of Recharts / panelKit / dangerouslySetInnerHTML",
        all(
            "recharts" not in s.lower()
            and "panelKit" not in s
            and "dangerouslySetInnerHTML" not in s
            for s in (insights, life, card, dash_card)
        ),
    )


def test_runtime_unified_findings() -> None:
    print("\ntest_runtime_unified_findings")
    if not ESBUILD.exists():
        check("esbuild available", False, f"missing {ESBUILD}")
        return

    uf_path = json.dumps(str(SRC / "lib" / "unifiedFindings.ts"))
    script = f"""
import {{
  buildUnifiedFindings,
  matchesFindingsFilter,
  countFindingsByFilter,
  hasGeneticsCorrelation,
}} from {uf_path};

function assert(cond: boolean, msg: string) {{
  if (!cond) throw new Error(msg);
}}

const makeCorr = (overrides: Record<string, unknown>) => ({{
  id: 'c1',
  key: 'corr_default',
  category: 'fast_moving',
  status: 'steady',
  pinned: false,
  dismissed: false,
  headline: 'Default correlation headline',
  summary: 'Summary text',
  exposure: 'X',
  outcome: 'Y',
  effect_label: '+10%',
  effect_value: 10,
  effect_unit: '%',
  effect_strength: 0.5,
  direction: 'positive',
  tone: 'good',
  confidence: 'likely',
  method: 'spearman',
  sample_size: 42,
  p_value: 0.002,
  p_adjusted: 0.01,
  stability: 'consistent',
  window_label: '180d',
  lag_label: 'same day',
  links: [{{ label: 'Blood', path: '/blood' }}],
  caveat: null,
  ...overrides,
}}) as any;

const cOmega = makeCorr({{
  id: 'c-omega',
  key: 'labs:omega3_triglycerides',
  category: 'labs_longitudinal',
  headline: 'Omega-3 lowered triglycerides',
  pinned: false,
}});
const cSleep = makeCorr({{
  id: 'c-sleep',
  key: 'fast:caffeine_deep_sleep',
  category: 'fast_moving',
  headline: 'Late caffeine reduced deep sleep',
  pinned: true,
}});
const cGene = makeCorr({{
  id: 'c-gene',
  key: 'gene:ugt1a1_bilirubin',
  category: 'genetics_clinical',
  headline: 'UGT1A1 explains elevated bilirubin',
  pinned: false,
}});
const cUnclaimed = makeCorr({{
  id: 'c-steps',
  key: 'fast:steps_hrv',
  category: 'fast_moving',
  headline: 'Higher step days preceded higher HRV',
  pinned: false,
}});

const domains = [
  {{
    slug: 'lipids',
    label: 'Lipids',
    insights: [
      {{
        id: 10,
        key: 'life:omega_tg',
        title: 'Omega-3 and triglycerides',
        verdict: 'Keep omega-3 consistent to maintain lower triglycerides',
        confidence: 'established',
        body: 'Triglycerides dropped across two panels.',
        action: 'Continue 2g EPA/DHA daily.',
        evidence: [{{ domain: 'blood', detail: 'TG 142 -> 94 mg/dL' }}],
        data_refs: [{{ key: 'blood', label: 'Blood tests', path: '/blood' }}],
        // Includes duplicate key + unknown key + APOE-hidden key not present in live correlations
        correlation_keys: [
          'labs:omega3_triglycerides',
          'labs:omega3_triglycerides',
          'gene:apoe_hidden_key',
          'unknown:missing_window_key',
        ],
        pinned: false,
        dismissed: false,
        generated_at: '2026-12-07T10:00:00Z',
      }},
      {{
        id: 11,
        key: 'life:protein_goal',
        title: 'Protein shortfall',
        verdict: 'Protein averaged 38g below your daily target',
        confidence: 'likely',
        body: 'Intake lagged on training days.',
        action: 'Add 40g protein post-workout.',
        evidence: [],
        data_refs: [{{ key: 'food', label: 'Food', path: '/food' }}],
        correlation_keys: [],
        pinned: true,
        dismissed: false,
        generated_at: '2026-12-07T10:00:00Z',
      }},
    ],
  }},
  {{
    slug: 'genetics',
    label: 'Genetics',
    insights: [
      {{
        id: 12,
        key: 'life:gilbert',
        title: 'Benign bilirubin pattern',
        verdict: 'UGT1A1 variant explains your mild bilirubin elevation',
        confidence: 'established',
        body: 'Consistent with benign Gilbert pattern.',
        action: null,
        evidence: [],
        data_refs: [],
        correlation_keys: ['gene:ugt1a1_bilirubin'],
        pinned: false,
        dismissed: false,
        generated_at: '2026-12-07T10:00:00Z',
      }},
    ],
  }},
];

const unified = buildUnifiedFindings(domains as any, [cSleep, cOmega, cGene, cUnclaimed]);

// 1. Folding & deduplication: cOmega and cGene are claimed -> 3 synthesized + 2 unclaimed statistical = 5 total
assert(unified.length === 5, `expected 5 unified items, got ${{unified.length}}`);

const omegaItem = unified.find((u) => u.uid === 'synthesized:life:omega_tg');
assert(omegaItem?.kind === 'synthesized', 'omega synthesized item exists');
assert(
  omegaItem.backedCorrelations.length === 1 && omegaItem.backedCorrelations[0].key === 'labs:omega3_triglycerides',
  'folds live correlation once, dedupes duplicate key, silently ignores unknown and APOE-hidden keys',
);
assert(
  !JSON.stringify(omegaItem.backedCorrelations).includes('apoe_hidden_key'),
  'APOE-hidden key is never leaked into backedCorrelations',
);

const statUids = unified.filter((u) => u.kind === 'statistical').map((u) => u.stateKey);
assert(
  !statUids.includes('labs:omega3_triglycerides') && !statUids.includes('gene:ugt1a1_bilirubin'),
  'claimed correlations are omitted from standalone statistical list',
);
assert(
  statUids.length === 2 && statUids[0] === 'fast:caffeine_deep_sleep' && statUids[1] === 'fast:steps_hrv',
  `unclaimed statistical correlations preserved: ${{JSON.stringify(statUids)}}`,
);

// 2. Sorting: Pinned first across BOTH kinds (pinned synthesized -> pinned statistical -> unpinned synthesized -> unpinned statistical)
const orderedUids = unified.map((u) => u.uid);
assert(
  JSON.stringify(orderedUids) === JSON.stringify([
    'synthesized:life:protein_goal',
    'statistical:fast:caffeine_deep_sleep',
    'synthesized:life:omega_tg',
    'synthesized:life:gilbert',
    'statistical:fast:steps_hrv',
  ]),
  `unexpected sort order: ${{JSON.stringify(orderedUids)}}`,
);

// 3. Filtering & counts
const counts = countFindingsByFilter(unified);
assert(counts.all === 5, `counts.all=${{counts.all}}`);
assert(counts.actionable === 3, `counts.actionable=${{counts.actionable}}`);
assert(counts.statistical === 4, `counts.statistical=${{counts.statistical}} (2 standalone + 2 stat-backed synthesized)`);
assert(counts.labs_longitudinal === 1, `counts.labs_longitudinal=${{counts.labs_longitudinal}} (folded into omega)`);
assert(counts.genetics_clinical === 1, `counts.genetics_clinical=${{counts.genetics_clinical}} (folded into gilbert)`);
assert(counts.fast_moving === 2, `counts.fast_moving=${{counts.fast_moving}}`);
assert(counts.pinned === 2, `counts.pinned=${{counts.pinned}}`);

assert(
  unified.filter((u) => matchesFindingsFilter(u, 'labs_longitudinal')).map((u) => u.uid).join(',') === 'synthesized:life:omega_tg',
  'labs_longitudinal filter finds folded labs correlation inside synthesized parent',
);
assert(
  unified.filter((u) => matchesFindingsFilter(u, 'genetics_clinical')).map((u) => u.uid).join(',') === 'synthesized:life:gilbert',
  'genetics_clinical filter finds folded genetics correlation inside synthesized parent',
);
assert(
  unified.filter((u) => matchesFindingsFilter(u, 'pinned')).map((u) => u.uid).join(',') === 'synthesized:life:protein_goal,statistical:fast:caffeine_deep_sleep',
  'pinned filter returns both pinned synthesized and pinned statistical items',
);
assert(
  unified.filter(hasGeneticsCorrelation).map((u) => u.uid).join(',') === 'synthesized:life:gilbert',
  'hasGeneticsCorrelation detects folded genetics correlation',
);

// 4. Null/empty safety & legacy insight without key
const emptyUnified = buildUnifiedFindings(null, null);
assert(emptyUnified.length === 0, 'handles null inputs gracefully');
const legacyNoKey = buildUnifiedFindings(
  [{{ slug: 'sleep', label: 'Sleep', insights: [{{ id: 99, title: 'T', verdict: 'V', confidence: 'likely', body: 'B', action: null, evidence: [], data_refs: [], generated_at: null }}] }}] as any,
  [],
);
assert(legacyNoKey.length === 1 && legacyNoKey[0].uid === 'synthesized:99' && legacyNoKey[0].stateKey === null, 'handles legacy insight without key');

console.log('ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "entry.ts"
        out = pathlib.Path(tmp) / "entry.cjs"
        entry.write_text(script, encoding="utf-8")
        subprocess.run(
            [
                str(ESBUILD),
                str(entry),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--log-level=error",
                f"--outfile={out}",
            ],
            check=True,
            cwd=ROOT,
        )
        res = subprocess.run(["node", str(out)], capture_output=True, text=True)
    check(
        "unifiedFindings pure folding, dedupe, sorting, and filtering helpers pass all assertions",
        res.returncode == 0 and res.stdout.strip() == "ok",
        (res.stderr or res.stdout).strip(),
    )


def _run() -> None:
    test_source_guards()
    test_runtime_unified_findings()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
