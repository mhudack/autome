#!/usr/bin/env python3
"""SNPedia pages are parsed with their strand, and the genotype page title
is built on that strand.

Before this, the title was built from forward-strand letters sorted
alphabetically. For the third of SNPedia pages that are minus-oriented
that page does not exist (so no magnitude), and at an A/T or C/G site it
names the complementary genotype (so the wrong repute). The page text
below is the real rs1042838 template, which is minus-oriented.

    .venv/bin/python pipeline/test_snpedia_orientation.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline.snpedia_client import SNPediaClient, genotype_to_snpedia_format  # noqa: E402

PAGE = """{{Rsnum
|rsid=1042838
|Gene=PGR
|Chromosome=11
|position=101062681
|Orientation=minus
|ReferenceAllele=G
|MissenseAllele=T
|GMAF=0.09504
|Assembly=GRCh38
|geno1=(G;G)
|geno2=(G;T)
|geno3=(T;T)
|Gene_s=PGR
|StabilizedOrientation=minus
}}
Minor [[allele]] (T) of this [[SNP]] identifies the [[PROGINS]] allele.
[[Category:Is a snp]]
"""


def test_orientation_and_alleles_are_parsed():
    p = SNPediaClient(use_cache=False).parse_snp_page(PAGE)
    assert p["orientation"] == "minus"
    assert p["reference_allele"] == "G"
    assert p["genotypes"] == ["(G;G)", "(G;T)", "(T;T)"]
    assert p["gene"] == "PGR" and p["position"] == 101062681


def test_genotype_title_is_on_the_pages_strand():
    # Forward strand at this site is C>A (the page's G>T complemented).
    assert genotype_to_snpedia_format("0/1", "C", "A", "minus") == "(G;T)"
    assert genotype_to_snpedia_format("1/1", "C", "A", "minus") == "(T;T)"
    assert genotype_to_snpedia_format("0/0", "C", "A", "minus") == "(G;G)"
    assert genotype_to_snpedia_format("0/1", "C", "A", "plus") == "(A;C)"
    assert genotype_to_snpedia_format("0/1", "C", "A") == "(A;C)", "no orientation given: forward, as before"
    assert genotype_to_snpedia_format("0/1", "C", "CT", "plus") is None, "indels have no genotype page"
    assert genotype_to_snpedia_format("./.", "C", "A", "plus") is None


def test_plus_page_without_stabilized_field_still_parses():
    p = SNPediaClient(use_cache=False).parse_snp_page("{{Rsnum\n|rsid=1\n|Orientation=plus\n|geno1=(A;A)\n}}")
    assert p["orientation"] == "plus" and p["reference_allele"] is None
    assert p["magnitude"] is None and p["repute"] is None, "an rsID page has no genotype values of its own"


def test_haploid_call_names_the_doubled_page():
    # G6PD rs1050828 on chrX: a man's call is one letter, the page is (T;T).
    assert genotype_to_snpedia_format("1", "C", "T", "plus") == "(T;T)"
    assert genotype_to_snpedia_format("0", "C", "T", "plus") == "(C;C)"
    assert genotype_to_snpedia_format("1", "C", "T", "minus") == "(A;A)"


def test_genotype_list_reaches_past_geno9():
    page = "{{Rsnum\n|rsid=2\n|Orientation=plus\n" + "".join(
        f"|geno{i}=(A;{'ACGT'[i % 4]})\n" for i in range(1, 12)) + "}}"
    p = SNPediaClient(use_cache=False).parse_snp_page(page)
    assert len(p["genotypes"]) == 11, "geno10 and geno11 were cut off by a single-digit pattern"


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
