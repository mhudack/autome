#!/usr/bin/env python3
"""PRS and ancestry on a genotyping-array genome (HUD-29, spec §2.5, §4.5).

With an array as the primary genome an absent score site is not assayed,
never homozygous reference: it is mean-substituted when the frequency is
known, else skipped, and counted. Coverage is reported two ways — sites
with a call ÷ sites scored, and Σ|β| over those ÷ Σ|β| — and a percentile
is published only when both reach 80%. A whole genome is scored exactly as
before. No database: the scorer's pure parts, and infer_ancestry with the
panel and the calls stubbed.

    .venv/bin/python backend/services/test_prs_array.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import prs_scoring as S  # noqa: E402


def _site(pos, weight=1.0):
    return {"chrom": "chr1", "pos": pos, "ref": "C", "effect": "T", "other": "C", "weight": weight}


ART = {"variants": [_site(10, 4.0), _site(20), _site(30), _site(40), _site(50, 2.0)],
       "effect_allele_freq": {"chr1:30": 0.5}}
CALLS = {"chr1:10": ("C", "T", "0/1"),     # a call
         "chr1:20": ("C", ".", "0/0")}     # an array reference call: alt '.', dose 0


def test_wgs_reads_absence_as_reference_as_before():
    sc = S._score_one(CALLS, ART)
    assert sc["raw"] == 4.0 and sc["n_resolved"] == 5 and sc["n_absent_homref"] == 3, sc
    assert sc["n_not_assayed"] == 0
    assert sc["n_called"] == 2 and sc["weight_called"] == 5.0 and sc["weight_total"] == 9.0


def test_array_absence_is_not_assayed_never_reference():
    sc = S._score_one(CALLS, ART, absent_as_homref=False)
    assert sc["n_absent_homref"] == 0, "nothing is read as reference"
    assert sc["n_not_assayed"] == 3
    assert sc["n_mean_substituted"] == 1, "chr1:30 has a frequency: 2 x 0.5 x 1.0"
    assert abs(sc["raw"] - (4.0 + 1.0)) < 1e-9, sc
    assert sc["n_resolved"] == 2 and sc["n_called"] == 2
    assert sc["weight_called"] == 5.0 and sc["weight_total"] == 9.0


def test_an_array_reference_call_is_dose_zero():
    sc = S._score_one({"chr1:10": ("C", ".", "0/0")}, {"variants": [_site(10)], "effect_allele_freq": {}},
                      absent_as_homref=False)
    assert sc["raw"] == 0.0 and sc["n_called"] == 1 and sc["n_resolved"] == 1


def _dist(scores):
    scores = sorted(scores)
    mean = sum(scores) / len(scores)
    sd = (sum((x - mean) ** 2 for x in scores) / len(scores)) ** 0.5
    return {"n": len(scores), "mean": mean, "sd": sd, "sorted_scores": scores}


def _art():
    return {"pgs_id": "PGS0", "trait": "t", "category": "clinical", "n_score_variants": 10,
            "n_used": 10, "coverage": 1.0,
            "distributions": {"EUR": _dist([float(i) for i in range(100)]), "ALL": _dist([0.0] * 100)}}


def _sc(n_called, weight_called, weight_total=100.0):
    return {"raw": 60.0, "n_resolved": n_called, "n_absent_homref": 0, "n_mean_substituted": 0,
            "n_skipped_unalignable": 0, "n_skipped_nocall": 0, "n_not_assayed": 10 - n_called,
            "n_called": n_called, "weight_called": weight_called, "weight_total": weight_total}


ANC = S._ancestry_result("EUR", 1.0, 2.0, [0.0] * 10, 887, 0, 887)


def test_array_percentile_needs_both_coverages_at_80_percent():
    ok = S._score_result(_art(), _sc(9, 85.0), "EUR", True, ANC, absent_as_homref=False)
    assert ok["percentile"] == 60.5 and ok["calibrated"] and ok["coverage_gate_passed"] is True, ok
    assert ok["site_coverage"] == 0.9 and ok["weight_coverage"] == 0.85
    assert ok["absent_as_homref"] is False
    assert ok["coverage_label"] == "Array · 90% of score sites, 85% of score weight assayed"

    low_sites = S._score_result(_art(), _sc(7, 95.0), "EUR", True, ANC, absent_as_homref=False)
    assert low_sites["percentile"] is None and not low_sites["calibrated"] and low_sites["z"] is None
    assert low_sites["coverage_gate_passed"] is False and low_sites["histogram"] is None
    assert "7 of 10 score sites assayed" in low_sites["reason"] and "80%" in low_sites["reason"]
    assert low_sites["coverage_label"] == ("Array · 70% of score sites, 95% of score weight assayed"
                                           " · not computed below 80%"), low_sites["coverage_label"]
    assert low_sites["raw"] == 60.0, "the raw score stays"

    low_weight = S._score_result(_art(), _sc(9, 50.0), "EUR", True, ANC, absent_as_homref=False)
    assert low_weight["percentile"] is None and low_weight["coverage_gate_passed"] is False


def test_array_ancestry_confident_needs_80_percent_of_markers_resolved():
    # A wide margin, but only 700 of 1,000 markers resolved: not confident.
    r = S._array_marker_gate(S._ancestry_result("EUR", 1.0, 2.0, [0.0] * 10, 700, 300, 1000))
    assert r["confident"] is False and r["markers_resolved_fraction"] == 0.7
    r = S._array_marker_gate(S._ancestry_result("EUR", 1.0, 2.0, [0.0] * 10, 800, 200, 1000))
    assert r["confident"] is True
    # The margin rule still applies on top.
    r = S._array_marker_gate(S._ancestry_result("EUR", 1.9, 2.0, [0.0] * 10, 1000, 0, 1000))
    assert r["confident"] is False


def test_unconfident_array_score_below_the_gate_drops_per_population_percentiles():
    unconf = S._ancestry_result("EUR", 1.9, 2.0, [0.0] * 10, 887, 0, 887)
    r = S._score_result(_art(), _sc(2, 20.0), "EUR", False, unconf, absent_as_homref=False)
    assert "percentiles_by_population" not in r and r["percentile"] is None


def test_wgs_score_is_not_gated():
    r = S._score_result(_art(), _sc(2, 20.0), "EUR", True, ANC)
    assert r["percentile"] == 60.5 and r["absent_as_homref"] is True
    assert r["coverage_gate_passed"] is None and r["coverage_label"] is None


def test_ancestry_skips_absent_markers_for_an_array():
    panel = {"k": 2, "markers": [{"chrom": "chr1", "pos": p, "ref": "C", "alt": "T", "mean": 1.0, "sd": 1.0}
                                 for p in (1, 2, 3)],
             "loadings": [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]],
             "centroids": {"EUR": [0.0, 0.0], "AFR": [5.0, 5.0]}}
    saved = S._ancestry_panel, S._fetch_user_calls
    S._ancestry_panel = lambda: panel
    S._fetch_user_calls = lambda conn, uid, sites: {"chr1:1": ("C", "T", "1/1")}
    try:
        wgs = S.infer_ancestry(None, 1, absent_as_homref=True)
        arr = S.infer_ancestry(None, 1, absent_as_homref=False)
    finally:
        S._ancestry_panel, S._fetch_user_calls = saved
    # WGS: markers 2 and 3 absent → dose 0 → z = -1 each.
    assert wgs["markers_resolved"] == 3 and wgs["markers_imputed"] == 0
    assert wgs["pcs_full"] == [0.0, -2.0], wgs["pcs_full"]
    assert wgs["absent_as_homref"] is True and wgs["markers_not_assayed"] == 0
    # Array: absent markers imputed at the mean (z = 0), counted.
    assert arr["markers_resolved"] == 1 and arr["markers_imputed"] == 2 and arr["markers_not_assayed"] == 2
    assert arr["pcs_full"] == [1.0, 0.0], arr["pcs_full"]
    assert arr["absent_as_homref"] is False


def test_absent_is_reference_reads_the_primary_source():
    from backend.services import genome_sources as G
    saved = G.primary_source
    try:
        G.primary_source = lambda conn, uid: {"kind": "array", "vendor": "23andme", "chip": "v5"}
        assert S.absent_is_reference(None, 1) is False
        G.primary_source = lambda conn, uid: {"kind": "wgs_vcf"}
        assert S.absent_is_reference(None, 1) is True
        G.primary_source = lambda conn, uid: None
        assert S.absent_is_reference(None, 1) is True
    finally:
        G.primary_source = saved


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
