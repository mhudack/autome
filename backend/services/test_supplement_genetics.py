#!/usr/bin/env python3
"""The supplement engine's genetic rules, allele-aware (audit H9).

Before this, any `1` in the genotype fired a trigger — inverted for
rs13266634, whose risk allele is the reference — and the condition
exclusions compared letter pairs with `0/1` strings and never fired,
including the HFE iron-overload exclusion. These are pure functions over
the person's (genotype, ref, alt) call; no database.

    .venv/bin/python backend/services/test_supplement_genetics.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
# The engine imports the database module, which insists on a URL at import;
# nothing here connects.
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
from backend.services import supplement_engine as E  # noqa: E402

HFE = E.GENETIC_CONDITION_EXCLUSIONS["hemochromatosis"]
GILBERT = E.GENETIC_CONDITION_EXCLUSIONS["gilbert_syndrome"]


def test_reference_risk_allele_fires_on_the_risk_genotype():
    m = E.GENE_SUPPLEMENT_MAP["rs13266634"]          # SLC30A8: risk C is the reference base
    # 0/1 carries one C: fires with one copy.
    t = E.genetic_trigger("rs13266634", m, ("0/1", "C", "T"), True)
    assert t and t["copies"] == 1 and t["risk_allele"] == "C", t
    # 1/1 is T/T: no C, and the old rule fired here.
    assert E.genetic_trigger("rs13266634", m, ("1/1", "C", "T"), True) is None
    # No row with the site confirmed by the reads is C/C: two copies.
    t = E.genetic_trigger("rs13266634", m, None, True, confirmed_ref=True)
    assert t and t["copies"] == 2 and t["genotype"] == "0/0" and t["strand"] == "reference"
    # No row without depth on record: not determined, never fires.
    assert E.genetic_trigger("rs13266634", m, None, True) is None, "absence is not reference without depth"
    # No row and no genome: nothing to say.
    assert E.genetic_trigger("rs13266634", m, None, False, confirmed_ref=True) is None


def test_alternate_risk_allele_needs_a_copy_and_absence_is_reference():
    m = E.GENE_SUPPLEMENT_MAP["rs1801133"]           # MTHFR C677T, T on the gene strand
    t = E.genetic_trigger("rs1801133", m, ("0/1", "G", "A"), True)
    assert t and t["copies"] == 1 and t["strand"] == "complement", "T is the A on the forward strand"
    assert E.genetic_trigger("rs1801133", m, ("1/1", "G", "A"), True)["copies"] == 2
    assert E.genetic_trigger("rs1801133", m, ("0/0", "G", "A"), True) is None
    assert E.genetic_trigger("rs1801133", m, None, True, confirmed_ref=True) is None, "confirmed reference: no T"
    assert E.genetic_trigger("rs1801133", m, None, True) is None, "unconfirmed absence: not determined"
    assert E.genetic_trigger("rs1801133", m, ("./.", "G", "A"), True) is None, "a no-call never fires"


def test_fut2_needs_both_copies():
    m = E.GENE_SUPPLEMENT_MAP["rs601338"]
    assert m["min_copies"] == 2 and "AA genotype" in m["reasoning"]
    assert E.genetic_trigger("rs601338", m, ("0/1", "G", "A"), True) is None, "one copy is a secretor"
    t = E.genetic_trigger("rs601338", m, ("1/1", "G", "A"), True)
    assert t and t["copies"] == 2


def test_strand_flip_and_ambiguity():
    assert E.risk_allele_copies("0/1", "G", "A", "T") == (1, "complement")
    assert E.risk_allele_copies("1/1", "G", "A", "T") == (2, "complement")
    assert E.risk_allele_copies("0/1", "G", "A", "A") == (1, "forward")
    assert E.risk_allele_copies("0/1", "A", "T", "A") == (None, "ambiguous"), "A/T site: the letter cannot say"
    assert E.risk_allele_copies("0/1", "G", "A", "C") == (1, "complement"), "C on the other strand is the reference G"
    assert E.risk_allele_copies("0/1", "G", "A", "GG") == (None, "none")
    assert E.risk_allele_copies("./.", "G", "A", "A") == (None, "nocall")


def test_hfe_exclusion_requires_homozygous_c282y_or_compound_het():
    c282y = "rs1800562"
    h63d = "rs1799945"
    # C282Y heterozygous alone: a carrier, not the condition.
    assert E.evaluate_condition("hemochromatosis", HFE, {c282y: ("0/1", "G", "A")}, True) is None
    # H63D homozygous alone: not the condition either.
    assert E.evaluate_condition("hemochromatosis", HFE, {h63d: ("1/1", "C", "G")}, True) is None
    # C282Y homozygous.
    hit = E.evaluate_condition("hemochromatosis", HFE, {c282y: ("1/1", "G", "A")}, True)
    assert hit and hit["excluded_supplements"] == HFE["excluded_supplements"]
    assert hit["rsid"] == c282y and "2 copies" in hit["genotype"], hit
    # Compound heterozygous.
    hit = E.evaluate_condition("hemochromatosis", HFE,
                               {c282y: ("0/1", "G", "A"), h63d: ("0/1", "C", "G")}, True)
    assert hit and hit["rsid"] == f"{h63d}, {c282y}"
    assert {m["rsid"]: m["copies"] for m in hit["markers"]} == {c282y: 1, h63d: 1}
    # The old letter-pair table could not fire on a 0/1 string at all; the
    # exclusion is what drops iron from the recommendations.
    assert "iron" in hit["excluded_supplements"]


def test_hfe_exclusion_reads_the_call_on_the_other_strand():
    # A file that writes C282Y as C>T (the complement of G>A) still counts.
    hit = E.evaluate_condition("hemochromatosis", HFE, {"rs1800562": ("1/1", "C", "T")}, True)
    assert hit and hit["markers"][0]["copies"] == 2


def test_gilbert_exclusion_is_recessive():
    assert E.evaluate_condition("gilbert", GILBERT, {"rs887829": ("0/1", "C", "T")}, True) is None
    hit = E.evaluate_condition("gilbert", GILBERT, {"rs887829": ("1/1", "C", "T")}, True)
    assert hit and "milk_thistle" in hit["excluded_supplements"]
    # The TA-repeat spelled as text, exact match only (phased separator normalized).
    hit = E.evaluate_condition("gilbert", GILBERT, {"rs3064744": ("TA7/TA7", "TA6", "TA7")}, True)
    assert hit and hit["rsid"] == "rs3064744"
    hit_phased = E.evaluate_condition("gilbert", GILBERT, {"rs3064744": ("TA7|TA7", "TA6", "TA7")}, True)
    assert hit_phased and hit_phased["rsid"] == "rs3064744"
    hit_77 = E.evaluate_condition("gilbert", GILBERT, {"rs3064744": ("7|7", "6", "7")}, True)
    assert hit_77 and hit_77["rsid"] == "rs3064744"
    assert E.evaluate_condition("gilbert", GILBERT, {"rs3064744": ("TA6/TA7", "TA6", "TA7")}, True) is None


def test_no_genome_means_no_condition():
    assert E.evaluate_condition("hemochromatosis", HFE, {}, False) is None
    assert E.evaluate_condition("hemochromatosis", HFE, {}, True) is None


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
