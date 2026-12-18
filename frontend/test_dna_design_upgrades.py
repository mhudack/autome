#!/usr/bin/env python3
"""Tests for the DNA page bug fixes and design upgrades:

  - DNA.tsx derives activeTab and activeSource from searchParams so in-page
    ?tab= links switch tabs immediately without remounting;
  - ClinicalFindings.tsx aligns its Tier header column with TierBadge and
    stacks rows below lg;
  - CpicDiplotypes.filterCpic filters by drug name (via recommendations),
    gene symbol, diplotype, or phenotype while keeping all genes on empty query;
  - GenomeMap.sortTraitGroups orders Notable first (elevated context, then
    distance from 50th percentile, uncalibrated last) and supports A-Z;
  - PercentileTrack draws a 50% midpoint hairline;
  - Ancestry surfaces the closest reference group in plain English.

`python frontend/test_dna_design_upgrades.py`.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:300]}'}")
    if not cond:
        failures.append(name)


def run_node(entry):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "check.cjs"
        subprocess.run(
            [str(esbuild), "--bundle", "--format=cjs", "--platform=node", "--jsx=automatic",
             "--loader=tsx", "--log-level=error", '--define:import.meta.env={"MODE":"test"}',
             f"--outfile={out}"],
            input=entry, text=True, check=True, cwd=FRONTEND,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
    return json.loads(res.stdout)


def test_dna_tab_sync():
    dna = (SRC / "pages/DNA.tsx").read_text()
    check("DNA.tsx derives activeTab directly from searchParams (no stale useState)",
          "const activeTab: MainTab =" in dna and "setActiveTab" not in dna)
    check("DNA.tsx derives activeSource from searchParams",
          "const activeSource: SourceTab = SOURCE_IDS.has(param as SourceTab) ? (param as SourceTab) : lastSource" in dna)


def test_clinical_findings_layout():
    cf = (SRC / "pages/ClinicalFindings.tsx").read_text()
    i_hdr = cf.index("const header = (")
    hdr = cf[i_hdr:cf.index("\n  )\n", i_hdr)]
    check("ClinicalFindings header wraps below lg", "flex flex-wrap lg:flex-nowrap" in hdr)
    check("ClinicalFindings header includes the w-10 Tier column before Significance",
          0 < hdr.find("lg:w-10 shrink-0\">Tier") < hdr.find('label="Significance"'))
    check("ClinicalFindings uses useNarrow('lg') and phone row height",
          "useNarrow('lg')" in cf and "rowHeight={narrow ? CLINICAL_ROW_NARROW : CLINICAL_ROW}" in cf)


def test_cpic_drug_search():
    res = run_node(
        'import { filterCpic } from "./src/components/genome/CpicDiplotypes"\n'
        'const genes = [\n'
        '  { id: 1, gene: "SLCO1B1", diplotype: "*1/*15", phenotype: "Decreased Function", status: "called" },\n'
        '  { id: 2, gene: "CYP2C19", diplotype: "*1/*2", phenotype: "Intermediate Metabolizer", status: "called" },\n'
        '  { id: 3, gene: "DPYD", diplotype: "*1/*1", phenotype: "Normal Metabolizer", status: "called" },\n'
        ']\n'
        'const recs = [\n'
        '  { drug: "simvastatin", source: "CPIC", classification: "Strong", recommendation: "Use lower dose", implications: null, genes: "SLCO1B1" },\n'
        '  { drug: "clopidogrel", source: "CPIC", classification: "Strong", recommendation: "Alternative therapy", implications: null, genes: "CYP2C19" },\n'
        ']\n'
        'const out = {\n'
        '  empty: filterCpic(genes, recs, ""),\n'
        '  drug: filterCpic(genes, recs, "statin"),\n'
        '  gene: filterCpic(genes, recs, "cyp2c19"),\n'
        '  pheno: filterCpic(genes, recs, "decreased"),\n'
        '  miss: filterCpic(genes, recs, "warfarin"),\n'
        '}\n'
        'process.stdout.write(JSON.stringify({\n'
        '  emptyGenes: out.empty.genes.map(g => g.gene),\n'
        '  emptyRecs: out.empty.recommendations.length,\n'
        '  drugGenes: out.drug.genes.map(g => g.gene),\n'
        '  drugRecs: out.drug.recommendations.map(r => r.drug),\n'
        '  geneGenes: out.gene.genes.map(g => g.gene),\n'
        '  geneRecs: out.gene.recommendations.map(r => r.drug),\n'
        '  phenoGenes: out.pheno.genes.map(g => g.gene),\n'
        '  missGenes: out.miss.genes.length,\n'
        '  missRecs: out.miss.recommendations.length,\n'
        '}))\n'
    )
    check("empty query keeps all genes and hides standalone rec rows",
          res["emptyGenes"] == ["SLCO1B1", "CYP2C19", "DPYD"] and res["emptyRecs"] == 0, res)
    check("drug query ('statin') matches simvastatin rec and surfaces SLCO1B1",
          res["drugGenes"] == ["SLCO1B1"] and res["drugRecs"] == ["simvastatin"], res)
    check("gene query ('cyp2c19') matches CYP2C19 and its clopidogrel rec",
          res["geneGenes"] == ["CYP2C19"] and res["geneRecs"] == ["clopidogrel"], res)
    check("phenotype query ('decreased') matches SLCO1B1",
          res["phenoGenes"] == ["SLCO1B1"], res)
    check("unmatched query returns empty",
          res["missGenes"] == 0 and res["missRecs"] == 0, res)


def test_prs_sort_and_track():
    res = run_node(
        'import { sortTraitGroups } from "./src/components/genome/GenomeMap"\n'
        'const g = (trait, pgs_id, percentile, calibrated = true, tier = "T1") => ({\n'
        '  key: trait.toLowerCase(), trait, description: null,\n'
        '  scores: [{ pgs_id, trait, calibrated, percentile, evidence_tier: tier }],\n'
        '})\n'
        'const groups = [\n'
        '  g("Asthma", "PGS1", 52),\n'
        '  g("Uncalibrated", "PGS2", null, false),\n'
        '  g("Low tail", "PGS3", 8),\n'
        '  g("High score", "PGS4", 92),\n'
        '  g("Contextualized", "PGS5", 91),\n'
        ']\n'
        'const ctx = { PGS5: { condition: "Contextualized" } }\n'
        'process.stdout.write(JSON.stringify({\n'
        '  notable: sortTraitGroups(groups, "notable", ctx).map(x => x.trait),\n'
        '  alpha: sortTraitGroups(groups, "alpha", ctx).map(x => x.trait),\n'
        '}))\n'
    )
    check("Notable puts elevated clinical context first, then extremity (high beats low on tie), uncalibrated last",
          res["notable"] == ["Contextualized", "High score", "Low tail", "Asthma", "Uncalibrated"], res)
    check("Alpha sorts alphabetically",
          res["alpha"] == ["Asthma", "Contextualized", "High score", "Low tail", "Uncalibrated"], res)

    gm = (SRC / "components/genome/GenomeMap.tsx").read_text()
    check("PercentileTrack renders a 50% midpoint hairline", "style={{ left: '50%' }}" in gm)


def test_overview_and_ancestry():
    ins = (SRC / "components/dna/Insights.tsx").read_text()
    check("Insights drops legacy DnaOverviewSlab and mounts Clinical Brief standouts + body-system directory",
          'data-summary="dna-overview"' not in ins
          and "<DnaOverviewSlab" not in ins
          and 'data-module="clinical-brief-standouts"' in ins
          and 'data-module="body-system-directory"' in ins)
    drawer = (SRC / "components/dna/DnaDrawer.tsx").read_text()
    check("BodySystemDrawerBody separates Early research cleanly behind a collapsible disclosure",
          "Early research" in drawer and "<details" in drawer)

    anc = (SRC / "components/genome/Ancestry.tsx").read_text()
    check("Ancestry surfaces plain-English nearest reference group",
          "Closest reference group:" in anc)
    check("Ancestry no longer depends on cramped Recharts ScatterChart",
          "ScatterChart" not in anc and "computePlacementLayout" in anc)

    # Verify computePlacementLayout on the real 1000 Genomes centroids across
    # tight collision scenarios (You on EUR, between SAS & AMR, on EAS, on AFR).
    res = run_node(
        'import { computePlacementLayout } from "./src/components/genome/Ancestry"\n'
        'const centroids = {\n'
        '  EUR: [-6.487, -7.25],\n'
        '  AFR: [15.73, 0.24],\n'
        '  EAS: [-6.764, 10.742],\n'
        '  SAS: [-5.711, -1.389],\n'
        '  AMR: [-5.206, -2.193],\n'
        '}\n'
        'const cases = [\n'
        '  ["eur", [-6.49, -7.25]],\n'
        '  ["sas_amr", [-5.45, -1.80]],\n'
        '  ["eas", [-6.76, 10.74]],\n'
        '  ["afr", [15.73, 0.24]],\n'
        ']\n'
        'const results = cases.map(([name, you]) => {\n'
        '  const L = computePlacementLayout(centroids, you)\n'
        '  const pts = L.points\n'
        '  let labelOverlaps = 0\n'
        '  let outOfBounds = 0\n'
        '  for (let i = 0; i < pts.length; i++) {\n'
        '    const a = pts[i].box\n'
        '    if (a.x1 < L.plot.left || a.x2 > L.plot.right || a.y1 < L.plot.top || a.y2 > L.plot.bottom) outOfBounds++\n'
        '    for (let j = i + 1; j < pts.length; j++) {\n'
        '      const b = pts[j].box\n'
        '      const ox = Math.max(0, Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1))\n'
        '      const oy = Math.max(0, Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1))\n'
        '      if (ox * oy > 0) labelOverlaps++\n'
        '    }\n'
        '  }\n'
        '  const eur = pts.find(p => p.key === "EUR")\n'
        '  const afr = pts.find(p => p.key === "AFR")\n'
        '  const eas = pts.find(p => p.key === "EAS")\n'
        '  const scaleX = Math.abs((afr.px - eur.px) / (afr.x - eur.x))\n'
        '  const scaleY = Math.abs((eas.py - eur.py) / (eas.y - eur.y))\n'
        '  return { name, labelOverlaps, outOfBounds, isotropic: Math.abs(scaleX - scaleY) < 1e-6 }\n'
        '})\n'
        'process.stdout.write(JSON.stringify(results))\n'
    )
    for row in res:
        check(f"placement ({row['name']}): zero label overlaps, inside bounds, isotropic scale",
              row["labelOverlaps"] == 0 and row["outOfBounds"] == 0 and row["isotropic"], row)


def test_all_scores_room_and_deferred_posthog():
    gm = (SRC / "components/genome/GenomeMap.tsx").read_text()
    check("All scores uses spacious rows/grid (no cramped xl:grid-cols-3)",
          "xl:grid-cols-3" not in gm)
    check("Polygenic scores use plain-English explainers, health-only default, and slide-over Explain drawer",
          "line-clamp-2" not in gm
          and "explainPrsTrait(" in gm
          and "isBehavioralOrSurveyTrait(" in gm
          and "Full explanation →" in gm
          and "<PrsDrawerBody" in gm)

    an = (SRC / "lib/analytics.ts").read_text()
    check("withPh defers non-urgent calls via scheduleLoad instead of eager load()",
          "if (urgent) void load()" in an and "else scheduleLoad()" in an)
    check("track passes beacon flag as urgent",
          "Boolean(opts.beacon)" in an)


def _run():
    test_dna_tab_sync()
    test_clinical_findings_layout()
    test_cpic_drug_search()
    test_prs_sort_and_track()
    test_overview_and_ancestry()
    test_all_scores_room_and_deferred_posthog()


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
