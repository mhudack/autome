#!/usr/bin/env python3
"""Variant rows say where they came from (HUD-29, additive fields): assay,
strand_ambiguous, and for a ClinVar-joined row the confirmation and the
fixed chip label.

    .venv/bin/python backend/routers/test_variant_provenance.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

from backend.routers import variants as V  # noqa: E402

BASE = {"id": 1, "chrom": "chr17", "pos": 5, "rsid": "rs1", "ref": "G", "alt": "A", "genotype": "0/1",
        "zygosity": "heterozygous", "depth": None, "qual": None}


class Row(dict):
    def keys(self):  # noqa: D401 — sqlite3.Row-like
        return list(super().keys())


def test_chip_row_below_the_gate_is_unconfirmed():
    v = V.row_to_variant(Row(BASE, clinical_significance="Pathogenic", review_stars=2, call_assay="array",
                             call_strand_ambiguous=False, clinvar_af_exac=0.00001, clinvar_af_tgp=None,
                             clinvar_af_esp=None))
    assert v.assay == "array" and v.confirmation == "array_unconfirmed"
    assert v.confirmation_label == "Array genotype · not clinically confirmed" and v.max_af == 0.00001


def test_chip_row_above_the_gate_is_labeled_but_reportable():
    v = V.row_to_variant(Row(BASE, clinical_significance="Pathogenic", call_assay="array",
                             clinvar_af_exac=None, clinvar_af_tgp=0.004, clinvar_af_esp=None))
    assert v.confirmation == "array" and v.confirmation_label


def test_wgs_row_is_sequenced_and_unlabeled():
    v = V.row_to_variant(Row(BASE, clinical_significance="Pathogenic", call_assay="wgs",
                             clinvar_af_exac=None, clinvar_af_tgp=None, clinvar_af_esp=None))
    assert v.confirmation == "sequenced" and v.confirmation_label is None
    plain = V.row_to_variant(Row(BASE))
    assert plain.assay is None and plain.confirmation is None, "rows without the columns keep the old shape"


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
