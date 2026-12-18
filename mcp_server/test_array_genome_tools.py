#!/usr/bin/env python3
"""The MCP genome tools on a genotyping-chip genome (HUD-29, spec §5).

A 23andMe file reports every site on the chip, `0/0` and `./.` included,
and nothing about the millions of positions it does not test. So:

  * every genome tool says which genome it read (`genome`);
  * a site with no row is `not_assayed` — "not tested by your chip";
  * a `0/0` row reads as reference and a `./.` row as no call, never as a
    variant, and neither is a ClinVar finding;
  * a rare P/LP chip call is an unconfirmed chip call, not a finding;
  * nothing says "not carried", "normal" or "no pathogenic variants" from
    coverage the chip does not have (spec §5, last bullet).

Runs the real JSON-RPC transport against an in-memory SQLite seed.

    .venv/bin/python mcp_server/test_array_genome_tools.py
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_mcp_tenancy as T  # noqa: E402

BANNED = ("not carried", "normal", "no pathogenic variants")


def _seed_array():
    conn = T._seed_dna()
    conn.executescript(
        """
        ALTER TABLE variants ADD COLUMN assay TEXT DEFAULT 'wgs';
        ALTER TABLE variants ADD COLUMN strand_ambiguous INTEGER DEFAULT 0;
        ALTER TABLE variants ADD COLUMN no_call_reason TEXT;
        ALTER TABLE variants ADD COLUMN source_id INTEGER;
        ALTER TABLE clinvar_annotations ADD COLUMN af_exac REAL;
        ALTER TABLE clinvar_annotations ADD COLUMN af_tgp REAL;
        ALTER TABLE clinvar_annotations ADD COLUMN af_esp REAL;
        DELETE FROM variants WHERE user_id = 1;
        DELETE FROM user_allele_matches WHERE user_id = 1;
        CREATE TABLE genome_sources (
            id INTEGER PRIMARY KEY, user_id INTEGER, kind TEXT, vendor TEXT, chip TEXT,
            build_in TEXT, build_out TEXT, file_sha256 TEXT, job_id TEXT, counts TEXT,
            coverage TEXT, concordance TEXT, sex_inferred TEXT, is_primary INTEGER,
            imported_at TEXT, superseded_at TEXT);
        INSERT INTO genome_sources VALUES
            (1, 1, 'array', '23andme', 'v5', 'GRCh37', 'GRCh38', 'abc', 'job', '{"stored": 4}',
             '{"sites_assayed": 4}', NULL, 'male', 1, '2026-10-10', NULL);
        CREATE TABLE user_apoe (
            user_id INTEGER PRIMARY KEY, rs429358_genotype TEXT, rs429358_depth INTEGER,
            rs429358_basis TEXT, rs7412_genotype TEXT, rs7412_depth INTEGER, rs7412_basis TEXT,
            diplotype TEXT, status TEXT, note TEXT, called_at TEXT);
        CREATE TABLE pharmcat_diplotypes (
            id INTEGER PRIMARY KEY, user_id INTEGER, gene TEXT, diplotype TEXT, phenotype TEXT,
            activity_score TEXT, tool_version TEXT, status TEXT, n_positions_missing INTEGER,
            missing_depth_ok INTEGER, missing_min_depth INTEGER, input_source TEXT,
            bundle_diplotype TEXT, generated_at TEXT, positions_assayed INTEGER, positions_total INTEGER,
            coverage_note TEXT, variants_detected TEXT);
        CREATE TABLE pharmcat_recommendations (
            id INTEGER PRIMARY KEY, user_id INTEGER, drug TEXT, source TEXT, genes TEXT,
            classification TEXT, recommendation TEXT, implications TEXT, coverage_note TEXT);
        INSERT INTO pharmcat_diplotypes (user_id, gene, diplotype, status, positions_assayed, positions_total)
        VALUES (1, 'CYP2C19', '*1/*2', 'called', 3, 9), (1, 'CYP2D6', NULL, 'not_callable', 2, 20);

        -- Alex's chip: a 0/0 at a pathogenic allele, a no-call, a rare
        -- pathogenic het (no ClinVar frequency: gated), a common
        -- pathogenic het (AF 0.2%: a finding).
        INSERT INTO variants (id, user_id, user_email, rsid, chrom, pos, ref, alt, genotype, zygosity, depth, assay)
        VALUES
            (10, 1, 'alice@example.com', 'rs10', 'chr17', 1000, 'G', '.', '0/0', 'homozygous_ref', NULL, 'array'),
            (11, 1, 'alice@example.com', 'rs11', 'chr17', 2000, 'C', '.', './.', 'missing', NULL, 'array'),
            (12, 1, 'alice@example.com', 'rs12', 'chr13', 3000, 'T', 'C', '0/1', 'heterozygous', NULL, 'array'),
            (13, 1, 'alice@example.com', 'rs13', 'chr18', 4000, 'G', 'A', '0/1', 'heterozygous', NULL, 'array');
        INSERT INTO clinvar_annotations
            (id, rsid, chrom, pos, ref, alt, clinical_significance, review_status, review_stars,
             gene_symbol, af_exac, af_tgp, af_esp)
        VALUES
            (20, 'rs10', 'chr17', 1000, 'G', 'A', 'Pathogenic', 'reviewed by expert panel', 3, 'BRCA1', NULL, NULL, NULL),
            (21, 'rs12', 'chr13', 3000, 'T', 'C', 'Pathogenic', 'reviewed by expert panel', 3, 'BRCA2', NULL, NULL, NULL),
            (22, 'rs13', 'chr18', 4000, 'G', 'A', 'Pathogenic', 'criteria provided, multiple submitters, no conflicts', 2, 'TTR', 0.002, NULL, NULL),
            (23, 'rs99', 'chr7', 5000, 'A', 'G', 'Pathogenic', 'reviewed by expert panel', 3, 'CFTR', NULL, NULL, NULL);
        INSERT INTO snpedia_annotations VALUES ('rs10', 4.0, 'bad', 'site text'), ('rs11', 3.0, 'bad', 'x');
        """
    )
    conn.commit()
    return conn


def _text(resp) -> str:
    return resp["result"]["content"][0]["text"]


def _tool(name, args=None) -> str:
    return _text(T._call(name, args or {}, T.ALICE))


def _no_banned(name: str, text: str) -> None:
    low = text.lower()
    for phrase in BANNED:
        assert phrase not in low, f"{name} says {phrase!r} on a chip genome: {text[:400]}"


def test_every_genome_tool_carries_the_genome():
    _seed_array()
    T._clear_caller()
    for name, args in (("lookup_variants", {"mode": "site", "chrom": "chr7", "pos": 5000}),
                       ("lookup_variants", {"mode": "rsid", "rsid": "rs10"}),
                       ("get_genetic_risk", {"kind": "pathogenic"}),
                       ("get_pgx", {"view": "profile"}),
                       ("get_genetic_risk", {"kind": "apoe"})):
        out = json.loads(_tool(name, args))
        g = out["genome"] if isinstance(out, dict) else out[0]["genome"]
        assert g["source"] == "array" and g["vendor"] == "23andme" and g["chip"] == "v5", (name, g)
        assert g["build_original"] == "GRCh37" and g["sites_assayed"] == 4 and g["primary"] is True


def test_dna_insight_tools_carry_the_genome():
    conn = _seed_array()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS dna_insights (
            id INTEGER PRIMARY KEY, user_id INTEGER, domain TEXT, title TEXT, verdict TEXT,
            confidence TEXT, body TEXT, action TEXT, sources TEXT, data_refs TEXT, generated_at TEXT,
            evidence_tier TEXT, tier_rule TEXT, rank INTEGER);
        INSERT INTO dna_insights (user_id, domain, title, verdict, confidence, body, action, sources,
                                  data_refs, generated_at, rank)
        VALUES (1, 'traits', 'Lactase', 'v', 'likely', 'lactase body', 'a', '[]', '[]', '2026-10-10', 1);
        """)
    conn.commit()
    T._clear_caller()
    out = json.loads(_tool("get_dna_insights", {}))
    assert out["genome"]["source"] == "array" and out["genome"]["chip"] == "v5", out
    rows = json.loads(_tool("get_dna_insights", {"query": "lactase"}))
    assert rows and all(r["genome"]["source"] == "array" for r in rows), rows


def test_a_site_off_the_chip_is_not_assayed():
    _seed_array()
    T._clear_caller()
    text = _tool("lookup_variants", {"mode": "site", "chrom": "chr7", "pos": 5000})
    out = json.loads(text)
    assert out["status"] == "not_assayed", out
    assert out["basis"] == "Not assayed: this position is not on the 23andMe v5 chip.", out
    assert out["reading"] == "not tested by your chip"
    _no_banned("lookup_variants:site", text)
    # By rsID, through ClinVar's position for it.
    text = _tool("lookup_variants", {"mode": "rsid", "rsid": "rs99"})
    assert json.loads(text)["status"] == "not_assayed"
    _no_banned("lookup_variants:rsid", text)


def test_reference_and_no_call_rows_are_not_variants():
    _seed_array()
    T._clear_caller()
    ref = json.loads(_tool("lookup_variants", {"mode": "rsid", "rsid": "rs10"}))
    assert ref["call"] == "reference" and ref["site_status"] == "hom_ref", ref
    nc = json.loads(_tool("lookup_variants", {"mode": "rsid", "rsid": "rs11"}))
    assert nc["call"] == "no_call" and nc["site_status"] == "no_call", nc
    found = json.loads(_tool("lookup_variants", {"mode": "search", "query": "rs1"}))
    calls = {r["rsid"]: r["call"] for r in found if r["type"] == "variant"}
    assert calls["rs10"] == "reference" and calls["rs11"] == "no_call" and calls["rs12"] == "variant", calls
    hm = json.loads(_tool("lookup_variants", {"mode": "high_magnitude"}))
    assert {r["rsid"]: r["call"] for r in hm} == {"rs10": "reference"}, "no-call rows are left out"


def test_chip_clinvar_calls_are_gated_and_coverage_is_given():
    _seed_array()
    T._clear_caller()
    text = _tool("get_genetic_risk", {"kind": "pathogenic"})
    out = json.loads(text)
    assert [r["rsid"] for r in out["findings"]] == ["rs13"], "AF 0.2% passes the gate; the 0/0 is no finding"
    assert out["findings"][0]["confirmation"] == "array"
    assert out["findings"][0]["confirmation_label"] == "Array genotype · not clinically confirmed"
    assert [r["rsid"] for r in out["unconfirmed_chip_calls"]] == ["rs12"]
    assert out["unconfirmed_chip_calls"][0]["confirmation"] == "array_unconfirmed"
    assert out["unconfirmed_header"].startswith("Unconfirmed chip calls.")
    cov = out["coverage"]
    # Five P/LP alleles in the seed (one is the WGS fixture's at chr1:100); rs99 and
    # chr1:100 are off the chip.
    assert cov["total"] == 5 and cov["assayed"] == 3, cov
    assert cov["label"] == "3 of 5 ClinVar P/LP sites assayed"
    _no_banned("get_genetic_risk:pathogenic", text)


def test_wgs_pathogenic_shape_is_unchanged():
    T._seed_dna()
    T._clear_caller()
    out = json.loads(_text(T._call("get_genetic_risk", {"kind": "pathogenic"}, T.BOB)))
    assert isinstance(out, list) and out[0]["rsid"] == "rs1" and out[0]["confirmation"] == "sequenced"


def test_pgx_counts_and_apoe_state_on_a_chip():
    _seed_array()
    T._clear_caller()
    text = _tool("get_pgx", {"view": "profile"})
    out = json.loads(text)
    by = {g["gene"]: g for g in out["genes"]}
    assert by["CYP2C19"]["coverage_label"] == "3 of 9 defining positions assayed"
    assert "Copy number" in by["CYP2D6"]["array_note"]
    assert out["coverage"]["label"] == "Chip: 5 of 29 PharmCAT positions assayed"
    _no_banned("get_pgx", text)
    text = _tool("get_genetic_risk", {"kind": "apoe"})
    out = json.loads(text)
    assert out["state"] == "not_assayed", out
    assert out["sites"]["rs429358"]["status"] == "not_assayed"
    assert "not assayed" in out["note"]
    _no_banned("get_genetic_risk:apoe", text)


def test_clinvar_coverage_needs_position_and_allele():
    from backend.services.genome_sources import clinvar_coverage
    conn = _seed_array()
    before = clinvar_coverage(conn, 1)
    assert before["assayed"] == 3, before
    conn.executescript(
        """
        INSERT INTO clinvar_annotations
            (id, rsid, chrom, pos, ref, alt, clinical_significance, review_status, review_stars, gene_symbol)
        VALUES
            (30, 'rs12', 'chr13', 3000, 'T', 'G', 'Pathogenic', 'reviewed by expert panel', 3, 'BRCA2'),
            (31, 'rs10', 'chr17', 1000, 'GA', 'G', 'Pathogenic', 'reviewed by expert panel', 3, 'BRCA1'),
            (32, 'rs13', 'chr18', 4000, 'C', 'T', 'Pathogenic', 'reviewed by expert panel', 3, 'TTR');
        """)
    conn.commit()
    cov = clinvar_coverage(conn, 1)
    # Counted: the 0/0 at the G>A SNV, the T>C het, the G>A het. Not: the
    # T>G at the T>C row's position, the indel at the 0/0's position, a
    # ClinVar ref that isn't the row's, and the site with no row.
    assert (cov["assayed"], cov["total"]) == (3, before["total"] + 3), cov


def test_the_not_assayed_reading_never_reads_as_a_negative():
    from backend.services import site_calls as S
    src = {"kind": "array", "vendor": "23andme", "chip": "v5"}
    call = S.classify_array(None, src)
    for text in (S.phrase_absence(call), call["basis"]):
        _no_banned("site_calls", text)
    assert not S.negative_allowed(call)
    # The genome API's own fixed strings.
    from backend.routers import genome as G
    from backend.services import clinvar_rules as C
    for text in (C.UNCONFIRMED_HEADER, C.ARRAY_ROW_LABEL):
        _no_banned("genome api", text)
    assert "/source" in {r.path.replace("/api/genome", "") for r in G.router.routes}


def test_pgx_single_variant_genotype_and_mh_chip_label():
    """HUD-112: VKORC1 (no PharmCAT phenotype) carries its genotype; a
    positive RYR1/CACNA1S chip call carries the chip-row label, a
    reference one and a whole-genome one don't."""
    conn = _seed_array()
    conn.executescript(
        """
        ALTER TABLE pharmcat_diplotypes ADD COLUMN assay TEXT;
        INSERT INTO pharmcat_diplotypes (user_id, gene, diplotype, phenotype, status, assay)
        VALUES
            (1, 'VKORC1', 'rs9923231 reference (C)/rs9923231 variant (T)', '', 'called', 'array'),
            (1, 'RYR1', 'Reference/c.7300G>A', 'Malignant Hyperthermia Susceptibility', 'called', 'array'),
            (1, 'CACNA1S', 'Reference/Reference', 'Uncertain Susceptibility', 'called', 'array');
        INSERT INTO pharmcat_recommendations (user_id, drug, source, genes, classification)
        VALUES (1, 'desflurane', 'CPIC', 'RYR1', 'Strong'),
               (1, 'sevoflurane', 'CPIC', 'CACNA1S,RYR1', 'Strong'),
               (2, 'desflurane', 'CPIC', 'RYR1', 'Strong');
        INSERT INTO pharmcat_diplotypes (user_id, gene, diplotype, phenotype, status, assay)
        VALUES (2, 'RYR1', 'Reference/c.7300G>A', 'Malignant Hyperthermia Susceptibility', 'called', 'wgs');
        """)
    conn.commit()
    T._clear_caller()
    by = {g["gene"]: g for g in json.loads(_tool("get_pgx", {"view": "profile"}))["genes"]}
    assert by["VKORC1"]["genotype_label"] == "−1639 G/A", by["VKORC1"]
    assert by["RYR1"]["confirmation"] == "array_unconfirmed"
    assert by["RYR1"]["confirmation_label"] == "Array genotype · not clinically confirmed"
    assert by["CACNA1S"]["confirmation"] is None, "a reference call is not a positive"
    assert by["CYP2C19"]["genotype_label"] is None and by["CYP2C19"]["confirmation"] is None
    out = json.loads(_tool("get_pgx", {"view": "profile"}))
    recs = {r["drug"]: r for r in out["recommendations"]}
    assert recs["desflurane"]["confirmation"] == "array_unconfirmed", recs
    assert recs["desflurane"]["confirmation_label"] == "Array genotype · not clinically confirmed"
    # Filtered to CACNA1S, an entry that also rests on RYR1 still says so.
    out = json.loads(_tool("get_pgx", {"view": "profile", "gene": "CACNA1S"}))
    recs = {r["drug"]: r for r in out["recommendations"]}
    assert recs["sevoflurane"]["confirmation"] == "array_unconfirmed", recs
    # The same call from a whole genome: no label on the call or its guidance.
    conn.execute("UPDATE pharmcat_diplotypes SET assay = 'wgs' WHERE user_id = 1")
    conn.commit()
    out = json.loads(_tool("get_pgx", {"view": "profile"}))
    assert all(g["confirmation"] is None for g in out["genes"])
    assert all(r["confirmation"] is None for r in out["recommendations"]), out["recommendations"]
    from backend.services.pgx_display import display_fields
    wgs = display_fields({"gene": "RYR1", "diplotype": "Reference/c.7300G>A", "status": "called",
                          "assay": "wgs"})
    assert wgs["confirmation"] is None and wgs["confirmation_label"] is None, "WGS is unaffected"


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
