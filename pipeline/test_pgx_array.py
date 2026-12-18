#!/usr/bin/env python3
"""PharmCAT input from a genotyping-array genome (HUD-29, spec §2.4, §4.4).

A chip reports every site it assays, so its PharmCAT VCF carries every
PharmCAT position: the chip's call, an explicit `0/0` for a reference call,
`./.` for a no-call or a position the chip does not assay. The preprocessor
runs without --missing-to-ref; tool_version says `array-no-fill`; CYP2D6 and
HLA are never called from a chip; UGT1A1*28 (a TA repeat) is not assayed;
each gene carries how many of its defining positions the chip assayed. A
whole genome's command is unchanged. Pure functions only — no database, no
Java.

    .venv/bin/python pipeline/test_pgx_array.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import pgx_export as X  # noqa: E402

POSITIONS_VCF = """\
##fileformat=VCFv4.2
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO
chr10\t94781859\trs4244285\tG\tA\t.\tPASS\tPX=CYP2C19
chr10\t94775367\trs4986893\tG\tA\t.\tPASS\tPX=CYP2C19
chr10\t94761900\trs12248560\tC\tT\t.\tPASS\tPX=CYP2C19
chr2\t233760233\trs3064744\tC\tCAT\t.\tPASS\tPX=UGT1A1
chr2\t233760498\trs4148323\tG\tA\t.\tPASS\tPX=UGT1A1
chr22\t42128945\trs3892097\tC\tT\t.\tPASS\tPX=CYP2D6
chrX\t154535277\trs1050828\tC\tT\t.\tPASS\tPX=G6PD
"""


def _positions():
    d = Path(tempfile.mkdtemp())
    p = d / "pharmcat_positions.vcf"
    p.write_text(POSITIONS_VCF)
    return X.read_positions(p)


ROWS = [
    {"id": 1, "chrom": "chr10", "pos": 94781859, "rsid": "rs4244285", "ref": "G", "alt": "A", "genotype": "0/1"},
    {"id": 2, "chrom": "chr10", "pos": 94775367, "rsid": "rs4986893", "ref": "G", "alt": ".", "genotype": "0/0"},
    {"id": 3, "chrom": "chr2", "pos": 233760498, "rsid": "rs4148323", "ref": "G", "alt": ".", "genotype": "./."},
    {"id": 4, "chrom": "chr22", "pos": 42128945, "rsid": "rs3892097", "ref": "C", "alt": "T", "genotype": "0/1"},
    # A chip row at the UGT1A1*28 repeat cannot be a real genotype; it is
    # written as not assayed whatever the file said.
    {"id": 5, "chrom": "chr2", "pos": 233760233, "rsid": "rs3064744", "ref": "C", "alt": "CAT", "genotype": "0/1"},
    {"id": 6, "chrom": "chrX", "pos": 154535277, "rsid": "rs1050828", "ref": "C", "alt": ".", "genotype": "0"},
]


def test_every_position_is_written_with_explicit_ref_and_missing():
    pos = _positions()
    rows, state = X.array_rows_at_positions(ROWS, pos, sex="male")
    by = {(r["chrom"], r["pos"]): r for r in rows}
    assert len(rows) == len(pos) == 7, "one row per PharmCAT position, none dropped"
    assert by[("chr10", 94781859)]["genotype"] == "0/1" and state[("chr10", 94781859)] == "called"
    ref = by[("chr10", 94775367)]
    assert ref["genotype"] == "0/0" and ref["alt"] == "A", "explicit 0/0 with PharmCAT's ALT, not '.'"
    nc = by[("chr2", 233760498)]
    assert nc["genotype"] == "./." and state[("chr2", 233760498)] == "no_call"
    na = by[("chr10", 94761900)]
    assert na["genotype"] == "./." and na["ref"] == "C" and na["alt"] == "T"
    assert state[("chr10", 94761900)] == "not_assayed"
    assert state[("chr2", 233760233)] == "not_assayed", "UGT1A1*28 is a repeat: not assayed"
    assert by[("chr2", 233760233)]["genotype"] == "./."
    assert by[("chrX", 154535277)]["genotype"] == "0", "a male's hemizygous X call stays haploid"
    lines = X.vcf_lines(rows, "user1")
    assert all(l.split("\t")[9] in ("0/1", "0/0", "./.", "0", ".") for l in lines if not l.startswith("#"))


def test_missing_on_a_males_x_is_haploid():
    pos = _positions()
    rows, _ = X.array_rows_at_positions([], pos, sex="male")
    by = {(r["chrom"], r["pos"]): r for r in rows}
    assert by[("chrX", 154535277)]["genotype"] == "."
    rows, _ = X.array_rows_at_positions([], pos, sex="female")
    assert {(r["chrom"], r["pos"]): r for r in rows}[("chrX", 154535277)]["genotype"] == "./."


def test_coverage_counts_per_gene():
    pos = _positions()
    _, state = X.array_rows_at_positions(ROWS, pos, sex="male")
    cov = X.array_coverage(pos, state)
    assert cov["positions_total"] == 7 and cov["positions_assayed"] == 5 and cov["positions_called"] == 4, cov
    assert cov["per_gene"]["CYP2C19"] == {"defining": 3, "assayed": 2, "called": 2}
    assert cov["per_gene"]["UGT1A1"] == {"defining": 2, "assayed": 1, "called": 0}
    assert cov["label"] == "Chip: 5 of 7 PharmCAT positions assayed"
    assert X.gene_coverage_label("CYP2C19", 2, 3) == "2 of 3 defining positions assayed", "no gene-name prefix"
    assert "Copy number" in X.gene_coverage_label("CYP2D6", 1, 1)
    assert X.gene_coverage_label("HLA-B", None, None) == "Not callable from array data."


def test_cyp2d6_and_hla_are_never_called_from_a_chip():
    parsed = {
        "CYP2D6": {"diplotypes": ["*1/*4"], "phenotypes": ["Intermediate Metabolizer"],
                   "activity_scores": ["1.0"], "call_source": "MATCHER"},
        "CYP2C19": {"diplotypes": ["*1/*2"], "phenotypes": ["Intermediate Metabolizer"],
                    "activity_scores": [], "call_source": "MATCHER"},
    }
    pos = _positions()
    _, state = X.array_rows_at_positions(ROWS, pos, sex="male")
    export, state = X.array_rows_at_positions(ROWS, pos, sex="male")
    rows = {r["gene"]: r for r in X.array_gene_rows(parsed, "male", X.array_coverage(pos, state), state=state,
                                                     genotypes=X.export_genotypes(export), positions=pos,
                                                     alleles=_alleles())}
    d6 = rows["CYP2D6"]
    assert d6["status"] == X.STATUS_NOT_CALLABLE and d6["diplotype"] is None and d6["phenotype"] is None
    c19 = rows["CYP2C19"]
    # *1/*2 with *17 (rs12248560, >= 1% everywhere) not on this chip: rule B
    # leaves it not determined (HUD-71 §2), and says what the chip did see.
    assert c19["status"] == "not_determined" and c19["diplotype"] is None, c19
    assert c19["variants_detected"] == [{"rsid": "rs4244285", "chrom": "chr10", "pos": 94781859,
                                         "genotype": "0/1"}], c19["variants_detected"]
    assert c19["positions_total"] == 3 and c19["positions_assayed"] == 2
    assert c19["coverage_label"] == "2 of 3 defining positions assayed"


def test_recommendations_resting_on_cyp2d6_are_dropped():
    recs = [{"drug": "codeine", "genes": "CYP2D6"}, {"drug": "clopidogrel", "genes": "CYP2C19"},
            {"drug": "x", "genes": "CYP2C9,HLA-B"}]
    assert [r["drug"] for r in X.array_recommendations(recs)] == ["clopidogrel"]


def test_preprocessor_never_fills_reference_for_an_array():
    arr = X.preprocessor_cmd("py", "pre.py", "in.vcf.gz", "/w", "b", array=True)
    wgs = X.preprocessor_cmd("py", "pre.py", "in.vcf.gz", "/w", "b", array=False)
    assert "--missing-to-ref" not in arr
    assert wgs == ["py", "pre.py", "-vcf", "in.vcf.gz", "--missing-to-ref", "-o", "/w", "-bf", "b"], \
        "the whole-genome command is unchanged"
    assert X.tool_version_for("3.4.0", array=True) == "pharmcat-3.4.0 array-no-fill"
    assert X.tool_version_for("3.4.0", array=False) == "pharmcat-3.4.0 missing-to-ref"


def test_coverage_from_stored_rows():
    rows = [{"gene": "CYP2C19", "assay": "array", "positions_total": 9, "positions_assayed": 3},
            {"gene": "CYP2D6", "assay": "array", "positions_total": 40, "positions_assayed": 6}]
    cov = X.coverage_from_stored(rows)
    assert cov["positions_total"] == 49 and cov["positions_assayed"] == 9
    assert cov["label"] == "Chip: 9 of 49 PharmCAT positions assayed"
    assert cov["per_gene"]["CYP2C19"]["label"] == "3 of 9 defining positions assayed"
    assert X.coverage_from_stored([{"gene": "CYP2C19", "assay": "wgs"}]) is None
    assert X.coverage_from_stored([{"gene": "CYP2C19"}]) is None, "rows from before m159 are WGS"


def _cov(per_gene):
    return {"per_gene": per_gene}


_TABLE = None


def _alleles():
    global _TABLE
    if _TABLE is None:
        from pipeline.genome_tools import PHARMCAT_VERSION
        _TABLE = X.load_pgx_alleles(PHARMCAT_VERSION)
    return _TABLE


def test_ugt1a1_is_never_determined_from_a_chip():
    # Its *28 is a TA repeat no chip assays: even a clean *1/*1 (or *1/*6)
    # could be hiding it.
    for dips, pheno in ((["*1/*1"], "Normal Metabolizer"), (["*1/*6"], "Intermediate Metabolizer")):
        parsed = {"UGT1A1": {"diplotypes": dips, "phenotypes": [pheno], "activity_scores": [],
                             "call_source": "MATCHER"}}
        r = X.array_gene_rows(parsed, "male", _cov({"UGT1A1": {"defining": 2, "assayed": 1, "called": 1}}))[0]
        assert r["status"] == X.STATUS_NOT_DETERMINED == "not_determined", r
        assert r["diplotype"] is None and r["phenotype"] is None and r["activity_score"] is None


def test_a_gene_without_cpic_functions_needs_every_position_called():
    # CYP3A4 has PharmCAT definitions and no CPIC allele functions: the rule
    # can't tell its normal alleles from the rest, so it stands only on a
    # fully called gene.
    parsed = {"CYP3A4": {"diplotypes": ["*1/*1"], "phenotypes": [], "activity_scores": [],
                         "call_source": "MATCHER"}}
    table = _alleles()
    assert table["_meta"]["genes"]["CYP3A4"]["classified"] is False
    for called, want in ((3, "called"), (2, "not_determined")):
        cov = _cov({"CYP3A4": {"defining": 3, "assayed": 3, "called": called}})
        r = X.array_gene_rows(parsed, "female", cov, alleles=table)[0]
        assert r["status"] == want, (called, r)
    # No table at all: every gene is held to the same strict rule.
    cov = _cov({"TPMT": {"defining": 3, "assayed": 3, "called": 3}})
    parsed = {"TPMT": {"diplotypes": ["*1/*1"], "phenotypes": ["Normal Metabolizer"], "activity_scores": [],
                       "call_source": "MATCHER"}}
    assert X.array_gene_rows(parsed, "female", cov)[0]["status"] == "called"
    cov = _cov({"TPMT": {"defining": 3, "assayed": 3, "called": 2}})
    assert X.array_gene_rows(parsed, "female", cov)[0]["status"] == "not_determined"
    # The whole-genome path is untouched.
    assert X.gene_rows(parsed, "female")[0]["status"] == "called"


def test_is_reference_diplotype():
    assert X.is_reference_diplotype(["*1/*1"]) and X.is_reference_diplotype(["*1A/*1A"])
    assert X.is_reference_diplotype(["Reference/Reference"])
    assert X.is_reference_diplotype(["rs12979860 reference (C)/rs12979860 reference (C)"])
    assert X.is_reference_diplotype(["B (reference)"])
    assert not X.is_reference_diplotype(["*1/*10"]) and not X.is_reference_diplotype(["*1/*2"])
    assert not X.is_reference_diplotype([]) and not X.is_reference_diplotype(["Unknown/Unknown"])


def test_recommendations_on_undetermined_genes_are_dropped():
    recs = [{"drug": "irinotecan", "genes": "UGT1A1"}, {"drug": "clopidogrel", "genes": "CYP2C19"},
            {"drug": "warfarin", "genes": "CYP2C9,VKORC1"}, {"drug": "azathioprine", "genes": "TPMT"}]
    gene_rows = [{"gene": "CYP2C19", "status": "not_determined"}, {"gene": "TPMT", "status": "called"},
                 {"gene": "CYP2C9", "status": "called"}]
    assert [r["drug"] for r in X.array_recommendations(recs, gene_rows)] == ["warfarin", "azathioprine"]
    assert "irinotecan" not in [r["drug"] for r in X.array_recommendations(recs)]


def test_haplogroup_input_keeps_derived_calls_only():
    rows = [{"genotype": "0/0"}, {"genotype": "1"}, {"genotype": "./."}, {"genotype": "0"}, {"genotype": "0/1"}]
    assert [r["genotype"] for r in X.non_reference_rows(rows)] == ["1", "0/1"]


def test_haplogroup_input_on_a_chip_keeps_reference_calls():
    # An assayed ancestral state is evidence; only no-calls are dropped.
    rows = [{"genotype": "0/0"}, {"genotype": "1"}, {"genotype": "./."}, {"genotype": "0"},
            {"genotype": "."}, {"genotype": "0/1"}]
    assert [r["genotype"] for r in X.called_rows(rows)] == ["0/0", "1", "0", "0/1"]


def test_haplogrep_runs_in_chip_mode_for_an_array_only():
    arr = X.haplogrep_cmd("hg3", "in.vcf", "out.txt", array=True)
    wgs = X.haplogrep_cmd("hg3", "in.vcf", "out.txt", array=False)
    assert arr[-1] == "--chip" and "--chip" not in wgs
    assert wgs == ["hg3", "classify", "--tree", "phylotree-rcrs@17.3", "--in", "in.vcf",
                   "--out", "out.txt", "--extend-report"], "the whole-genome command is unchanged"


def test_reference_mt_call_writes_a_valid_vcf_record():
    lines = X.vcf_lines([{"chrom": "chrM", "pos": 3243, "rsid": None, "ref": "A", "alt": ".", "genotype": "0"}],
                        "u")
    rec = lines[-1].split("\t")
    assert rec[3] == "A" and rec[4] == "." and rec[9] == "0"


# ── HUD-71 §2: rule B, the vendored allele table, the fixtures ─────────────

ROOT = Path(__file__).resolve().parent.parent
PGX_FIXTURES = ROOT / "fixtures" / "imports" / "genome_array" / "_pgx"


def test_the_allele_table_is_for_the_pinned_pharmcat():
    from pipeline.genome_tools import PHARMCAT_VERSION
    t = X.load_pgx_alleles(PHARMCAT_VERSION)
    m = t["_meta"]
    assert m["pharmcat_version"] == PHARMCAT_VERSION
    assert "PharmCAT/v" + PHARMCAT_VERSION in m["pharmcat_definitions"], "definitions from the pinned release"
    assert m["cpic_api"].startswith("https://api.cpicpgx.org/") and len(m["cpic_pulled"]) == 10
    assert sorted(X.pgx_alleles_path(PHARMCAT_VERSION).parent.glob("pgx_alleles_*.json")) == \
        [X.pgx_alleles_path(PHARMCAT_VERSION)], "one table, for the version the jar runs"
    # The spec's named facts.
    assert t["SLCO1B1"]["*5"]["function"] == t["SLCO1B1"]["*15"]["function"] == "No function"
    assert [i[2] for i in t["SLCO1B1"]["*5"]["identifying"]] == ["rs4149056"]
    assert [i[2] for i in t["SLCO1B1"]["*14"]["identifying"]] == ["rs11045819"], \
        "rs2306283 is shared with normal *37: not identifying"
    assert "rs4244285" in [i[2] for i in t["CYP2C19"]["*2"]["identifying"]]
    assert t["VKORC1"]["rs9923231 variant (T)"]["non_normal"] and t["CYP4F2"]["*3"]["non_normal"]
    assert not t["CYP4F2"]["*2"]["non_normal"], "CYP4F2: *3 is the effect allele"
    assert all(n in t["DPYD"] for n in X.ALWAYS_REQUIRED["DPYD"])
    assert "CYP2D6" not in t, "never called from a chip"
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "pgx_alleles_9.9.9.json"
        bad.write_text(json.dumps({"_meta": {"pharmcat_version": PHARMCAT_VERSION}}))
        orig = X.PGX_ALLELES_DIR
        X.PGX_ALLELES_DIR = Path(d)
        try:
            X.load_pgx_alleles("9.9.9")
            raise AssertionError("a table built for another PharmCAT version was accepted")
        except ValueError:
            pass
        finally:
            X.PGX_ALLELES_DIR = orig


def _run_fixture(d: Path):
    chip = json.loads((d / "chip.json").read_text())
    positions = {}
    for p in chip["positions"]:
        positions[(p["chrom"], p["pos"])] = {"gene": p["gene"], "ref": "N", "alts": set(),
                                             "rsids": {p["rsid"]} if p["rsid"] else set()}
    export, state = X.array_rows_at_positions(chip["rows"], positions, chip["sex"])
    cov = X.array_coverage(positions, state)
    anc = chip.get("ancestry") or {}
    group = X.ancestry_group(anc.get("superpopulation"), anc.get("confident"))
    parsed = X.parse_phenotype(json.loads((d / "phenotype.json").read_text()))
    rows = X.array_gene_rows(parsed, chip["sex"], cov, state=state, genotypes=X.export_genotypes(export),
                             positions=positions, group=group, alleles=_alleles())
    recs = X.array_recommendations(X.parse_report(json.loads((d / "report.json").read_text())), rows)
    return rows, recs


def test_pgx_fixtures_match_their_oracle():
    cases = sorted(p for p in PGX_FIXTURES.iterdir() if p.is_dir())
    assert len(cases) >= 14, f"only {len(cases)} _pgx cases"
    problems = []
    for d in cases:
        oracle = json.loads((d / "oracle.json").read_text())
        rows, recs = _run_fixture(d)
        by = {r["gene"]: r for r in rows}
        for gene, want in oracle["genes"].items():
            r = by.get(gene)
            if r is None:
                problems.append(f"{d.name}: no {gene} row")
                continue
            got = {k: r.get(k) for k in ("status", "diplotype", "phenotype", "coverage_note")}
            got["variants_detected"] = [{"rsid": v["rsid"], "genotype": v["genotype"]}
                                        for v in r.get("variants_detected") or []]
            if got != want:
                problems.append(f"{d.name} {gene}: got {got}, expected {want} ({r.get('rule')})")
        kept = {r["drug"]: {"coverage_note": r.get("coverage_note")} for r in recs}
        if kept != oracle["recommendations"]:
            problems.append(f"{d.name}: recommendations {kept}, expected {oracle['recommendations']}")
        missing = [r["gene"] for r in rows if "variants_detected" not in r or "coverage_note" not in r]
        if missing:
            problems.append(f"{d.name}: rows without variants_detected / coverage_note: {missing}")
    assert not problems, "\n  " + "\n  ".join(problems)


def test_no_phenotype_rests_on_an_untested_common_allele():
    """Acceptance 4, swept: for every gene in the table, every group and a
    range of partial chips, a kept phenotype has every non-normal allele at
    >= 1% in the group tested (any group when not confident) — bar the
    all-no-function case — and carries the note exactly when some
    non-normal allele went untested."""
    t = _alleles()
    groups = [None] + sorted(X.ANCESTRY_GROUPS)
    for gene, table in t.items():
        if gene == "_meta":
            continue
        meta = t["_meta"]["genes"][gene]
        ident = sorted({(c, p) for a in table.values() if a["non_normal"] for c, p, _r in a["identifying"]},
                       key=lambda k: k[1])
        for cut in range(0, len(ident) + 1, max(1, len(ident) // 6)):
            state = {k: "called" for k in ident[:cut]}
            for group in groups:
                v = X.judge_gene(gene, ["*1/*1"], ["Normal"], table, meta, {"defining": 1, "called": 1},
                                 state, {}, group)
                untested = [n for n, a in table.items() if a["non_normal"]
                            and not any(state.get((c, p)) == "called" for c, p, _r in a["identifying"])]
                common = [n for n in untested if meta["single_variant"]
                          or (X.allele_frequency(table[n], group) or 0) >= X.FREQUENCY_FLOOR
                          or n in X.ALWAYS_REQUIRED.get(gene, ())]
                if v["keep"]:
                    assert not common, (gene, group, cut, common)
                    assert (v["note"] == X.RARE_UNTESTED_NOTE) == bool(untested), (gene, group, cut, v)
                else:
                    assert common, (gene, group, cut, v)


def test_kept_always_and_disagreeing_candidates():
    t = _alleles()
    meta = t["_meta"]["genes"]
    rs = {r: (c, p) for c, p, r in meta["CYP2C19"]["positions"]}
    state = {rs["rs4244285"]: "called"}
    v = X.judge_gene("CYP2C19", ["*2/*2"], ["Poor Metabolizer"], t["CYP2C19"], meta["CYP2C19"], {}, state,
                     {rs["rs4244285"]: "1/1"}, None)
    assert v["keep"] and v["note"] is None, v
    # The same call read as reference (0/0) is no evidence of *2: not kept.
    v = X.judge_gene("CYP2C19", ["*2/*2"], ["Poor Metabolizer"], t["CYP2C19"], meta["CYP2C19"], {}, state,
                     {rs["rs4244285"]: "0/0"}, None)
    assert not v["keep"], v
    # Candidates that disagree on the phenotype are not determined, even
    # with every common allele tested.
    state = {(c, p): "called" for a in t["CYP3A5"].values() for c, p, _r in a["identifying"]}
    v = X.judge_gene("CYP3A5", ["*1/*3", "*3/*3"], ["Intermediate Metabolizer", "Poor Metabolizer"],
                     t["CYP3A5"], meta["CYP3A5"], {}, state, {}, "EUR")
    assert not v["keep"] and "disagree" in v["why"], v


def test_ancestry_groups():
    assert X.ancestry_group("EUR", True) == "EUR" and X.ancestry_group("EUR", False) is None
    assert X.ancestry_group(None, True) is None and X.ancestry_group("XYZ", True) is None
    a = {"freq": {"Sub-Saharan African": 0.02, "African American/Afro-Caribbean": 0.05, "European": None,
                  "East Asian": 0.3}}
    assert X.allele_frequency(a, "AFR") == 0.05, "the higher of the two African groups"
    assert X.allele_frequency(a, "EUR") == 0.3, "no figure for the group: its highest anywhere"
    assert X.allele_frequency(a, None) == 0.3
    assert X.allele_frequency({"freq": {}}, "EUR") is None


def test_a_position_only_row_is_not_assayed():
    pos = _positions()
    rows = [{"id": 1, "chrom": "chr10", "pos": 94781859, "rsid": None, "ref": "G", "alt": ".",
             "genotype": "./.", "no_call_reason": "liftover_other_chrom"},
            {"id": 2, "chrom": "chr10", "pos": 94775367, "rsid": None, "ref": "G", "alt": ".",
             "genotype": "./.", "no_call_reason": "no_call"}]
    out, state = X.array_rows_at_positions(rows, pos, sex="female")
    assert state[("chr10", 94781859)] == "not_assayed", "the chip assayed that probe on another chromosome"
    assert state[("chr10", 94775367)] == "no_call"
    assert all(r["genotype"] in ("./.", ".") for r in out if r["pos"] in (94781859, 94775367)), \
        "never a genotype, never a fill"
    cov = X.array_coverage(pos, state)
    assert cov["per_gene"]["CYP2C19"]["assayed"] == 1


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
