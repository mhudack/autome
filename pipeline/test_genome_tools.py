#!/usr/bin/env python3
"""The PharmCAT / haplogroup pipeline's pure parts (pipeline/pgx_export.py).

No database, no Java, no network. What is guarded here is what went wrong
in the September 2026 audit: the VCF handed to PharmCAT must have exactly
one row per PharmCAT position (a second row at a position was how the
preprocessor's reference fill "trumped" the real call), haploid calls must
stay haploid, a gene with several candidate diplotypes must be stored as
ambiguous rather than as its first candidate, an Unknown must not be
stored as a call, the genes PharmCAT cannot type from a VCF must still
get a row, and a chrY site lifted onto the minus strand must have its
alleles complemented.

    .venv/bin/python pipeline/test_genome_tools.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import pgx_export as X  # noqa: E402

POSITIONS_VCF = """\
##fileformat=VCFv4.2
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO
chr12\t21178615\trs4149056\tT\tC\t.\tPASS\tPX=SLCO1B1
chr7\t99672916\trs776746\tT\tC\t.\tPASS\tPX=CYP3A5
chr16\t31096368\trs9923231\tC\tT\t.\tPASS\tPX=VKORC1
chr1\t97450058\trs3918290\tC\tT\t.\tPASS\tPX=DPYD
chr1\t97450058\trs3918290\tC\tA\t.\tPASS\tPX=DPYD
chrX\t154532990\t.\tC\tT\t.\tPASS\tPX=G6PD
"""


def _positions_file() -> Path:
    d = Path(tempfile.mkdtemp())
    p = d / "pharmcat_positions.vcf"
    p.write_text(POSITIONS_VCF)
    return p


def _row(chrom, pos, ref, alt, genotype, rsid=None, _id=[0]):
    _id[0] += 1
    return {"id": _id[0], "chrom": chrom, "pos": pos, "rsid": rsid,
            "ref": ref, "alt": alt, "genotype": genotype}


def test_positions_file_merges_alts_per_site():
    pos = X.read_positions(_positions_file())
    assert len(pos) == 5, pos
    assert pos[("chr1", 97450058)]["alts"] == {"T", "A"}
    assert pos[("chr1", 97450058)]["gene"] == "DPYD"
    assert pos[("chrX", 154532990)]["ref"] == "C"


def test_one_row_per_position_prefers_pharmcat_alt_when_rows_disagree():
    pos = X.read_positions(_positions_file())
    rows = [
        _row("chr12", 21178615, "T", "C", "0/1", "rs4149056"),
        _row("chr12", 21178615, "T", "TA", "0/1", "rs4149056"),   # indel at the same site
        _row("chr7", 99672916, "T", "TG", "0/1"),                  # first: not a PharmCAT ALT
        _row("chr7", 99672916, "T", "C", "1/1"),                   # second: the PharmCAT ALT
        _row("chr7", 99672916, "T", "G", "0/1"),                   # third: not a PharmCAT ALT
        _row("chr2", 1000, "A", "G", "0/1"),                       # not a PharmCAT position
    ]
    out = X.select_rows_at_positions(rows, pos)
    # Rows at one position are one record split per ALT (HUD-323): joined
    # back, T>C 0/1 + T>TA 0/1 is T>C,TA 1/2, not a reference copy.
    assert [(r["chrom"], r["pos"], r["alt"], r["genotype"]) for r in out] == [
        ("chr7", 99672916, "C", "./."), ("chr12", 21178615, "C,TA", "1/2")], out
    # Four ALT copies at chr7 cannot be one diploid call: the PharmCAT-ALT
    # row is written, even when it is not first, as missing.


def test_one_row_per_position_joins_split_alts():
    pos = X.read_positions(_positions_file())
    rows = [_row("chr12", 21178615, "T", "TA", "0/1"), _row("chr12", 21178615, "T", "TAA", "0/1")]
    out = X.select_rows_at_positions(rows, pos)
    assert len(out) == 1 and (out[0]["ref"], out[0]["alt"], out[0]["genotype"]) == ("T", "TA,TAA", "1/2"), out


def test_genotype_normalization():
    assert X.normalize_gt("0/1") == "0/1"
    assert X.normalize_gt("1") == "1", "haploid stays haploid"
    assert X.normalize_gt("1/False") == "1", "cyvcf2's phase flag is not an allele (audit H7)"
    assert X.normalize_gt("1/True") == "1"
    assert X.normalize_gt("0|1") == "0|1", "phased separator kept"
    assert X.normalize_gt("./.") == "./."
    assert X.normalize_gt(None) == "./."
    assert X.normalize_gt("") == "./."
    assert X.gt_is_haploid("1") and not X.gt_is_haploid("1/1")


def test_vcf_export_header_sorting_and_haploid():
    rows = [
        _row("chrX", 154532990, "C", "T", "1"),
        _row("chr12", 21178615, "T", "C", "0/1", "rs4149056"),
        _row("chr7", 99672916, "T", "C", "1/1", "rs776746"),
        _row("chr7", 99672900, "A", "G", "0/1"),
        _row("chrM", 750, "A", "G", "1/1"),
    ]
    lines = X.vcf_lines(rows, "user1", contig_lengths={"chr7": 159345973, "chrX": 156040895})
    assert lines[0] == "##fileformat=VCFv4.2"
    contigs = [ln for ln in lines if ln.startswith("##contig")]
    assert contigs == ["##contig=<ID=chr7,length=159345973>", "##contig=<ID=chr12>",
                       "##contig=<ID=chrX,length=156040895>", "##contig=<ID=chrM>"], contigs
    assert any(ln.startswith("##FORMAT=<ID=GT") for ln in lines)
    header = [ln for ln in lines if ln.startswith("#CHROM")][0]
    assert header.split("\t")[-1] == "user1" and header.count("\t") == 9
    body = [ln.split("\t") for ln in lines if not ln.startswith("#")]
    assert [(b[0], int(b[1])) for b in body] == [
        ("chr7", 99672900), ("chr7", 99672916), ("chr12", 21178615),
        ("chrX", 154532990), ("chrM", 750)], "contig order then position"
    assert body[1][2] == "rs776746" and body[0][2] == "."
    assert body[3][8] == "GT" and body[3][9] == "1", "haploid GT written as-is"
    assert body[2][9] == "0/1"
    assert all(len(b) == 10 for b in body)


def test_vcf_write_roundtrip_file():
    d = Path(tempfile.mkdtemp())
    p = X.write_vcf([_row("chr1", 5, "A", "T", "0/1")], "user7", d / "x.vcf")
    text = p.read_text()
    assert text.endswith("\n") and "\tuser7\n" in text and "chr1\t5\t.\tA\tT\t.\tPASS\t.\tGT\t0/1" in text


def test_haploidize_chrx_for_male():
    fill = "chrX\t154532990\t.\tC\tT\t.\tPASS\tPX=G6PD\tGT\t0/0\n"
    assert X.haploidize_chrx_line(fill) == "chrX\t154532990\t.\tC\tT\t.\tPASS\tPX=G6PD\tGT\t0\n"
    phased = "chrX\t154532990\t.\tC\tT\t.\tPASS\t.\tGT:AD\t1|1:0,30\n"
    assert X.haploidize_chrx_line(phased).split("\t")[9] == "1:0,30\n"
    het = "chrX\t154532990\t.\tC\tT\t.\tPASS\t.\tGT\t0/1\n"
    assert X.haploidize_chrx_line(het) == het, "a heterozygous non-PAR call is left for PharmCAT to judge"
    par = "chrX\t2000000\t.\tC\tT\t.\tPASS\t.\tGT\t0/0\n"
    assert X.haploidize_chrx_line(par) == par, "PAR1 is diploid in a male"
    auto = "chr7\t99672916\t.\tT\tC\t.\tPASS\t.\tGT\t0/0\n"
    assert X.haploidize_chrx_line(auto) == auto
    assert X.haploidize_chrx_line("#CHROM\tPOS\n") == "#CHROM\tPOS\n"


def test_sex_inference_from_chry():
    assert X.infer_sex(3909, 6005) == "male"
    assert X.infer_sex(0, 3) == "female"
    assert X.infer_sex(120, 400) is None, "a few hundred chrY rows is neither"


# A trimmed phenotype.json in PharmCAT 3.4's layout: geneReports keyed by
# gene; sourceDiplotypes is the list of candidates.
def _dip(gene, a1, a2, phen, score=None, label=None):
    return {"gene": gene, "label": label or f"{a1}/{a2}",
            "allele1": {"gene": gene, "name": a1}, "allele2": {"gene": gene, "name": a2},
            "phenotypes": [phen] if phen else [], "activityScore": score}


PHENOTYPE = {
    "geneReports": {
        "SLCO1B1": {"geneSymbol": "SLCO1B1", "callSource": "MATCHER",
                    "sourceDiplotypes": [_dip("SLCO1B1", "*1", "*15", "Decreased Function")]},
        "CYP3A5": {"geneSymbol": "CYP3A5", "callSource": "MATCHER",
                   "sourceDiplotypes": [_dip("CYP3A5", "*3", "*3", "Poor Metabolizer")]},
        "CYP2C9": {"geneSymbol": "CYP2C9", "callSource": "MATCHER",
                   "sourceDiplotypes": [_dip("CYP2C9", "*1", "*1", "Normal Metabolizer", "2.0")]},
        "CYP2B6": {"geneSymbol": "CYP2B6", "callSource": "MATCHER",
                   "sourceDiplotypes": [_dip("CYP2B6", "*1", "*2", "Normal Metabolizer"),
                                        _dip("CYP2B6", "*1", "*10", "Indeterminate")]},
        "TPMT": {"geneSymbol": "TPMT", "callSource": "MATCHER",
                 "sourceDiplotypes": [_dip("TPMT", "Unknown", "Unknown", "No Result",
                                           "No Result", "Unknown/Unknown")]},
        "CYP2D6": {"geneSymbol": "CYP2D6", "callSource": "NONE",
                   "sourceDiplotypes": [_dip("CYP2D6", "Unknown", "Unknown", "No Result",
                                             None, "Unknown/Unknown")]},
        "HLA-B": {"geneSymbol": "HLA-B", "callSource": "NONE",
                  "sourceDiplotypes": [_dip("HLA-B", "Unknown", "Unknown", None, None, "Unknown/Unknown")]},
        "G6PD": {"geneSymbol": "G6PD", "callSource": "MATCHER",
                 "sourceDiplotypes": [{"gene": "G6PD", "label": "B (reference)",
                                       "allele1": {"gene": "G6PD", "name": "B (reference)"},
                                       "allele2": None, "phenotypes": ["Normal"]}]},
        "VKORC1": {"geneSymbol": "VKORC1", "callSource": "MATCHER",
                   "sourceDiplotypes": [_dip("VKORC1", "rs9923231 reference (C)",
                                             "rs9923231 variant (T)", None)]},
    }
}


def test_phenotype_parsing():
    p = X.parse_phenotype(PHENOTYPE)
    assert p["SLCO1B1"]["diplotypes"] == ["*1/*15"]
    assert p["SLCO1B1"]["phenotypes"] == ["Decreased Function"]
    assert p["CYP2B6"]["diplotypes"] == ["*1/*2", "*1/*10"]
    assert p["CYP2B6"]["phenotypes"] == ["Normal Metabolizer", "Indeterminate"]
    assert p["CYP2C9"]["activity_scores"] == ["2.0"]
    assert p["TPMT"]["activity_scores"] == [], "'No Result' is not a score"
    assert p["CYP2D6"]["call_source"] == "NONE"
    assert p["G6PD"]["diplotypes"] == ["B (reference)"], "a hemizygous call has one allele"
    assert p["VKORC1"]["diplotypes"] == ["rs9923231 reference (C)/rs9923231 variant (T)"]


def test_status_derivation():
    p = X.parse_phenotype(PHENOTYPE)
    assert X.derive_status("SLCO1B1", p["SLCO1B1"], "male") == "called"
    assert X.derive_status("CYP2B6", p["CYP2B6"], "male") == "ambiguous"
    assert X.derive_status("TPMT", p["TPMT"], "male") == "unknown"
    assert X.derive_status("CYP2D6", p["CYP2D6"], "male") == "not_callable"
    assert X.derive_status("HLA-B", p["HLA-B"], "male") == "not_callable"
    assert X.derive_status("G6PD", p["G6PD"], "male") == "called"
    assert X.derive_status("G6PD", p["G6PD"], None) == "not_callable", "G6PD needs a sex"
    # A gene PharmCAT lists as not callable stays so even if a label sneaks in.
    assert X.derive_status("HLA-A", {"diplotypes": ["*57:01/*57:01"], "call_source": "MATCHER"},
                           "male") == "not_callable"


def test_gene_rows_store_shape():
    rows = {r["gene"]: r for r in X.gene_rows(X.parse_phenotype(PHENOTYPE), "male")}
    assert set(rows) == set(PHENOTYPE["geneReports"]), "every reported gene gets a row"
    assert rows["SLCO1B1"]["diplotype"] == "*1/*15" and rows["SLCO1B1"]["status"] == "called"
    assert rows["CYP3A5"]["diplotype"] == "*3/*3" and rows["CYP3A5"]["phenotype"] == "Poor Metabolizer"
    assert rows["CYP2B6"]["status"] == "ambiguous"
    assert rows["CYP2B6"]["diplotype"] == "*1/*2 | *1/*10", "ambiguous keeps every candidate"
    assert rows["CYP2B6"]["n_candidates"] == 2
    assert rows["TPMT"]["status"] == "unknown" and rows["TPMT"]["diplotype"] is None
    assert rows["CYP2D6"]["status"] == "not_callable" and rows["CYP2D6"]["diplotype"] is None
    assert rows["CYP2D6"]["phenotype"] is None, "'No Result' is not a phenotype"
    assert rows["CYP2C9"]["activity_score"] == "2.0"
    assert rows["VKORC1"]["phenotype"] == "" or rows["VKORC1"]["phenotype"] is None


REPORT = {
    "drugs": {
        "CPIC Guideline Annotation": {
            "simvastatin": {"guidelines": [{"source": "CPIC_GUIDELINE", "annotations": [
                {"drugRecommendation": "Prescribe  a lower\nstarting dose.",
                 "classification": "Strong",
                 "implications": ["SLCO1B1: Increased simvastatin acid exposure"],
                 "genotypes": [{"diplotypes": [{"gene": "SLCO1B1", "label": "*1/*15"}]}]},
                {"drugRecommendation": "", "classification": "Strong"},
            ]}]},
            "amitriptyline": {"guidelines": [{"source": "CPIC_GUIDELINE", "annotations": [
                {"drugRecommendation": "Initiate therapy with recommended starting dose.",
                 "classification": {"term": "Optional"},
                 "implications": {"CYP2C19": "Normal metabolism"},
                 "genotypes": [{"diplotypes": [{"gene": "CYP2C19", "label": "*1/*1"},
                                               {"gene": "CYP2D6", "label": "Unknown/Unknown"}]}]},
            ]}]},
        },
        "DPWG Guideline Annotation": {
            "tacrolimus": {"guidelines": [{"source": "DPWG_GUIDELINE", "annotations": [
                {"drugRecommendation": "Use 1.5 times the standard dose.", "classification": None,
                 "implications": None, "genotypes": []},
            ]}]},
        },
        "FDA Label Annotation": {"x": {"guidelines": [{"annotations": []}]}},
    }
}


def test_report_parsing():
    recs = X.parse_report(REPORT)
    by = {(r["drug"], r["source"]): r for r in recs}
    assert set(by) == {("simvastatin", "CPIC"), ("amitriptyline", "CPIC"), ("tacrolimus", "DPWG")}
    s = by[("simvastatin", "CPIC")]
    assert s["recommendation"] == "Prescribe a lower starting dose.", "whitespace collapsed"
    assert s["genes"] == "SLCO1B1" and s["classification"] == "Strong"
    assert s["implications"] == "SLCO1B1: Increased simvastatin acid exposure"
    a = by[("amitriptyline", "CPIC")]
    assert a["genes"] == "CYP2C19,CYP2D6", "genes come from the diplotypes, not the wrapper key"
    assert a["classification"] == "Optional" and a["implications"] == "CYP2C19: Normal metabolism"
    t = by[("tacrolimus", "DPWG")]
    assert t["genes"] is None and t["classification"] is None and t["implications"] == ""


def test_missing_report_count():
    d = Path(tempfile.mkdtemp())
    p = d / "x.missing_pgx_var.vcf"
    p.write_text("##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tMissing\n"
                 "chr1\t97078987\trs114096998\tG\tT\t.\tPASS\tPX=DPYD\tGT\t0|0\n"
                 "chr1\t97078993\trs148799944\tC\tG\t.\tPASS\tPX=DPYD\tGT\t0|0\n"
                 "chr7\t99672916\trs776746\tT\tC\t.\tPASS\tPX=CYP3A5\tGT\t0|0\n")
    assert X.count_missing(p) == (3, {"DPYD": 2, "CYP3A5": 1})
    assert X.count_missing(d / "absent.vcf") == (0, {})


def test_bundle_diplotypes():
    calls = [{"gene_symbol": "SLCO1B1", "diplotype": "*1/*15"},
             {"gene_symbol": "CYP3A5", "diplotype": "*3/*3"},
             {"gene_symbol": "X", "diplotype": None}, "junk"]
    assert X.bundle_diplotypes(calls) == {"SLCO1B1": "*1/*15", "CYP3A5": "*3/*3"}
    assert X.bundle_diplotypes(None) == {}


def test_liftover_strand_complement():
    assert X.lift_alleles("A", "G", "+") == ("A", "G")
    assert X.lift_alleles("A", "G", "-") == ("T", "C"), "minus-strand hit: complement both"
    assert X.lift_alleles("AC", "A", "-") == ("GT", "T"), "an indel is reverse-complemented"
    assert X.reverse_complement("ACGTN") == "NACGT"


def test_haplogrep_and_yhaplo_reports():
    hg = X.parse_haplogrep('"SampleID"\t"Haplogroup"\t"Rank"\t"Quality"\t"Range"\n'
                           '"user1"\t"HV1b2"\t"1"\t"1.0000"\t"1-16569"\n')
    assert hg == {"haplogroup": "HV1b2", "quality": 1.0, "sample": "user1"}
    assert X.parse_haplogrep('"SampleID"\t"Haplogroup"\n') is None
    y = X.parse_yhaplo("user1 R-Y2905         R-Y2905         R1a1a1b1a1a1a1           \n")
    assert y == {"sample": "user1", "short": "R-Y2905", "haplogroup": "R-Y2905",
                 "long_form": "R1a1a1b1a1a1a1"}
    assert X.count_derived_snps("user1 M207 M173 M420 M417 Z645\n") == 5
    assert X.count_derived_snps("") == 0


def test_y_call_threshold():
    assert X.y_call_acceptable(312, "R-Y2905")
    assert not X.y_call_acceptable(5, "R-Y2905"), "five derived sites is noise"
    assert not X.y_call_acceptable(500, "A"), "the tree root means nothing matched"
    assert not X.y_call_acceptable(500, None)


def test_contig_order():
    assert sorted(["chrM", "chr10", "chr2", "chrX", "chr1_random", "chr1"], key=X.contig_key) == \
        ["chr1", "chr2", "chr10", "chrX", "chrM", "chr1_random"]


def test_fai_lengths():
    d = Path(tempfile.mkdtemp())
    p = d / "hg38.fa.bgz.fai"
    p.write_text("chr1\t248956422\t112\t70\t71\nchrM\t16569\t3\t70\t71\n")
    assert X.read_fai_lengths(p) == {"chr1": 248956422, "chrM": 16569}
    assert X.read_fai_lengths(d / "missing.fai") == {}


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
    os.environ.setdefault("PYTHONHASHSEED", "0")
    sys.exit(_run())
