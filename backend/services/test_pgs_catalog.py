#!/usr/bin/env python3
"""The PGS Catalog selection's pure parts: ancestry class, panel tag,
record parsing, the top-2-per-trait rule with its tie-break, the family
resolution, the trait-coverage picks, and the calculator import's row.

    .venv/bin/python backend/services/test_pgs_catalog.py
"""
from __future__ import annotations

import gzip
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import pgs_catalog as C  # noqa: E402
from backend.services import pgsc_import as I  # noqa: E402
from backend.services.evidence_tiers import tier_prs  # noqa: E402


def _score(pgs_id, efo="EFO_1", gwas=100_000, dev=0, nv=5000, dist=None, method="LDpred2", pub="PGP1", ev=1, cohorts=()):
    return {"id": pgs_id, "name": pgs_id, "trait_efo": [{"id": efo, "label": efo}], "trait_reported": efo,
            "variants_number": nv, "method_name": method, "publication": {"id": pub, "firstauthor": "A B", "PMID": 1},
            "ancestry_distribution": {"gwas": {"dist": dist or {"EUR": 100}, "count": gwas},
                                      "dev": {"dist": dist or {"EUR": 100}, "count": dev} if dev else {},
                                      "eval": {"dist": {"EUR": 100}, "count": ev}},
            "ftp_harmonized_scoring_files": {"GRCh38": {"positions": f"https://x/{pgs_id}_hmPOS_GRCh38.txt.gz"}},
            "samples_variants": [{"sample_number": gwas, "cohorts": [{"name_short": c, "name_full": c} for c in cohorts]}],
            "samples_training": []}


def test_ancestry_class():
    assert C.ancestry_class({"EUR": 100}) == "EUR"
    assert C.ancestry_class({"EUR": 68.6, "EAS": 31.4}) == "multi_incl_EUR"
    assert C.ancestry_class({"MAO": 100}) == "multi_incl_EUR"
    assert C.ancestry_class({"EAS": 95, "EUR": 5}) == "other", "a token EUR share is not multi-ancestry incl. EUR"
    assert C.ancestry_class({"EAS": 100}) == "other"
    assert C.ancestry_class({"NR": 100}) == "NR" and C.ancestry_class({}) == "NR"


def test_panel_for():
    assert C.panel_for("coronary artery disease", ["Cardiovascular disease"]) == "clinical"
    assert C.panel_for("Hiatus hernia", ["Other disease"]) == "screening"
    assert C.panel_for("Hypoglycemia", ["Other trait"]) == "screening", "the catalog's Other trait bucket is not 'fun' by default"
    assert C.panel_for("low density lipoprotein cholesterol measurement", ["Lipid or lipoprotein measurement"]) == "biomarker"
    assert C.panel_for("body height", ["Body measurement"]) == "fun"
    assert C.panel_for("educational attainment", ["Other trait"]) == "fun"


def test_parse_score_uses_training_n_and_eval_count():
    traits = {"EFO_1": {"id": "EFO_1", "label": "type 2 diabetes mellitus", "trait_categories": ["Metabolic disorder"]}}
    r = C.parse_score(_score("PGS1", gwas=0, dev=323_195, ev=3), traits)
    assert r["gwas_n"] == 0 and r["dev_n"] == 323_195 and r["training_n"] == 323_195
    assert r["catalog_eval_count"] == 3 and r["dev_ancestry_class"] == "EUR" and r["panel"] == "clinical"
    assert r["scoring_file_url"].endswith("_hmPOS_GRCh38.txt.gz") and r["trait_name"] == "type 2 diabetes mellitus"


def test_trait_description_from_the_ontology_without_its_source_tag():
    traits = {"EFO_1": {"id": "EFO_1", "label": "abdominal aortic aneurysm",
                        "description": "Enlargement of the abdominal aorta. [NCIT: P378]"}}
    r = C.parse_score(_score("PGS1"), traits)
    assert r["trait_description"] == "Enlargement of the abdominal aorta.", r["trait_description"]
    assert C.parse_score(_score("PGS2", efo="EFO_9"), traits)["trait_description"] is None
    traits["EFO_1"]["description"] = "An  arrhythmia. (CDISC)"
    assert C.parse_score(_score("PGS3"), traits)["trait_description"] == "An arrhythmia."
    traits["EFO_1"]["description"] = "Mean corpuscular hemoglobin (MCH)"
    assert C.parse_score(_score("PGS4"), traits)["trait_description"] == "Mean corpuscular hemoglobin (MCH)"
    snap = C.load_snapshot()
    by_id = {t["id"]: t for t in snap["traits"]}
    described = sum(1 for s in snap["scores"] if C.trait_description(s, by_id))
    assert described > 0.9 * len(snap["scores"]), f"only {described} of {len(snap['scores'])} described"


def test_rule_top_two_per_trait_with_tie_break():
    traits = {"EFO_1": {"id": "EFO_1", "label": "x", "trait_categories": ["Other disease"]}}
    rows = C.parse_snapshot({"scores": [
        _score("PGS1", gwas=900_000), _score("PGS2", gwas=500_000, nv=2000), _score("PGS3", gwas=500_000, nv=9000),
        _score("PGS4", gwas=40_000), _score("PGS5", gwas=900_000, nv=500), _score("PGS6", gwas=900_000, dist={"EAS": 100}),
    ], "traits": list(traits.values())})
    sel = C.rule_selected_ids(rows)
    assert set(sel) == {"PGS1", "PGS3"}, sel
    assert sel["PGS1"] == 1 and sel["PGS3"] == 2, "PGS3 beats PGS2 on n_variants at equal n"


def test_families_and_coverage_picks():
    traits = [{"id": "EFO_1", "label": "schizophrenia", "trait_categories": ["Neurological disorder"]},
              {"id": "MONDO_0005180", "label": "Parkinson disease", "trait_categories": ["Neurological disorder"]}]
    snap = {"scores": [
        _score("PGS002000", pub="PGP000263", method="LDpred2 (bigsnpr)", gwas=0, dev=300_000),
        _score("PGS002001", pub="PGP000263", method="Penalized regression (bigstatsr)", gwas=0, dev=300_000),
        _score("PGS000900", efo="MONDO_0005180", gwas=1_400_000, nv=90),
        _score("PGS000901", efo="MONDO_0005180", gwas=10_000, nv=5000),
        _score("PGS000327", cohorts=("PGC",)),
    ], "traits": traits}
    rows = C.parse_snapshot(snap)
    fam = {m["pgs_id"]: m["family"] for m in C.family_members(rows)}
    assert fam == {"PGS002000": "prive2022-ldpred2", "PGS000327": "pgc"}, fam
    picks = C.coverage_picks(rows, snap, set(C.rule_selected_ids(rows)) | set(fam))
    by = {p["reason"].split(":")[1].split(";")[0].strip(): p for p in picks if p["pgs_id"]}
    assert by["Parkinson disease"]["pgs_id"] == "PGS000900" and "relaxed" in by["Parkinson disease"]["reason"]
    assert all(p["pgs_id"] is None for p in picks if "no catalog trait" in p["reason"])


def test_view_sql_carries_the_rule():
    sql = C.SELECTED_VIEW_SQL
    assert f"training_n >= {C.MIN_TRAINING_N}" in sql and f"n_variants >= {C.MIN_VARIANTS}" in sql
    assert f"rank_in_trait <= {C.PER_TRAIT}" in sql and "'EUR', 'multi_incl_EUR'" in sql
    assert "allow_ancestry_mismatch" in sql and "o.action = 'include'" in sql and "<> 'exclude'" in sql


def test_vendored_snapshot_selects_enough():
    snap = C.load_snapshot()
    rows = C.parse_snapshot(snap)
    rule = C.rule_selected_ids(rows)
    fam = {m["pgs_id"] for m in C.family_members(rows)}
    assert len(rule) >= 150, len(rule)
    assert {"PGS002024", "PGS002023", "PGS002724", "PGS000013"} <= (set(rule) | fam)
    assert "PGS000050" in {x["pgs_id"] for x in C.FORCE_EXCLUDE}
    byid = {r["pgs_id"]: r for r in rows}
    assert byid["PGS000050"]["dev_ancestry_class"] == "other"


def test_import_row_and_tail_flag():
    calc = {"SUM": "1.2", "percentile_MostSimilarPop": "99.4", "Z_MostSimilarPop": "2.6", "MostSimilarPop": "EUR", "Z_norm2": "2.5"}
    match = {"matched": 900, "unmatched": 10, "excluded": 0, "total": 910, "match_rate": 0.989}
    cat = {"trait_name": "x", "panel": "clinical", "training_n": 300_000, "catalog_eval_count": 4,
           "dev_ancestry_class": "EUR", "publication": {"first_author": "A"}, "trait_efo": "EFO_1"}
    r = I.score_row("PGS1", calc, match, cat, "EUR")
    assert r["percentile"] == 99.4 and r["tail_flag"] == I.TAIL_FLAG and r["calibrated"]
    assert r["evidence_tier"] == "T1" and "4 catalog sample sets" in r["tier_rule"]
    assert r["coverage"] == 0.989 and not r["coverage_flag"] and r["n_used"] == 900 and r["absent_as_homref"]
    assert not r["portability_flag"] and r["source"] == "pgsc_calc" and r["panel"] == "clinical"
    r2 = I.score_row("PGS2", {"SUM": "0.1"}, None, {"dev_ancestry_class": "EAS", "training_n": 10_000, "catalog_eval_count": 1}, "EUR")
    assert r2["percentile"] is None and r2["reason"] and not r2["calibrated"] and r2["portability_flag"]
    assert r2["evidence_tier"] == "T3"
    r3 = I.score_row("PGS3", {"SUM": "2.0"}, None, {"dev_ancestry_class": "EUR", "training_n": 200_000, "catalog_eval_count": 2},
                     "EUR", published={"source": "UKB", "cohort": "ukb", "mean": 0, "sd": 1,
                                       "quantiles": {"1": -2.3, "50": 0.0, "99": 2.3}})
    assert r3["ancestry_method"] == "published-reference" and 90 < r3["percentile"] < 99.1 and r3["reference_source"].startswith("UKB")


def test_bare_pgs_id_strips_the_harmonization_suffix():
    assert I.bare_pgs_id("PGS000008_hmPOS_GRCh38") == "PGS000008"
    assert I.bare_pgs_id("PGS002724_hmPOS_GRCh37") == "PGS002724"
    assert I.bare_pgs_id("PGS000008") == "PGS000008"


def test_find_batches_and_readers_against_the_real_pgsc_calc_v2_3_0_shape():
    """pgsc_calc v2.3.0 with --run_ancestry writes <sampleset>_pgs.txt.gz
    (no DENOM/AVG; MostSimilarPop moved to its own file) rather than the
    aggregated_scores.txt.gz this module was first written against —
    found live on 2026-09-27 when the importer's own file-discovery
    turned up nothing. Fixtures below are trimmed copies of the real
    output."""
    import shutil
    import tempfile
    d = tempfile.mkdtemp()
    try:
        score_dir = os.path.join(d, "batch00", "alex", "score")
        match_dir = os.path.join(d, "batch00", "alex", "match")
        os.makedirs(score_dir); os.makedirs(match_dir)
        with gzip.open(os.path.join(score_dir, "alex_pgs.txt.gz"), "wt") as f:
            f.write("sampleset\tFID\tIID\tPGS\tSUM\tZ_MostSimilarPop\tZ_norm1\tZ_norm2\tpercentile_MostSimilarPop\n")
            f.write("alex\tSAMPLE0001\tSAMPLE0001\tPGS000008_hmPOS_GRCh38\t-1.0598\t-2.2\t-2.4\t-2.2\t1.05\n")
            f.write("reference\tHG00096\tHG00096\tPGS000008_hmPOS_GRCh38\t-0.0025\t0.16\t0.18\t0.16\t58.3\n")
        with gzip.open(os.path.join(score_dir, "alex_popsimilarity.txt.gz"), "wt") as f:
            f.write("sampleset\tFID\tIID\tPC1\tPC2\tRF_P_AFR\tRF_P_EUR\tMostSimilarPop\tMostSimilarPop_LowConfidence\n")
            f.write("alex\tSAMPLE0001\tSAMPLE0001\t-11.9\t-44.9\t0.0\t1.0\tEUR\tFalse\n")
            f.write("reference\tHG00096\tHG00096\t-15.4\t-46.3\t0.0\t1.0\tEUR\tFalse\n")
        with open(os.path.join(match_dir, "alex_summary.csv"), "w", newline="") as f:
            f.write("dataset,accession,score_pass,match_status,count\n")
            f.write("alex,PGS000008_hmPOS_GRCh38,true,matched,780\n")
            f.write("alex,PGS000008_hmPOS_GRCh38,true,unmatched,20\n")

        batches = I.find_batches(d)
        assert len(batches) == 1 and batches[0]["sampleset"] == "alex"
        assert batches[0]["aggregated"].endswith("alex_pgs.txt.gz")
        assert batches[0]["popsimilarity"] and batches[0]["popsimilarity"].endswith("alex_popsimilarity.txt.gz")
        assert batches[0]["summary"] and batches[0]["summary"].endswith("alex_summary.csv")

        calc = I.read_aggregated(batches[0]["aggregated"])
        assert list(calc.keys()) == ["PGS000008"], "the reference row must be skipped and the id must be bare"
        assert calc["PGS000008"]["SUM"] == "-1.0598"

        ps = I.read_popsimilarity(batches[0]["popsimilarity"])
        assert list(ps.keys()) == ["SAMPLE0001"]
        assert ps["SAMPLE0001"]["superpopulation"] == "EUR" and ps["SAMPLE0001"]["low_confidence"] is False
        assert ps["SAMPLE0001"]["probabilities"] == {"AFR": 0.0, "EUR": 1.0}
        assert ps["SAMPLE0001"]["pcs"] == [-11.9, -44.9]

        match = I.read_match_summary(batches[0]["summary"])
        assert list(match.keys()) == ["PGS000008"], "accession must also be de-suffixed"
        assert match["PGS000008"]["matched"] == 780 and match["PGS000008"]["total"] == 800
        assert match["PGS000008"]["match_rate"] == 0.975
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_tier_prs_with_eval_count():
    assert tier_prs(200_000, None, eval_count=2)[0] == "T1"
    assert tier_prs(200_000, None, eval_count=1)[0] == "T2"
    assert tier_prs(20_000, None, eval_count=0)[0] == "T3"
    assert tier_prs(200_000, True)[0] == "T1", "the hand-kept flag still works without a count"


def _run():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL {name}: {e!r}")
    return fails


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
