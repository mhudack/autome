#!/usr/bin/env python3
"""The per-source classifiers behind user_allele_matches, without a database.

    .venv/bin/python backend/services/test_allele_matches.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import allele_matches as M  # noqa: E402


def test_gwas_risk_copies():
    m = M.classify_gwas("0/1", "C", "T", "rs123-T")
    assert m["strand"] == "forward" and m["copies"] == 1 and m["source_allele"] == "T"
    assert M.classify_gwas("1/1", "C", "T", "rs123-T")["copies"] == 2
    assert M.classify_gwas("0/0", "C", "T", "rs123-T")["copies"] == 0, "carried none of the risk allele"
    m = M.classify_gwas("0/1", "C", "T", "rs123-A")          # A is T on the other strand
    assert m["strand"] == "complement" and m["copies"] == 1 and m["source_allele"] == "T"
    m = M.classify_gwas("1/1", "A", "T", "rs123-A")          # A/T site: cannot say
    assert m["strand"] == "ambiguous" and m["copies"] is None
    assert M.classify_gwas("0/1", "C", "T", "rs123-?") is None, "no reported risk allele"
    assert M.classify_gwas("0/1", "C", "T", None) is None
    assert M.classify_gwas("./.", "C", "T", "rs123-T") is None
    assert M.classify_gwas("0/1", "C", "T", "T")["copies"] == 1, "the bare per-SNP token is accepted too"


def test_gwas_haploid_copies():
    # A man's chrX call: one copy at most.
    m = M.classify_gwas("1", "C", "T", "rs1050828-T")
    assert m["copies"] == 1 and m["user_genotype"] == "(T)"
    assert M.classify_gwas("0", "C", "T", "rs1050828-T")["copies"] == 0


def test_snpedia_page_genotype_and_lookup():
    pages = {"(G;T)": {"magnitude": 2.5, "repute": "bad", "summary": "PROGINS"},
             "(G;G)": {"magnitude": 0, "repute": "neutral", "summary": "common"}}
    # rs1042838: minus-oriented page; person is 0/1 at C>A on the forward strand.
    m = M.classify_snpedia("0/1", "C", "A", "minus", pages)
    assert m["source_genotype"] == "(G;T)" and m["magnitude"] == 2.5 and m["repute"] == "bad"
    assert m["user_genotype"] == "(A;C)" and m["strand"] == "complement"
    m = M.classify_snpedia("0/0", "C", "A", "minus", pages)
    assert m["source_genotype"] == "(G;G)" and m["magnitude"] == 0
    # Plus-oriented: letters as they are.
    m = M.classify_snpedia("0/1", "C", "T", "plus", {"(C;T)": {"magnitude": 3, "repute": "good", "summary": "x"}})
    assert m["source_genotype"] == "(C;T)" and m["magnitude"] == 3 and m["strand"] == "forward"
    # Unknown orientation: no genotype page is claimed, and it says so.
    m = M.classify_snpedia("0/1", "C", "T", None, {"(C;T)": {"magnitude": 3}})
    assert m["strand"] == "ambiguous" and m["magnitude"] is None
    m = M.classify_snpedia("0/1", "C", "T", "unknown", {"(C;T)": {"magnitude": 3}})
    assert m["strand"] == "ambiguous" and m["magnitude"] is None, "'unknown' from the backfill reads as no orientation"
    assert M.classify_snpedia("0/1", "C", "CT", "plus", {}) is None, "indels have no SNPedia genotype"


def test_snpedia_haploid_looks_up_the_doubled_page():
    # G6PD rs1050828 on chrX, plus-oriented page; a man called "1" at C>T
    # is Rs1050828(T;T) on SNPedia.
    pages = {"(T;T)": {"magnitude": 4, "repute": "bad", "summary": "G6PD deficiency (A- variant)"},
             "(C;T)": {"magnitude": 2, "repute": "bad", "summary": "carrier"}}
    m = M.classify_snpedia("1", "C", "T", "plus", pages)
    assert m is not None, "a haploid call was dropped from every SNPedia surface"
    assert m["source_genotype"] == "(T;T)" and m["magnitude"] == 4
    assert m["user_genotype"] == "(T)", "the person's call is shown as what it is"
    m = M.classify_snpedia("0", "C", "T", "plus", pages)
    assert m["source_genotype"] == "(C;C)" and m["magnitude"] is None


def test_pharmgkb_picks_the_persons_genotype_row():
    rows = [{"genotype": "CC", "annotation_text": "normal"},
            {"genotype": "CT", "annotation_text": "reduced"},
            {"genotype": "TT", "annotation_text": "poor"}]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/1", "C", "T", rows)] == ["reduced"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("1/1", "C", "T", rows)] == ["poor"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/0", "C", "T", rows)] == ["normal"]
    # Other strand: GA/AA rows at a C/T site.
    rows2 = [{"genotype": "GG", "annotation_text": "n"}, {"genotype": "GA", "annotation_text": "r"}, {"genotype": "AA", "annotation_text": "p"}]
    (m,) = M.classify_pharmgkb("0/1", "C", "T", rows2)
    assert m["annotation_text"] == "r" and m["strand"] == "complement"
    assert M.classify_pharmgkb("0/1", "C", "T", [{"genotype": "GG", "annotation_text": "x"}]) == [], \
        "GG is CC reversed: not carried by a het, and the rows were readable, so the annotation does not apply"
    assert M.classify_pharmgkb("./.", "C", "T", rows) == []


def test_pharmgkb_single_allele_rows_give_one_row_per_carried_allele():
    rows3 = [{"genotype": "T", "annotation_text": "carrier"}, {"genotype": "C", "annotation_text": "ref"}]
    out = M.classify_pharmgkb("0/1", "C", "T", rows3)
    assert [m["annotation_text"] for m in out] == ["carrier", "ref"], "both alleles carried, both rows, in the order given"
    assert [m["source_genotype"] for m in out] == ["T", "C"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("1/1", "C", "T", rows3)] == ["carrier"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/0", "C", "T", rows3)] == ["ref"]
    # Reversed input order is preserved: deterministic by the caller's ORDER BY id.
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/1", "C", "T", rows3[::-1])] == ["ref", "carrier"]


def test_pharmgkb_haploid():
    rows = [{"genotype": "CC", "annotation_text": "normal"},
            {"genotype": "CT", "annotation_text": "carrier"},
            {"genotype": "TT", "annotation_text": "deficient"}]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("1", "C", "T", rows)] == ["deficient"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0", "C", "T", rows)] == ["normal"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("1", "C", "T", [{"genotype": "T", "annotation_text": "a"}])] == ["a"]


def test_pharmgkb_indel_tokens_resolve_against_the_site():
    # A deletion: ref CAAG, alt C. PharmGKB writes the alleles as AAG (the
    # inserted bases without the anchor) and del.
    assert M.normalize_pharmgkb_token("del", "CAAG", "C") == "C"
    assert M.normalize_pharmgkb_token("-", "CAAG", "C") == "C"
    assert M.normalize_pharmgkb_token("ins", "CAAG", "C") == "CAAG"
    assert M.normalize_pharmgkb_token("AAG", "CAAG", "C") == "CAAG", "the anchor base is restored"
    assert M.normalize_pharmgkb_token("CAAG", "CAAG", "C") == "CAAG"
    assert M.normalize_pharmgkb_token("TTT", "CAAG", "C") is None, "not this site's insertion"
    assert M.normalize_pharmgkb_token("del", "C", "T") is None, "no deletion allele at a SNP site"
    assert M.normalize_pharmgkb_token("A", "C", "T") == "A", "a base is passed through for the strand fit"
    # An insertion: ref C, alt CAAG.
    assert M.normalize_pharmgkb_token("ins", "C", "CAAG") == "CAAG"
    assert M.normalize_pharmgkb_token("del", "C", "CAAG") == "C"

    rows = [{"genotype": "AAG/AAG", "annotation_text": "two copies"},
            {"genotype": "AAG/del", "annotation_text": "one copy"},
            {"genotype": "del/del", "annotation_text": "none"}]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("1/1", "CAAG", "C", rows)] == ["none"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/1", "CAAG", "C", rows)] == ["one copy"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/0", "CAAG", "C", rows)] == ["two copies"]
    (m,) = M.classify_pharmgkb("0/1", "CAAG", "C", rows)
    assert m["strand"] == "forward" and m["source_genotype"] == "AAG/del"
    # ins/del spellings bind the same way.
    rows2 = [{"genotype": "ins/ins", "annotation_text": "ii"}, {"genotype": "ins/del", "annotation_text": "id"},
             {"genotype": "del/del", "annotation_text": "dd"}]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/1", "C", "CAAG", rows2)] == ["id"]
    assert [m["annotation_text"] for m in M.classify_pharmgkb("0/1", "C", "CAAG", [{"genotype": "del", "annotation_text": "d"}])] == ["d"]


def test_pharmgkb_unreadable_rows_keep_the_annotation_at_variant_level():
    # Star alleles cannot be read against a site: one marker row, no text,
    # so the consumers' NOT EXISTS exclusion does not drop the annotation.
    out = M.classify_pharmgkb("0/1", "C", "T", [{"genotype": "*1/*2", "annotation_text": "x"}])
    assert len(out) == 1 and out[0]["strand"] == "unresolved"
    assert out[0]["annotation_text"] is None and out[0]["source_genotype"] is None
    assert out[0]["user_genotype"] == "(C;T)"
    # An indel spelling at a SNP site: unreadable, same marker.
    out = M.classify_pharmgkb("0/1", "C", "T", [{"genotype": "del/del", "annotation_text": "x"}])
    assert [m["strand"] for m in out] == ["unresolved"]
    # Mixed: a readable row that is the person's wins over an unreadable one.
    out = M.classify_pharmgkb("0/1", "C", "T", [{"genotype": "*1/*2", "annotation_text": "x"},
                                                {"genotype": "CT", "annotation_text": "het"}])
    assert [m["annotation_text"] for m in out] == ["het"]
    # Mixed, no readable row is the person's: still unresolved, not dropped,
    # because the unreadable row might be theirs.
    out = M.classify_pharmgkb("0/1", "C", "T", [{"genotype": "*1/*2", "annotation_text": "x"},
                                                {"genotype": "TT", "annotation_text": "hom"}])
    assert [m["strand"] for m in out] == ["unresolved"]
    assert M.classify_pharmgkb("0/1", "C", "T", []) == [], "no rows at all: nothing to say"


def test_array_reference_call_with_unknown_alt():
    """A chip's 0/0 row has alt '.': the site is the reference base alone."""
    m = M.classify_gwas("0/0", "C", ".", "rs123-C")
    assert m["strand"] == "forward" and m["copies"] == 2, "risk allele is the reference: two copies"
    assert M.classify_gwas("0/0", "C", ".", "rs123-T") is None, "the unknown ALT may be T: no claim"
    assert M.classify_gwas("0/0", "C", ".", "rs123-G") is None, "G complements C: a strand guess, no claim"
    assert M.classify_gwas("./.", "C", ".", "rs123-C") is None, "a no-call binds nothing"
    s = M.classify_snpedia("0/0", "C", ".", "plus", {"(C;C)": {"magnitude": 0, "repute": "good", "summary": "normal"}})
    assert s["source_genotype"] == "(C;C)" and s["user_genotype"] in ("CC", "C/C", "(C;C)")
    assert M.classify_snpedia("./.", "C", ".", "plus", {}) is None
    rows = [{"genotype": "CC", "annotation_text": "ref/ref"}, {"genotype": "GG", "annotation_text": "comp"}]
    out = M.classify_pharmgkb("0/0", "C", ".", rows)
    assert [o["annotation_text"] for o in out] == ["ref/ref"], out
    assert M.classify_pharmgkb("./.", "C", ".", rows) == []


def test_copy_value_escapes_carriage_returns():
    assert M._copy_value("a\rb\nc\td") == "a b c d"
    assert M._copy_value(None) == "\\N"
    assert M._copy_value("back\\slash") == "back\\\\slash"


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
