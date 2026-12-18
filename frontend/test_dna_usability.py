#!/usr/bin/env python3
"""Tests for the DNA synthesis usability & actionability upgrades on the frontend:

  * visibleInsights search, actionableOnly, labLinkedOnly, and hideReviewed filtering;
  * insightReviewKey deterministic 16-hex hashing & findTrackedAction matching;
  * groupInsightsByPriority decision buckets (Needs action, Monitor, Medications, Background, Reviewed);
  * classifyRealityRows ("Genes vs. Reality" scorecard thresholds, /oura BP route,
    Lipoprotein(a) exact biomarker links, /variant/:rsid links, and clinical buckets);
  * resolveDrugQuery brand-name alias expansion & Object.hasOwn prototype safety;
  * isPureNormalPhenotype & isNonNormalGene edge cases (Abnormal, mixed calls, Indeterminate);
  * matchActiveAgainstCpic whole-word boundaries & non-normal gene filtering;
  * InsightRow collapsed summary live-lab (flagged-first) & tracked-action chips, expanded
    + Track action & Mark reviewed controls, formatted live labs, and uncontrolled techRef;
  * Insights.tsx dedicated Medications tab (standalone DrugLookupCard + CpicDiplotypes),
    Insights command bar, GenesVsRealityCard, By domain / By priority view toggle,
    serialized reviewed saves, CpicDiplotypes normal-gene disclosure, print isolation,
    and 1-click early-research reveal;
  * BloodTests.tsx `/blood?biomarker=` URL deep-linking and manual-edit sync.

`python frontend/test_dna_usability.py`.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:250]}"))
    if not cond:
        failures.append(name)


def run_node_bundle(entry_code: str) -> dict:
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
            input=entry_code,
            text=True,
            check=True,
            cwd=FRONTEND,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout)


def test_dna_insights_filters_priority_reality_and_drug_aliases() -> None:
    entry = """
import {
  visibleInsights, hasLabLink, insightReviewKey,
  findTrackedAction, buildTrackedActionTitle, groupInsightsByPriority,
} from './src/lib/dnaInsights'
import { classifyRealityRows } from './src/components/dna/GenesVsRealityCard'
import { resolveDrugQuery, matchActiveAgainstCpic, isNonNormalGene, isPureNormalPhenotype } from './src/components/dna/DrugLookupCard'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { InsightRow } from './src/components/dna/InsightRow'

const DATA = {
  domains: [
    {
      domain: 'medications',
      label: 'Medications',
      insights: [
        {
          id: 1, title: 'Statins and muscle pain', verdict: 'decreased function',
          confidence: 'established', evidence_tier: 'T1', summary: 'Lower dose advised.',
          body: 'SLCO1B1 affects simvastatin clearance.', action: 'Share with doctor before statins.',
          sources: [{ rsid: 'rs4149056', source: 'PharmCAT', detail: 'SLCO1B1' }],
          data_refs: [], live_measurements: [], technical_detail: 'SLCO1B1 *1/*15'
        },
        {
          id: 3, title: 'PPI metabolism', verdict: 'rapid metabolizer',
          confidence: 'likely', evidence_tier: 'T2', summary: 'Faster omeprazole clearance.',
          body: 'CYP2C19 rapid metabolizer.', action: null,
          sources: [{ rsid: 'rs12248560', source: 'PharmCAT', detail: 'CYP2C19' }],
          data_refs: [], live_measurements: [], technical_detail: 'CYP2C19 *1/*17'
        }
      ]
    },
    {
      domain: 'heart-metabolic',
      label: 'Heart & Metabolic',
      insights: [
        {
          id: 2, title: 'Gilbert syndrome', verdict: 'benign slower clearance',
          confidence: 'established', evidence_tier: 'T2', summary: 'Higher bilirubin.',
          body: 'Benign UGT1A1 variant.', action: null,
          sources: [{ rsid: 'rs8175347', source: 'ClinVar', detail: 'UGT1A1' }],
          data_refs: [
            { label: 'Total Bilirubin', path: '/blood?biomarker=Total%20Bilirubin' },
            { label: 'Food log', path: '/food' },
          ],
          live_measurements: [{
            marker: 'Total Bilirubin', value: 2.1, unit: 'mg/dL', flag: 'H',
            date: '2026-09-15', newer_than_insight: true, path: '/blood?biomarker=Total%20Bilirubin'
          }],
          technical_detail: 'UGT1A1 *28/*28 (rs8175347)'
        },
        {
          id: 4, title: 'Normal lipid panel', verdict: 'typical baseline',
          confidence: 'likely', evidence_tier: 'T2', summary: 'Normal baseline lipids.',
          body: 'Tracked on bloods.', action: null,
          sources: [],
          data_refs: [],
          live_measurements: [{
            marker: 'LDL Cholesterol', value: 92, unit: 'mg/dL', flag: null,
            date: '2026-09-15', newer_than_insight: false, path: '/blood?biomarker=LDL%20Cholesterol'
          }],
          technical_detail: null
        }
      ]
    },
    {
      domain: 'traits',
      label: 'Traits',
      insights: [
        {
          id: 5, title: 'Caffeine metabolism', verdict: 'fast metabolizer',
          confidence: 'likely', evidence_tier: 'T2', summary: 'CYP1A2 fast.',
          body: 'Fast caffeine clearance.', action: null,
          sources: [], data_refs: [], live_measurements: [], technical_detail: null
        }
      ]
    }
  ]
}

const byQuery = visibleInsights(DATA, { activeDomain: null, strongOnly: true, highlightId: null, query: 'rs8175347 bilirubin' })
const byAction = visibleInsights(DATA, { activeDomain: null, strongOnly: true, highlightId: null, actionableOnly: true })
const byLab = visibleInsights(DATA, { activeDomain: null, strongOnly: true, highlightId: null, labLinkedOnly: true })

const reviewKey5 = insightReviewKey('Caffeine metabolism')
const reviewKeys = new Set([reviewKey5])
const hiddenRev = visibleInsights(DATA, { activeDomain: null, strongOnly: true, highlightId: null, hideReviewed: true, reviewedKeys: reviewKeys })
const visAll = visibleInsights(DATA, { activeDomain: null, strongOnly: true, highlightId: null })
const priority = groupInsightsByPriority(visAll.domains, { reviewedKeys: reviewKeys })

const trackedHit = findTrackedAction(DATA.domains[0].insights[0], [
  { id: 9, title: 'Share with doctor before statins', insight_title: 'Statins and muscle pain', domain: 'medications', priority: 'high', status: 'open' },
])

const reality = classifyRealityRows([
  // 87th pct with normal labs -> baseline (NOT confirmed-high!)
  {
    entry_key: 'mid87_prs', prior_label: 'Mid 87th PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000099', percentile: 87 } }, prior_percentile: 87, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: { 'LDL-C': { date: '2026-09-15', value: 85, unit: 'mg/dL', low: 0, high: 100 } },
    trend: 'flat', status: 'concordant', rule: 'mid prior', framing: 'normal', evaluated_at: '2026-09-16'
  },
  // 50th pct with flagged BP -> not-the-genes (Elevated · monitor) + /oura route
  {
    entry_key: 'sbp_prs', prior_label: 'Systolic BP PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000301', percentile: 50 } }, prior_percentile: 50, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: { 'systolic BP': { date: '2026-09-15', value: 142, unit: 'mmHg', low: null, high: 130 } },
    trend: 'rising', status: 'concordant', rule: 'mid prior', framing: 'elevated', evaluated_at: '2026-09-16'
  },
  // 94th pct discordant-high -> outperforming
  {
    entry_key: 'ldl_prs', prior_label: 'LDL cholesterol PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000061', percentile: 94 } }, prior_percentile: 94, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: { 'Lp(a)': { date: '2026-09-15', value: 45, unit: 'nmol/L', low: 0, high: 75 } },
    trend: 'flat', status: 'discordant-high', rule: 'high prior, normal', framing: 'monitor', evaluated_at: '2026-09-16'
  },
  // HFE variant-only prior with 1 lab (insufficient-data) -> Needs repeat · high prior + /variant/rs1800562
  {
    entry_key: 'hfe', prior_label: 'HFE C282Y / H63D', prior_type: 'variants',
    prior_value: { sites: [{ rsid: 'rs1800562', name: 'C282Y', status: 'het', genotype: 'G/A', depth: 30, copies: 1, basis: '30x' }] },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: { ferritin: { date: '2026-09-15', value: 180, unit: 'ng/mL', low: 30, high: 300 } },
    trend: 'single reading', status: 'insufficient-data', rule: '1 obs', framing: 'not evaluable', evaluated_at: '2026-09-16'
  },
  // 92nd pct with 0 labs -> Untested · high prior
  {
    entry_key: 'cad_prs', prior_label: 'Coronary artery disease PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000019', percentile: 92 } }, prior_percentile: 92, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: {},
    trend: null, status: 'insufficient-data', rule: '0 obs', framing: 'not evaluable', evaluated_at: '2026-09-16'
  },
])

const expandedReality = classifyRealityRows([
  // UGT1A1 *28/*28 + mild high bilirubin + recent range-bounded normal ALT -> explains-lab
  {
    entry_key: 'ugt1a1_bilirubin', prior_label: 'UGT1A1 (bilirubin clearance)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' }, kind: 'explains', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: {
      'total bilirubin': { date: '2026-11-01', value: 2.1, unit: 'mg/dL', low: 0.1, high: 1.2 },
      ALT: { date: '2026-11-01', value: 22, unit: 'U/L', low: 0, high: 41, context_only: true },
    },
    trend: 'flat', status: 'concordant', rule: 'prior high; last 1 observations out of range (higher)', framing: 'concordant', evaluated_at: '2026-11-02'
  },
  // Safety check 1: UGT1A1 + high bilirubin + ELEVATED ALT must NOT say "Explains lab"
  {
    entry_key: 'ugt1a1_unsafe', prior_label: 'UGT1A1 (elevated ALT)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' }, kind: 'explains', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: {
      'total bilirubin': { date: '2026-11-01', value: 2.4, unit: 'mg/dL', low: 0.1, high: 1.2 },
      ALT: { date: '2026-11-01', value: 98, unit: 'U/L', low: 0, high: 41, context_only: true },
    },
    trend: 'rising', status: 'concordant', rule: 'prior high; last 1 observations out of range (higher)', framing: 'concordant', evaluated_at: '2026-11-02'
  },
  // Safety check 2: UGT1A1 + high bilirubin + NO ALT on record (or unbounded ALT) must NOT say "Explains lab"
  {
    entry_key: 'ugt1a1_no_alt', prior_label: 'UGT1A1 (no ALT)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' }, kind: 'explains', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: {
      'total bilirubin': { date: '2026-11-01', value: 2.1, unit: 'mg/dL', low: 0.1, high: 1.2 },
      ALT: { date: '2026-11-01', value: 150, unit: 'U/L', low: null, high: null, context_only: true },
    },
    trend: 'flat', status: 'concordant', rule: 'prior high; last 1 observations out of range (higher)', framing: 'concordant', evaluated_at: '2026-11-02'
  },
  // Safety check 3: UGT1A1 + severe bilirubin (>4.0 mg/dL / >3x ULN) must NOT say "Explains lab"
  {
    entry_key: 'ugt1a1_severe', prior_label: 'UGT1A1 (severe)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' }, kind: 'explains', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: {
      'total bilirubin': { date: '2026-11-01', value: 5.2, unit: 'mg/dL', low: 0.1, high: 1.2 },
      ALT: { date: '2026-11-01', value: 22, unit: 'U/L', low: 0, high: 41, context_only: true },
    },
    trend: 'rising', status: 'concordant', rule: 'prior high; last 1 observations out of range (higher)', framing: 'concordant', evaluated_at: '2026-11-02'
  },
  // SLCO1B1 *1/*15 + CONTROLLED (normal) LDL-C -> still actionable-med with Check a medication CTA
  {
    entry_key: 'slco1b1_lipids', prior_label: 'SLCO1B1 (statin transport)', prior_type: 'pgx+variants',
    prior_value: { pgx: { gene: 'SLCO1B1', diplotype: '*1/*15', phenotype: 'Decreased Function' }, kind: 'medication', level: 'high', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null,
    latest_observed: { 'LDL-C': { date: '2026-11-01', value: 82, unit: 'mg/dL', low: 0, high: 100 } },
    trend: 'flat', status: 'concordant', rule: 'pharmacogenomic variant; review statin choice and dose', framing: 'pharmacogenomic relevance', evaluated_at: '2026-11-02'
  },
  // LPA variant with 0 labs -> untested with recommended_test + upload CTA, and NO raw '0/1' in priorSummary
  {
    entry_key: 'lpa_variants', prior_label: 'LPA (lipoprotein(a))', prior_type: 'variants',
    prior_value: { sites: [{ rsid: 'rs10455872', name: 'LPA rs10455872', status: 'variant', genotype: '0/1', alleles: 'A/G', depth: 30, copies: 1, basis: '30x' }], level: 'high', direction: 'higher', recommended_test: 'Lp(a) blood test' },
    prior_percentile: null, prior_tier: 'T1', prior_available: true,
    observed: null, latest_observed: {},
    trend: null, status: 'insufficient-data', rule: '0 obs', framing: 'not evaluable', evaluated_at: '2026-11-02'
  },
  // Single-copy MTHFR het (level='low') with 0 labs -> must be EXCLUDED (never 'Untested · high prior')
  {
    entry_key: 'mthfr_het_untested', prior_label: 'MTHFR C677T', prior_type: 'variants',
    prior_value: { sites: [{ rsid: 'rs1801133', name: 'C677T', status: 'variant', genotype: '0/1', alleles: 'G/A', depth: 30, copies: 1, basis: '30x' }], level: 'low', direction: 'higher' },
    prior_percentile: null, prior_tier: 'T2', prior_available: true,
    observed: null, latest_observed: {},
    trend: null, status: 'insufficient-data', rule: '0 observation(s) with a reference range; 1 needed', framing: 'not evaluable', evaluated_at: '2026-11-02'
  },
  // Vitamin D (direction='lower', level='high') with HIGH Vitamin D -> must NOT be 'confirmed-high'
  {
    entry_key: 'vitd_high_val', prior_label: 'GC (Vitamin D binding protein)', prior_type: 'variants',
    prior_value: { sites: [{ rsid: 'rs2282679', name: 'GC', status: 'variant', genotype: '1/1', alleles: 'G/G', depth: 30, copies: 2, basis: '30x' }], level: 'high', direction: 'lower' },
    prior_percentile: null, prior_tier: 'T2', prior_available: true,
    observed: null,
    latest_observed: { 'Vitamin D': { date: '2026-11-01', value: 120, unit: 'ng/mL', low: 30, high: 100 } },
    trend: 'rising', status: 'concordant', rule: 'prior high; mixed recent observations', framing: 'concordant', evaluated_at: '2026-11-02'
  },
])

const aliases = {
  lipitor: resolveDrugQuery('Lipitor'),
  plavix: resolveDrugQuery('Plavix'),
  advil: resolveDrugQuery('Advil'),
  simvastatin: resolveDrugQuery('simvastatin'),
  protoConstructor: resolveDrugQuery('constructor'),
  protoToString: resolveDrugQuery('toString'),
}

const genes = [
  { id: 1, gene: 'SLCO1B1', diplotype: '*1/*15', phenotype: 'Decreased Function', status: 'called' },
  { id: 2, gene: 'CYP2C9', diplotype: '*1/*3', phenotype: 'Intermediate Metabolizer', status: 'called' },
  { id: 3, gene: 'CYP2C19', diplotype: '*1/*1', phenotype: 'Normal Metabolizer', status: 'called' },
  { id: 4, gene: 'CYP2D6', diplotype: '*1/*?', phenotype: 'Indeterminate', status: 'called' },
  { id: 5, gene: 'RYR1', diplotype: null, phenotype: 'Malignant Hyperthermia', status: 'not_callable' },
  { id: 6, gene: 'TPMT', diplotype: '*1/*3A', phenotype: 'Decreased Function; Normal Function', status: 'ambiguous' },
  { id: 7, gene: 'DPYD', diplotype: '*1/*2A', phenotype: 'Abnormal Metabolizer', status: 'called' },
]

const recs = [
  { drug: 'atorvastatin', genes: 'SLCO1B1', classification: 'Moderate', recommendation: 'Monitor closely.' },
  { drug: 'ibuprofen', genes: 'CYP2C9', classification: 'Strong', recommendation: 'Use lowest starting dose.' },
  { drug: 'citalopram', genes: 'CYP2C19', classification: 'Strong', recommendation: 'Initiate therapy with recommended starting dose.' },
  { drug: 'succinylcholine', genes: 'SLCO1B1', classification: 'Strong', recommendation: 'Avoid volatile anesthetics.' },
]

const activeHits = matchActiveAgainstCpic(
  ['Lipitor 10mg', 'Vitamin D3', 'Advil', 'Choline', 'Escitalopram', 'Citalopram'],
  recs,
  genes,
)

const rowHtml = renderToStaticMarkup(
  <MemoryRouter>
    <InsightRow
      insight={DATA.domains[1].insights[0]}
      technicalMode={true}
      domainLabel="Heart & Metabolic"
      reviewed={true}
      onToggleReviewed={() => {}}
    />
  </MemoryRouter>
)

const actionRowHtml = renderToStaticMarkup(
  <MemoryRouter>
    <InsightRow
      insight={DATA.domains[0].insights[0]}
      trackedAction={null}
      onTrackAction={() => {}}
    />
  </MemoryRouter>
)

process.stdout.write(JSON.stringify({
  byQueryIds: byQuery.domains.flatMap(d => d.strong.map(i => i.id)),
  byActionIds: byAction.domains.flatMap(d => d.strong.map(i => i.id)),
  byLabIds: byLab.domains.flatMap(d => d.strong.map(i => i.id)),
  hasLab1: hasLabLink(DATA.domains[0].insights[0]),
  hasLab2: hasLabLink(DATA.domains[1].insights[0]),
  reviewKey5,
  hiddenRevCount: hiddenRev.hiddenReviewed,
  hiddenRevIds: hiddenRev.domains.flatMap(d => d.strong.map(i => i.id)),
  prioritySummary: priority.map(g => ({ key: g.key, ids: g.strong.map(x => x.insight.id) })),
  trackedHitId: trackedHit?.id ?? null,
  actionTitle: buildTrackedActionTitle(DATA.domains[0].insights[0]),
  realitySummary: reality.map(r => ({
    key: r.entry.entry_key, bucket: r.bucket, label: r.statusLabel,
    priorPath: r.priorPath, obsPath: r.observedPath,
  })),
  expandedReality: expandedReality.map(r => ({
    key: r.entry.entry_key, bucket: r.bucket, label: r.statusLabel,
    priorSummary: r.priorSummary,
    priorPath: r.priorPath, obsPath: r.observedPath, contextNote: r.contextNote, actionPath: r.actionPath,
  })),
  aliases,
  nonNormalGenes: genes.filter(isNonNormalGene).map(g => g.gene),
  pureNormalChecks: {
    normal: isPureNormalPhenotype('Normal Metabolizer'),
    likelyNormal: isPureNormalPhenotype('Likely Normal Function'),
    abnormal: isPureNormalPhenotype('Abnormal Metabolizer'),
    mixed: isPureNormalPhenotype('Decreased Function; Normal Function'),
  },
  activeHitsCount: activeHits.length,
  activeHitsDrugs: activeHits.map(h => h.rec.drug),
  rowHtml,
  actionRowHtml,
}))
"""
    r = run_node_bundle(entry)
    check("multi-token search matches rsID + live lab marker", r["byQueryIds"] == [2], r["byQueryIds"])
    check("actionableOnly returns only insights with an action", r["byActionIds"] == [1], r["byActionIds"])
    check("labLinkedOnly returns only insights with live labs or /blood ref", r["byLabIds"] == [2, 4] and not r["hasLab1"] and r["hasLab2"], r)
    check("insightReviewKey produces a deterministic 16-char lowercase hex hash",
          len(r["reviewKey5"]) == 16 and all(c in "0123456789abcdef" for c in r["reviewKey5"]), r["reviewKey5"])
    check("hideReviewed hides reviewed insights and reports hiddenReviewed count",
          r["hiddenRevCount"] == 1 and 5 not in r["hiddenRevIds"], r)
    check("groupInsightsByPriority buckets Needs action (action + flagged lab), Monitor, Medications, Reviewed",
          r["prioritySummary"] == [
              {"key": "needs-action", "ids": [1, 2]},
              {"key": "monitor", "ids": [4]},
              {"key": "medications", "ids": [3]},
              {"key": "reviewed", "ids": [5]},
          ], r["prioritySummary"])
    check("findTrackedAction matches by insight_title", r["trackedHitId"] == 9, r["trackedHitId"])
    check("classifyRealityRows fixes 90th pct threshold, /oura BP route, Lipoprotein(a) link, /variant/ link & Needs repeat",
          r["realitySummary"] == [
              {"key": "sbp_prs", "bucket": "not-the-genes", "label": "Elevated · monitor", "priorPath": "/dna?tab=scores", "obsPath": "/oura"},
              {"key": "ldl_prs", "bucket": "outperforming", "label": "Outperforming genes", "priorPath": "/dna?tab=scores", "obsPath": "/blood?biomarker=Lipoprotein(a)"},
              {"key": "cad_prs", "bucket": "untested", "label": "Untested · high prior", "priorPath": "/dna?tab=scores", "obsPath": None},
              {"key": "hfe", "bucket": "untested", "label": "Needs repeat · high prior", "priorPath": "/variant/rs1800562", "obsPath": "/blood?biomarker=Ferritin"},
              {"key": "mid87_prs", "bucket": "baseline", "label": "In range", "priorPath": "/dna?tab=scores", "obsPath": "/blood?biomarker=LDL%20Cholesterol"},
          ], r["realitySummary"])
    check("classifyRealityRows classifies UGT1A1 safety guards, SLCO1B1 Actionable med, LPA alleles (no 0/1), direction-aware VitD, and excludes low-prior hets",
          r["expandedReality"] == [
              {"key": "slco1b1_lipids", "bucket": "actionable-med", "label": "Actionable · check med",
               "priorSummary": "SLCO1B1 *1/*15 · Decreased Function",
               "priorPath": "/dna?tab=medications", "obsPath": "/blood?biomarker=LDL%20Cholesterol",
               "contextNote": None, "actionPath": "/dna?tab=medications"},
              {"key": "ugt1a1_unsafe", "bucket": "confirmed-high", "label": "Confirmed · monitor",
               "priorSummary": "UGT1A1 *28/*28 · Poor Metabolizer",
               "priorPath": "/dna?tab=medications", "obsPath": "/blood?biomarker=Bilirubin",
               "contextNote": "ALT also flagged", "actionPath": None},
              {"key": "ugt1a1_no_alt", "bucket": "confirmed-high", "label": "Confirmed · monitor",
               "priorSummary": "UGT1A1 *28/*28 · Poor Metabolizer",
               "priorPath": "/dna?tab=medications", "obsPath": "/blood?biomarker=Bilirubin",
               "contextNote": None, "actionPath": None},
              {"key": "ugt1a1_severe", "bucket": "confirmed-high", "label": "Confirmed · monitor",
               "priorSummary": "UGT1A1 *28/*28 · Poor Metabolizer",
               "priorPath": "/dna?tab=medications", "obsPath": "/blood?biomarker=Bilirubin",
               "contextNote": "ALT normal", "actionPath": None},
              {"key": "ugt1a1_bilirubin", "bucket": "explains-lab", "label": "Explains lab",
               "priorSummary": "UGT1A1 *28/*28 · Poor Metabolizer",
               "priorPath": "/dna?tab=medications", "obsPath": "/blood?biomarker=Bilirubin",
               "contextNote": "ALT normal", "actionPath": None},
              {"key": "vitd_high_val", "bucket": "monitor", "label": "Monitor",
               "priorSummary": "GC G/G",
               "priorPath": "/variant/rs2282679", "obsPath": "/blood?biomarker=Vitamin%20D",
               "contextNote": None, "actionPath": None},
              {"key": "lpa_variants", "bucket": "untested", "label": "Untested · high prior",
               "priorSummary": "LPA rs10455872 A/G",
               "priorPath": "/variant/rs10455872", "obsPath": None,
               "contextNote": "Check: Lp(a) blood test", "actionPath": "/upload?type=lab"},
          ], r["expandedReality"])
    check("resolveDrugQuery expands brand aliases and guards Object.prototype keys",
          r["aliases"]["lipitor"]["effective"] == "atorvastatin"
          and r["aliases"]["plavix"]["effective"] == "clopidogrel"
          and r["aliases"]["advil"]["effective"] == "ibuprofen"
          and r["aliases"]["simvastatin"]["aliasOf"] is None
          and r["aliases"]["protoConstructor"]["effective"] == "constructor"
          and r["aliases"]["protoConstructor"]["aliasOf"] is None
          and r["aliases"]["protoToString"]["effective"] == "toString"
          and r["aliases"]["protoToString"]["aliasOf"] is None,
          r["aliases"])
    check("isPureNormalPhenotype rejects Abnormal and mixed Decreased; Normal calls",
          r["pureNormalChecks"] == {"normal": True, "likelyNormal": True, "abnormal": False, "mixed": False},
          r["pureNormalChecks"])
    check("isNonNormalGene keeps mixed/Abnormal calls and excludes Normal, Indeterminate, not_callable",
          r["nonNormalGenes"] == ["SLCO1B1", "CYP2C9", "TPMT", "DPYD"], r["nonNormalGenes"])
    check("matchActiveAgainstCpic enforces whole-word match & skips Normal Metabolizer recs",
          r["activeHitsCount"] == 2 and set(r["activeHitsDrugs"]) == {"atorvastatin", "ibuprofen"},
          r["activeHitsDrugs"])
    check("InsightRow surfaces live lab chip & reviewed metadata on collapsed summary (no nested <a> in <summary>)",
          'data-row="signals"' in r["rowHtml"]
          and "data-summary-lab" in r["rowHtml"]
          and "Reviewed ✓" in r["rowHtml"]
          and "<a " not in r["rowHtml"].split("</summary>")[0],
          r["rowHtml"][:600])
    check("InsightRow renders formatted live lab value, semantic flag label, formatted date & deduped data_refs",
          "data-live-labs" in r["rowHtml"]
          and r["rowHtml"].count("/blood?biomarker=Total%20Bilirubin") == 1
          and 'href="/food"' in r["rowHtml"]
          and "High" in r["rowHtml"]
          and "Sep 15, 2026" in r["rowHtml"]
          and "updated" in r["rowHtml"],
          r["rowHtml"][:600])
    check("InsightRow renders + Track action button and quiet Action metadata when untracked",
          "data-summary-meta" in r["actionRowHtml"]
          and "data-track-action-btn" in r["actionRowHtml"]
          and "+ Track action" in r["actionRowHtml"],
          r["actionRowHtml"][:600])


def test_static_wiring() -> None:
    insights = (SRC / "components/dna/Insights.tsx").read_text()
    row = (SRC / "components/dna/InsightRow.tsx").read_text()
    blood = (SRC / "pages/BloodTests.tsx").read_text()
    drug = (SRC / "components/dna/DrugLookupCard.tsx").read_text()
    cpic = (SRC / "components/genome/CpicDiplotypes.tsx").read_text()

    dna = (SRC / "pages/DNA.tsx").read_text()
    check("DNA.tsx splits Medications into its own top-level tab and routes legacy ?domain=medications there",
          "id: 'medications', label: 'Medications'" in dna
          and "domainParam === 'medications'" in dna
          and "<MedicationsInsightsSection" in dna)
    check("Insights.tsx splits Brief and Medications with embedded DrugLookupCard, collapsed CPIC ref, APOE card, and GenesVsRealityCard",
          "export function AllFindingsSection()" not in insights
          and "export function MedicationsInsightsSection(" in insights
          and "<DrugLookupCard" in insights and "embedded" in insights
          and "<GenesVsRealityCard />" in insights
          and 'data-module="apoe"' in insights
          and 'data-module="cpic-technical-reference"' in insights
          and "<CpicDiplotypes" not in insights
          and 'data-medications-controls' not in insights
          and 'to="/dna?tab=medications"' in insights)
    check("Insights.tsx guards reviewed toggles until preferences load and serializes writes",
          "const canReview = prefsLoaded && !prefsError && prefs != null" in insights
          and "reviewQueueRef" in insights)
    check("Insights.tsx drops legacy By domain/priority and Technical mode bars and syncs URL permalinks",
          "By domain" not in insights
          and "Technical mode" not in insights
          and "openDrawerParams" in insights)
    drawer = (SRC / "components/dna/DnaDrawer.tsx").read_text()
    check("DnaDrawer exposes early-research findings behind a clean collapsible disclosure inside BodySystemDrawerBody",
          "Early research" in drawer and "BodySystemDrawerBody" in drawer)
    check("InsightRow wires technicalMode via uncontrolled techRef (never controlled open=)",
          "if (techRef.current) techRef.current.open = technicalMode" in row
          and "<details ref={techRef}" in row)
    check("CpicDiplotypes collapses clean normal pharmacogenes (excluding chip CYP2D6) inside native <details>",
          "data-cpic-normal-group" in cpic and "normalGenes.length > 0" in cpic
          and "chipNotDetermined" in cpic)
    check("DrugLookupCard includes print-sheet 1-page Clinician PGx summary with IS_NATIVE guard & confirmation notes",
          "data-clinician-pgx-card" in drug and "print-sheet" in drug and "window.print()" in drug
          and "!IS_NATIVE" in drug and "array_unconfirmed" in drug)
    check("BloodTests.tsx reads ?biomarker= and ?q= query params and clears URL params on drawer close",
          "searchParams.get('biomarker')" in blood and "searchParams.get('q')" in blood
          and "next.delete('biomarker')" in blood)


if __name__ == "__main__":
    test_dna_insights_filters_priority_reality_and_drug_aliases()
    test_static_wiring()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
