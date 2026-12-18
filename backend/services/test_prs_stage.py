#!/usr/bin/env python3
"""The PRS stage's pure parts: the PC-regression calibration, the config
hash, portability and coverage flags, the panel config's shape.

    .venv/bin/python backend/services/test_prs_stage.py
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import prs_scoring as P  # noqa: E402
from backend.services import prs_stage as S  # noqa: E402


def test_pc_regression_recovers_a_pc_dependent_mean():
    rng = random.Random(7)
    pcs, scores = {}, {}
    for i in range(600):
        pc = [rng.gauss(0, 1) for _ in range(4)]
        pcs[f"s{i}"] = pc
        scores[f"s{i}"] = 10 + 2.0 * pc[0] - 1.0 * pc[1] + rng.gauss(0, 0.5)
    fit = P.fit_pc_regression(scores, pcs)
    assert fit and abs(fit["beta"][0] - 10) < 0.15 and abs(fit["beta"][1] - 2) < 0.1 and abs(fit["beta"][2] + 1) < 0.1
    # A person at PC1=+2: expected mean 14; a raw score of 14 is the 50th percentile there,
    # although it would be far above the population-wide mean of 10.
    r = P.pc_regression_percentile(fit, [2, 0, 0, 0], 14.0)
    assert abs(r["percentile"] - 50) < 6, r
    assert P.pc_regression_percentile(fit, [2, 0, 0, 0], 15.0)["percentile"] > 90
    assert P.fit_pc_regression({"a": 1.0}, {"a": [0, 0, 0, 0]}) is None, "too few samples"


def test_histogram_and_config_hash():
    h = P.histogram([float(i) for i in range(100)], 25.5, bins=10)
    assert h["user_bin"] == 2 and abs(sum(h["counts"]) - 100) < 0.01 and len(h["edges"]) == 11
    assert P.histogram([], 1.0) is None and P.histogram([1.0, 1.0], 1.0) is None
    a, b = S.config_hash(), S.config_hash()
    assert a == b and len(a) == 16


def test_panel_config_shape():
    cfg = P.panel_config()
    ids = {e["pgs_id"] for e in cfg["scores"]}
    for must in ("PGS000019", "PGS000125", "PGS000035", "PGS000061", "PGS000027", "PGS000714", "PGS000055",
                 "PGS000050", "PGS000350", "PGS002269", "PGS001232", "PGS002012", "PGS000039", "PGS000043"):
        assert must in ids, must
    for e in cfg["scores"]:
        assert e["publication"]["pmid"] and e["publication"]["year"], e["pgs_id"]
        assert "external_validation" in e and "training_ancestry" in e
    assert P.panel_entry("PGS000334")["publication"]["first_author"] == "Zhang Q"


def test_score_result_flags_and_versions():
    art = {"pgs_id": "PGS000050", "trait": "Breast cancer", "category": "clinical", "n_score_variants": 44,
           "n_used": 40, "coverage": 0.9, "reference_panel": "1000G high-coverage 3202",
           "distributions": {"EUR": {"n": 600, "mean": 0.0, "sd": 1.0, "n_distinct": 500,
                                     "sorted_scores": [i / 100 - 3 for i in range(600)]}}}
    sc = {"raw": 1.0, "n_resolved": 36, "n_absent_homref": 20, "n_absent_depth_backed": None,
          "n_mean_substituted": 0, "n_skipped_unalignable": 0, "n_skipped_nocall": 0}
    anc = {"superpopulation": "EUR", "confident": True, "margin": 0.5, "pcs": [0, 0, 0, 0]}
    r = P._score_result(art, sc, "EUR", True, anc)
    assert r["portability_flag"] is True and "EAS" in r["portability_note"], "an EAS-trained score for a EUR genome"
    assert r["coverage_flag"] is True, "36/40 = 0.9 < 0.95"
    assert r["ancestry_method"] == "population-matched" and r["reference_population"] == "1000G EUR"
    assert r["evidence_tier"] in ("T2", "T3") and r["publication"]["pmid"] == 27931260
    assert r["histogram"]["user_bin"] is not None and r["calibrated"]
    probs = S.population_probabilities({"EUR": 1.0, "AFR": 1.5, "EAS": 2.0})
    assert probs["EUR"] > probs["AFR"] > probs["EAS"] and abs(sum(probs.values()) - 1) < 0.01


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
