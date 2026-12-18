#!/usr/bin/env python3
"""Tests for PRS label clarity, cluster cross-referencing, plain-English
fallbacks, and the Genes vs. Reality performance-vs-genes redesign:

  1. Zero PRS_EXPLAINER_RULES collisions across all distinct EFOs in
     backend/data/pgs_catalog/pgs_catalog_2026-09-27.json.gz and panel.json
     (specifically splitting lean body mass vs. grip strength, and splitting
     all distinct depression/mood/care-seeking phenotypes);
  2. Fallback phrasing names the concrete trait (never "higher measured values")
     and strips [AUTO: ...], [NCIT: ...], [EFO: ...], [MONDO: ...], and `| ...`;
  3. Cluster cross-referencing links sibling and domain-related PRS models,
     flags wide spreads (>= 30 percentile points) honestly without averaging,
     and renders full provenance in PrsDrawerBody;
  4. Genes vs. Reality organizes markers into Underperforming vs. Overperforming
     narrative bands, generates a dynamic 2–3 sentence executive summary,
     shows inline narrative stories, and preserves all UGT1A1 safety guards.

`python3 frontend/test_prs_clarity_and_gvr_performance.py`.
"""
import gzip
import json
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
REPO = FRONTEND.parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"
CATALOG_GZ = REPO / "backend/data/pgs_catalog/pgs_catalog_2026-09-27.json.gz"
PANEL_JSON = REPO / "backend/data/prs_reference/panel.json"
failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def run_node(entry: str, extra_args: list[str] | None = None) -> dict:
    assert ESBUILD.exists(), "esbuild missing: run npm ci in frontend"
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
        cmd = ["node", str(out), *(extra_args or [])]
        res = subprocess.run(cmd, check=True, capture_output=True, text=True)
        return json.loads(res.stdout)


def test_prs_rules_zero_collisions_against_catalog_and_panel() -> None:
    with gzip.open(CATALOG_GZ, "rt") as f:
        cat = json.load(f)
    panel = json.loads(PANEL_JSON.read_text())

    catalog_items = [
        {"efo": t["id"], "trait": t["label"], "desc": t.get("description") or ""}
        for t in cat["traits"]
    ]
    panel_items = [
        {"efo": f"PANEL:{s['pgs_id']}", "trait": s["trait"], "desc": ""}
        for s in panel["scores"]
    ]

    with tempfile.TemporaryDirectory() as d:
        inp = Path(d) / "traits.json"
        inp.write_text(json.dumps({"catalog": catalog_items, "panel": panel_items}))
        res = run_node(
            r"""
import fs from 'fs'
import { explainPrsTrait, PRS_EXPLAINER_RULES } from './src/lib/dnaBrief'

const { catalog, panel } = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'))

const evalList = (list) => list.map((it) => {
  const hitIdx = PRS_EXPLAINER_RULES.findIndex((r) => r.match.test((it.trait || '').trim()))
  const high = explainPrsTrait({
    pgs_id: it.efo, trait: it.trait, trait_efo: it.efo, trait_description: it.desc,
    percentile: 91, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR',
  })
  const low = explainPrsTrait({
    pgs_id: it.efo, trait: it.trait, trait_efo: it.efo, trait_description: it.desc,
    percentile: 9, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR',
  })
  return {
    efo: it.efo,
    trait: it.trait,
    hitIdx,
    displayName: high.displayName,
    oneLinerHigh: high.oneLiner,
    oneLinerLow: low.oneLiner,
    whatItMeans: high.whatItMeans,
  }
})

process.stdout.write(JSON.stringify({
  catalog: evalList(catalog),
  panel: evalList(panel),
}))
""",
            [str(inp)],
        )

    # 1. No single rule in PRS_EXPLAINER_RULES may match >1 distinct catalog EFO
    hits_by_rule: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for row in res["catalog"]:
        if row["hitIdx"] >= 0:
            hits_by_rule[row["hitIdx"]].append((row["efo"], row["trait"]))
    multi_rule_hits = {k: v for k, v in hits_by_rule.items() if len(v) > 1}
    check(
        "zero PRS_EXPLAINER_RULES match more than one distinct EFO in PGS Catalog",
        len(multi_rule_hits) == 0,
        multi_rule_hits,
    )

    # 2. No two distinct rule-matched EFOs share an identical displayName
    by_dn: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in res["catalog"]:
        if row["hitIdx"] >= 0:
            by_dn[row["displayName"].lower()].append((row["efo"], row["trait"]))
    dn_collisions = {k: v for k, v in by_dn.items() if len(v) > 1}
    check(
        "zero displayName collisions across distinct rule-matched EFOs",
        len(dn_collisions) == 0,
        dn_collisions,
    )

    # 3. Specific required splits: lean body mass vs grip strength & depression phenotypes
    cat_map = {r["trait"].lower(): r for r in res["catalog"]}
    panel_map = {r["trait"].lower(): r for r in res["panel"]}

    lean = cat_map["lean body mass"]["displayName"]
    grip = cat_map["grip strength measurement"]["displayName"]
    check(
        "lean body mass and grip strength have distinct accurate displayNames",
        lean == "Lean body mass" and grip == "Hand grip strength" and lean != grip,
        (lean, grip),
    )

    depression_names = {
        "major depressive disorder": cat_map["major depressive disorder"]["displayName"],
        "depression (icd-10)": panel_map["depression (icd-10)"]["displayName"],
        "depressive disorder": cat_map["depressive disorder"]["displayName"],
        "depressive symptom measurement": cat_map["depressive symptom measurement"]["displayName"],
        "depressive episode measurement": cat_map["depressive episode measurement"]["displayName"],
        "gp": cat_map["seeing a general practitioner for nerves, anxiety, tension or depression, self-reported"]["displayName"],
        "psych": cat_map["seeing a psychiatrist for nerves, anxiety, tension or depression, self-reported"]["displayName"],
    }
    check(
        "all 7 distinct depression/mood/care-seeking phenotypes have unique accurate names",
        len(set(v.lower() for v in depression_names.values())) == 7
        and depression_names["major depressive disorder"] == "Major depressive disorder"
        and depression_names["depression (icd-10)"] == "Depression (ICD-10)"
        and "self-reported" in depression_names["depressive symptom measurement"].lower()
        and "GP" in depression_names["gp"]
        and "psychiatrist" in depression_names["psych"].lower(),
        depression_names,
    )

    hemo_names = {
        "hb": cat_map["hemoglobin measurement"]["displayName"],
        "mch": cat_map["mean corpuscular hemoglobin"]["displayName"],
        "mchc": cat_map["mean corpuscular hemoglobin concentration"]["displayName"],
    }
    check(
        "hemoglobin, MCH, and MCHC have distinct displayNames",
        len(set(hemo_names.values())) == 3,
        hemo_names,
    )

    # 4. Zero boilerplate leaks and zero "higher/lower measured values" across all 813 traits
    leaks = []
    for row in res["catalog"]:
        blob = f"{row['oneLinerHigh']} {row['oneLinerLow']} {row['whatItMeans']}"
        if any(tok in blob for tok in ("measured values", "[AUTO:", "[NCIT:", "[EFO:", "[MONDO:", "|")):
            leaks.append((row["efo"], row["trait"], row["oneLinerHigh"][:120]))
    check(
        "zero catalog traits emit 'measured values' or ontology boilerplate ([AUTO:], [NCIT:], [EFO:], [MONDO:], |)",
        len(leaks) == 0,
        leaks[:5],
    )


def test_fallbacks_clusters_and_drawer_rendering() -> None:
    res = run_node(
        r"""
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import {
  cleanTraitDescription,
  explainPrsTrait,
  getRelatedTraitCluster,
  analyzePrsClusterContext,
} from './src/lib/dnaBrief'
import { PrsDrawerBody } from './src/components/dna/PrsDrawerBody'

const cleanedAuto = cleanTraitDescription('The volume of a platelet. [AUTO: patterns/patterns/entity_attribute]')
const cleanedNcit = cleanTraitDescription('A melancholy feeling of sadness and despair. [NCIT: C2982]')
const cleanedPipe = cleanTraitDescription('Number of eosinophils in blood. | Secondary redundant ontology gloss [EFO: 0004842]')

const plateletVol = explainPrsTrait({
  pgs_id: 'PGS001234', trait: 'platelet volume',
  trait_description: 'The volume of a platelet. [AUTO: patterns/patterns/entity_attribute]',
  percentile: 92, calibrated: true, n_score_variants: 500, n_used: 495, coverage: 0.99, ancestry_used: 'EUR',
})

// Unmatched quantitative trait fallback check (must name concrete trait, never "higher measured values")
const fallbackQuantHigh = explainPrsTrait({
  pgs_id: 'PGS999001', trait: 'serum cystatin C measurement',
  trait_description: 'Amount of cystatin C in serum. [AUTO: patterns/entity_attribute]',
  percentile: 91, calibrated: true, n_score_variants: 200, n_used: 200, coverage: 1, ancestry_used: 'EUR',
})
const fallbackQuantLow = explainPrsTrait({
  pgs_id: 'PGS999002', trait: 'serum cystatin C measurement',
  trait_description: '',
  percentile: 8, calibrated: true, n_score_variants: 200, n_used: 200, coverage: 1, ancestry_used: 'EUR',
})
const fallbackDisease = explainPrsTrait({
  pgs_id: 'PGS999003', trait: 'gout', category: 'clinical',
  trait_description: 'Inflammatory arthritis from uric acid crystals. [MONDO: 0005393]',
  percentile: 93, calibrated: true, n_score_variants: 300, n_used: 300, coverage: 1, ancestry_used: 'EUR',
})

// Depression wide-spread cluster (76th, 8th, 96th)
const dep1 = {
  pgs_id: 'PGS000145', trait: 'Depression (ICD-10)', trait_efo: 'PANEL_DEP', source: 'in_app',
  percentile: 96, calibrated: true, n_score_variants: 40000, n_used: 39800, coverage: 0.995, ancestry_used: 'EUR',
  publication: { first_author: 'Howard DM', year: 2019, title: 'Genome-wide meta-analysis of depression' },
}
const dep2 = {
  pgs_id: 'PGS002037', trait: 'major depressive disorder', trait_efo: 'MONDO_0002009', source: 'pgsc_calc',
  percentile: 76, calibrated: true, n_score_variants: 120000, n_used: 118500, coverage: 0.987, ancestry_used: 'EUR',
  publication: { first_author: 'Privé F', year: 2022, title: 'Portability of 245 polygenic scores' },
}
const dep3 = {
  pgs_id: 'PGS001999', trait: 'depressive symptom measurement', trait_efo: 'EFO_0007006', source: 'pgsc_calc',
  percentile: 8, calibrated: true, n_score_variants: 85000, n_used: 84200, coverage: 0.99, ancestry_used: 'EUR',
  publication: { first_author: 'Okbay A', year: 2016, title: 'Genetic variants associated with subjective well-being' },
}
const lean = {
  pgs_id: 'PGS003001', trait: 'lean body mass', trait_efo: 'EFO_0004995', source: 'pgsc_calc',
  percentile: 89, calibrated: true, n_score_variants: 50000, n_used: 49000, coverage: 0.98, ancestry_used: 'EUR',
}
const grip = {
  pgs_id: 'PGS003002', trait: 'grip strength measurement', trait_efo: 'EFO_0006941', source: 'pgsc_calc',
  percentile: 88, calibrated: true, n_score_variants: 55000, n_used: 54000, coverage: 0.98, ancestry_used: 'EUR',
}
// Inverse-polarity clusters: opposite percentiles mean physiological agreement, NOT uncertainty
const rr = {
  pgs_id: 'PGS004001', trait: 'RR interval', trait_efo: 'EFO_0004831', source: 'pgsc_calc',
  percentile: 95, calibrated: true, n_score_variants: 30000, n_used: 29500, coverage: 0.98, ancestry_used: 'EUR',
}
const vrate = {
  pgs_id: 'PGS004002', trait: 'ventricular rate measurement', trait_efo: 'EFO_0007928', source: 'pgsc_calc',
  percentile: 5, calibrated: true, n_score_variants: 30000, n_used: 29500, coverage: 0.98, ancestry_used: 'EUR',
}
const hdl = {
  pgs_id: 'PGS004003', trait: 'high density lipoprotein cholesterol measurement', trait_efo: 'EFO_0004612', source: 'pgsc_calc',
  percentile: 90, calibrated: true, n_score_variants: 40000, n_used: 39500, coverage: 0.99, ancestry_used: 'EUR',
}
const ldl = {
  pgs_id: 'PGS004004', trait: 'low density lipoprotein cholesterol measurement', trait_efo: 'EFO_0004611', source: 'pgsc_calc',
  percentile: 10, calibrated: true, n_score_variants: 40000, n_used: 39500, coverage: 0.99, ancestry_used: 'EUR',
}
// Same-EFO siblings in a non-comparable cluster STILL flag wide spread when they diverge >= 30 pts
const ldlSib = {
  pgs_id: 'PGS004005', trait: 'low density lipoprotein cholesterol measurement', trait_efo: 'EFO_0004611', source: 'pgsc_calc',
  percentile: 72, calibrated: true, n_score_variants: 20000, n_used: 19800, coverage: 0.99, ancestry_used: 'EUR',
}

const allGroups = [
  { key: 'PANEL_DEP', scores: [dep1] },
  { key: 'MONDO_0002009', scores: [dep2] },
  { key: 'EFO_0007006', scores: [dep3] },
  { key: 'EFO_0004995', scores: [lean] },
  { key: 'EFO_0006941', scores: [grip] },
  { key: 'EFO_0004831', scores: [rr] },
  { key: 'EFO_0007928', scores: [vrate] },
  { key: 'EFO_0004612', scores: [hdl] },
  { key: 'EFO_0004611', scores: [ldl] },
]

const depCluster = analyzePrsClusterContext(dep2, [dep2], allGroups, 'MONDO_0002009')
const bodyCluster = analyzePrsClusterContext(lean, [lean], allGroups, 'EFO_0004995')
const ecgCluster = analyzePrsClusterContext(rr, [rr], allGroups, 'EFO_0004831')
const lipidsCluster = analyzePrsClusterContext(hdl, [hdl], allGroups, 'EFO_0004612')
const sameEfoWide = analyzePrsClusterContext(ldl, [ldl, ldlSib], allGroups, 'EFO_0004611')

const drawerHtml = renderToStaticMarkup(
  <MemoryRouter>
    <PrsDrawerBody
      score={dep2}
      siblings={[dep2]}
      relatedScores={depCluster.relatedScores}
      cluster={depCluster.cluster}
      onClose={() => {}}
    />
  </MemoryRouter>
)

const ecgDrawerHtml = renderToStaticMarkup(
  <MemoryRouter>
    <PrsDrawerBody
      score={rr}
      siblings={[rr]}
      relatedScores={ecgCluster.relatedScores}
      cluster={ecgCluster.cluster}
      onClose={() => {}}
    />
  </MemoryRouter>
)

process.stdout.write(JSON.stringify({
  cleanedAuto,
  cleanedNcit,
  cleanedPipe,
  plateletVol,
  fallbackQuantHigh,
  fallbackQuantLow,
  fallbackDisease,
  depClusterId: getRelatedTraitCluster(dep2)?.id,
  bodyClusterId: getRelatedTraitCluster(lean)?.id,
  depSpread: { min: depCluster.minPct, max: depCluster.maxPct, spread: depCluster.spread, wide: depCluster.isWideSpread, nRelated: depCluster.relatedScores.length },
  bodySpread: { min: bodyCluster.minPct, max: bodyCluster.maxPct, spread: bodyCluster.spread, wide: bodyCluster.isWideSpread, nRelated: bodyCluster.relatedScores.length },
  ecgSpread: { wide: ecgCluster.isWideSpread, nRelated: ecgCluster.relatedScores.length, comparable: ecgCluster.cluster?.comparablePolarity },
  lipidsSpread: { wide: lipidsCluster.isWideSpread, nRelated: lipidsCluster.relatedScores.length, comparable: lipidsCluster.cluster?.comparablePolarity },
  sameEfoWide: { min: sameEfoWide.minPct, max: sameEfoWide.maxPct, spread: sameEfoWide.spread, wide: sameEfoWide.isWideSpread },
  drawerHtml,
  ecgDrawerHtml,
}))
"""
    )

    check("cleanTraitDescription strips [AUTO:], [NCIT:], [EFO:], and pipe glosses",
          res["cleanedAuto"] == "The volume of a platelet."
          and res["cleanedNcit"] == "A melancholy feeling of sadness and despair."
          and res["cleanedPipe"] == "Number of eosinophils in blood.",
          (res["cleanedAuto"], res["cleanedNcit"], res["cleanedPipe"]))
    check("platelet volume renders crisp MPV name and 'higher baseline platelet volume'",
          res["plateletVol"]["displayName"] == "Mean platelet volume (MPV)"
          and "higher baseline platelet volume" in res["plateletVol"]["yourContext"],
          res["plateletVol"])
    check("fallback quantitative high/low names concrete trait and never says 'measured values'",
          "toward higher baseline serum cystatin C" in res["fallbackQuantHigh"]["oneLiner"]
          and "toward lower baseline serum cystatin C" in res["fallbackQuantLow"]["oneLiner"]
          and "measured values" not in res["fallbackQuantHigh"]["oneLiner"]
          and "[AUTO:" not in res["fallbackQuantHigh"]["oneLiner"],
          (res["fallbackQuantHigh"]["oneLiner"], res["fallbackQuantLow"]["oneLiner"]))
    check("fallback disease trait says 'higher-than-average genetic risk for gout' and strips [MONDO:]",
          "higher-than-average genetic risk for gout" in res["fallbackDisease"]["oneLiner"]
          and "[MONDO:" not in res["fallbackDisease"]["oneLiner"],
          res["fallbackDisease"]["oneLiner"])
    check("depression cluster detects wide spread (8th–96th, spread=88) across 2 related scores",
          res["depClusterId"] == "mood-depression"
          and res["depSpread"] == {"min": 8, "max": 96, "spread": 88, "wide": True, "nRelated": 2},
          res["depSpread"])
    check("body composition cluster links lean body mass (89th) and grip strength (88th) without false wide-spread flag",
          res["bodyClusterId"] == "body-composition"
          and res["bodySpread"]["wide"] is False
          and res["bodySpread"]["nRelated"] == 1,
          res["bodySpread"])
    check("inverse-polarity clusters (RR interval 95th vs ventricular rate 5th; HDL 90th vs LDL 10th) cross-link WITHOUT triggering isWideSpread",
          res["ecgSpread"] == {"wide": False, "nRelated": 1, "comparable": False}
          and res["lipidsSpread"] == {"wide": False, "nRelated": 1, "comparable": False}
          and "data-prs-divergence-callout" not in res["ecgDrawerHtml"]
          and "data-prs-related-cluster" in res["ecgDrawerHtml"],
          (res["ecgSpread"], res["lipidsSpread"]))
    check("same-EFO siblings diverging >= 30 pts still trigger isWideSpread even inside a non-comparable domain cluster",
          res["sameEfoWide"] == {"min": 10, "max": 72, "spread": 62, "wide": True},
          res["sameEfoWide"])
    check("PrsDrawerBody renders wide-spread divergence callout and full related-score provenance",
          "data-prs-divergence-callout" in res["drawerHtml"]
          and "cannot be averaged" in res["drawerHtml"]
          and "data-prs-related-cluster" in res["drawerHtml"]
          and "Depression (ICD-10)" in res["drawerHtml"]
          and "Depressive symptoms (self-reported)" in res["drawerHtml"]
          and "PGS000145" in res["drawerHtml"]
          and "In-app panel" in res["drawerHtml"]
          and "Howard DM (2019)" in res["drawerHtml"]
          and "39,800 variants" in res["drawerHtml"]
          and "PGS001999" in res["drawerHtml"]
          and "PGS Catalog" in res["drawerHtml"]
          and "Okbay A (2016)" in res["drawerHtml"],
          res["drawerHtml"][:800])


def test_gvr_performance_bands_executive_summary_and_safety_guards() -> None:
    res = run_node(
        r"""
import { classifyRealityRows, groupRealityBands } from './src/components/dna/GenesVsRealityCard'
import { buildGvrBrief, buildGvrExecutiveSummary } from './src/lib/dnaBrief'

const entries = [
  // Underperforming (not-the-genes): low LDL genes, elevated LDL-C
  {
    entry_key: 'ldl_prs', prior_label: 'LDL cholesterol PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000061', percentile: 46 }, level: 'mid', direction: 'higher' },
    prior_percentile: 46, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: { 'LDL-C': { date: '2026-11-18', value: 3.11, unit: 'mmol/L', low: null, high: 2.5 } },
    trend: 'rising', status: 'concordant', rule: 'mid prior', framing: 'elevated', evaluated_at: '2026-11-19',
  },
  // Overperforming (discordant-high): 94th pct BP genes, clean BP
  {
    entry_key: 'sbp_prs', prior_label: 'Systolic BP PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000301', percentile: 94 }, level: 'high', direction: 'higher' },
    prior_percentile: 94, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: { 'systolic BP': { date: '2026-11-18', value: 114, unit: 'mmHg', low: null, high: 130 } },
    trend: 'flat', status: 'discordant-high', rule: 'high prior, normal', framing: 'outperforming', evaluated_at: '2026-11-19',
  },
  // Explains lab (safe UGT1A1: mild bilirubin + recent normal ALT)
  {
    entry_key: 'ugt1a1_bilirubin', prior_label: 'UGT1A1 (bilirubin clearance)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' }, kind: 'explains', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: {
      'total bilirubin': { date: '2026-11-01', value: 2.1, unit: 'mg/dL', low: 0.1, high: 1.2 },
      ALT: { date: '2026-11-01', value: 22, unit: 'U/L', low: 0, high: 41, context_only: true },
    },
    trend: 'flat', status: 'concordant', rule: 'concordant', framing: 'explains', evaluated_at: '2026-11-02',
  },
  // Safety guard: UGT1A1 with elevated ALT MUST land in underperforming (confirmed-high), NOT explains-lab
  {
    entry_key: 'ugt1a1_unsafe', prior_label: 'UGT1A1 unsafe check', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' }, kind: 'explains', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: {
      'total bilirubin': { date: '2026-11-01', value: 2.4, unit: 'mg/dL', low: 0.1, high: 1.2 },
      ALT: { date: '2026-11-01', value: 98, unit: 'U/L', low: 0, high: 41, context_only: true },
    },
    trend: 'rising', status: 'concordant', rule: 'concordant', framing: 'concordant', evaluated_at: '2026-11-02',
  },
  // Monitor (high prior with opposite-direction / mixed reading — NOT underperforming!)
  {
    entry_key: 'vitd_high_val', prior_label: 'GC (Vitamin D binding protein)', prior_type: 'variants',
    prior_value: { sites: [{ rsid: 'rs2282679', name: 'GC', status: 'variant', genotype: '1/1', alleles: 'G/G', depth: 30, copies: 2, basis: '30x' }], level: 'high', direction: 'lower' },
    prior_percentile: null, prior_tier: 'T2', prior_available: true,
    observed: null,
    latest_observed: { 'Vitamin D': { date: '2026-11-01', value: 120, unit: 'ng/mL', low: 30, high: 100 } },
    trend: 'rising', status: 'concordant', rule: 'prior high; mixed recent observations', framing: 'concordant', evaluated_at: '2026-11-02',
  },
  // Actionable med
  {
    entry_key: 'slco1b1_lipids', prior_label: 'SLCO1B1 (statin transport)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'SLCO1B1', diplotype: '*1/*15', phenotype: 'Decreased Function' }, kind: 'medication', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: { 'LDL-C': { date: '2026-11-01', value: 82, unit: 'mg/dL', low: 0, high: 100 } },
    trend: 'flat', status: 'concordant', rule: 'pgx', framing: 'pgx', evaluated_at: '2026-11-02',
  },
  // Baseline on track
  {
    entry_key: 'dbp_prs', prior_label: 'Diastolic BP PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000302', percentile: 52 }, level: 'mid', direction: 'higher' },
    prior_percentile: 52, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: { 'diastolic BP': { date: '2026-11-18', value: 74, unit: 'mmHg', low: null, high: 80 } },
    trend: 'flat', status: 'concordant', rule: 'mid', framing: 'ok', evaluated_at: '2026-11-19',
  },
  // Untested high prior
  {
    entry_key: 'lpa_variants', prior_label: 'LPA (lipoprotein(a))', prior_type: 'variants',
    prior_value: { sites: [{ rsid: 'rs10455872', name: 'LPA', status: 'variant', genotype: '0/1', alleles: 'A/G', depth: 30, copies: 1, basis: '30x' }], level: 'high', direction: 'higher', recommended_test: 'Lp(a) blood test' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: {},
    trend: null, status: 'insufficient-data', rule: '0 obs', framing: 'untested', evaluated_at: '2026-11-19',
  },
]

const rows = classifyRealityRows(entries)
const bands = groupRealityBands(rows)
const execSummary = buildGvrExecutiveSummary(rows)
const singularSummary = buildGvrExecutiveSummary(rows.filter((r) => r.entry.entry_key === 'ldl_prs' || r.entry.entry_key === 'sbp_prs'))
const overRow = rows.find((r) => r.entry.entry_key === 'sbp_prs')
const underRow = rows.find((r) => r.entry.entry_key === 'ldl_prs')

process.stdout.write(JSON.stringify({
  bandSummary: bands.map((b) => ({ key: b.key, title: b.title, keys: b.rows.map((r) => r.entry.entry_key) })),
  execSummary,
  singularSummary,
  overHeadline: buildGvrBrief(overRow.entry, overRow.bucket, overRow.statusLabel).headline,
  underHeadline: buildGvrBrief(underRow.entry, underRow.bucket, underRow.statusLabel).headline,
}))
"""
    )

    check(
        "groupRealityBands separates monitor out of underperforming, preserves UGT1A1 safety guard, and orders all bands cleanly",
        res["bandSummary"] == [
            {"key": "underperforming", "title": "Underperforming your genes", "keys": ["ldl_prs", "ugt1a1_unsafe"]},
            {"key": "overperforming", "title": "Overperforming your genes", "keys": ["sbp_prs"]},
            {"key": "monitor", "title": "High genetic baseline · monitor", "keys": ["vitd_high_val"]},
            {"key": "explains-lab", "title": "Genes explaining a lab", "keys": ["ugt1a1_bilirubin"]},
            {"key": "actionable-med", "title": "Actionable medication genetics", "keys": ["slco1b1_lipids"]},
            {"key": "baseline", "title": "On track with genes", "keys": ["dbp_prs"]},
            {"key": "untested", "title": "Still untested", "keys": ["lpa_variants"]},
        ],
        res["bandSummary"],
    )
    check(
        "executive summary excludes monitor from underperforming count and mentions monitor, explains-lab, meds, and untested separately",
        "beating your genetics on 1 (Systolic BP)" in res["execSummary"]
        and "2 markers are underperforming your genetic baseline" in res["execSummary"]
        and "1 elevated genetic baseline (GC) warrants routine watch" in res["execSummary"]
        and "benign genetic explanation for 1 flagged lab" in res["execSummary"]
        and "1 actionable medication rule" in res["execSummary"]
        and "1 high-prior marker" in res["execSummary"],
        res["execSummary"],
    )
    check(
        "executive summary uses grammatically clean singular verb agreement for 1 underperforming marker",
        "1 marker is underperforming your genetic baseline" in res["singularSummary"]
        and "or need " not in res["singularSummary"],
        res["singularSummary"],
    )
    check(
        "inline brief headlines spell out beating genetic headwind and non-genetic underperformance",
        "Beating a 94th-percentile genetic headwind" in res["overHeadline"]
        and "likely lifestyle or non-genetic drivers" in res["underHeadline"],
        (res["overHeadline"], res["underHeadline"]),
    )


def test_theme_and_wiring_guards() -> None:
    gvr = (SRC / "components/dna/GenesVsRealityCard.tsx").read_text()
    gm = (SRC / "components/genome/GenomeMap.tsx").read_text()
    drawer = (SRC / "components/dna/DnaDrawer.tsx").read_text()

    check(
        "GenesVsRealityCard renders executive summary, performance bands, and positive emerald overperforming framing",
        "data-gvr-executive-summary" in gvr
        and "data-gvr-band=" in gvr
        and "border-emerald-200" in gvr
        and "Underperforming your genes" in gvr
        and "Overperforming your genes" in gvr
        and "isMildBilirubinElevation" in gvr
        and "hasConfirmedNormalContext" in gvr,
    )
    check(
        "GenomeMap wires cluster cross-referencing, wide-spread divergence, and exact sibling selection into PrsDrawerBody",
        "analyzePrsClusterContext(" in gm
        and "data-prs-crossref=" in gm
        and "Wide spread" in gm
        and "selectedGroup.scores.find((s) => s.pgs_id === scoreParam)" in gm
        and "score={selectedScore}" in gm
        and "relatedScores={selectedClusterInfo?.relatedScores ?? []}" in gm
        and "onSelectScore={openScoreById}" in gm,
    )
    check(
        "Zero Tailwind gray-* utilities in modified DNA/Genome files (THEME.md compliance)",
        all("gray-" not in text for text in (gvr, gm, drawer)),
    )


if __name__ == "__main__":
    test_prs_rules_zero_collisions_against_catalog_and_panel()
    test_fallbacks_clusters_and_drawer_rendering()
    test_gvr_performance_bands_executive_summary_and_safety_guards()
    test_theme_and_wiring_guards()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
