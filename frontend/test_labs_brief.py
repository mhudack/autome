#!/usr/bin/env python3
"""Tests for the Labs Calm Brief redesign (`lib/labsBrief.ts` + components):

  * Classifies active flags (H/L/A/critical), improving flags, stale flags,
    and direction-aware in-range drift (including one-sided lower bounds);
  * Strictly gates UGT1A1 Gilbert-pattern bilirubin downgrade on high prior level,
    unit-aware ceiling (umol/L vs mg/dL), total (never direct) bilirubin, and
    recent range-bounded normal liver enzymes;
  * Strictly gates Creatine Kinase contextual classification on single draw,
    verified U/L unit, and < 500 U/L; keeps >= 500 U/L or persistent CK in attention;
  * Never demotes active flags into In range; surfaces critical flags first with
    urgent advice; handles low TSAT and low LDL accurately;
  * Prevents substring cross-contamination and prototype-key collisions;
  * Degrades cleanly with zero DNA priors/insights;
  * Preserves unresolved series unit suppression and Calm Brief UI parity.

`python3 frontend/test_labs_brief.py`.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:260]}"))
    if not cond:
        failures.append(name)


def run_node(entry: str) -> dict:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "bundle.cjs"
        subprocess.run(
            [
                str(ESBUILD), "--bundle", "--format=cjs", "--platform=node",
                "--jsx=automatic", "--loader=tsx", "--log-level=error",
                '--define:import.meta.env={"MODE":"test"}', f"--outfile={out}",
            ],
            input=entry, text=True, check=True, cwd=FRONTEND,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout)


def test_labs_brief_logic() -> None:
    res = run_node(r"""
import { enrichBiomarkers } from './src/lib/labsBrief'
import type { BiomarkerTrend } from './src/hooks/useBloodTests'
import type { PriorPhenotypeEntry } from './src/types'
import type { InsightsResponse } from './src/lib/dnaInsights'

const makePrior = (entry_key: string, prior_label: string, prior_value: PriorPhenotypeEntry['prior_value']): PriorPhenotypeEntry => ({
  entry_key,
  prior_label,
  prior_type: 'pgx+variants',
  prior_value,
  prior_percentile: null,
  prior_tier: 'T1',
  prior_available: true,
  observed: null,
  latest_observed: null,
  trend: null,
  status: 'concordant',
  rule: null,
  framing: null,
  evaluated_at: null,
})

const trends: BiomarkerTrend[] = [
  {
    canonical_id: 'ldl_cholesterol',
    biomarker_name: 'LDL Cholesterol',
    category: 'Lipids',
    unit: 'mmol/L',
    data_points: [
      { result_id: 1, date: '2026-06-01', value: 3.8, flag: 'H', range_low: null, range_high: 2.5 },
      { result_id: 2, date: '2026-11-01', value: 3.2, flag: 'H', range_low: null, range_high: 2.5 },
    ],
  },
  {
    canonical_id: 'transferrin_saturation',
    biomarker_name: 'Transferrin Saturation',
    category: 'Vitamins & Minerals',
    unit: '%',
    data_points: [
      { result_id: 3, date: '2025-09-01', value: 68, flag: 'H', range_low: 20, range_high: 55 },
    ],
  },
  {
    canonical_id: 'alt',
    biomarker_name: 'ALT',
    category: 'Liver',
    unit: 'U/L',
    data_points: [
      { result_id: 4, date: '2025-06-01', value: 18, flag: null, range_low: 10, range_high: 50 },
      { result_id: 5, date: '2026-01-01', value: 30, flag: null, range_low: 10, range_high: 50 },
      { result_id: 6, date: '2026-11-01', value: 44, flag: null, range_low: 10, range_high: 50 },
    ],
  },
  {
    canonical_id: 'ggt',
    biomarker_name: 'GGT',
    category: 'Liver',
    unit: 'U/L',
    data_points: [
      { result_id: 7, date: '2026-11-01', value: 24, flag: null, range_low: null, range_high: 60 },
    ],
  },
  {
    canonical_id: 'bilirubin',
    biomarker_name: 'Bilirubin',
    category: 'Liver',
    unit: 'umol/L',
    data_points: [
      { result_id: 8, date: '2026-06-01', value: 26, flag: 'H', range_low: null, range_high: 13 },
      { result_id: 9, date: '2026-11-01', value: 16, flag: 'H', range_low: null, range_high: 13 },
    ],
  },
  {
    canonical_id: 'creatine_kinase',
    biomarker_name: 'Creatine Kinase',
    category: 'Muscle',
    unit: 'U/L',
    data_points: [
      { result_id: 10, date: '2026-08-01', value: 340, flag: 'H', range_low: 40, range_high: 200 },
    ],
  },
  {
    canonical_id: null,
    biomarker_name: 'Mystery Marker (no unit)',
    category: 'Other',
    unit: 'mg/L',
    unresolved: 'unit missing',
    data_points: [
      { result_id: 11, date: '2026-11-01', value: 5, flag: null, range_low: 1, range_high: 10 },
    ],
  },
]

const priors: PriorPhenotypeEntry[] = [
  makePrior('ugt1a1_bilirubin', 'UGT1A1 (bilirubin clearance)', {
    pgx: { gene: 'UGT1A1', diplotype: '*28/*28', phenotype: 'Poor Metabolizer' },
    level: 'high',
    kind: 'explains',
  }),
  makePrior('slco1b1_lipids', 'SLCO1B1 (statin transport)', {
    pgx: { gene: 'SLCO1B1', diplotype: '*1/*15', phenotype: 'Decreased Function' },
    level: 'high',
    kind: 'medication',
  }),
]

const withDna = enrichBiomarkers(trends, priors, null, '2026-11-01')
const withoutDna = enrichBiomarkers(trends, [], null, '2026-11-01')
const byName = (arr: typeof withDna.items, n: string) => arr.find((i) => i.trend.biomarker_name === n)

// 1. Clinical safety: normal UGT1A1 (*1/*1, level: 'low', kind: 'explains') must NOT downgrade bilirubin
const normalUgtPrior = [
  makePrior('ugt1a1_bilirubin', 'UGT1A1', {
    pgx: { gene: 'UGT1A1', diplotype: '*1/*1', phenotype: 'Normal Metabolizer' },
    level: 'low',
    kind: 'explains',
  }),
]
const normalUgtRes = enrichBiomarkers(trends, normalUgtPrior, null, '2026-11-01')

// 2. Clinical safety: US mg/dL severe bilirubin (10 mg/dL) must stay in attention even with UGT1A1 high prior
const usSevereBili = enrichBiomarkers(
  [
    {
      canonical_id: 'bilirubin',
      biomarker_name: 'Total Bilirubin',
      category: 'Liver',
      unit: 'mg/dL',
      data_points: [{ result_id: 21, date: '2026-11-01', value: 10.0, flag: 'H', range_low: 0.1, range_high: 1.2 }],
    },
    trends[3], // GGT normal
  ],
  priors,
  null,
  '2026-11-01',
)

// 3. Clinical safety: Direct Bilirubin must NEVER downgrade to benign even with UGT1A1
const directBili = enrichBiomarkers(
  [
    {
      canonical_id: null,
      biomarker_name: 'Direct Bilirubin',
      category: 'Liver',
      unit: 'umol/L',
      data_points: [{ result_id: 22, date: '2026-11-01', value: 12, flag: 'H', range_low: null, range_high: 5 }],
    },
    trends[3],
  ],
  priors,
  null,
  '2026-11-01',
)

// 4. Clinical safety: Bilirubin without any liver enzymes OR with elevated canonical alkaline_phosphatase must stay in attention
const biliNoLiver = enrichBiomarkers([trends[4]], priors, null, '2026-11-01')
const biliWithHighAlp = enrichBiomarkers(
  [
    trends[4],
    trends[3], // GGT normal
    {
      canonical_id: 'alkaline_phosphatase',
      biomarker_name: 'Alkaline Phosphatase',
      category: 'Liver',
      unit: 'U/L',
      data_points: [{ result_id: 23, date: '2026-11-01', value: 185, flag: 'H', range_low: 30, range_high: 130 }],
    },
  ],
  priors,
  null,
  '2026-11-01',
)

// 5. Clinical safety: CK >= 500 U/L OR persistent CK across >= 2 draws must stay in attention
const ck600 = enrichBiomarkers(
  [
    {
      canonical_id: 'creatine_kinase',
      biomarker_name: 'Creatine Kinase',
      category: 'Muscle',
      unit: 'U/L',
      data_points: [{ result_id: 30, date: '2026-11-01', value: 600, flag: 'H', range_low: 40, range_high: 200 }],
    },
  ],
  priors,
  null,
  '2026-11-01',
)
const ckPersistent = enrichBiomarkers(
  [
    {
      canonical_id: 'creatine_kinase',
      biomarker_name: 'Creatine Kinase',
      category: 'Muscle',
      unit: 'U/L',
      data_points: [
        { result_id: 31, date: '2026-08-01', value: 320, flag: 'H', range_low: 40, range_high: 200 },
        { result_id: 32, date: '2026-11-01', value: 340, flag: 'H', range_low: 40, range_high: 200 },
      ],
    },
  ],
  priors,
  null,
  '2026-11-01',
)

// 6. Low flags ('L'), Abnormal flags ('A'), Critical flags, and strict '<' / '>' comparators
const flagEdgeCases = enrichBiomarkers(
  [
    {
      canonical_id: 'potassium',
      biomarker_name: 'Potassium',
      category: 'Electrolytes',
      unit: 'mmol/L',
      data_points: [{ result_id: 40, date: '2026-11-01', value: 6.4, flag: 'H', range_low: 3.5, range_high: 5.1, critical: true }],
    },
    {
      canonical_id: 'hemoglobin',
      biomarker_name: 'Hemoglobin',
      category: 'Hematology',
      unit: 'g/dL',
      data_points: [{ result_id: 41, date: '2026-11-01', value: 11.8, flag: 'L', range_low: 13.5, range_high: 17.5 }],
    },
    {
      canonical_id: null,
      biomarker_name: 'ANA Screen',
      category: 'Inflammation',
      unit: null,
      data_points: [{ result_id: 42, date: '2026-11-01', value: 1, flag: 'A', range_low: null, range_high: null }],
    },
    {
      canonical_id: 'transferrin_saturation',
      biomarker_name: 'Transferrin Saturation',
      category: 'Iron',
      unit: '%',
      data_points: [{ result_id: 43, date: '2026-11-01', value: 12, flag: 'L', range_low: 20, range_high: 55 }],
    },
    {
      canonical_id: 'ldl_cholesterol',
      biomarker_name: 'LDL Cholesterol',
      category: 'Lipids',
      unit: 'mmol/L',
      data_points: [{ result_id: 44, date: '2026-11-01', value: 0.8, flag: 'L', range_low: 1.0, range_high: 2.5 }],
    },
    {
      canonical_id: 'non_hdl_cholesterol',
      biomarker_name: 'Non-HDL Cholesterol',
      category: 'Lipids',
      unit: 'mmol/L',
      data_points: [{ result_id: 45, date: '2026-11-01', value: 3.4, flag: 'H', range_low: null, range_high: 3.3 }],
    },
    {
      canonical_id: 'hs_crp',
      biomarker_name: 'hs-CRP',
      category: 'Inflammation',
      unit: 'mg/L',
      data_points: [{ result_id: 46, date: '2026-11-01', value: 3.0, flag: null, range_low: null, range_high: 3.0, range_comparator: '<' }],
    },
  ],
  [],
  null,
  '2026-11-01',
)

// 7. Direction-aware drift: rising HDL / falling LDL must NOT drift; falling eGFR on one-sided '> 60' MUST drift down
const driftCases = enrichBiomarkers(
  [
    {
      canonical_id: 'hdl_cholesterol',
      biomarker_name: 'HDL Cholesterol',
      category: 'Lipids',
      unit: 'mmol/L',
      data_points: [
        { result_id: 50, date: '2025-01-01', value: 1.1, flag: null, range_low: 1.0, range_high: 2.2 },
        { result_id: 51, date: '2026-01-01', value: 1.6, flag: null, range_low: 1.0, range_high: 2.2 },
        { result_id: 52, date: '2026-11-01', value: 2.0, flag: null, range_low: 1.0, range_high: 2.2 },
      ],
    },
    {
      canonical_id: 'ldl_cholesterol',
      biomarker_name: 'LDL Cholesterol',
      category: 'Lipids',
      unit: 'mmol/L',
      data_points: [
        { result_id: 53, date: '2025-01-01', value: 2.4, flag: null, range_low: 1.0, range_high: 2.5 },
        { result_id: 54, date: '2026-01-01', value: 1.6, flag: null, range_low: 1.0, range_high: 2.5 },
        { result_id: 55, date: '2026-11-01', value: 1.15, flag: null, range_low: 1.0, range_high: 2.5 },
      ],
    },
    {
      canonical_id: 'egfr',
      biomarker_name: 'eGFR',
      category: 'Kidney',
      unit: 'mL/min',
      data_points: [
        { result_id: 56, date: '2024-01-01', value: 98, flag: null, range_low: 60, range_high: null, range_comparator: '>' },
        { result_id: 57, date: '2025-06-01', value: 82, flag: null, range_low: 60, range_high: null, range_comparator: '>' },
        { result_id: 58, date: '2026-11-01', value: 68, flag: null, range_low: 60, range_high: null, range_comparator: '>' },
      ],
    },
  ],
  [],
  null,
  '2026-11-01',
)

// 8. Substring non-collision + prototype-property safety ('constructor', 'toString')
const fakeInsights: InsightsResponse = {
  generated_at: '2026-11-01',
  reconciliations: [
    {
      topic: 'glucose',
      label: 'Glucose',
      explanation: 'Fasting glucose reconciliation.',
      labs: [{ marker: 'Fasting Glucose', value: 5.1, unit: 'mmol/L', date: '2026-11-01', flag: null }],
    } as any,
    {
      topic: 'empty',
      label: 'Empty',
      explanation: 'Empty marker should never match.',
      labs: [{ marker: '', value: 1, unit: '', date: '2026-11-01', flag: null }],
    } as any,
  ],
  domains: [
    {
      domain: 'lipids',
      label: 'Lipids',
      insights: [
        {
          id: 99,
          title: 'Non-HDL insight',
          summary: 'Non-HDL summary',
          verdict: 'watch',
          live_measurements: [{ marker: 'Non-HDL Cholesterol', value: 3.5 }],
        } as any,
      ],
    } as any,
  ],
} as any

const collisionRes = enrichBiomarkers(
  [
    {
      canonical_id: 'ast',
      biomarker_name: 'AST',
      category: 'Liver',
      unit: 'U/L',
      data_points: [{ result_id: 60, date: '2026-11-01', value: 22, flag: null, range_low: 10, range_high: 40 }],
    },
    {
      canonical_id: 'hdl_cholesterol',
      biomarker_name: 'HDL Cholesterol',
      category: 'Lipids',
      unit: 'mmol/L',
      data_points: [{ result_id: 61, date: '2026-11-01', value: 1.6, flag: null, range_low: 1.0, range_high: null }],
    },
    {
      canonical_id: null,
      biomarker_name: 'constructor',
      category: 'Other',
      unit: 'U/L',
      data_points: [{ result_id: 62, date: '2026-11-01', value: 10, flag: null, range_low: 0, range_high: 20 }],
    },
    {
      canonical_id: null,
      biomarker_name: 'toString',
      category: 'Other',
      unit: 'U/L',
      data_points: [{ result_id: 63, date: '2026-11-01', value: 10, flag: null, range_low: 0, range_high: 20 }],
    },
  ],
  [],
  fakeInsights,
  '2026-11-01',
)

console.log(JSON.stringify({
  attWithDna: withDna.attention.map((i) => i.trend.biomarker_name),
  expWithDna: withDna.explained.map((i) => i.trend.biomarker_name),
  attWithoutDna: withoutDna.attention.map((i) => i.trend.biomarker_name),
  dnaLinkedCount: withDna.dnaLinkedCount,
  dnaLinkedWithout: withoutDna.dnaLinkedCount,
  altDrifting: byName(withDna.items, 'ALT')?.isDriftingUp,
  altWhy: byName(withDna.items, 'ALT')?.whyCare,
  altMeaning: byName(withDna.items, 'ALT')?.meaning,
  ldlImproving: byName(withDna.items, 'LDL Cholesterol')?.isImprovingFlag,
  ldlHasDna: Boolean(byName(withDna.items, 'LDL Cholesterol')?.dna),
  ldlAdviceCount: byName(withDna.items, 'LDL Cholesterol')?.advice.length,
  ldlHasRecheck: byName(withDna.items, 'LDL Cholesterol')?.advice.some((a) => a.includes('3–6 months')),
  tsatStale: byName(withDna.items, 'Transferrin Saturation')?.isStaleFlag,
  biliFlaggedWithDna: byName(withDna.items, 'Bilirubin')?.isActiveFlag,
  biliFlaggedWithoutDna: byName(withoutDna.items, 'Bilirubin')?.isActiveFlag,
  unresolvedUnit: byName(withDna.items, 'Mystery Marker (no unit)')?.unitDisplay,
  nextDrawIds: withDna.nextDraw.map((x) => x.id),
  normalUgtBiliPriority: byName(normalUgtRes.items, 'Bilirubin')?.priority,
  usSevereBiliPriority: byName(usSevereBili.items, 'Total Bilirubin')?.priority,
  directBiliPriority: byName(directBili.items, 'Direct Bilirubin')?.priority,
  biliNoLiverPriority: byName(biliNoLiver.items, 'Bilirubin')?.priority,
  biliHighAlpPriority: byName(biliWithHighAlp.items, 'Bilirubin')?.priority,
  ck600Priority: ck600.items[0]?.priority,
  ckPersistentPriority: ckPersistent.items[0]?.priority,
  firstAttentionCritical: flagEdgeCases.attention[0]?.trend.biomarker_name,
  potassiumCriticalNote: byName(flagEdgeCases.items, 'Potassium')?.rowNote,
  potassiumAdvice: byName(flagEdgeCases.items, 'Potassium')?.advice[0],
  hbRowNote: byName(flagEdgeCases.items, 'Hemoglobin')?.rowNote,
  anaRowNote: byName(flagEdgeCases.items, 'ANA Screen')?.rowNote,
  lowTsatSummary: byName(flagEdgeCases.items, 'Transferrin Saturation')?.briefSummary,
  lowTsatAdvice: byName(flagEdgeCases.items, 'Transferrin Saturation')?.advice.join(' '),
  lowLdlSummary: byName(flagEdgeCases.items, 'LDL Cholesterol')?.briefSummary,
  nonHdlPriority: byName(flagEdgeCases.items, 'Non-HDL Cholesterol')?.priority,
  hsCrpStrictLtOut: byName(flagEdgeCases.items, 'hs-CRP')?.isActiveFlag,
  driftAttention: driftCases.attention.map((i) => i.trend.biomarker_name),
  egfrDriftDown: byName(driftCases.items, 'eGFR')?.isDriftingDown,
  astDna: byName(collisionRes.items, 'AST')?.dna,
  hdlDna: byName(collisionRes.items, 'HDL Cholesterol')?.dna,
  constructorRole: byName(collisionRes.items, 'constructor')?.role,
  toStringRole: byName(collisionRes.items, 'toString')?.role,
}))
""")

    check("with DNA: LDL, TSAT, and drifting ALT are in Needs attention",
          set(res["attWithDna"]) == {"LDL Cholesterol", "Transferrin Saturation", "ALT"}, res["attWithDna"])
    check("with DNA: Bilirubin (UGT1A1 high prior + normal GGT) and single mild CK move to contextual",
          set(res["expWithDna"]) == {"Bilirubin", "Creatine Kinase"}, res["expWithDna"])
    check("without DNA: Bilirubin moves into Needs attention and stays actively flagged",
          "Bilirubin" in res["attWithoutDna"] and res["biliFlaggedWithoutDna"] is True and res["biliFlaggedWithDna"] is False)
    check("exact DNA-linked count matches LDL + Bilirubin + CK (= 3) and 0 without DNA",
          res["dnaLinkedCount"] == 3 and res["dnaLinkedWithout"] == 0, res["dnaLinkedCount"])
    check("ALT upward drift detected with plain-English whyCare, GGT unit, and trajectory meaning",
          res["altDrifting"] is True and "liver cells" in res["altWhy"].lower() and "18" in res["altMeaning"] and "24 U/L" in res["altMeaning"])
    check("LDL improving flag, SLCO1B1 DNA bridge, and retained 3-6 month recheck bullet",
          res["ldlImproving"] is True and res["ldlHasDna"] is True and res["ldlHasRecheck"] is True)
    check("TSAT stale flag detected", res["tsatStale"] is True)
    check("unresolved series suppresses duplicate unit", res["unresolvedUnit"] == "")
    check("next-draw checklist synthesizes missing Lp(a), fasting TSAT repeat, and rested draw",
          {"prep-lpa", "prep-tsat", "prep-rest"}.issubset(set(res["nextDrawIds"])), res["nextDrawIds"])
    check("normal UGT1A1 (*1/*1) with kind:'explains' does NOT downgrade bilirubin",
          res["normalUgtBiliPriority"] == "attention", res["normalUgtBiliPriority"])
    check("US mg/dL severe bilirubin (10 mg/dL) stays in attention",
          res["usSevereBiliPriority"] == "attention", res["usSevereBiliPriority"])
    check("Direct Bilirubin NEVER downgrades to benign",
          res["directBiliPriority"] == "attention", res["directBiliPriority"])
    check("Bilirubin with no recent liver enzymes OR elevated canonical alkaline_phosphatase stays in attention",
          res["biliNoLiverPriority"] == "attention" and res["biliHighAlpPriority"] == "attention",
          (res["biliNoLiverPriority"], res["biliHighAlpPriority"]))
    check("CK >= 500 U/L and persistent CK stay in attention",
          res["ck600Priority"] == "attention" and res["ckPersistentPriority"] == "attention",
          (res["ck600Priority"], res["ckPersistentPriority"]))
    check("Critical flag sorts first in attention with urgent clinician advice",
          res["firstAttentionCritical"] == "Potassium" and res["potassiumCriticalNote"] == "Critical"
          and "critical" in res["potassiumAdvice"].lower(), res["potassiumAdvice"])
    check("Low ('L') and Abnormal ('A') rowNotes never mislabel as Borderline high",
          res["hbRowNote"] == "Low" and res["anaRowNote"] == "Abnormal",
          (res["hbRowNote"], res["anaRowNote"]))
    check("Low TSAT gets iron-deficiency copy (never 'flagged high' or 'skip iron')",
          "below" in res["lowTsatSummary"].lower() and "skip iron" not in res["lowTsatAdvice"].lower()
          and "ferritin" in res["lowTsatAdvice"].lower(), res["lowTsatSummary"])
    check("Low LDL never says 'above target'",
          "above target" not in res["lowLdlSummary"].lower() and "below" in res["lowLdlSummary"].lower(), res["lowLdlSummary"])
    check("Borderline flagged Non-HDL stays in attention (never demoted to In range)",
          res["nonHdlPriority"] == "attention", res["nonHdlPriority"])
    check("Strict '<' range_comparator flags boundary value (3.0 vs < 3.0)",
          res["hsCrpStrictLtOut"] is True, res["hsCrpStrictLtOut"])
    check("Direction-aware drift ignores rising HDL & falling LDL, flags falling eGFR (> 60)",
          res["driftAttention"] == ["eGFR"] and res["egfrDriftDown"] is True, res["driftAttention"])
    check("No substring cross-contamination (AST != Fasting Glucose, HDL != Non-HDL) and prototype keys safe",
          res["astDna"] is None and res["hdlDna"] is None
          and res["constructorRole"] == "Other" and res["toStringRole"] == "Other",
          (res["astDna"], res["hdlDna"], res["constructorRole"], res["toStringRole"]))


def test_ui_parity() -> None:
    page = (SRC / "pages/BloodTests.tsx").read_text()
    dna_page = (SRC / "pages/DNA.tsx").read_text()
    drawer = (SRC / "components/labs/LabsDrawer.tsx").read_text()
    vis = (SRC / "components/labs/LabsVisuals.tsx").read_text()

    check("BloodTests uses Geist Sans font-body page heading and underline tabs without vertical scrollbar overflow",
          'className="font-body text-2xl' in page and 'role="tablist"' in page and "border-b-2" in page
          and "-mb-px" not in page and "overflow-y-hidden" in page and "[scrollbar-width:none]" in page)
    check("DNA underline tabs avoid -mb-px vertical overflow inside overflow-x-auto",
          "-mb-px" not in dna_page and "overflow-y-hidden" in dna_page and "[scrollbar-width:none]" in dna_page)
    check("BloodTests includes Calm Brief sections, Rows/Charts toggle, and no localStorage PHI",
          'data-labs-section="attention"' in page and "Flagged, with context" in page
          and "For your next blood draw" in page and "Rows" in page and "Charts" in page
          and "localStorage" not in page)
    check("LabsVisuals renders feather-light borderless sparkline and calm monochrome trend chart",
          "export function InlineRangeSpark" in vis and "export function CalmTrendChart" in vis
          and "strokeWidth={1.1}" in vis and "Number.isFinite" in vis)
    check("LabsDrawer uses flush native <dialog> modal with showModal(), closedby fallback, and value_text",
          "<dialog" in drawer and "showModal()" in drawer and "closedBy" in drawer
          and "inset-y-0 right-0" in drawer and "r.value_text" in drawer
          and "What this is &amp; why you care" in drawer and "What your result means" in drawer)


def _run() -> int:
    test_labs_brief_logic()
    test_ui_parity()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
