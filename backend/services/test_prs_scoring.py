#!/usr/bin/env python3
"""The runtime PRS scorer's gates, on pure functions with the database stubbed.

Guards the September 2026 audit fixes (H8): the percentile is mid-rank and
withheld on a coarse reference; a no-call or haploid token skips the site
rather than scoring as homozygous reference; the build is decided by a
quorum of markers or recorded by the bundle, and an undecidable build
returns `unknown` with the scores withheld rather than an empty card; the
ancestry gate is honored — an unconfident placement gets a percentile per
population and no headline.

    .venv/bin/python backend/services/test_prs_scoring.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import prs_scoring as S  # noqa: E402


# ------------------------------------------------------------ percentile --

def _dist(scores):
    scores = sorted(scores)
    mean = sum(scores) / len(scores)
    sd = (sum((x - mean) ** 2 for x in scores) / len(scores)) ** 0.5
    return {"n": len(scores), "mean": mean, "sd": sd, "sorted_scores": scores}


def test_percentile_is_mid_rank_on_ties():
    # 100 samples, 60 distinct values: a 25-wide tie block from index 25..49.
    scores = list(range(25)) + [25.0] * 25 + [float(x) for x in range(50, 100)]
    d = _dist(scores)
    r = S._percentile(d, 25.0)
    # bisect_right alone read the block's top edge (50th); mid-rank reads its middle.
    assert r["percentile"] == 37.5, r
    assert S._percentile(d, 24.0)["percentile"] == 24.5
    assert S._percentile(d, 1000.0)["percentile"] == 100.0
    assert S._percentile(d, -1.0)["percentile"] == 0.0


def test_percentile_withheld_on_a_coarse_reference():
    # PGS000350: 633 samples, ten distinct values.
    scores = [float(i % 10) for i in range(633)]
    r = S._percentile(_dist(scores), 4.0)
    assert r["percentile"] is None and "10 distinct" in r["reason"], r
    assert r["z"] is not None, "the z-score is still reported"
    # n_distinct recorded by the builder is honored without a recount.
    d = _dist([float(i) for i in range(200)])
    d["n_distinct"] = 12
    assert S._percentile(d, 5.0)["percentile"] is None


def test_percentile_withheld_on_a_small_reference():
    r = S._percentile(_dist([float(i) for i in range(49)]), 10.0)
    assert r["percentile"] is None and "49 samples" in r["reason"]
    assert S._percentile(_dist([float(i) for i in range(50)]), 10.0)["percentile"] == 21.0


# ------------------------------------------------------------- alt count --

def test_alt_count_skips_nocalls_and_haploid_tokens():
    assert S._alt_count("0/1") == (1, "ok")
    assert S._alt_count("1|1") == (2, "ok")
    assert S._alt_count("0/0") == (0, "ok")
    assert S._alt_count("./.") == (None, "nocall")
    assert S._alt_count("0/.") == (None, "nocall")
    assert S._alt_count("") == (None, "nocall")
    assert S._alt_count(None) == (None, "nocall")
    assert S._alt_count("1") == (None, "haploid")
    assert S._alt_count("1/False") == (None, "haploid"), "cyvcf2's phase flag, written by the VCF loader"
    assert S._alt_count("1/True") == (None, "haploid")
    assert S._alt_count("1/2") == (None, "other_alt")


def test_score_one_substitutes_or_skips_unreadable_sites():
    art = {
        "variants": [
            {"chrom": "chr1", "pos": 10, "ref": "A", "effect": "G", "other": "A", "weight": 1.0},
            {"chrom": "chr1", "pos": 20, "ref": "C", "effect": "T", "other": "C", "weight": 1.0},
            {"chrom": "chr1", "pos": 30, "ref": "C", "effect": "T", "other": "C", "weight": 1.0},
            {"chrom": "chr1", "pos": 40, "ref": "G", "effect": "A", "other": "G", "weight": 1.0},
            {"chrom": "chr1", "pos": 50, "ref": "G", "effect": "A", "other": "G", "weight": 1.0},
        ],
        "effect_allele_freq": {"chr1:20": 0.25},
    }
    calls = {
        "chr1:10": ("A", "G", "1/1"),      # two effect copies
        "chr1:20": ("C", "T", "./."),      # no-call → mean dosage 2 x 0.25
        "chr1:30": ("C", "T", "1"),        # haploid, no frequency → skipped
        "chr1:40": ("G", "GA", "0/1"),     # an indel at the site, not the SNP → unalignable
        # chr1:50 absent → homozygous reference, 0 copies of A
    }
    sc = S._score_one(calls, art)
    assert abs(sc["raw"] - (2.0 + 0.5)) < 1e-9, sc
    assert sc["n_resolved"] == 2 and sc["n_absent_homref"] == 1
    assert sc["n_mean_substituted"] == 1
    assert sc["n_skipped_nocall"] == 1
    assert sc["n_skipped_unalignable"] == 1


def test_score_one_reads_the_call_on_either_strand():
    art = {"variants": [{"chrom": "chr2", "pos": 5, "ref": "G", "effect": "A", "other": "G", "weight": 2.0}],
           "effect_allele_freq": {}}
    # The user's file writes the site as C>T: complement of G>A.
    sc = S._score_one({"chr2:5": ("C", "T", "0/1")}, art)
    assert sc["raw"] == 2.0 and sc["n_resolved"] == 1
    # An artifact whose effect/other are on the other strand from its ref.
    art = {"variants": [{"chrom": "chr2", "pos": 5, "ref": "G", "effect": "T", "other": "C", "weight": 1.0}],
           "effect_allele_freq": {}}
    assert S._panel_alt(art["variants"][0]) == "A"
    sc = S._score_one({"chr2:5": ("G", "A", "1/1")}, art)
    assert sc["raw"] == 2.0


# ------------------------------------------------------- chrX dosage (HUD-138) --

_X_ART = {
    "variants": [
        # Non-PAR sites.
        {"chrom": "chrX", "pos": 5_000_000, "ref": "A", "effect": "G", "other": "A", "weight": 1.0},
        {"chrom": "chrX", "pos": 6_000_000, "ref": "C", "effect": "T", "other": "C", "weight": 10.0},
        {"chrom": "chrX", "pos": 7_000_000, "ref": "G", "effect": "A", "other": "G", "weight": 100.0},
        {"chrom": "chrX", "pos": 8_000_000, "ref": "G", "effect": "A", "other": "G", "weight": 1000.0},
        # PAR1: diploid even for a man.
        {"chrom": "chrX", "pos": 100_000, "ref": "T", "effect": "C", "other": "T", "weight": 10000.0},
        # An autosome never changes.
        {"chrom": "chr1", "pos": 9, "ref": "A", "effect": "G", "other": "A", "weight": 100000.0},
    ],
    "effect_allele_freq": {"chrX:7000000": 0.25, "chrX:8000000": 0.5},
}
_X_CALLS = {
    "chrX:5000000": ("A", "G", "1"),          # a man's single allele: one effect copy
    "chrX:6000000": ("C", "T", "1/1"),        # a diploid spelling of the same: still one copy
    "chrX:7000000": ("G", "A", "./."),        # no-call → 1 x frequency
    # chrX:8000000 absent → one reference copy
    "chrX:100000": ("T", "C", "1/1"),         # PAR1 stays two copies
    "chr1:9": ("A", "G", "0/1"),
}


def test_male_nonpar_chrx_is_one_copy_like_the_reference_panel():
    sc = S._score_one(dict(_X_CALLS), _X_ART, sex="male")
    want = 1 * 1.0 + 1 * 10.0 + 0.25 * 100.0 + 0 + 2 * 10000.0 + 1 * 100000.0
    assert abs(sc["raw"] - want) < 1e-9, (sc["raw"], want)
    assert sc["n_mean_substituted"] == 1 and sc["n_absent_homref"] == 1
    assert sc["n_skipped_nocall"] == 0 and sc["n_skipped_unalignable"] == 0


def test_male_haploid_call_with_the_loaders_phase_flag_is_read():
    art = {"variants": [_X_ART["variants"][0]], "effect_allele_freq": {}}
    for gt, dose in (("1/False", 1.0), ("0/False", 0.0), ("1", 1.0), ("0/0", 0.0), ("1|1", 1.0)):
        sc = S._score_one({"chrX:5000000": ("A", "G", gt)}, art, sex="male")
        assert sc["raw"] == dose and sc["n_resolved"] == 1, (gt, sc)
    # A heterozygous call cannot be one copy: substituted when known, else skipped.
    sc = S._score_one({"chrX:5000000": ("A", "G", "0/1")}, art, sex="male")
    assert sc["n_resolved"] == 0 and sc["n_skipped_nocall"] == 1, sc


def test_female_and_unknown_sex_keep_the_diploid_reading():
    for sex in ("female", None, "unknown"):
        sc = S._score_one(dict(_X_CALLS), _X_ART, sex=sex)
        # 5000000: haploid token → no frequency → skipped; 6000000: 1/1 → 2;
        # 7000000: mean 2 x 0.25; 8000000: absent → two reference copies; PAR: 2.
        want = 2 * 10.0 + 0.5 * 100.0 + 2 * 10000.0 + 100000.0
        assert abs(sc["raw"] - want) < 1e-9, (sex, sc["raw"], want)
        assert sc["n_skipped_nocall"] == 1, sex


def test_male_array_not_assayed_chrx_site_takes_one_times_frequency():
    sc = S._score_one({}, _X_ART, absent_as_homref=False, sex="male")
    assert abs(sc["raw"] - (0.25 * 100.0 + 0.5 * 1000.0)) < 1e-9, sc
    assert sc["n_not_assayed"] == len(_X_ART["variants"])


def test_hemizygous_regions():
    assert S.is_hemizygous("chrX", 2_781_480, "male")
    assert not S.is_hemizygous("chrX", 2_781_479, "male"), "PAR1 end"
    assert not S.is_hemizygous("chrX", 155_701_383, "male"), "PAR2 start"
    assert S.is_hemizygous("X", 50_000_000, "Male")
    assert not S.is_hemizygous("chrX", 50_000_000, "female")
    assert not S.is_hemizygous("chrX", 50_000_000, None)
    assert not S.is_hemizygous("chr1", 50_000_000, "male")


def test_user_sex_prefers_the_genome_and_never_guesses_a_conflict():
    class C:
        def __init__(self, row=None, boom=False): self.row, self.boom = row, boom
        def execute(self, *a, **k):
            if self.boom:
                raise RuntimeError("no table")
            return self
        def fetchone(self): return self.row
        def rollback(self): pass
    q = lambda prof, inf: S.user_sex(C({"sex_profile": prof, "sex_inferred": inf}), 1)  # noqa: E731
    assert q("Male", "male") == "male"
    assert q("female", None) == "female", "profile when the genome could not say"
    assert q(None, "female") == "female"
    assert q("other", "male") == "male", "a profile value that is neither does not block the genome"
    assert q("male", "female") is None and q("female", "male") is None, "a conflict is unknown, not a guess"
    assert q("other", None) is None and q(None, None) is None and q("", "") is None
    assert S.user_sex(C(None), 1) is None
    assert S.user_sex(C(boom=True), 1) is None


def test_hemizygous_multiallelic_calls_in_a_man_are_not_one_copy():
    assert S._alt_count("1/2", hemizygous=True) == (None, "other_alt")
    assert S._alt_count("0/2", hemizygous=True) == (None, "other_alt")
    art = {"variants": [_X_ART["variants"][0]], "effect_allele_freq": {"chrX:5000000": 0.3}}
    for gt in ("1/2", "0/2"):
        sc = S._score_one({"chrX:5000000": ("A", "G", gt)}, art, sex="male")
        assert sc["n_resolved"] == 0 and sc["n_mean_substituted"] == 1, (gt, sc)
        assert abs(sc["raw"] - 0.3) < 1e-9, "substituted at 1 x frequency, not scored"


def test_par_table_matches_the_other_two_in_the_repo():
    from backend.services import genome_qc
    from pipeline import pgx_export
    assert tuple(S._CHRX_PAR) == tuple(genome_qc._PAR) == tuple(pgx_export.CHRX_PAR)


def test_chrx_ploidy_is_on_the_score_accounting():
    for sex, want in (("male", "male_haploid"), ("female", "diploid"), (None, "unknown_sex_diploid")):
        assert S._score_one(dict(_X_CALLS), _X_ART, sex=sex)["chrx_ploidy"] == want
    assert S._score_one({}, {"variants": [_X_ART["variants"][5]], "effect_allele_freq": {}},
                        sex="male")["chrx_ploidy"] is None, "no chrX site: no note"


def _stub_pipeline(calls):
    """Patch _compute_all_uncached's collaborators; returns an undo function."""
    from backend.services import site_calls
    art = {**_art(), "pgs_id": "PGS9", "n_score_variants": 1, "n_used": 1, "coverage": 1.0,
           "variants": [_X_ART["variants"][0]], "effect_allele_freq": {}}
    xart = {**art, "n_used": 1, "dropped": []}
    saved = {k: getattr(S, k) for k in ("detect_build", "absent_is_reference", "infer_ancestry", "_index",
                                         "_artifact", "_xapoe_artifact", "_fetch_user_calls", "_ancestry_panel",
                                         "_unreliable_sites")}
    saved_depth = site_calls.has_depth_data
    S.detect_build = lambda conn, uid: {"build": "GRCh38"}
    S.absent_is_reference = lambda conn, uid: True
    S.infer_ancestry = lambda conn, uid, absent_as_homref=None: None
    S._index = lambda: [{"pgs_id": "PGS9"}]
    S._artifact = lambda pid: art
    S._xapoe_artifact = lambda pid: xart
    S._fetch_user_calls = lambda conn, uid, sites: dict(calls)
    S._ancestry_panel = lambda: None
    S._unreliable_sites = lambda conn, uid, sites, calls, absent_ref: {}
    site_calls.has_depth_data = lambda conn, uid: False

    def undo():
        for k, v in saved.items():
            setattr(S, k, v)
        site_calls.has_depth_data = saved_depth
    return undo


def test_compute_all_uncached_reads_one_copy_in_both_versions_for_a_man():
    undo = _stub_pipeline({"chrX:5000000": ("A", "G", "1/1")})
    try:
        for sex, want, ploidy in (("male", 1.0, "male_haploid"), ("female", 2.0, "diploid"),
                                  (None, 2.0, "unknown_sex_diploid")):
            conn = _Conn({"genome_qc_reports": [{"sex_profile": None, "sex_inferred": sex}] if sex else []})
            r = S._compute_all_uncached(conn, 1)
            by = {x["apoe_excluded"]: x for x in r["scores"]}
            assert set(by) == {False, True}, "the full and the _xAPOE score"
            for version, row in by.items():
                assert row["raw"] == want and row["chrx_ploidy"] == ploidy, (sex, version, row["raw"])
            assert by[True]["score_id"] == "PGS9_xAPOE"
    finally:
        undo()


def test_compute_all_cache_token_includes_sex():
    n = {"calls": 0}
    original = S._compute_all_uncached
    S._compute_all_uncached = lambda conn, uid: n.__setitem__("calls", n["calls"] + 1) or {"scores": [], "build": "x"}
    try:
        S.invalidate_cache()
        bundle = [{"t": "2026-09-01"}]
        S.compute_all(_Conn({"MAX(imported_at)": bundle, "genome_qc_reports": []}), 7)
        S.compute_all(_Conn({"MAX(imported_at)": bundle, "genome_qc_reports": []}), 7)
        assert n["calls"] == 1, "same genome, same (unknown) sex: cached"
        male = {"MAX(imported_at)": bundle, "genome_qc_reports": [{"sex_profile": None, "sex_inferred": "male"}]}
        r = S.compute_all(_Conn(male), 7)
        assert n["calls"] == 2, "None -> male (a late QC row) recomputes"
        assert r["genome_version"] == "bundle:2026-09-01", "the version field is the genome's alone"
        S.compute_all(_Conn(male), 7)
        assert n["calls"] == 2
        S.compute_all(_Conn({"MAX(imported_at)": bundle,
                             "genome_qc_reports": [{"sex_profile": "female", "sex_inferred": "female"}]}), 7)
        assert n["calls"] == 3, "male -> female recomputes"
    finally:
        S._compute_all_uncached = original
        S.invalidate_cache()


# ------------------------------------------------------------------ build --

def _pos(build: str, rsids):
    idx = 3 if build == "GRCh38" else 2
    return {m[0]: m[idx] for m in S._BUILD_MARKERS if m[0] in rsids}


def test_build_needs_a_quorum():
    few = [m[0] for m in S._BUILD_MARKERS[:2]]
    r = S._vote_build(_pos("GRCh38", few))
    assert r["build"] == "unknown" and "2 of" in r["reason"], r
    enough = [m[0] for m in S._BUILD_MARKERS[:3]]
    assert S._vote_build(_pos("GRCh38", enough))["build"] == "GRCh38"
    assert S._vote_build(_pos("GRCh37", enough))["build"] == "GRCh37"
    assert S._vote_build({})["build"] == "unknown"


def test_build_tolerates_a_stale_marker_but_not_a_split():
    ids = [m[0] for m in S._BUILD_MARKERS[:10]]
    positions = _pos("GRCh38", ids)
    positions[ids[0]] = 12345                              # a marker whose coordinate is wrong
    assert S._vote_build(positions)["build"] == "GRCh38"
    positions[ids[1]] = _pos("GRCh37", [ids[1]])[ids[1]]   # one dissenting vote in ten is tolerated
    assert S._vote_build(positions)["build"] == "GRCh38"
    for rsid in ids[2:5]:                                  # four of ten is a split
        positions[rsid] = _pos("GRCh37", [rsid])[rsid]
    r = S._vote_build(positions)
    assert r["build"] == "unknown" and "disagree" in r["reason"], r


class _Conn:
    """A stub connection: answers each SQL prefix from a canned list."""

    def __init__(self, answers):
        self.answers = answers          # {substring of sql: rows}
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append(sql)
        for key, rows in self.answers.items():
            if key in sql:
                return _Cursor(rows)
        raise AssertionError(f"unexpected query: {sql[:80]}")


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


def test_detect_build_prefers_the_current_bundle_record():
    now = datetime(2026, 9, 1, 12, 0, 0)
    conn = _Conn({
        "FROM genome_bundles": [{"genome_build": "GRCh38", "imported_at": now}],
        "MAX(created_at)": [{"t": now + timedelta(minutes=5)}],
    })
    r = S.detect_build(conn, 1)
    assert r == {"build": "GRCh38", "method": "bundle", "votes": None, "reason": None}, r


def test_detect_build_ignores_a_bundle_older_than_the_genome():
    then = datetime(2026, 8, 1)
    conn = _Conn({
        "FROM genome_bundles": [{"genome_build": "GRCh37", "imported_at": then}],
        "MAX(created_at)": [{"t": then + timedelta(days=10)}],   # a VCF import replaced it
        "rsid IN": [{"rsid": m[0], "chrom": m[1], "pos": m[3]} for m in S._BUILD_MARKERS[:5]],
    })
    r = S.detect_build(conn, 1)
    assert r["build"] == "GRCh38" and r["method"] == "markers", r


def test_detect_build_without_a_bundle_table_falls_back_to_markers():
    class Boom(_Conn):
        def execute(self, sql, params=None):
            if "genome_bundles" in sql:
                raise RuntimeError("relation does not exist")
            return super().execute(sql, params)
    conn = Boom({"rsid IN": []})
    r = S.detect_build(conn, 1)
    assert r["build"] == "unknown" and r["reason"], r


def test_compute_all_withholds_scores_on_an_unknown_build_instead_of_failing_closed():
    conn = _Conn({
        "FROM genome_bundles": [],
        "rsid IN": [],
        "MAX(created_at)": [{"t": None, "n": 0}],
    })
    r = S._compute_all_uncached(conn, 1)
    assert r["build"] == "unknown" and r["scores"] == [] and r["reason"], r
    assert r["error"] == r["reason"], "the old key is kept for the page"
    assert "disclaimer" in r and r["ancestry"] is None


# --------------------------------------------------------------- ancestry --

def test_ancestry_margin_and_confidence():
    r = S._ancestry_result("EUR", 1.0, 2.0, [0.1] * 10, 880, 7, 887)
    assert r["margin"] == 0.5 and r["confidence"] == 0.5 and r["confident"]
    assert len(r["pcs"]) == 4 and len(r["pcs_full"]) == 10
    assert r["markers_resolved"] == 880 and r["markers_imputed"] == 7 and r["markers_total"] == 887
    r = S._ancestry_result("EUR", 1.9, 2.0, [0.0] * 10, 887, 0, 887)
    assert r["margin"] == 0.05 and not r["confident"]


def _art():
    eur = _dist([float(i) for i in range(100)])
    afr = _dist([float(i) + 50 for i in range(100)])
    return {"pgs_id": "PGS0", "trait": "t", "category": "clinical", "n_score_variants": 10,
            "n_used": 8, "coverage": 0.8, "skipped_chromosomes": ["chr2"],
            "distributions": {"EUR": eur, "AFR": afr, "ALL": _dist([0.0] * 100)}}


def _sc():
    return {"raw": 60.0, "n_resolved": 6, "n_absent_homref": 4, "n_mean_substituted": 1,
            "n_skipped_unalignable": 1, "n_skipped_nocall": 0}


def test_confident_ancestry_gives_one_calibrated_percentile():
    anc = S._ancestry_result("EUR", 1.0, 2.0, [0.0] * 10, 887, 0, 887)
    r = S._score_result(_art(), _sc(), "EUR", True, anc)
    assert r["calibrated"] and r["ancestry_used"] == "EUR" and r["percentile"] == 60.5, r
    assert r["reference_n"] == 100 and "percentiles_by_population" not in r
    assert r["coverage"] == 0.75 and r["reference_coverage"] == 0.8, "the person's own coverage, and the builder's"
    assert r["coverage_depth_backed"] is None, "no depth on record: no depth-backed figure"
    sc2 = dict(_sc(), n_absent_depth_backed=3)
    r2 = S._score_result(_art(), sc2, "EUR", True, None)
    assert r2["coverage_depth_backed"] == 0.625, "(6 - 4 + 3) / 8: absent sites count only when the reads confirm them"
    assert r["n_resolved"] == 6 and r["n_skipped_unalignable"] == 1
    assert r["skipped_chromosomes"] == ["chr2"]


def test_unconfident_ancestry_gives_every_population_and_no_headline():
    anc = S._ancestry_result("EUR", 1.9, 2.0, [0.0] * 10, 887, 0, 887)
    r = S._score_result(_art(), _sc(), "EUR", False, anc)
    assert r["percentile"] is None and not r["calibrated"] and r["ancestry_used"] is None
    assert "not confident" in r["reason"], r
    by_pop = r["percentiles_by_population"]
    assert set(by_pop) == {"EUR", "AFR"}, "ALL is not a population"
    assert by_pop["EUR"]["percentile"] == 60.5 and by_pop["AFR"]["percentile"] == 10.5
    assert by_pop["EUR"]["reference_n"] == 100


def test_missing_population_distribution_is_not_substituted():
    anc = S._ancestry_result("SAS", 1.0, 2.0, [0.0] * 10, 887, 0, 887)
    r = S._score_result(_art(), _sc(), "SAS", True, anc)
    assert r["percentile"] is None and not r["calibrated"] and "no SAS" in r["reason"]


def test_coarse_reference_is_uncalibrated_even_when_confident():
    art = _art()
    art["distributions"]["EUR"] = _dist([float(i % 5) for i in range(100)])
    anc = S._ancestry_result("EUR", 1.0, 2.0, [0.0] * 10, 887, 0, 887)
    r = S._score_result(art, _sc(), "EUR", True, anc)
    assert r["percentile"] is None and not r["calibrated"] and "distinct" in r["reason"]
    assert r["ancestry_used"] == "EUR" and r["z"] is not None


# --------------------------------------------------------------- cache --

def test_compute_all_is_cached_per_genome_version():
    calls = {"n": 0}
    original = S._compute_all_uncached
    S._compute_all_uncached = lambda conn, uid: calls.__setitem__("n", calls["n"] + 1) or {"scores": [], "build": "x"}
    try:
        S.invalidate_cache()
        conn = _Conn({"MAX(imported_at)": [{"t": "2026-09-01"}]})
        a = S.compute_all(conn, 7)
        b = S.compute_all(conn, 7)
        assert calls["n"] == 1 and a == b and a["genome_version"] == "bundle:2026-09-01"
        a["scores"].append("mutated")
        assert S.compute_all(conn, 7)["scores"] == [], "callers get a copy"
        conn = _Conn({"MAX(imported_at)": [{"t": "2026-09-02"}]})
        S.compute_all(conn, 7)
        assert calls["n"] == 2, "a new import recomputes"
        S.compute_all(_Conn({"MAX(imported_at)": [{"t": "2026-09-02"}]}), 8)
        assert calls["n"] == 3, "another person is another key"
    finally:
        S._compute_all_uncached = original
        S.invalidate_cache()


_GATE_ART = {
    "variants": [
        {"chrom": "chr6", "pos": 100, "ref": "A", "effect": "G", "other": "A", "weight": 1.0},
        {"chrom": "chr7", "pos": 200, "ref": "A", "effect": "G", "other": "A", "weight": 1.0},
    ],
    "effect_allele_freq": {"chr6:100": 0.25, "chr7:200": 0.25},
}


def test_absent_low_mappability_site_is_not_read_as_reference():
    sc = S._score_one({}, _GATE_ART, unreliable={"chr6:100": "low_mappability"})
    assert sc["n_gated_low_mappability"] == 1 and sc["n_absent_homref"] == 1
    assert sc["n_mean_substituted"] == 1 and sc["n_resolved"] == 1
    assert abs(sc["raw"] - 0.5) < 1e-9, "2 x 0.25 for the gated site, 0 for the reference one"
    ref = S._score_one({}, _GATE_ART)
    assert ref["raw"] == 0.0 and ref["n_gated_low_mappability"] == 0


def test_low_depth_call_is_gated_but_a_low_mappability_flag_does_not_gate_a_call():
    calls = {"chr6:100": ("A", "G", "1/1"), "chr7:200": ("A", "G", "1/1")}
    sc = S._score_one(calls, _GATE_ART, unreliable={"chr6:100": "low_depth", "chr7:200": "low_mappability"})
    assert sc["n_gated_low_depth"] == 1 and sc["n_gated_low_mappability"] == 0
    assert sc["n_called"] == 1, "the gated call no longer counts as the person's own"
    assert abs(sc["raw"] - (0.5 + 2.0)) < 1e-9


def test_gated_site_without_a_frequency_is_skipped_not_scored():
    art = {**_GATE_ART, "effect_allele_freq": {}}
    sc = S._score_one({}, art, unreliable={"chr6:100": "low_mappability"})
    assert sc["n_skipped_nocall"] == 1 and sc["n_resolved"] == 1 and sc["raw"] == 0.0


def test_array_never_gates_absent_sites_as_low_mappability():
    sc = S._score_one({}, _GATE_ART, absent_as_homref=False, unreliable={"chr6:100": "low_mappability"})
    assert sc["n_gated_low_mappability"] == 0 and sc["n_not_assayed"] == 2


def test_compute_all_passes_the_gate_to_both_versions_and_coverage_falls():
    undo = _stub_pipeline({"chrX:5000000": ("A", "G", "1/1")})
    S._unreliable_sites = lambda conn, uid, sites, calls, absent_ref: {"chrX:5000000": "low_depth"}
    try:
        r = S._compute_all_uncached(_Conn({"genome_qc_reports": [{"sex_profile": None, "sex_inferred": "male"}]}), 1)
        assert len(r["scores"]) == 2
        for row in r["scores"]:
            assert row["n_gated_low_depth"] == 1 and row["n_gated_low_mappability"] == 0, row["score_id"]
            assert row["raw"] == 0.0 and row["coverage"] == 0.0, "no frequency to fill: skipped, not scored"
    finally:
        undo()


def test_gated_male_chrx_site_substitutes_one_copy():
    art = {**_X_ART, "variants": [_X_ART["variants"][0]],
           "effect_allele_freq": {"chrX:5000000": 0.4}}
    key = f"{art['variants'][0]['chrom']}:{art['variants'][0]['pos']}"
    art["effect_allele_freq"] = {key: 0.4}
    sc = S._score_one({key: ("A", "G", "1/1")}, art, sex="male", unreliable={key: "low_depth"})
    assert sc["n_gated_low_depth"] == 1
    assert abs(sc["raw"] - 0.4 * art["variants"][0]["weight"]) < 1e-9, "1 x frequency, not 2"


class _DepthConn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=()):
        rows = self.rows

        class _R:
            def fetchall(self_):
                return rows
        return _R()


def test_unreliable_sites_reads_depth_and_the_mhc():
    sites = [("chr6", 30_000_000), ("chr7", 200), ("chr8", 300), ("chr9", 400)]
    calls = {"chr7:200": ("A", "G", "0/1"), "chr8:300": ("A", "G", "0/1")}
    conn = _DepthConn([{"chrom": "chr7", "pos": 200, "depth": 9}, {"chrom": "chr8", "pos": 300, "depth": 10}])
    out = S._unreliable_sites(conn, 1, sites, calls, True)
    assert out.get("chr6:30000000") == "low_mappability", "absent in the MHC"
    assert out.get("chr7:200") == "low_depth" and "chr8:300" not in out, "DP 9 gates, DP 10 does not"
    assert "chr9:400" not in out, "absent outside a low-mappability region stays reference"
    assert "chr6:30000000" not in S._unreliable_sites(conn, 1, sites, calls, False)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
