#!/usr/bin/env python3
"""Tests for the DNA Clinical Brief redesign (`lib/dnaBrief.ts` + drawers):

  * Standout deduplication across overlapping stroke/bilirubin/iron topics;
  * Drug-first plain-English Medication profiles (SLCO1B1, UGT1A1, NAT2, VKORC1+CYP4F2, CYP3A4+CYP3A5);
  * Plain-English Polygenic Score explainers with explicit directionality & Health vs Survey separation;
  * Dynamic Genes vs. Reality briefs with history and actionable next steps;
  * Ancestry DeepAncestrySection renders clean 2-column hero cards without redundant top pill.

`python3 frontend/test_dna_brief.py`.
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


def test_dna_brief_logic() -> None:
    res = run_node(r"""
import {
  pickStandoutInsights,
  buildMedicationProfiles,
  explainPrsTrait,
  isBehavioralOrSurveyTrait,
  isSexInapplicableTrait,
  buildGvrBrief,
  formatStarAllele,
} from './src/lib/dnaBrief'

const domains = [
  {
    domain: 'heart-metabolic',
    label: 'Heart & Metabolic',
    insights: [
      { id: 1, title: 'Stroke', verdict: 'higher with family history', confidence: 'preliminary', evidence_tier: 'T1', summary: 'Stroke risk.', body: 'b', action: 'Watch BP', sources: [], live_measurements: [{ marker: 'LDL-C', value: 3.1, flag: 'H', path: '/blood' }] },
      { id: 2, title: 'Ischemic stroke', verdict: 'family history', confidence: 'preliminary', evidence_tier: 'T1', summary: 'Duplicate stroke.', body: 'b', action: 'Watch BP', sources: [], live_measurements: [{ marker: 'LDL-C', value: 3.1, flag: 'H', path: '/blood' }] },
      { id: 3, title: 'Bilirubin', verdict: 'strong genetic tilt toward higher bilirubin', confidence: 'preliminary', evidence_tier: 'T1', summary: 'Gilbert pattern.', body: 'b', action: null, sources: [], live_measurements: [{ marker: 'Bilirubin', value: 14.2, flag: 'H', path: '/blood' }] },
      { id: 4, title: 'Bilirubin and bile-acid handling', verdict: 'variants present', confidence: 'preliminary', evidence_tier: 'T3', summary: 'Extra.', body: 'b', action: null, sources: [], live_measurements: [{ marker: 'Bilirubin', value: 14.2, flag: 'H', path: '/blood' }] },
      { id: 5, title: 'Abdominal aortic aneurysm', verdict: 'higher genetic tilt than more than nine in ten people', confidence: 'preliminary', evidence_tier: 'T1', summary: 'AAA.', body: 'b', action: 'Ultrasound later', sources: [], live_measurements: [] },
    ],
  },
]
const standouts = pickStandoutInsights(domains, [], 7)

const medProfiles = buildMedicationProfiles(
  [
    { gene: 'SLCO1B1', diplotype: '*1/*15', phenotype: 'Decreased Function', status: 'called' },
    { gene: 'NAT2', diplotype: '*6/*6', phenotype: 'Poor Metabolizer', status: 'called' },
    { gene: 'VKORC1', diplotype: 'rs9923231 reference (C)/rs9923231 variant (T)', phenotype: '', status: 'called' },
    { gene: 'CYP4F2', diplotype: '*1/*4', phenotype: '', status: 'called' },
    { gene: 'CYP3A4', diplotype: '*1/*22', phenotype: 'Intermediate Metabolizer', status: 'called' },
    { gene: 'CYP3A5', diplotype: '*3/*3', phenotype: 'Poor Metabolizer', status: 'called' },
    { gene: 'DPYD', diplotype: '*1/*1', phenotype: 'Normal Metabolizer', status: 'called' },
  ],
  [
    { drug: 'simvastatin', source: 'CPIC', classification: 'Strong', recommendation: 'Use alternative statin.', implications: 'Higher myopathy risk.', genes: 'SLCO1B1' },
    { drug: 'hydralazine', source: 'CPIC', classification: 'Strong', recommendation: 'Start low at 40-75 mg.', implications: 'Slow acetylation.', genes: 'NAT2' },
  ],
)

const vel = explainPrsTrait({ pgs_id: 'PGS001957', trait: 'velocity of sound measurement', percentile: 91, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' })
const eye = explainPrsTrait(
  { pgs_id: 'PGS001373', trait: 'eye measurement', percentile: 97, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' },
  [
    { pgs_id: 'PGS001373', trait: 'eye measurement', percentile: 97, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' },
    { pgs_id: 'PGS002140', trait: 'eye measurement', percentile: 39, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' },
  ],
)
const kids = explainPrsTrait({ pgs_id: 'PGS002309', trait: 'number of children ever born measurement', percentile: 98, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' })
const selfHarm = explainPrsTrait({ pgs_id: 'PGS002222', trait: 'Self-injurious behavior', percentile: 94, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' })
const qrs = explainPrsTrait({ pgs_id: 'PGS001948', trait: 'QRS duration', percentile: 100, calibrated: true, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR' })

const gvrBrief = buildGvrBrief(
  {
    entry_key: 'ldl_prs', prior_label: 'LDL cholesterol PRS', prior_type: 'prs',
    prior_value: { prs: { pgs_id: 'PGS000061', percentile: 46 }, recommended_test: 'Lipid panel (LDL-C, ApoB)' },
    prior_percentile: 46, prior_tier: 'T1', prior_available: true,
    observed: { 'LDL-C': [{ date: '2026-11-18', value: 3.11, unit: 'mmol/L', low: null, high: 2.5 }, { date: '2026-05-01', value: 2.8, unit: 'mmol/L', low: null, high: 2.5 }] },
    latest_observed: { 'LDL-C': { date: '2026-11-18', value: 3.11, unit: 'mmol/L', low: null, high: 2.5 } },
    trend: 'rising', status: 'concordant', rule: null, framing: null, evaluated_at: null,
  },
  'not-the-genes',
  'Elevated · monitor',
)

process.stdout.write(JSON.stringify({
  standoutTitles: standouts.map(s => s.title),
  medIds: medProfiles.map(m => m.id),
  medHeadlines: medProfiles.map(m => m.drugHeadline),
  vkorc1Fmt: formatStarAllele('rs9923231 reference (C)/rs9923231 variant (T)'),
  vel, eye, kids, selfHarm, qrs,
  eyeIsSurvey: isBehavioralOrSurveyTrait({ trait: 'eye measurement', category: 'biomarker' }),
  qrsIsSurvey: isBehavioralOrSurveyTrait({ trait: 'QRS duration', category: 'biomarker' }),
  menstrualInapplicableXY: isSexInapplicableTrait('menstrual cycle attribute', 'XY'),
  prostateInapplicableXX: isSexInapplicableTrait('benign prostatic hyperplasia', 'XX'),
  gvrBrief,
}))
""")

    check("standout deduplication collapses duplicate stroke and bilirubin rows",
          len(res["standoutTitles"]) == 3 and "Abdominal aortic aneurysm" in res["standoutTitles"],
          res["standoutTitles"])
    check("medication profiles group VKORC1+CYP4F2 and CYP3A4+CYP3A5 and exclude normal DPYD",
          res["medIds"] == ["statins", "nat2-acetylator", "warfarin", "cyp3a"],
          res["medIds"])
    check("medication profile headlines lead with real drugs, not raw NAT2/CYP3A5 acronyms",
          any("Hydralazine" in h for h in res["medHeadlines"]) and any("Statins" in h for h in res["medHeadlines"]),
          res["medHeadlines"])
    check("formatStarAllele compacts verbose PharmCAT rsID strings",
          res["vkorc1Fmt"] == "C/T (rs9923231)", res["vkorc1Fmt"])
    check("velocity of sound is translated to Heel bone ultrasound speed with explicit direction",
          "bone" in res["vel"]["displayName"].lower() and "Denser" in res["vel"]["dirLabel"], res["vel"])
    check("eye measurement flags ambiguous catalog bucket and notes sibling spread (39th to 97th)",
          "Ambiguous" in res["eye"]["dirLabel"] and "39th to 97th" in res["eye"]["yourContext"], res["eye"])
    check("number of children states explicit direction (MORE children)",
          "MORE children" in res["kids"]["dirLabel"], res["kids"])
    check("Self-injurious behavior explicitly distinguishes survey self-harm items from recklessness",
          "NOT about physical recklessness" in res["selfHarm"]["whatItMeans"], res["selfHarm"])
    check("QRS duration explains ECG ventricular contraction wave",
          "ECG" in res["qrs"]["displayName"] and "ventricles" in res["qrs"]["whatItMeans"], res["qrs"])
    check("survey vs health classification separates eye measurement from QRS duration",
          res["eyeIsSurvey"] is True and res["qrsIsSurvey"] is False)
    check("sex-specific trait filtering matches XY and XX dynamically",
          res["menstrualInapplicableXY"] is True and res["prostateInapplicableXX"] is True)
    check("GVR brief produces chronological history and concrete advice",
          len(res["gvrBrief"]["history"]) == 2 and len(res["gvrBrief"]["advice"]) >= 2, res["gvrBrief"])


def test_ancestry_no_redundant_pill() -> None:
    anc = (SRC / "components/genome/Ancestry.tsx").read_text()
    gm = (SRC / "components/genome/GenomeMap.tsx").read_text()
    dna = (SRC / "pages/DNA.tsx").read_text()
    ins = (SRC / "components/dna/Insights.tsx").read_text()
    check("Ancestry places JourneyTimeline directly under DeepAncestrySection (no redundant top summary pill)",
          anc.index("<DeepAncestrySection />") < anc.index("<JourneyTimeline") < anc.index("<GeneticPlacementSection"))
    check("DeepAncestrySection renders 2-column Maternal/Paternal cards with Ashkenazi HV1b2 & Polish R-Y2905 badges",
          "Ashkenazi Jewish founder" in gm and "Polish West Slavic" in gm and "grid-cols-1 lg:grid-cols-2" in gm)
    check("DNA.tsx exposes genome tabs strictly in order (Polygenic Scores, Medications, Ancestry, Browser — insights moved to /insights)",
          "id: 'findings'" not in dna
          and "label: 'All findings'" not in dna
          and "id: 'insights'" not in dna
          and "id: 'browse', label: 'Browser'" in dna
          and "id: 'scores', label: 'Polygenic Scores'" in dna
          and "id: 'medications', label: 'Medications'" in dna
          and "id: 'ancestry', label: 'Ancestry'" in dna
          and dna.index("id: 'scores', label: 'Polygenic Scores'")
          < dna.index("id: 'medications', label: 'Medications'")
          < dna.index("id: 'ancestry', label: 'Ancestry'")
          < dna.index("id: 'browse', label: 'Browser'")
          and "GenomeLabsBriefCard" not in dna
          and "<InsightsSection" not in dna
          and "briefMode" not in ins
          and "Technical mode" not in ins
          and "By domain" not in ins
          and "Regenerate" not in ins)
    check("APOE renders as a regular card in Band 1 (no floating APOE pill) and drawers sync URL permalinks",
          'data-module="apoe"' in ins
          and "ApoeDrawerBody" in ins
          and "openDrawerParams({ finding:" in ins
          and "openDrawerParams({ system:" in ins
          and "openDrawerParams({ apoe: '1' })" in ins)
    check("Legacy DnaOverviewSlab and dead Medications Technical mode controls are completely removed",
          "DnaOverviewSlab" not in ins and "data-medications-controls" not in ins and "<CpicDiplotypes" not in ins)
    check("Polygenic scores removes duplicate heading and per-page search/filter bars (unified via global search)",
          "Polygenic scores</h2>" not in gm and ">Notable<" not in gm and ">A–Z<" not in gm
          and 'type="search"' not in gm and "High tail" not in gm)
    check("Per-page search bars are removed across DNA, Insights, and Polygenic Scores",
          'type="search"' not in dna and 'type="search"' not in ins and 'type="search"' not in gm
          and "DNA_SEARCH_CLS" not in dna and "DNA_SEARCH_CLS" not in ins and "DNA_SEARCH_CLS" not in gm)
    check("Ancestry GeneticPlacementSection uses Deep Pine You marker and nearest-row highlight",
          "stroke-emerald-800" in anc and "bg-emerald-50/70" in anc and "WHOLE-GENOME PLACEMENT" in anc.upper())
    check("DNA.tsx keeps fixed-height header and all 4 tabs share the same section intro rhythm",
          "sm:min-h-[68px]" in dna
          and "Health &amp; trait scores" in gm
          and "Deep lineages &amp; whole-genome placement" in gm)


if __name__ == "__main__":
    test_dna_brief_logic()
    test_ancestry_no_redundant_pill()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
