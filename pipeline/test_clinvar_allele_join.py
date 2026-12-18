#!/usr/bin/env python3
"""Check allele matching, annotation parsing and deletion normalization.

Both VCFs use invented coordinates, identifiers and calls. The mock
annotations cover ambiguous sites, conflicting classifications, unsupported
records and exact matches. The normalization check requires bcftools.

    .venv/bin/python pipeline/test_clinvar_allele_join.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import clinvar_vcf as C  # noqa: E402

FIX = ROOT / "pipeline" / "fixtures"
DECOYS = {f"rs91000000{i:02}" for i in range(1, 11)}
TRUE_PATHOGENIC = {"rs9100000011", "rs9100000012"}
# One decoy's mismatched annotation lacks an alternate allele.
DECOYS_IN_REBUILT = DECOYS - {"rs9100000010"}


def _user_calls() -> list[dict]:
    calls = []
    for line in (FIX / "user_decoys.vcf").read_text().splitlines():
        if line.startswith("#"):
            continue
        chrom, pos, rsid, ref, alt, *_rest = line.split("\t")
        gt = _rest[-1]
        calls.append({"chrom": chrom, "pos": int(pos), "rsid": rsid, "ref": ref, "alt": alt, "gt": gt})
    return calls


def _clinvar_rows() -> list[dict]:
    rej: Counter = Counter()
    rows = list(C.parse_clinvar_vcf(FIX / "clinvar_decoys.vcf", rej))
    _clinvar_rows.rejects = rej  # type: ignore[attr-defined]
    return rows


from backend.services.clinvar_rules import is_pathogenic as _is_plp  # noqa: E402


# ------------------------------------------------------------------ tests --

def test_parser_spellings_stars_and_rejects():
    rows = _clinvar_rows()
    by_key = {(r["chrom"], r["pos"], r["ref"], r["alt"]): r for r in rows}
    example_benign = by_key[("chr2", 100, "C", "T")]
    assert example_benign["clinical_significance"] == "Benign"
    assert example_benign["review_status"] == "reviewed by expert panel"
    assert example_benign["review_stars"] == 3
    assert example_benign["gene_symbol"] == "TESTGENE"
    assert example_benign["rsid"] == "rs9100000001"
    assert by_key[("chr7", 1100, "ATCT", "A")]["review_stars"] == 4, "practice guideline is four stars"
    assert by_key[("chr11", 800, "CAA", "C")]["review_stars"] == 0, "no assertion criteria is zero"
    conflicting = by_key[("chr16", 900, "C", "T")]
    assert conflicting["clinical_significance"].startswith("Conflicting")
    assert conflicting["conflict_summary"], "CLNSIGCONF is kept"
    assert "|" not in example_benign["clinical_significance"] and "_" not in example_benign["review_status"]
    rej = _clinvar_rows.rejects  # type: ignore[attr-defined]
    assert rej["no alternate allele"] == 2, f"the ALT-less rs9100000013 and rs9100000010 records are rejected: {dict(rej)}"
    assert not any(r["ref"] == r["alt"] for r in rows)
    assert all(r["clinical_significance"] for r in rows)


def test_allele_exact_match_finds_the_expected_calls_and_none_of_the_decoys():
    rows = _clinvar_rows()
    by_allele = {}
    for r in rows:
        by_allele.setdefault((r["chrom"], r["pos"], r["ref"], r["alt"]), []).append(r)
    found = {}
    for call in _user_calls():
        hits = by_allele.get((call["chrom"], call["pos"], call["ref"], call["alt"]), [])
        plp = [h for h in hits if _is_plp(h["clinical_significance"]) and (h["review_stars"] or 0) >= 1]
        if plp:
            found[call["rsid"]] = plp
    assert set(found) == TRUE_PATHOGENIC, f"allele-exact findings: {sorted(found)}"
    assert not (set(found) & DECOYS)
    for rsid, hits in found.items():
        assert len(hits) == 1, f"{rsid}: one P/LP row per true allele, got {len(hits)}"
    # Compound classifications still count as pathogenic.
    assert found["rs9100000012"][0]["clinical_significance"].startswith("Pathogenic/Pathogenic, low penetrance")
    drug_response = [r for r in rows if r["rsid"] == "rs9100000013"]
    assert drug_response and drug_response[0]["clinical_significance"] == "drug response"


def test_rsid_only_match_reports_every_decoy_which_is_the_bug():
    rows = _clinvar_rows()
    by_rsid = {}
    for r in rows:
        if r["rsid"]:
            by_rsid.setdefault(r["rsid"], []).append(r)
    wrongly = set()
    for call in _user_calls():
        plp = [h for h in by_rsid.get(call["rsid"], []) if _is_plp(h["clinical_significance"])
               and not (h["ref"] == call["ref"] and h["alt"] == call["alt"])]
        if plp:
            wrongly.add(call["rsid"])
    assert wrongly == DECOYS_IN_REBUILT, f"rsID-only should implicate the decoys: {sorted(wrongly)}"


def test_the_decoy_alleles_in_the_fixture_are_benign_or_absent():
    rows = _clinvar_rows()
    by_allele = {(r["chrom"], r["pos"], r["ref"], r["alt"]): r for r in rows}
    for call in _user_calls():
        if call["rsid"] not in DECOYS:
            continue
        own = by_allele.get((call["chrom"], call["pos"], call["ref"], call["alt"]))
        if own is None:
            assert call["rsid"] == "rs9100000008", f"{call['rsid']} should be in ClinVar as carried"
            continue
        assert "enign" in own["clinical_significance"], (call["rsid"], own["clinical_significance"])


def test_left_normalization_makes_two_spellings_of_one_deletion_meet():
    assert shutil.which("bcftools"), "bcftools is required (apt-get install bcftools)"
    tmp = Path(tempfile.mkdtemp(prefix="norm_test_"))
    # chrT: a 5-A homopolymer at 11-15 inside unique sequence.
    seq = "GATTACAGCT" + "AAAAA" + "GTCCGATTGC"
    ref = tmp / "ref.fa"
    ref.write_text(f">chrT\n{seq}\n")
    header = ("##fileformat=VCFv4.2\n##contig=<ID=chrT,length=%d>\n"
              "##FORMAT=<ID=GT,Number=1,Type=String,Description=\"GT\">\n"
              "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n" % len(seq))
    # One A deleted from the run. ClinVar-style: anchored at the base before
    # the run (pos 10, CA>C). Caller-style: anchored at the run's last base
    # (pos 14, AA>A). Same haplotype, different tuples.
    left = tmp / "left.vcf"
    right = tmp / "right.vcf"
    left.write_text(header + "chrT\t10\t.\tTA\tT\t.\t.\t.\tGT\t0/1\n")
    right.write_text(header + "chrT\t14\t.\tAA\tA\t.\t.\t.\tGT\t0/1\n")

    def norm(src: Path) -> tuple:
        out = tmp / (src.stem + ".norm.vcf.gz")
        C.normalize_vcf(src, ref, out, rename_chroms=False, primary_only=False, log=lambda m: None)
        body = subprocess.run(["bcftools", "view", "-H", str(out)], capture_output=True, text=True, check=True).stdout
        chrom, pos, _id, r, a, *_ = body.strip().split("\t")
        return chrom, int(pos), r, a

    assert norm(left) == norm(right), (norm(left), norm(right))
    assert norm(right) == ("chrT", 10, "TA", "T"), "left-aligned to the base before the run"
    shutil.rmtree(tmp, ignore_errors=True)


def test_review_stars_scale():
    assert C.review_stars("practice guideline") == 4
    assert C.review_stars("reviewed by expert panel") == 3
    assert C.review_stars("criteria provided, multiple submitters, no conflicts") == 2
    assert C.review_stars("criteria provided, single submitter") == 1
    assert C.review_stars("criteria provided, conflicting classifications") == 1
    assert C.review_stars("no assertion criteria provided") == 0
    assert C.review_stars("criteria provided, multiple submitters") == 2, "without the no-conflicts suffix it was filed as zero"
    assert C.review_stars("something new from ClinVar") is None, "unknown text is NULL, not a silent zero"
    assert "something new from clinvar" in C._UNMAPPED_REVIEW, "and is remembered so it is logged once"
    assert C.review_stars(None) is None


def test_origin_ors_every_value_and_accepts_tuples():
    assert C._origin_text("1") == "germline"
    assert C._origin_text("33") == "germline;de novo", "a pre-ORed bit set"
    assert C._origin_text("1|2") == "germline;somatic", "several values were being cut at the first"
    assert C._origin_text(("1", "32")) == "germline;de novo", "cyvcf2 hands a Number=. field back as a tuple"
    assert C._origin_text((1, 2)) == "germline;somatic"
    assert C._origin_text("0") == "unknown"
    assert C._origin_text("") is None and C._origin_text(None) is None and C._origin_text(".") is None


def test_rsid_is_the_digits():
    assert C._rsid_from("9100000002") == "rs9100000002"
    assert C._rsid_from("rs9100000002") == "rs9100000002"
    assert C._rsid_from("9100000002|999") == "rs9100000002"
    assert C._rsid_from(("9100000002", "999")) == "rs9100000002"
    assert C._rsid_from(9100000002) == "rs9100000002"
    assert C._rsid_from(".") is None and C._rsid_from("") is None and C._rsid_from(None) is None


def test_gene_symbol_is_the_first_and_gene_symbols_the_list():
    rows = _clinvar_rows()
    for r in rows:
        if r["gene_symbols"] and ";" in r["gene_symbols"]:
            assert r["gene_symbol"] == r["gene_symbols"].split(";")[0]
            assert ";" not in r["gene_symbol"], "the gene page compares gene_symbol with equality"
            break
    by_key = {(r["chrom"], r["pos"], r["ref"], r["alt"]): r for r in rows}
    example = by_key[("chr2", 100, "C", "T")]
    assert example["gene_symbol"] == "TESTGENE" and example["gene_symbols"] == "TESTGENE"
    assert "gene_symbols" in C.COLUMNS


def test_duplicate_alleles_keep_the_best_reviewed_then_lowest_variation_id():
    def row(pos, ref, alt, stars, vid):
        return {"chrom": "chr1", "pos": pos, "ref": ref, "alt": alt, "review_stars": stars, "variation_id": vid}
    rej = Counter()
    out = list(C.dedupe_alleles(iter([
        row(10, "A", "G", 1, 500),
        row(10, "A", "G", 3, 900),     # same allele, better reviewed: wins
        row(10, "A", "T", 0, 700),     # a different allele at the same position: kept
        row(12, "C", "T", None, 300),
        row(12, "C", "T", None, 200),  # same stars (none): the lower variation id wins
        row(12, "C", "T", 2, None),    # better reviewed, no id: wins over both
    ]), rej))
    assert [(r["pos"], r["ref"], r["alt"], r["variation_id"]) for r in out] == [
        (10, "A", "G", 900), (10, "A", "T", 700), (12, "C", "T", None)]
    assert rej["duplicate allele"] == 3
    out = list(C.dedupe_alleles(iter([row(12, "C", "T", None, 300), row(12, "C", "T", None, 200)])))
    assert out[0]["variation_id"] == 200
    assert list(C.dedupe_alleles(iter([]))) == []
    unique = [name for name, _ in C.INDEXES if "unique" in name]
    assert unique, "a partial unique index on the allele guards the dedupe on the next rebuild"
    assert "WHERE" in dict(C.INDEXES)[unique[0]], "partial: some ClinVar alleles are past the B-tree row limit"


def test_copy_value_escapes_every_line_break():
    assert C._copy_value("a\rb") == "a b", "a bare carriage return in a phenotype aborted the COPY"
    assert C._copy_value("a\r\nb\tc") == "a  b c"
    assert C._copy_value(None) == "\\N"


# ----------------------------------------------------------------- runner --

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
