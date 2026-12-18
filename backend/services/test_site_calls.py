#!/usr/bin/env python3
"""Absence is not reference: a site with no variant row is homozygous
reference only with depth on record, and APOE is derived from two
explicit sites.

    .venv/bin/python backend/services/test_site_calls.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import site_calls as S  # noqa: E402
from backend.services import apoe as A  # noqa: E402


def test_absent_row_needs_depth_to_be_reference():
    assert S.classify(None, None)["status"] == "not_determined"
    assert S.classify(None, 19)["status"] == "no_call"
    assert S.classify(None, 20)["status"] == "hom_ref"
    assert S.classify(None, 38)["depth"] == 38
    assert not S.negative_allowed(S.classify(None, None))
    assert not S.negative_allowed(S.classify(None, 5))
    assert S.negative_allowed(S.classify(None, 40))
    assert S.phrase_absence(S.classify(None, 40)) == "not carried (homozygous reference, depth 40)"
    assert S.phrase_absence(S.classify(None, 5)).startswith("not determined (depth 5 below 20)")
    assert S.phrase_absence(S.classify(None, None)).startswith("not determined (no read depth")


def test_an_inferred_site_reads_as_no_alleles_downstream():
    from backend.services.apoe import _letters
    c = S.classify(None, None, neighborhood=(6, 41.0))
    assert _letters(c, {"ref": "C", "alt": "T"}) is None, "no ε3/ε3 from an inference (HUD-345)"
    assert "no depth at the site; inferred from nearby calls: median depth 41 within 5 kb" in S.phrase_absence(c)


def test_neighborhood_coverage_is_an_inference_not_a_negative():
    c = S.classify(None, None, neighborhood=(6, 41.0))
    assert c["status"] == "not_determined" and c["depth"] is None and c["depth_basis"] == "neighborhood"
    assert c["inferred"] and c["neighborhood_median_depth"] == 41
    assert not S.negative_allowed(c) and "not carried" not in S.phrase_absence(c), "HUD-345"
    assert "inferred from nearby calls" in S.phrase_absence(c), "an inference, labeled as one (HUD-321)"
    assert "inferred from nearby calls" in c["basis"]
    assert S.classify(None, None, neighborhood=(2, 41.0))["status"] == "not_determined", "two calls is not a sequenced region"
    assert S.classify(None, None, neighborhood=(9, 12.0))["status"] == "not_determined", "shallow neighbourhood"
    assert S.classify(None, 9, neighborhood=(9, 41.0))["status"] == "no_call", "depth at the base wins over the neighbourhood"


def test_a_row_is_a_call_with_its_own_depth():
    het = S.classify({"genotype": "0/1", "zygosity": "heterozygous", "depth": 31}, None)
    assert het["status"] == "variant" and het["depth"] == 31
    ref = S.classify({"genotype": "0/0", "zygosity": "homozygous_ref", "depth": 44}, None)
    assert ref["status"] == "hom_ref" and S.negative_allowed(ref)
    nocall = S.classify({"genotype": "./.", "zygosity": "nocall", "depth": 3}, 50)
    assert nocall["status"] == "no_call", "a no-call row is not rescued by a depth row"


def test_apoe_haplotypes():
    assert A.diplotype_from(("T", "T"), ("C", "C")) == ("ε3/ε3", None)
    assert A.diplotype_from(("T", "C"), ("C", "C")) == ("ε3/ε4", None)
    assert A.diplotype_from(("C", "C"), ("C", "C")) == ("ε4/ε4", None)
    assert A.diplotype_from(("T", "T"), ("C", "T")) == ("ε2/ε3", None)
    assert A.diplotype_from(("T", "T"), ("T", "T")) == ("ε2/ε2", None)
    dip, note = A.diplotype_from(("C", "T"), ("T", "C"))
    assert dip == "ε2/ε4" and "phase" in note
    dip, note = A.diplotype_from(("C", "C"), ("C", "T"))
    assert dip == "ε1/ε4" and "ε1" in note


def test_apoe_letters_from_calls():
    site = A.SITES["rs429358"]
    assert A._letters({"status": "hom_ref"}, site) == ("T", "T")
    assert A._letters({"status": "variant", "genotype": "0/1", "ref": "T", "alt": "C"}, site) == ("T", "C")
    assert A._letters({"status": "variant", "genotype": "1|1", "ref": "T", "alt": "C"}, site) == ("C", "C")
    assert A._letters({"status": "no_call"}, site) is None
    assert A._letters({"status": "not_determined"}, site) is None
    assert A._letters({"status": "variant", "genotype": "0/1", "ref": "T", "alt": "TA"}, site) is None, "an indel is not an ε allele"


class _Conn:
    """A stand-in connection: variant rows and depth rows by (chrom, pos)."""
    def __init__(self, variants, depths):
        self.variants, self.depths = variants, depths

    def execute(self, sql, params):
        if "PERCENTILE_CONT" in sql:
            return _Cur([{"n": 0, "med": None}])
        loci = list(zip(params[1::2], params[2::2]))
        if "FROM variants" in sql:
            rows = [dict(chrom=c, pos=p, **self.variants[(c, p)]) for c, p in loci if (c, p) in self.variants]
        else:
            rows = [{"chrom": c, "pos": p, "depth": self.depths[(c, p)]} for c, p in loci if (c, p) in self.depths]
        return _Cur(rows)


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


R1, R2 = (A.SITES["rs429358"]["chrom"], A.SITES["rs429358"]["pos"]), (A.SITES["rs7412"]["chrom"], A.SITES["rs7412"]["pos"])


def test_apoe_call_without_depth_is_not_determined():
    """The commonest genome — no row at either site — cannot be called
    ε3/ε3 until the reads say both sites were covered."""
    res = A.call_apoe(_Conn({}, {}), 1)
    assert res["status"] == "not_determined" and res["diplotype"] is None
    assert "rs429358" in res["note"] and "rs7412" in res["note"]
    res = A.call_apoe(_Conn({}, {R1: 41, R2: 37}), 1)
    assert res["status"] == "called" and res["diplotype"] == "ε3/ε3"
    assert res["sites"]["rs429358"]["depth"] == 41 and res["sites"]["rs7412"]["genotype"] == "C/C"
    res = A.call_apoe(_Conn({}, {R1: 41, R2: 12}), 1)
    assert res["status"] == "not_determined" and "rs7412" in res["note"] and "rs429358" not in res["note"].split("rs7412")[0].split("—")[1]


def test_apoe_call_from_variant_rows():
    variants = {R1: {"rsid": "rs429358", "ref": "T", "alt": "C", "genotype": "0/1", "zygosity": "heterozygous", "depth": 33}}
    res = A.call_apoe(_Conn(variants, {R2: 29}), 1)
    assert res["status"] == "called" and res["diplotype"] == "ε3/ε4"
    assert res["sites"]["rs429358"]["genotype"] == "T/C" and res["sites"]["rs429358"]["depth"] == 33
    res = A.call_apoe(_Conn(variants, {}), 1)
    assert res["status"] == "not_determined", "one het row and an unread rs7412 is not ε3/ε4"
    text = A.summary_text(A.call_apoe(_Conn(variants, {R2: 29}), 1))
    assert "ε3/ε4" in text and "rs429358 (chr19:44,908,684) T/C depth 33" in text and "rs7412 (chr19:44,908,822) C/C depth 29" in text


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
