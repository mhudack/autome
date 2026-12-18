#!/usr/bin/env python3
"""Evidence tiers are rules, not words: the same fields always give the
same tier, T3 verdicts carry no risk language, and the acceptance cases
from the Sep 26, 2026 ticket land where the ticket says.

    .venv/bin/python backend/services/test_evidence_tiers.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import evidence_tiers as T  # noqa: E402


def test_acceptance_cases():
    # A zero-star ClinVar essential-tremor record in TGM4: T3.
    assert T.tier_clinvar("Pathogenic", 0, "TGM4")[0] == "T3"
    # SNPedia magnitude-2 candidate-gene hits (CSF2RA, IL3RA): T3.
    assert T.tier_snpedia()[0] == "T3"
    # A large-consortium PRS with validation: T1.
    assert T.tier_prs(184_000, True)[0] == "T1"
    # Factor V Leiden-style: 2-star P/LP in F5 (not ACMG SF): T2.
    assert T.tier_clinvar("Pathogenic", 2, "F5")[0] == "T2"
    # HFE C282Y 2-star in an ACMG SF gene: T1.
    t, rule = T.tier_clinvar("Pathogenic/Pathogenic, low penetrance; risk factor", 2, "HFE")
    assert t == "T1" and "ACMG" in rule


def test_clinvar_rules():
    assert T.tier_clinvar("Benign", 3, "BRCA1")[0] == "T3"
    assert T.tier_clinvar("Conflicting classifications of pathogenicity", 1, "BRCA1") == ("T3", "clinvar: conflicting classification")
    assert T.tier_clinvar("Likely pathogenic", 1, "XYZ")[0] == "T2"
    assert T.tier_clinvar("Pathogenic", 3, "BRCA2;ZAR1L")[0] == "T1", "a gene list still matches"
    assert T.tier_clinvar("Pathogenic", 3, "BRCA2", allele_exact=False)[0] == "T3"


def test_pharmgkb_gwas_prs_pharmcat():
    assert T.tier_pharmgkb("1A")[0] == "T1" and T.tier_pharmgkb("2b")[0] == "T2" and T.tier_pharmgkb("3")[0] == "T3"
    assert T.tier_gwas("beta", "increase", "[0.032-0.044] unit increase", "120,934 British ancestry individuals")[0] == "T2"
    assert T.tier_gwas("beta", "increase", "[0.032-0.044] unit increase", "2,000 individuals")[0] == "T3"
    assert T.tier_gwas("beta", "increase", "NR unit increase", "120,934 individuals")[0] == "T3", "no interval"
    assert T.tier_gwas(None, None, None, "120,934 individuals")[0] == "T3"
    assert T.tier_gwas("or", "increase", "[1.1-1.3]", "50,000 cases", risk_allele=None)[0] == "T3"
    assert T.parse_n("120,934 British ancestry individuals, 127,548 individuals") == 120934
    assert T.tier_prs(50_000, True)[0] == "T2" and T.tier_prs(50_000, False)[0] == "T3"
    assert T.tier_pharmcat("called", True)[0] == "T1" and T.tier_pharmcat("called", False)[0] == "T2"
    assert T.tier_pharmcat("ambiguous", True)[0] == "T3"
    assert T.tier_apoe("called")[0] == "T2" and T.tier_apoe("not_determined")[0] == "T3"


def test_best_and_verdicts():
    assert T.best("T3", "T1", None) == "T1" and T.best() == "T3"
    assert T.verdict_allowed("T1", "elevated risk")
    assert not T.verdict_allowed("T3", "3x schizophrenia risk")
    assert not T.verdict_allowed("T3", "protective")
    assert T.verdict_allowed("T3", "association reported")
    assert T.constrain_verdict("T3", "elevated risk") == "association reported; not established for you"
    assert T.constrain_verdict("T2", "modestly higher than average") == "modestly higher than average"
    assert T.tier_from_confidence("established") == "T1" and T.tier_from_confidence("x") == "T3"


def test_items_get_the_same_answer_as_rows():
    assert T.tier_for_item({"source": "ClinVar", "significance": "Pathogenic", "review_stars": 2, "gene": "LDLR"})[0] == "T1"
    assert T.tier_for_item({"source": "SNPedia", "magnitude": 4.0})[0] == "T3"
    assert T.tier_for_item({"source": "GWAS", "trait": "x"})[0] == "T3", "aggregates are never more than T3"
    assert T.tier_for_item({"source": "PharmCAT", "diplotype": "*1/*2", "reference_positions_depth_confirmed": False})[0] == "T2"
    assert T.tier_for_item({"source": "X", "evidence_tier": "T1", "tier_rule": "stored"}) == ("T1", "stored")
    assert len(T.ACMG_SF_V32) == 81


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
