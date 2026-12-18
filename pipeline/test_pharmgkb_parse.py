#!/usr/bin/env python3
"""The PharmGKB parsers and the cache rule, without a database or network.

Guards audit finding H15 (the per-genotype file was extracted only on a
forced download, so an ordinary run left pharmgkb_alleles empty and every
annotation variant-level) and the Variant/Haplotypes cells that begin
with a gene or star allele and list the rsID after it.

    .venv/bin/python pipeline/test_pharmgkb_parse.py
"""
from __future__ import annotations

import io
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import pharmgkb_client as P  # noqa: E402


def test_rsids_are_taken_per_token_wherever_they_sit():
    assert P.rsids_in_cell("rs4244285") == ["rs4244285"]
    assert P.rsids_in_cell("rs1799853, rs1057910") == ["rs1799853", "rs1057910"]
    assert P.rsids_in_cell("CYP2D6*4, rs3892097") == ["rs3892097"], "a gene-first cell used to be skipped whole"
    assert P.rsids_in_cell("CYP2C19*2, CYP2C19*3") == []
    assert P.rsids_in_cell("RS12345") == ["rs12345"]
    assert P.rsids_in_cell("rs12345-A") == [], "not a bare rsID"
    assert P.rsids_in_cell("") == [] and P.rsids_in_cell(None) == []


def test_clinical_and_allele_files_parse():
    tmp = Path(tempfile.mkdtemp(prefix="pgkb_"))
    clinical = tmp / "clinical_annotations.tsv"
    clinical.write_text(
        "Clinical Annotation ID\tVariant/Haplotypes\tGene\tLevel of Evidence\tPhenotype Category\t"
        "Drug(s)\tPhenotype(s)\tSignificance\tPMID\tSentence\n"
        "1\tCYP2D6*4, rs3892097\tCYP2D6\t1A\tMetabolism/PK\tcodeine\t\tyes\t123\tS1\n"
        "2\tCYP2C19*2\tCYP2C19\t1A\tEfficacy\tclopidogrel\t\tyes\t124\tS2\n"
        "3\trs4149056, rs2306283\tSLCO1B1\t1A\tToxicity\tsimvastatin\tmyopathy\tyes\t125\tS3\n"
    )
    rows = list(P.parse_pharmgkb_clinical(clinical))
    assert [(r['clinical_annotation_id'], r['rsid']) for r in rows] == [("1", "rs3892097"), ("3", "rs4149056"), ("3", "rs2306283")]
    assert rows[0]['drug'] == "codeine" and rows[2]['phenotype'] == "myopathy"

    alleles = tmp / "clinical_ann_alleles.tsv"
    alleles.write_text(
        "Clinical Annotation ID\tGenotype/Allele\tAnnotation Text\tAllele Function\n"
        "3\tCC\tPatients with the CC genotype...\t\n"
        "3\tCT\tPatients with the CT genotype...\tDecreased function\n"
        "3\t\tno genotype: dropped\t\n"
        "\tTT\tno annotation: dropped\t\n"
    )
    arows = list(P.parse_pharmgkb_alleles(alleles))
    assert [(a['clinical_annotation_id'], a['genotype']) for a in arows] == [("3", "CC"), ("3", "CT")]
    assert arows[0]['allele_function'] is None and arows[1]['allele_function'] == "Decreased function"


def test_extraction_takes_both_files_from_the_zip():
    tmp = Path(tempfile.mkdtemp(prefix="pgkb_zip_"))
    z = tmp / "clinicalAnnotations.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("clinical_annotations.tsv", "Clinical Annotation ID\tVariant/Haplotypes\n")
        zf.writestr("clinical_ann_alleles.tsv", "Clinical Annotation ID\tGenotype/Allele\n")
        zf.writestr("clinical_ann_evidence.tsv", "ignored\n")
    a, b = tmp / "a.tsv", tmp / "b.tsv"
    P._extract_clinical_zip(z, a, b)
    assert a.exists() and b.exists()
    assert b.read_text().startswith("Clinical Annotation ID\tGenotype/Allele")


def test_cache_hit_needs_both_files():
    """download_pharmgkb must not report a cache hit while the per-genotype
    file is missing. With the annotations file alone it goes to the
    network; here the network is a stub that records the attempt."""
    tmp = Path(tempfile.mkdtemp(prefix="pgkb_cache_"))
    original_dir = P.CACHE_DIR
    original_get = P.requests.get
    attempted = []

    class _Boom(Exception):
        pass

    def fake_get(*a, **k):
        attempted.append(a[0])
        raise _Boom("no network in tests")

    try:
        P.CACHE_DIR = tmp
        P.requests.get = fake_get
        (tmp / "clinical_annotations.tsv").write_text("x")
        clinical, _ = P.download_pharmgkb(force_refresh=False)
        assert attempted, "annotations alone is not a cache hit"
        assert clinical is None, "and the failed download is reported, not the stale cache"
        attempted.clear()
        (tmp / "clinical_ann_alleles.tsv").write_text("y")
        clinical, _ = P.download_pharmgkb(force_refresh=False)
        assert not attempted and clinical == tmp / "clinical_annotations.tsv", "both present: cache hit"
    finally:
        P.CACHE_DIR = original_dir
        P.requests.get = original_get


def test_empty_allele_file_is_refused():
    tmp = Path(tempfile.mkdtemp(prefix="pgkb_empty_"))
    original_dir = P.CACHE_DIR
    try:
        P.CACHE_DIR = tmp
        try:
            P.load_pharmgkb_alleles_staging()
            raise AssertionError("missing file must raise")
        except RuntimeError as e:
            assert "not cached" in str(e)
        (tmp / "clinical_ann_alleles.tsv").write_text("Clinical Annotation ID\tGenotype/Allele\tAnnotation Text\tAllele Function\n")
        try:
            P.load_pharmgkb_alleles_staging()
            raise AssertionError("0 rows must raise before any database work")
        except RuntimeError as e:
            assert "0 rows" in str(e)
    finally:
        P.CACHE_DIR = original_dir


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
