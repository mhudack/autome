#!/usr/bin/env python3
"""PharmCAT display fields (HUD-112).

* A called single-variant gene (VKORC1, IFNL3) has no PharmCAT phenotype,
  so it carries its genotype; an uncalled one carries nothing (the page then
  says "not determined").
* A positive RYR1 or CACNA1S call from a chip carries the ClinVar chip-row
  label; a reference call, a whole-genome call and any other gene don't.
* A called genotype resting on reference-filled positions the reads don't
  confirm is withheld; a single allele is a genotype only on chrX.
* Guidance resting on a chip-unconfirmed call carries the same label, and
  so does the insights signal item for the call.
* The API route adds the fields to every gene row and guidance entry,
  keeping every key it already returned.

    .venv/bin/python backend/services/test_pgx_display.py
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
from backend.services import pgx_display as P  # noqa: E402
from backend.services.clinvar_rules import ARRAY_ROW_LABEL  # noqa: E402

VKORC1_HET = "rs9923231 reference (C)/rs9923231 variant (T)"


def test_vkorc1_genotype_on_the_coding_strand():
    assert P.single_variant_genotype(VKORC1_HET) == "−1639 G/A"
    assert P.single_variant_genotype("rs9923231 variant (T)/rs9923231 variant (T)") == "−1639 A/A"
    assert P.single_variant_genotype("rs9923231 reference (C)/rs9923231 reference (C)") == "−1639 G/G"


def test_unnamed_single_site_reads_plus_strand():
    assert P.single_variant_genotype("rs12979860 reference (C)/rs12979860 variant (T)") == "rs12979860 C/T"


def test_single_allele_only_on_chrx():
    # One allele is a hemizygous call only on a chrX gene; elsewhere it is
    # not a genotype (geneticist F5).
    assert P.single_variant_genotype("rs12979860 variant (T)") is None
    assert P.single_variant_genotype("rs12979860 variant (T)", gene="IFNL3") is None
    assert P.single_variant_genotype("rs9923231 variant (T)", gene="VKORC1") is None
    assert P.single_variant_genotype("rs1050828 variant (T)", gene="G6PD") == "rs1050828 T"


def _vk(**kw):
    row = {"gene": "VKORC1", "diplotype": "rs9923231 reference (C)/rs9923231 reference (C)",
           "status": "called", "assay": "wgs"}
    row.update(kw)
    return P.display_fields(row)


def test_ref_filled_unconfirmed_withholds_the_genotype():
    # WGS runs PharmCAT with --missing-to-ref: a G/G resting on a filled
    # position the reads don't confirm is not shown (geneticist F1).
    assert _vk(n_positions_missing=1, missing_depth_ok=False)["genotype_label"] is None
    assert _vk(n_positions_missing=1, missing_depth_ok=None)["genotype_label"] is None
    assert _vk(n_positions_missing=1, missing_depth_ok=True)["genotype_label"] == "−1639 G/G"
    assert _vk(n_positions_missing=0, missing_depth_ok=None)["genotype_label"] == "−1639 G/G"
    assert _vk()["genotype_label"] == "−1639 G/G", "no missing count recorded: nothing filled"


def test_guidance_resting_on_an_unconfirmed_chip_call():
    def rows(assay):
        return [dict(r, **P.display_fields(r)) for r in (
            {"gene": "RYR1", "diplotype": "Reference/c.7300G>A", "status": "called", "assay": assay},
            {"gene": "CACNA1S", "diplotype": "Reference/Reference", "status": "called", "assay": assay},
            {"gene": "CYP2C9", "diplotype": "*1/*1", "status": "called", "assay": assay})]
    chip, wgs = rows("array"), rows("wgs")
    for genes in ("RYR1", "CACNA1S,RYR1", " ryr1 , CACNA1S"):
        f = P.guidance_fields(genes, chip)
        assert f["confirmation"] == "array_unconfirmed" and f["confirmation_label"] == ARRAY_ROW_LABEL, genes
        assert P.guidance_fields(genes, wgs) == {"confirmation": None, "confirmation_label": None}, genes
    for genes in ("CACNA1S", "CYP2C9", "", None):
        assert P.guidance_fields(genes, chip)["confirmation"] is None, genes


def test_insights_item_labels_a_chip_mh_call():
    from backend.services.dna_insights import (pharmcat_signal_item, CHIP_UNCONFIRMED_PGX_KIND,
                                               CHIP_UNCONFIRMED_PGX_DETAIL)
    base = {"gene": "RYR1", "diplotype": "Reference/c.7300G>A",
            "phenotype": "Malignant Hyperthermia Susceptibility", "n_positions_missing": 0,
            "missing_depth_ok": None, "missing_min_depth": None, "status": "called"}
    chip = pharmcat_signal_item(dict(base, assay="array"))
    assert chip["evidence_kind"] == "guideline (array genotype, not clinically confirmed)" == CHIP_UNCONFIRMED_PGX_KIND
    assert chip["detail"].endswith(CHIP_UNCONFIRMED_PGX_DETAIL)
    assert CHIP_UNCONFIRMED_PGX_DETAIL == ("Array genotype, not clinically confirmed. Rare-variant calls from "
                                           "genotyping chips require confirmation by sequencing before they "
                                           "are acted on.")
    assert "Guideline-grade" not in chip["detail"]
    wgs = pharmcat_signal_item(dict(base, assay="wgs"))
    assert wgs["evidence_kind"] == "guideline" and wgs["detail"].endswith("Guideline-grade evidence.")
    filled = pharmcat_signal_item(dict(base, gene="CYP2C19", diplotype="*2/*2", assay="wgs",
                                       n_positions_missing=2, missing_depth_ok=False))
    assert filled["evidence_kind"] == "guideline (reference positions unconfirmed)"
    assert "2 PGx positions were filled as reference" in filled["detail"]


def test_not_called_is_not_a_genotype():
    for status in ("unknown", "not_determined", "not_callable", "ambiguous"):
        assert P.single_variant_genotype(VKORC1_HET, status) is None, status
    assert P.single_variant_genotype(None) is None
    assert P.single_variant_genotype("") is None
    assert P.single_variant_genotype(VKORC1_HET, None) == "−1639 G/A", "pre-m129 rows are called"


def test_star_alleles_and_mixed_sites_are_not_single_variant():
    assert P.single_variant_genotype("*1/*15") is None
    assert P.single_variant_genotype("Reference/c.7300G>A") is None
    assert P.single_variant_genotype("rs1 reference (C)/rs2 variant (T)") is None
    assert P.single_variant_genotype(f"{VKORC1_HET} | rs9923231 variant (T)/rs9923231 variant (T)") is None


def test_mh_chip_positive_is_unconfirmed():
    for gene, dip in (("RYR1", "Reference/c.7300G>A"), ("CACNA1S", "Reference/c.520C>T"),
                      ("ryr1", "c.1840C>T/c.1840C>T")):
        f = P.display_fields({"gene": gene, "diplotype": dip, "status": "called", "assay": "array"})
        assert f["confirmation"] == "array_unconfirmed", (gene, dip)
        assert f["confirmation_label"] == ARRAY_ROW_LABEL == "Array genotype · not clinically confirmed"
    amb = P.display_fields({"gene": "RYR1", "diplotype": "Reference/Reference | Reference/c.103T>C",
                            "status": "ambiguous", "assay": "array"})
    assert amb["confirmation"] == "array_unconfirmed", "any candidate naming a variant"


def test_mh_not_unconfirmed_otherwise():
    cases = [
        {"gene": "RYR1", "diplotype": "Reference/Reference", "status": "called", "assay": "array"},
        {"gene": "RYR1", "diplotype": "Reference/c.7300G>A", "status": "called", "assay": "wgs"},
        {"gene": "RYR1", "diplotype": "Reference/c.7300G>A", "status": "called", "assay": None},
        {"gene": "RYR1", "diplotype": None, "status": "not_determined", "assay": "array"},
        {"gene": "RYR1", "diplotype": "Reference/c.7300G>A", "status": "unknown", "assay": "array"},
        {"gene": "CYP2C19", "diplotype": "*1/*2", "status": "called", "assay": "array"},
    ]
    for row in cases:
        f = P.display_fields(row)
        assert f["confirmation"] is None and f["confirmation_label"] is None, row


def test_insights_confidence_cap_for_pharmcat_items():
    from backend.services import dna_insights as D
    base = {"gene": "RYR1", "diplotype": "Reference/c.7300G>A",
            "phenotype": "Malignant Hyperthermia Susceptibility", "n_positions_missing": 0,
            "missing_depth_ok": None, "missing_min_depth": None, "status": "called"}
    chip = D.pharmcat_signal_item(dict(base, assay="array"))
    wgs = D.pharmcat_signal_item(dict(base, assay="wgs"))
    filled = D.pharmcat_signal_item(dict(base, gene="CYP2C19", diplotype="*2/*2", assay="wgs",
                                         n_positions_missing=2, missing_depth_ok=False))
    assert D._item_max_confidence(chip) == "preliminary", "chip RYR1 positive"
    assert D._item_max_confidence(wgs) == "established", "WGS call"
    assert filled["reference_positions_depth_confirmed"] is False
    assert D._item_max_confidence(filled) == "likely", "unconfirmed reference-filled positions"
    ins = D._clean_insight({"domain": "drug-response", "title": "Anesthesia", "body": "b",
                            "confidence": "established", "source_ids": [7]},
                           {7: dict(chip, id=7)}, apoe_hidden=False)
    assert ins is not None and ins["confidence"] == "preliminary", ins
    ins = D._clean_insight({"domain": "drug-response", "title": "Anesthesia", "body": "b",
                            "confidence": "established", "source_ids": [7]},
                           {7: dict(wgs, id=7)}, apoe_hidden=False)
    assert ins is not None and ins["confidence"] == "established", ins


def test_route_adds_fields_and_keeps_keys():
    from backend.routers import genome as G

    rows = [
        {"id": 1, "user_id": 7, "gene": "VKORC1", "diplotype": VKORC1_HET, "phenotype": "",
         "status": "called", "assay": "wgs", "bundle_diplotype": VKORC1_HET, "missing_positions": None,
         "generated_at": None, "input_source": "variants"},
        {"id": 2, "user_id": 7, "gene": "RYR1", "diplotype": "Reference/c.7300G>A",
         "phenotype": "Malignant Hyperthermia Susceptibility", "status": "called", "assay": "array",
         "bundle_diplotype": None, "missing_positions": None, "generated_at": None, "input_source": "variants"},
    ]

    class _Cur:
        def __init__(self, data):
            self.data = data

        def fetchall(self):
            return self.data

    class _Conn:
        def execute(self, sql, params=None):
            if "pharmcat_diplotypes" in sql:
                return _Cur([dict(r) for r in rows])
            assert " genes," in sql, "the guidance select names its genes"
            return _Cur([{"drug": "desflurane", "source": "CPIC", "genes": "RYR1", "classification": "Strong",
                          "recommendation": "r", "implications": "i", "coverage_note": None},
                         {"drug": "warfarin", "source": "FDA", "genes": "CYP2C9,VKORC1",
                          "classification": "Unspecified", "recommendation": "r", "implications": "",
                          "coverage_note": None}])

    @contextmanager
    def fake_ctx():
        yield _Conn()

    class _User:
        user_id = 7

    saved = (G.get_db_context, G._with_genome)
    G.get_db_context = fake_ctx
    G._with_genome = lambda d, uid: {"genome": None}
    try:
        out = G.get_pharmcat(user=_User())
    finally:
        G.get_db_context, G._with_genome = saved
    by = {g["gene"]: g for g in out["genes"]}
    assert by["VKORC1"]["genotype_label"] == "−1639 G/A"
    assert by["VKORC1"]["diplotype"] == VKORC1_HET and by["VKORC1"]["phenotype"] == "", "nothing renamed"
    assert by["VKORC1"]["confirmation"] is None
    assert by["RYR1"]["confirmation"] == "array_unconfirmed"
    assert by["RYR1"]["confirmation_label"] == ARRAY_ROW_LABEL
    assert by["RYR1"]["genotype_label"] is None
    recs = {r["drug"]: r for r in out["recommendations"]}
    assert recs["desflurane"]["confirmation"] == "array_unconfirmed"
    assert recs["desflurane"]["confirmation_label"] == ARRAY_ROW_LABEL
    assert recs["warfarin"]["confirmation"] is None and recs["warfarin"]["confirmation_label"] is None
    for g in out["genes"]:
        for k in ("id", "gene", "diplotype", "phenotype", "status", "bundle_diplotype", "bundle_agrees"):
            assert k in g, (g["gene"], k)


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
