#!/usr/bin/env python3
"""The allele-binding helper: letters from a call, strand fit, copies.

Guards the September 2026 fix that bound GWAS, SNPedia and PharmGKB
associations to the alleles the person carries. The cases here are the
ones that went wrong or nearly did: a risk allele given on the other
strand (rs1042838's SNPedia page is minus-oriented), an A/T site where
both strands fit and nothing can be concluded from letters alone, the
old VCF loader's comma-joined alt, a no-call — and, from the audit that
followed, a three-allele site that is not ambiguous after all, and a
man's single-letter chrX call against a two-letter source genotype.

    .venv/bin/python backend/services/test_alleles.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import alleles as A  # noqa: E402


def test_letters_from_calls():
    assert A.letter_alleles("0/1", "C", "T") == ("C", "T")
    assert A.letter_alleles("1/1", "C", "T") == ("T", "T")
    assert A.letter_alleles("0/0", "C", "T") == ("C", "C")
    assert A.letter_alleles("1/2", "C", "T,G") == ("T", "G"), "old comma-joined alt"
    assert A.letter_alleles("1", "A", "G") == ("G",), "haploid"
    assert A.letter_alleles("0|1", "C", "T") == ("C", "T"), "phased separator"
    assert A.letter_alleles("./.", "C", "T") is None
    assert A.letter_alleles("./1", "C", "T") is None
    assert A.letter_alleles(None, "C", "T") is None
    assert A.letter_alleles("0/3", "C", "T") is None, "index past the alts"


def test_risk_allele_fit():
    assert A.fit_allele("T", "C", "T").strand == "forward"
    assert A.fit_allele("C", "C", "T").strand == "forward"
    f = A.fit_allele("A", "C", "T")            # A is the complement of T
    assert f.strand == "complement" and f.alleles == ("T",)
    assert A.fit_allele("G", "C", "T").strand == "complement", "G on the reverse strand is the C"
    assert A.fit_allele("AT", "C", "T").strand == "none", "only a non-base can fit neither strand at a SNP"
    assert A.fit_allele("A", "A", "T").strand == "ambiguous", "A/T site: both strands fit"
    assert A.fit_allele("C", "C", "G").strand == "ambiguous", "C/G site likewise"
    assert A.fit_allele("?", "C", "T").strand == "none"
    assert A.fit_allele(None, "C", "T").strand == "none"


def test_ambiguity_is_only_a_biallelic_at_or_cg_site():
    # Three alleles: A, T and G. "A" and its complement both sit in the
    # site, but the site as a whole is not its own complement, so the
    # forward reading is the only consistent one.
    assert A.strand_ambiguous({"A", "T"}) and A.strand_ambiguous({"C", "G"})
    assert not A.strand_ambiguous({"A", "T", "G"})
    assert not A.strand_ambiguous({"C", "T"})
    f = A.fit_allele("A", "A", "T,G")
    assert f.strand == "forward" and f.alleles == ("A",)
    assert A.fit_allele("C", "A", "T,G").strand == "complement", "C is not at the site; its complement G is"
    assert A.fit_genotype("(A;T)", "A", "T,G").strand == "forward"
    assert A.fit_genotype("(A;T)", "A", "T").strand == "ambiguous", "the biallelic case is unchanged"
    # A self-complementary allele at an indel site: AT reads AT on both
    # strands; the site {AT, A} is not ambiguous.
    assert A.fit_allele("AT", "AT", "A").strand == "forward"
    assert A.carries(A.letter_alleles("0/1", "A", "T,G"), ("A",)) == 1, "and the copy count is kept"


def test_copies_carried():
    het = A.letter_alleles("0/1", "C", "T")
    hom = A.letter_alleles("1/1", "C", "T")
    assert A.carries(het, ("T",)) == 1
    assert A.carries(hom, ("T",)) == 2
    assert A.carries(het, ("C",)) == 1
    assert A.carries(A.letter_alleles("0/0", "C", "T"), ("T",)) == 0
    assert A.carries(None, ("T",)) is None
    assert A.carries(het, ("C", "T")) == 1 and A.carries(het, ("T", "C")) == 1
    assert A.carries(hom, ("C", "T")) == 0


def test_haploid_call_matches_the_doubled_genotype():
    # G6PD rs1050828, chrX, C>T; a man is called "1", one letter.
    hemi = A.letter_alleles("1", "C", "T")
    assert hemi == ("T",)
    assert A.carries(hemi, ("T", "T")) == 1, "a hemizygous T is the source's (T;T)"
    assert A.carries(hemi, ("C", "T")) == 0, "and is not the heterozygote"
    assert A.carries(hemi, ("C", "C")) == 0
    assert A.carries(hemi, ("T",)) == 1, "one copy of the allele, not two"
    assert A.carries(A.letter_alleles("0", "C", "T"), ("T",)) == 0
    assert A.genotype_string(hemi) == "(T)"
    assert A.genotype_string(hemi, diploid=True) == "(T;T)", "how SNPedia and PharmGKB name it"
    assert A.genotype_string(hemi, orientation="minus", diploid=True) == "(A;A)"
    assert A.genotype_string(("C", "T"), diploid=True) == "(C;T)", "diploid=True changes nothing for a diploid call"


def test_snpedia_genotype_with_declared_orientation():
    # rs1042838: page is minus-oriented, ReferenceAllele=G there, so the
    # reference-strand allele is C. A person called 0/1 at C>A carries (C;A)
    # on the forward strand, which is (G;T) in the page's orientation.
    f = A.fit_genotype("(G;T)", "C", "A", orientation="minus")
    assert f.strand == "forward" and f.alleles == ("C", "A")
    assert A.carries(A.letter_alleles("0/1", "C", "A"), f.alleles) == 1
    assert A.fit_genotype("(G;G)", "C", "A", orientation="minus").alleles == ("C", "C")
    assert A.fit_genotype("(G;T)", "C", "A", orientation="plus").strand == "none", "wrong strand declared → no fit, no guess"
    assert A.genotype_string(A.letter_alleles("0/1", "C", "A"), orientation="minus") == "(G;T)"
    assert A.genotype_string(A.letter_alleles("0/1", "C", "A")) == "(A;C)"


def test_genotype_without_orientation_is_inferred_or_flagged():
    assert A.fit_genotype("(C;T)", "C", "T").strand == "forward"
    assert A.fit_genotype("CT", "C", "T").strand == "forward", "PharmGKB spelling"
    f = A.fit_genotype("(G;A)", "C", "T")
    assert f.strand == "complement" and sorted(f.alleles) == ["C", "T"]
    assert A.fit_genotype("(A;T)", "A", "T").strand == "ambiguous"
    assert A.fit_genotype("(G;G)", "C", "T").strand == "complement", "(G;G) reversed is (C;C)"
    assert A.fit_genotype("(G;T)", "C", "T").strand == "none", "G and T cannot both be one strand of C/T"
    assert A.fit_genotype("(I;D)", "C", "CT").strand == "none", "indel shorthand is not a base"
    assert A.fit_genotype("", "C", "T").strand == "none"


def test_complement():
    assert A.complement("A") == "T" and A.complement("C") == "G"
    assert A.complement("ACG") == "CGT", "multi-base alleles reverse-complement"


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
