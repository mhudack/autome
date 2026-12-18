"""Unit tests for the PRS scoring engine (#56, Phase 1).

Pure-stdlib so it runs with `python backend/services/test_prs.py` (no pytest
needed); the functions are also pytest-discoverable.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from prs import (  # noqa: E402
    ScoreVariant, parse_pgs_scoring_file, is_strand_ambiguous,
    effect_dosage, score_genome,
)


def test_strand_ambiguous():
    assert is_strand_ambiguous("A", "T")
    assert is_strand_ambiguous("C", "G")
    assert not is_strand_ambiguous("A", "G")
    assert not is_strand_ambiguous("C", "T")


def test_effect_dosage_direct():
    # effect=A other=G; calls give 2/1/0 copies of A.
    assert effect_dosage(("A", "A"), "A", "G") == 2
    assert effect_dosage(("A", "G"), "A", "G") == 1
    assert effect_dosage(("G", "G"), "A", "G") == 0


def test_effect_dosage_strand_flip():
    # User reported on the opposite strand: T/C instead of A/G.
    assert effect_dosage(("T", "T"), "A", "G") == 2   # T complements to A
    assert effect_dosage(("T", "C"), "A", "G") == 1


def test_effect_dosage_mismatch_returns_none():
    # A/C can't be reconciled with an A/G site even flipped (A/C → T/G), so it's
    # a genuine mismatch that must be skipped rather than guessed.
    assert effect_dosage(("A", "C"), "A", "G") is None


def test_score_uses_user_calls():
    variants = [
        ScoreVariant("chr1", 100, "A", "G", 0.5),   # 2 copies → +1.0
        ScoreVariant("chr1", 200, "T", "C", 1.0),   # 1 copy  → +1.0
        ScoreVariant("chr2", 300, "G", "A", 2.0),   # 0 copies → +0.0
    ]
    calls = {
        "chr1:100": ("A", "A"),
        "chr1:200": ("T", "C"),
        "chr2:300": ("A", "A"),
    }
    r = score_genome(variants, calls)
    assert abs(r.raw_score - 2.0) < 1e-9
    assert r.n_used == 3
    assert r.n_missing == 0
    assert r.coverage == 1.0


def test_ambiguous_dropped():
    variants = [
        ScoreVariant("chr1", 100, "A", "T", 1.0),   # strand-ambiguous → dropped
        ScoreVariant("chr1", 200, "A", "G", 1.0),   # kept
    ]
    calls = {"chr1:100": ("A", "A"), "chr1:200": ("A", "A")}
    r = score_genome(variants, calls)
    assert r.n_ambiguous_dropped == 1
    assert r.n_used == 1
    assert abs(r.raw_score - 2.0) < 1e-9
    assert r.coverage == 1.0   # denominator excludes the ambiguous site


def test_mean_dosage_substitution():
    variants = [ScoreVariant("chr1", 100, "A", "G", 2.0)]
    # No user call; panel effect-allele freq 0.3 → dosage 0.6 → +1.2.
    r = score_genome(variants, user_calls={}, panel_eaf={"chr1:100": 0.3})
    assert abs(r.raw_score - 1.2) < 1e-9
    assert r.n_mean_substituted == 1
    assert r.n_used == 0
    assert r.coverage == 0.0   # coverage = real calls only


def test_missing_without_panel():
    variants = [ScoreVariant("chr1", 100, "A", "G", 2.0)]
    r = score_genome(variants, user_calls={}, panel_eaf={})
    assert r.n_missing == 1
    assert r.raw_score == 0.0


def test_parse_pgs_scoring_file_harmonized():
    text = [
        "#pgs_id=PGS000001",
        "#trait_reported=Breast cancer",
        "rsID\tchr_name\tchr_position\teffect_allele\tother_allele\teffect_weight\thm_chr\thm_pos",
        "rs1\t1\t111\tA\tG\t0.1\t1\t999",
        "rs2\t2\t222\tT\tC\t-0.2\t2\t888",
    ]
    pgs_id, variants = parse_pgs_scoring_file(text)
    assert pgs_id == "PGS000001"
    assert len(variants) == 2
    # Harmonized GRCh38 coords (hm_*) preferred over native.
    assert variants[0].chrom == "chr1" and variants[0].pos == 999
    assert variants[0].effect_allele == "A" and abs(variants[0].weight - 0.1) < 1e-9
    assert variants[1].pos == 888 and abs(variants[1].weight + 0.2) < 1e-9


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
