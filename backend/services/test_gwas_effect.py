#!/usr/bin/env python3
"""GWAS effect rendering: dosage from the match row, a signed typed effect
from the importer's columns, and no zero asserted from an absent row.

    .venv/bin/python backend/services/test_gwas_effect.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import gwas_effect as E  # noqa: E402

SAVAGE = {"risk_allele": "rs12206087-A", "or_beta": 0.038, "effect_type": "beta",
          "effect_direction": "increase", "odds_ratio": None, "beta": 0.038, "beta_unit": "unit",
          "first_author": "Savage JE", "date": "2018-01-11", "pubmed_id": "29326435",
          "source_allele": "A", "copies": 1, "strand": "forward", "ref": "A", "alt": "G"}


def test_the_acceptance_rendering():
    assert E.summary_line("rs12206087", SAVAGE) == \
        "rs12206087: 1 effect allele (A), β=+0.038 unit (Savage 2018)"
    d = E.describe(SAVAGE)
    assert d["effect_allele"] == "A" and d["other_allele"] == "G"
    assert d["effect_allele_dosage"] == 1 and d["dosage_basis"] == "observed"
    assert d["citation"] == "Savage 2018"


def test_beta_is_signed_and_z_scores_are_not_odds_ratios():
    down = dict(SAVAGE, effect_direction="decrease", beta=-0.038)
    assert E.effect_phrase(down) == "β=-0.038 unit (Savage 2018)"
    z = dict(SAVAGE, or_beta=6.8, beta=6.8, beta_unit="z-score")
    assert E.effect_phrase(z) == "β=+6.8 z-score (Savage 2018)"
    orr = {"or_beta": 1.08, "effect_type": "or", "odds_ratio": 1.08, "first_author": "Smith A", "date": "2019-05-01"}
    assert E.effect_phrase(orr) == "OR 1.08 (Smith 2019)"
    untyped = {"or_beta": 6.8, "pubmed_id": "123"}
    assert E.effect_phrase(untyped) == "6.80 as reported, type unknown (PMID 123)"
    nodir = dict(SAVAGE, effect_direction=None, beta=None)
    assert E.effect_phrase(nodir) == "β=0.038 unit, direction not reported (Savage 2018)"
    assert E.effect_phrase({"or_beta": None}) is None


def test_the_interval_rides_along_when_the_catalog_gives_one():
    with_ci = dict(SAVAGE, ci_95="[0.032-0.044] unit increase")
    assert E.effect_phrase(with_ci) == "β=+0.038 unit [0.032-0.044] (Savage 2018)"
    assert E.ci_range("[1.05-1.12]") == "[1.05-1.12]"
    assert E.ci_range("[NR] unit increase") is None, "NR is not an interval"
    assert E.ci_range("NR z score increase") is None and E.ci_range(None) is None


def test_dosage_is_never_zero_from_an_absent_row():
    absent = dict(SAVAGE, source_allele=None, copies=None, strand=None)
    d = E.describe(absent)
    assert d["effect_allele_dosage"] is None
    assert d["dosage_basis"] == "no_call_at_site"
    assert d["dosage"] == "effect-allele count not assessed"
    assert d["effect_allele"] == "A", "the catalog's allele is still named"
    amb = dict(SAVAGE, copies=None, strand="ambiguous", ref="A", alt="T")
    assert E.describe(amb)["dosage_basis"] == "ambiguous"
    assert E.dosage_phrase(2, "forward") == "2 effect alleles"
    assert E.dosage_phrase(0, "complement") == "0 effect alleles", "a zero from a row is a real zero"


def test_other_allele_needs_a_biallelic_site():
    assert E.other_allele("A", "A", "G") == "G"
    assert E.other_allele("G", "A", "G") == "A"
    assert E.other_allele("A", "A", "G,T") is None
    assert E.other_allele("C", "A", "G") is None
    assert E.allele_base("rs1-?") is None and E.allele_base("rs1-A") == "A"


def test_citation_falls_back():
    assert E.citation("Savage JE", "2018-01-11") == "Savage 2018"
    assert E.citation("Savage JE", None) == "Savage"
    assert E.citation(None, "2018-01-11", "99") == "PMID 99"
    assert E.citation(None, None, None) is None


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
