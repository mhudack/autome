#!/usr/bin/env python3
"""A multi-allelic site stored one row per ALT (HUD-323).

A genome bundle, and the VCF loader when it splits a record itself, write
a site where the person carries two different ALTs as two rows, `1/0` and
`0/1`, and in each row the `0` is the *other ALT*, not the reference.
Read one row at a time, every consumer credited a reference allele the
person does not carry: GWAS copies, the SNPedia genotype page, PharmGKB's
per-genotype row, the PRS dosage, the PharmCAT input, the supplement
engine. About 96k positions on each whole genome in production were split
this way when this was found.

    .venv/bin/python backend/services/test_split_multiallelic.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

# supplement_engine imports the database module, which wants a URL; nothing
# here connects to it.
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import alleles as A  # noqa: E402
from backend.services import allele_matches as M  # noqa: E402
from backend.services import prs_scoring as S  # noqa: E402
from backend.services import supplement_engine as E  # noqa: E402
from pipeline import pgx_export as X  # noqa: E402

TWO_SNVS = [("A", "G", "1/0"), ("A", "C", "0/1")]       # the call is G/C
SNV_AND_DELETION = [("A", "G", "1/0"), ("AT", "A", "0/1")]  # from AT > GT,A 1/2: A/G at the SNV


# ------------------------------------------------------------ merge_site --

def test_two_alts_are_one_call_with_no_reference():
    assert A.merge_site(TWO_SNVS, 0) == ("A", "G,C", "1/2")
    assert A.merge_site(TWO_SNVS, 1) == ("A", "C,G", "1/2")
    ref, alt, gt = A.merge_site(TWO_SNVS, 0)
    letters = A.letter_alleles(gt, ref, alt)
    assert sorted(letters) == ["C", "G"]
    assert A.carries(letters, ("A",)) == 0, "the reference is not carried"
    assert A.carries(letters, ("G",)) == 1 and A.carries(letters, ("C",)) == 1


def test_indel_and_snv_are_put_on_one_reference():
    # In the SNV's frame a padded deletion keeps the reference base at this
    # position (geneticist review, F1): AT>GT,A 1/2 is A/G at the SNV.
    assert A.merge_site(SNV_AND_DELETION, 0) == ("A", "G", "0/1")
    # In the deletion's frame the SNV is written on the longer REF.
    assert A.merge_site(SNV_AND_DELETION, 1) == ("AT", "A,GT", "1/2")
    assert A.record_frame(SNV_AND_DELETION) == 1
    assert A.preferred_frame(SNV_AND_DELETION) == 0, "an SNV row stands for the site"
    assert A.frame_order([("AT", "A", "0/1"), ("A", "AC", "1/0"), ("A", "G", "0/0")]) == [2, 1, 0]


def test_a_single_row_is_unchanged():
    assert A.merge_site([("C", "T", "0/1")], 0) == ("C", "T", "0/1")
    assert A.merge_site([("C", "T", "0/1")]) == ("C", "T", "0/1")


def test_an_insertion_beside_an_snv_is_the_reference_there():
    rows = [("A", "G", "1/0"), ("A", "AT", "0/1")]
    assert A.merge_site(rows, 0) == ("A", "G", "0/1"), "A/G at the SNV"
    assert A.merge_site(rows, 1) == ("A", "AT,G", "1/2"), "the insertion's frame keeps both"


def test_complex_and_spanning_alleles_stay_other():
    assert A.merge_site([("A", "G", "1/0"), ("AT", "G", "0/1")], 0) == ("A", "G,*", "1/2"), "AT>G is complex"
    assert A.merge_site([("A", "G", "1/0"), ("A", "*", "0/1")], 0) == ("A", "G,*", "1/2"), "spanning deletion"


def test_reference_only_copies_are_what_no_row_accounts_for():
    # An ALT the person doesn't carry is not part of the call (F2).
    assert A.merge_site([("A", "G", "0/1"), ("A", "C", "0/0")], 0) == ("A", "G", "0/1")
    assert A.merge_site([("A", "G", "1/1"), ("A", "C", "0/0")], 0) == ("A", "G", "1/1")
    assert A.merge_site([("A", "G", "1"), ("A", "C", "0")], 0) == ("A", "G", "1"), "haploid"
    assert A.merge_site([("A", "G", "0/0"), ("A", "C", "0/1")], 0) == ("A", "C", "0/1"), \
        "the row's own ALT is left out when it carries none"
    assert A.merge_site([("A", ".", "0/0"), ("A", ".", "0/0")], 0) == ("A", ".", "0/0"), \
        "two reference calls with no ALT stay a reference call"


def test_the_same_record_twice_counts_once():
    assert A.merge_site([("A", "G", "0/1"), ("A", "G", "0/1")], 0) == ("A", "G", "0/1")
    assert A.merge_site([("A", "G", "0/1"), ("A", "G", "1/1")], 0) is None, "one ALT, two genotypes"


def test_rows_that_cannot_be_one_call_are_none():
    assert A.merge_site([("A", "G", "1/0"), ("A", "C", "./.")], 0) is None, "a no-call in either"
    assert A.merge_site([("A", "G", "1/0"), ("A", "C", "1")], 0) is None, "ploidies differ"
    assert A.merge_site([("A", "G", "1/1"), ("A", "C", "0/1")], 0) is None, "three ALT copies"
    assert A.merge_site([("A", "G", "1/0"), ("C", "T", "0/1")], 0) is None, "two references"
    assert A.merge_site([("A", "G,C", "1/2"), ("A", "T", "0/1")], 0) is None, "an unsplit row"
    assert A.merge_site([], 0) is None


def test_a_no_alt_reference_row_beside_a_called_row_is_none():
    """M1: a chip's 0/0 with ALT '.' and a row carrying an ALT disagree."""
    assert A.merge_site([("A", ".", "0/0"), ("A", "G", "0/1")], 1) is None
    assert A.merge_site([("A", ".", "0/0"), ("A", "G", "0/0")], 1) == ("A", ".", "0/0")


def test_phase_is_kept_when_every_row_is_phased():
    """M2."""
    rows = [("A", "G", "1|0"), ("A", "C", "0|1")]
    assert A.merge_site(rows, 0) == ("A", "G,C", "1|2")
    assert A.merge_site(rows, 1) == ("A", "C,G", "2|1")
    assert A.merge_site([("A", "G", "0|1"), ("A", "C", "0|0")], 0) == ("A", "G", "0|1")
    assert A.merge_site([("A", "G", "1|0"), ("A", "C", "0/1")], 0) == ("A", "G,C", "1/2"), "mixed: unphased"
    assert A.merge_site([("A", "G", "1|0"), ("A", "C", "1|0")], 0) is None, "two ALTs on one haplotype"


def test_strand_at_a_merged_site_is_ambiguous_when_both_strands_fit():
    """F2: at a merged site a letter whose complement is also a site allele
    can't be placed, however many alleles the site has."""
    sites = _sites([(1, "chr1", 100, "C", "G", "0/1"), (2, "chr1", 100, "C", "A", "0/0")])
    site, _ = M.site_call(sites, 1, "chr1", 100, "C", "G", "0/1")
    assert site.merged and site == ("C", "G", "0/1")
    m = M.classify_gwas(site[2], site[0], site[1], "rs1-G", merged=site.merged)
    assert m["strand"] == "ambiguous" and m["copies"] is None, m
    assert A.fit_allele("G", "C", "G,A", merged=True).strand == "ambiguous"
    assert A.fit_allele("G", "C", "G,A").strand == "forward", "an unsplit three-allele row is as before"
    assert A.fit_genotype("CG", "C", "G,A", merged=True).strand == "ambiguous"
    assert A.fit_allele("A", "C", "G,A", merged=True).strand == "forward", "T is not a site allele"

def test_other_is_not_a_site_allele():
    assert A.site_alleles("A", "G,*") == {"A", "G"}
    assert A.fit_allele("A", "A", "G,*").strand == "forward"
    assert A.fit_allele("T", "A", "T,*").strand == "ambiguous", "an A/T site stays ambiguous"
    assert A.fit_allele("*", "A", "G,*").strand == "none"


# ---------------------------------------------- user_allele_matches build --

def _sites(rows):
    """split_sites' shape from (id, chrom, pos, ref, alt, genotype)."""
    out: dict = {}
    for i, c, p, ref, alt, gt in rows:
        out.setdefault((c, p), []).append({"id": i, "chrom": c, "pos": p, "ref": ref, "alt": alt,
                                            "genotype": gt})
    return out


SITES = _sites([(1, "chr1", 100, "A", "G", "1/0"), (2, "chr1", 100, "A", "C", "0/1"),
                (3, "chr2", 200, "A", "G", "1/0"), (4, "chr2", 200, "AT", "A", "0/1")])


def test_gwas_risk_allele_that_is_the_reference_has_zero_copies():
    """The issue's regression: two SNV rows at one position, risk allele =
    ref. Read alone, row 1's `1/0` gave one copy of A."""
    assert M.classify_gwas("1/0", "A", "G", "rs1-A")["copies"] == 1, "the old reading, row alone"
    for vid, ref, alt, gt in ((1, "A", "G", "1/0"), (2, "A", "C", "0/1")):
        site, _ = M.site_call(SITES, vid, "chr1", 100, ref, alt, gt)
        assert M.classify_gwas(site[2], site[0], site[1], "rs1-A", merged=site.merged)["copies"] == 0, vid
        # G and C complement each other, and both are carried: no strand.
        for risk in ("rs1-G", "rs1-C"):
            m = M.classify_gwas(site[2], site[0], site[1], risk, merged=site.merged)
            assert m["strand"] == "ambiguous" and m["copies"] is None, (vid, risk, m)


def test_gwas_at_an_snv_and_deletion_site():
    site, rank = M.site_call(SITES, 3, "chr2", 200, "A", "G", "1/0")
    assert rank == 0 and site == ("A", "G", "0/1")
    assert M.classify_gwas(site[2], site[0], site[1], "rs2-A", merged=site.merged)["copies"] == 1, \
        "the deletion's haplotype has the reference base here (F1)"
    assert M.classify_gwas(site[2], site[0], site[1], "rs2-G", merged=site.merged)["copies"] == 1
    _, rank = M.site_call(SITES, 4, "chr2", 200, "AT", "A", "0/1")
    assert rank == 1


def test_a_row_alone_is_read_as_before():
    site, rank = M.site_call(SITES, 9, "chr3", 300, "C", "T", "0/1")
    assert site == ("C", "T", "0/1") and rank == 0
    assert M.site_call({}, 9, "chr3", 300, "C", "T", "0/1") == (("C", "T", "0/1"), 0)


def test_unreadable_split_site_is_matched_by_nothing():
    sites = _sites([(1, "chr1", 100, "A", "G", "1/0"), (2, "chr1", 100, "A", "C", "./.")])
    site, _ = M.site_call(sites, 1, "chr1", 100, "A", "G", "1/0")
    assert site is None


def test_snpedia_genotype_is_both_alts():
    rows = {"(C;G)": {"magnitude": 2.5, "repute": "Bad", "summary": "s"},
            "(A;G)": {"magnitude": 0, "repute": "Good", "summary": "wrong page"}}
    assert M.classify_snpedia("1/0", "A", "G", "plus", rows)["source_genotype"] == "(A;G)", "old"
    site, _ = M.site_call(SITES, 1, "chr1", 100, "A", "G", "1/0")
    m = M.classify_snpedia(site[2], site[0], site[1], "plus", rows)
    assert m["user_genotype"] == "(C;G)" and m["source_genotype"] == "(C;G)" and m["magnitude"] == 2.5
    site, _ = M.site_call(SITES, 3, "chr2", 200, "A", "G", "1/0")
    m = M.classify_snpedia(site[2], site[0], site[1], "plus", rows)
    assert m["source_genotype"] == "(A;G)", "SNV + padded deletion is A/G at the SNV (F1)"
    sites = _sites([(1, "chr1", 100, "A", "G", "1/0"), (2, "chr1", 100, "AT", "G", "0/1")])
    site, _ = M.site_call(sites, 1, "chr1", 100, "A", "G", "1/0")
    assert M.classify_snpedia(site[2], site[0], site[1], "plus", rows) is None, \
        "a complex allele has no SNPedia page genotype"


def test_pharmgkb_row_is_the_two_alts():
    ann = [{"genotype": "AG", "annotation_text": "ref/alt"}, {"genotype": "CG", "annotation_text": "alt/alt"},
           {"genotype": "AA", "annotation_text": "ref/ref"}]
    site, _ = M.site_call(SITES, 1, "chr1", 100, "A", "G", "1/0")
    out = M.classify_pharmgkb(site[2], site[0], site[1], ann, merged=site.merged)
    assert [o["annotation_text"] for o in out] == ["alt/alt"], out
    assert out[0]["strand"] == "ambiguous", "C/G at a merged site: both strands fit"


def test_picker_keeps_one_match_per_source_row_per_site():
    p = M.SplitSitePicker()
    assert p.offer(("gwas", 7, "chr1", 100), 1, [("from row 2",)], True) == []
    assert p.offer(("gwas", 7, "chr1", 100), 0, [("from row 1",)], True) == []
    assert p.offer(("gwas", 7, "chr1", 100), 1, [("row 2 again",)], True) == []
    assert p.offer(("gwas", 8, "chr9", 1), 0, [("alone",)], False) == [("alone",)], "not split: emitted now"
    assert list(p.held()) == [[("from row 1",)]]


def _sqlite():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, "
                 "rsid TEXT, ref TEXT, alt TEXT, genotype TEXT, zygosity TEXT)")
    rows = [
        (1, 1, "chr1", 100, "rs1", "A", "G", "1/0", "heterozygous"),
        (2, 1, "chr1", 100, "rs1", "A", "C", "0/1", "heterozygous"),
        (3, 1, "chr2", 200, "rs2", "C", "T", "0/1", "heterozygous"),
        (4, 2, "chr1", 100, "rs1", "A", "G", "0/1", "heterozygous"),   # another person, one row
        (5, 1, "chr3", 300, "rs3", "A", "G", "1/0", "heterozygous"),   # rsID on one row only
        (6, 1, "chr3", 300, "rs3b", "A", "T", "0/1", "heterozygous"),
    ]
    conn.executemany("INSERT INTO variants VALUES (?,?,?,?,?,?,?,?,?)", rows)
    return conn


def test_split_sites_query_is_per_person_and_only_multi_row():
    conn = _sqlite()
    sites = M.split_sites(conn, 1)
    assert sorted(sites) == [("chr1", 100), ("chr3", 300)]
    assert [r["id"] for r in sites[("chr1", 100)]] == [1, 2]
    assert M.split_sites(conn, 2) == {}, "another person's rows never join"


# -------------------------------------------------------------- consumers --

def test_supplement_engine_reads_the_whole_site():
    conn = _sqlite()
    calls = E._fetch_calls(conn, 1, ["rs1", "rs2", "rs3"])
    gt, ref, alt = calls["rs1"]                       # G/C, read from both rows
    assert calls["rs1"].merged
    assert E.risk_allele_copies(gt, ref, alt, "A", merged=True)[0] == 0, "reference not carried"
    assert E.risk_allele_copies(gt, ref, alt, "G", merged=True) == (None, "ambiguous"), \
        "G and C both carried: the strand can't be told"
    assert E.marker_copies({"risk_allele": "A"}, calls["rs1"], True) == 0, "the flag rides on the call"
    assert E.marker_copies({"risk_allele": "G"}, calls["rs1"], True) is None
    assert calls["rs2"] == ("0/1", "C", "T"), "a row alone is as stored"
    gt, ref, alt = calls["rs3"]                       # G/T, the T row under another rsID
    assert E.risk_allele_copies(gt, ref, alt, "G", merged=True)[0] == 1, "the other row has another rsID"
    assert E.risk_allele_copies(gt, ref, alt, "A", merged=True) == (None, "ambiguous"), "T is carried"


def test_supplement_engine_reads_one_position_per_rsid():
    """An rsID at two positions (a liftover duplicate) is read at the
    position of its lowest-id row, never merged across both."""
    conn = _sqlite()
    conn.executemany("INSERT INTO variants VALUES (?,?,?,?,?,?,?,?,?)", [
        (7, 1, "chr4", 10, "rs7", "A", "G", "0/1", "heterozygous"),
        (8, 1, "chr5", 20, "rs7", "C", "T", "1/0", "heterozygous"),
        (9, 1, "chr5", 20, None, "C", "G", "0/1", "heterozygous"),
    ])
    calls = E._fetch_calls(conn, 1, ["rs7"])
    assert calls["rs7"] == ("0/1", "A", "G"), calls
    assert not getattr(calls["rs7"], "merged", False)


def test_snpedia_pages_wanted_are_the_merged_call():
    from pipeline import snpedia_genotypes as G
    conn = _sqlite()
    conn.execute("CREATE TABLE snpedia_annotations (rsid TEXT, orientation TEXT)")
    conn.execute("INSERT INTO snpedia_annotations VALUES ('rs1', 'plus')")
    conn.execute("DELETE FROM variants WHERE id > 2")
    assert G._wanted_pages(conn, 1) == [("rs1", "(C;G)")]


class _FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params):
        return self

    def fetchall(self):
        return self.rows


def test_prs_split_site_is_not_scored_as_reference():
    rows = [{"chrom": "chr1", "pos": 100, "ref": "A", "alt": "G", "genotype": "1/0"},
            {"chrom": "chr1", "pos": 100, "ref": "A", "alt": "C", "genotype": "0/1"},
            {"chrom": "chr2", "pos": 5, "ref": "C", "alt": "T", "genotype": "0/1"}]
    calls = S._fetch_user_calls(_FakeConn(rows), "1", [("chr1", 100), ("chr2", 5)])
    assert calls["chr2:5"] == ("C", "T", "0/1")
    assert calls["chr1:100"] == ("A", "G,C", "1/2")
    assert S._align_call(calls["chr1:100"], "A", "G")[3] == "other_alt", \
        "a second ALT is substituted, never dosed as ref/alt"
    bad = [{"chrom": "chr1", "pos": 100, "ref": "A", "alt": "G", "genotype": "1/1"},
           {"chrom": "chr1", "pos": 100, "ref": "A", "alt": "C", "genotype": "0/1"}]
    calls = S._fetch_user_calls(_FakeConn(bad), "1", [("chr1", 100)])
    assert S._align_call(calls["chr1:100"], "A", "G")[3] == "nocall"


def test_pharmcat_gets_the_record_before_it_was_split():
    positions = {("chr10", 94942290): {"ref": "AT", "alts": {"A"}},
                 ("chr7", 1): {"ref": "A", "alts": {"G"}}}
    rows = [{"chrom": "chr10", "pos": 94942290, "rsid": "rs1", "ref": "A", "alt": "G", "genotype": "1/0"},
            {"chrom": "chr10", "pos": 94942290, "rsid": "rs1", "ref": "AT", "alt": "A", "genotype": "0/1"},
            {"chrom": "chr7", "pos": 1, "rsid": None, "ref": "A", "alt": "G", "genotype": "1/1"},
            {"chrom": "chr7", "pos": 1, "rsid": None, "ref": "A", "alt": "C", "genotype": "0/1"}]
    out = {(r["chrom"], r["pos"]): r for r in X.select_rows_at_positions(rows, positions)}
    r = out[("chr10", 94942290)]
    assert (r["ref"], r["alt"], r["genotype"]) == ("AT", "A,GT", "1/2"), r
    r = out[("chr7", 1)]
    assert r["alt"] == "G" and r["genotype"] == "./.", "can't be one call: missing, never reference"
    line = [ln for ln in X.vcf_lines([out[("chr10", 94942290)]], "s") if ln.startswith("chr10")][0]
    assert line.split("\t")[3:5] == ["AT", "A,GT"] and line.endswith("\t1/2")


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
