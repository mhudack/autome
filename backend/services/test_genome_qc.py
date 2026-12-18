#!/usr/bin/env python3
"""Genotype QC: the pure rules — Ti/Tv, het/hom, sex inference, the
status rules, VCF header parsing.

    .venv/bin/python backend/services/test_genome_qc.py
"""
from __future__ import annotations

import gzip
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import genome_qc as Q  # noqa: E402


def test_titv_and_het_hom():
    assert Q.titv([("A", "G"), ("C", "T"), ("A", "C"), ("AC", "A")]) == 2.0
    assert Q.titv([("A", "C")]) == 0.0 and Q.titv([("A", "G")]) is None
    assert Q.het_hom(["0/1", "0|1", "1/1", "./.", "1"]) == 2.0
    assert Q.variant_type("A", "G") == "snv" and Q.variant_type("AT", "A") == "indel" and Q.variant_type("A", "<DEL>") == "other"


def test_sex_inference():
    assert Q.infer_sex(0.05, 4000)[0] == "male"
    assert Q.infer_sex(0.55, 12)[0] == "female"
    assert Q.infer_sex(0.3, 300)[0] is None


def test_status_rules():
    base = {"sex_inferred": "male", "contamination": None, "titv": 2.08, "build": "GRCh38", "call_rate": 0.999}
    status, fails, warns = Q.status_of(base, "male")
    assert status == "warn" and not fails and any("contamination" in w for w in warns)
    status, fails, _ = Q.status_of(base, "female")
    assert status == "fail" and "sex check" in fails[0]
    status, fails, _ = Q.status_of(dict(base, titv=1.7), "male")
    assert status == "fail" and "Ti/Tv" in fails[0]
    status, fails, warns = Q.status_of(dict(base, titv=1.948), "male")
    assert status == "warn" and not fails and any("Ti/Tv" in w for w in warns), "DRAGEN's 1.948 is a warning, not a failure"
    status, fails, _ = Q.status_of(dict(base, contamination=0.03), "male")
    assert status == "fail" and "contamination" in fails[0]
    status, fails, _ = Q.status_of(dict(base, build="GRCh37"), "male")
    assert status == "fail" and "liftover" in fails[0]
    status, _, warns = Q.status_of(base, None)
    assert status == "warn" and any("profile sex not recorded" in w for w in warns)


def test_vcf_header_parsing():
    header = ('##fileformat=VCFv4.2\n'
              '##DRAGENCommandLine=<ID=HashTableBuild,Version="SW: 00.000.000.4.4.1",CommandLineOptions="x">\n'
              '##DRAGENCommandLine=<ID=dragen,Version="SW: 13.021.779.4.4.4, HW: 13.021.779",Date="x">\n'
              '##reference=file:///scratch/hg38-alt_masked/DRAGEN/11\n'
              '#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE0001\n'
              'chr1\t1\t.\tA\tG\t1\tPASS\t.\tGT\t0/1\n')
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.vcf.gz")
        with gzip.open(p, "wt") as f:
            f.write(header)
        info = Q.parse_vcf_header(p)
    assert info["sample_name"] == "SAMPLE0001" and info["caller"] == "DRAGEN"
    assert info["caller_version"] == "13.021.779.4.4.4" and "hg38" in info["reference"]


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
