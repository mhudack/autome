#!/usr/bin/env python3
"""Unit tests for HUD-510: GENCODE v46 MANE Select coordinates & AlphaGenome AVI scoring.

Pure synthetic fixtures only — no network, no real user data, no pytest.
Run directly or via `./scripts/test.sh`:
    .venv/bin/python backend/services/test_gencode_and_alphagenome.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("FULLDNA_SQL_ALLOW_SQLITE", "1")
os.environ.setdefault("JWT_SECRET_KEY", "hud510-test-secret")

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


def _sqlite_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.create_function("now", 0, lambda: "2026-12-05T00:00:00Z")
    from backend.services.disclosure import sqlite_functions
    sqlite_functions(conn)
    conn.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT);
        CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT, PRIMARY KEY (user_id, key));
        CREATE TABLE variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            rsid TEXT,
            genotype TEXT,
            zygosity TEXT,
            depth INTEGER,
            genotype_quality INTEGER,
            call_confidence TEXT,
            call_origin TEXT,
            allele_balance REAL
        );
        CREATE TABLE clinvar_annotations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chrom TEXT,
            pos INTEGER,
            ref TEXT,
            alt TEXT,
            rsid TEXT,
            clinical_significance TEXT,
            review_status TEXT,
            review_stars INTEGER,
            last_evaluated TEXT,
            phenotype_list TEXT,
            gene_symbol TEXT,
            variation_id TEXT,
            evidence_tier TEXT,
            tier_rule TEXT,
            af_exac REAL,
            af_tgp REAL,
            af_esp REAL
        );
        CREATE TABLE gnomad_frequencies (
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            found BOOLEAN NOT NULL DEFAULT 0,
            af REAL,
            popmax_af REAL,
            PRIMARY KEY (chrom, pos, ref, alt)
        );
        CREATE TABLE alphamissense_scores (
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            transcript_id TEXT,
            protein_variant TEXT,
            am_pathogenicity REAL,
            am_class TEXT
        );
        CREATE TABLE gencode_features (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chrom TEXT NOT NULL,
            start_pos INTEGER NOT NULL,
            end_pos INTEGER NOT NULL,
            strand TEXT,
            feature_type TEXT NOT NULL,
            gene_symbol TEXT,
            gene_id TEXT,
            transcript_id TEXT,
            exon_number INTEGER,
            is_mane_select BOOLEAN NOT NULL DEFAULT 1,
            donor_pos INTEGER,
            acceptor_pos INTEGER
        );
        CREATE TABLE alphagenome_avi_scores (
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            found BOOLEAN NOT NULL DEFAULT 1,
            avi_phred REAL,
            avi_raw REAL,
            avi_quantile REAL,
            top_percentile REAL,
            top_modality TEXT,
            top_feature_importance REAL,
            feature_importances_json TEXT,
            track_info_json TEXT,
            atlas_url TEXT,
            model_version TEXT,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (chrom, pos, ref, alt)
        );
        CREATE TABLE genome_qc_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            platform TEXT,
            created_at TEXT DEFAULT '2026-12-05T00:00:00Z'
        );
        CREATE TABLE genome_reads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            path TEXT,
            format TEXT,
            sha256 TEXT,
            registered_at TEXT DEFAULT '2026-12-05T00:00:00Z'
        );
        CREATE TABLE wgs_analyses (
            user_id INTEGER NOT NULL,
            analysis TEXT NOT NULL,
            status TEXT,
            reason TEXT,
            platform TEXT,
            detail TEXT,
            tool TEXT,
            tool_version TEXT,
            run_id TEXT,
            computed_at TEXT,
            PRIMARY KEY (user_id, analysis)
        );
        CREATE TABLE gene_assessments (
            user_id INTEGER NOT NULL,
            gene TEXT NOT NULL,
            panel TEXT NOT NULL,
            status TEXT,
            statement TEXT,
            n_sites INTEGER,
            n_sites_covered INTEGER,
            n_variant INTEGER,
            findings TEXT,
            evidence_tier TEXT,
            basis TEXT,
            run_id TEXT,
            computed_at TEXT,
            PRIMARY KEY (user_id, gene, panel)
        );
        CREATE TABLE user_locus_depth (
            user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER,
            source TEXT, call_status TEXT, gq INTEGER, filter TEXT
        );
        CREATE TABLE snpedia_annotations (
            rsid TEXT PRIMARY KEY, magnitude REAL, repute TEXT, summary TEXT
        );
        CREATE TABLE pharmgkb_annotations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, rsid TEXT, gene TEXT, drug TEXT,
            phenotype_category TEXT, evidence_level TEXT, phenotype TEXT
        );
        CREATE TABLE gwas_associations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, rsid TEXT, trait TEXT, mapped_trait TEXT,
            mapped_gene TEXT, p_value REAL, or_beta REAL, risk_allele TEXT,
            effect_type TEXT, effect_direction TEXT, odds_ratio REAL, beta REAL,
            beta_unit TEXT, ci_95 TEXT, first_author TEXT, date TEXT,
            pubmed_id TEXT, sample_size TEXT, evidence_tier TEXT, tier_rule TEXT
        );
        CREATE TABLE user_allele_matches (
            user_id INTEGER, source TEXT, source_id INTEGER, variant_id INTEGER,
            source_allele TEXT, copies INTEGER, strand TEXT
        );
        CREATE TABLE genome_sources (
            user_id INTEGER, kind TEXT, vendor TEXT, chip TEXT,
            build_original TEXT, sites_assayed INTEGER, is_primary BOOLEAN, label TEXT
        );
    """)
    conn.execute("INSERT INTO users (id, email) VALUES (1, 'synthetic@example.test')")
    conn.execute("INSERT INTO users (id, email) VALUES (2, 'bystander@example.test')")
    conn.commit()
    return conn


def _synthetic_gencode_rows() -> list[dict]:
    """Synthetic GENCODE v46 rows in PyRanges 0-based half-open `[Start, End)`
    format (exact upstream feather convention, converted to 1-based closed
    `[Start + 1, End]` on ingest). Includes verified OR4F5 (+) and NOC2L (-)
    GRCh38 exons plus short-gene, zero-CDS UTR, and non-coding cases."""
    return [
        # 1. BRCA1 (+ strand, protein_coding, MANE_Select + longer non-MANE transcript)
        # 1-based exons: 10000..10500 and 12000..12600 -> 0-based [9999, 10500) and [11999, 12600)
        {"Chromosome": "chr17", "Start": 9999, "End": 15000, "Strand": "+", "Feature": "gene",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": None, "exon_number": None,
         "gene_type": "protein_coding", "transcript_type": None, "tag": ""},
        {"Chromosome": "chr17", "Start": 9999, "End": 12600, "Strand": "+", "Feature": "transcript",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "basic,MANE_Select"},
        {"Chromosome": "chr17", "Start": 9999, "End": 10500, "Strand": "+", "Feature": "exon",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr17", "Start": 9999, "End": 10100, "Strand": "+", "Feature": "UTR",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr17", "Start": 10100, "End": 10500, "Strand": "+", "Feature": "CDS",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr17", "Start": 11999, "End": 12600, "Strand": "+", "Feature": "exon",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr17", "Start": 11999, "End": 12400, "Strand": "+", "Feature": "CDS",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr17", "Start": 12400, "End": 12600, "Strand": "+", "Feature": "UTR",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_MANE",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        # Longer non-MANE transcript for BRCA1 — must be skipped
        {"Chromosome": "chr17", "Start": 9999, "End": 15000, "Strand": "+", "Feature": "transcript",
         "gene_name": "BRCA1", "gene_id": "ENSG_BRCA1", "transcript_id": "ENST_BRCA1_ALT",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "basic"},

        # 2. LDLR (- strand, NO MANE_Select -> longest transcript fallback)
        # 1-based exons: exon 1 54500..55000, exon 2 50000..50500
        {"Chromosome": "19", "Start": 49999, "End": 55000, "Strand": "-", "Feature": "gene",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": None, "exon_number": None,
         "gene_type": "protein_coding", "transcript_type": None, "tag": ""},
        {"Chromosome": "19", "Start": 51999, "End": 55000, "Strand": "-", "Feature": "transcript",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_SHORT",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 49999, "End": 55000, "Strand": "-", "Feature": "transcript",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 54499, "End": 55000, "Strand": "-", "Feature": "exon",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 54800, "End": 55000, "Strand": "-", "Feature": "UTR",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 54499, "End": 54800, "Strand": "-", "Feature": "CDS",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 49999, "End": 50500, "Strand": "-", "Feature": "exon",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 50199, "End": 50500, "Strand": "-", "Feature": "CDS",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},
        {"Chromosome": "19", "Start": 49999, "End": 50199, "Strand": "-", "Feature": "UTR",
         "gene_name": "LDLR", "gene_id": "ENSG_LDLR", "transcript_id": "ENST_LDLR_LONG",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding", "tag": ""},

        # 3. Short single-exon gene (< 2 kb: 1-based 80000..80800) with zero-CDS UTR fallback
        {"Chromosome": "chr2", "Start": 79999, "End": 80800, "Strand": "+", "Feature": "transcript",
         "gene_name": "SINGLE1", "gene_id": "ENSG_SINGLE1", "transcript_id": "ENST_SINGLE1",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr2", "Start": 79999, "End": 80800, "Strand": "+", "Feature": "exon",
         "gene_name": "SINGLE1", "gene_id": "ENSG_SINGLE1", "transcript_id": "ENST_SINGLE1",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr2", "Start": 79999, "End": 80100, "Strand": "+", "Feature": "UTR",
         "gene_name": "SINGLE1", "gene_id": "ENSG_SINGLE1", "transcript_id": "ENST_SINGLE1",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},

        # 4. Verified GRCh38 OR4F5 (+ strand, 0-based [65418, 71585), exon 1 [65418, 65433), exon 2 [65519, 65573))
        {"Chromosome": "chr1", "Start": 65418, "End": 71585, "Strand": "+", "Feature": "transcript",
         "gene_name": "OR4F5", "gene_id": "ENSG00000186092.7", "transcript_id": "ENST00000641515.2",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr1", "Start": 65418, "End": 65433, "Strand": "+", "Feature": "exon",
         "gene_name": "OR4F5", "gene_id": "ENSG00000186092.7", "transcript_id": "ENST00000641515.2",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr1", "Start": 65519, "End": 65573, "Strand": "+", "Feature": "exon",
         "gene_name": "OR4F5", "gene_id": "ENSG00000186092.7", "transcript_id": "ENST00000641515.2",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},

        # 5. Verified GRCh38 NOC2L (- strand, exon 1 [959214, 959256), exon 2 [958928, 959081))
        {"Chromosome": "chr1", "Start": 944202, "End": 959256, "Strand": "-", "Feature": "transcript",
         "gene_name": "NOC2L", "gene_id": "ENSG00000188976.11", "transcript_id": "ENST00000327044.7",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr1", "Start": 959214, "End": 959256, "Strand": "-", "Feature": "exon",
         "gene_name": "NOC2L", "gene_id": "ENSG00000188976.11", "transcript_id": "ENST00000327044.7",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr1", "Start": 958928, "End": 959081, "Strand": "-", "Feature": "exon",
         "gene_name": "NOC2L", "gene_id": "ENSG00000188976.11", "transcript_id": "ENST00000327044.7",
         "exon_number": 2, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},

        # 6. Short panel gene (< 2 kb) for promoter spill regression (HBB, + strand, 1-based 30000..30800)
        {"Chromosome": "chr11", "Start": 29999, "End": 30800, "Strand": "+", "Feature": "transcript",
         "gene_name": "HBB", "gene_id": "ENSG_HBB", "transcript_id": "ENST_HBB",
         "exon_number": None, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},
        {"Chromosome": "chr11", "Start": 29999, "End": 30800, "Strand": "+", "Feature": "exon",
         "gene_name": "HBB", "gene_id": "ENSG_HBB", "transcript_id": "ENST_HBB",
         "exon_number": 1, "gene_type": "protein_coding", "transcript_type": "protein_coding",
         "tag": "MANE_Select"},

        # 7. Non-coding gene — must be excluded
        {"Chromosome": "chr1", "Start": 999, "End": 2000, "Strand": "+", "Feature": "transcript",
         "gene_name": "LINC_SKIP", "gene_id": "ENSG_LINC", "transcript_id": "ENST_LINC",
         "exon_number": None, "gene_type": "lncRNA", "transcript_type": "lncRNA", "tag": "MANE_Select"},
    ]


def test_migration_and_rls_registrations():
    import dna_server as D
    from backend.migrations import m254_gencode_and_alphagenome_avi as M254
    from backend.services import account_data as AD
    from backend.services import app_rls as A
    from backend.services import disclosure as DISC

    check("m254 MIGRATION_VERSION == 254", M254.MIGRATION_VERSION == 254)
    check("gencode_features in _SQL_SHARED_TABLES", "gencode_features" in D._SQL_SHARED_TABLES)
    check("alphagenome_avi_scores in _SQL_CARRIED_TABLES", "alphagenome_avi_scores" in D._SQL_CARRIED_TABLES)
    check("alphagenome_avi_scores in APP_WRITES_SHARED (SELECT+INSERT only)",
          A.APP_WRITES_SHARED.get("alphagenome_avi_scores") == frozenset({"SELECT", "INSERT"}))
    check("wgs_analyses registered in disclosure.SQL_GATED for rare_variant_annotation",
          "wgs_analyses" in DISC.SQL_GATED and "rare_variant_annotation" in DISC.SQL_GATED["wgs_analyses"][0])
    check("all new tables classified in account_data.NOT_PERSONAL",
          {"gencode_features", "gencode_features_staging", "alphagenome_avi_scores"} <= set(AD.NOT_PERSONAL))
    check("disclosure._chrom handles uppercase CHR19",
          DISC._chrom("CHR19") == "chr19" and DISC.is_apoe_site("CHR19", 44908684))

    rels = {
        "gencode_features": {"kind": "r", "has_user_id": False},
        "alphagenome_avi_scores": {"kind": "r", "has_user_id": False},
    }
    w = A.desired(
        rels,
        owned=set(),
        parent_owned={},
        shared={"gencode_features"},
        carried={"alphagenome_avi_scores": D._SQL_CARRIED_TABLES["alphagenome_avi_scores"]},
    )
    check("gencode_features: shared SELECT, no RLS",
          w.grants[("gencode_features", A.APP)] == A.READ
          and w.grants[("gencode_features", A.OPS)] == A.READ
          and "gencode_features" not in w.rls)
    check("alphagenome_avi_scores: carried RLS on, hh_app SELECT+INSERT only, no UPDATE/DELETE",
          "alphagenome_avi_scores" in w.rls
          and w.grants[("alphagenome_avi_scores", A.APP)] == frozenset({"SELECT", "INSERT"})
          and A.P_APP_CARRIED in w.policies["alphagenome_avi_scores"]
          and A.P_APP_CARRIED_INSERT in w.policies["alphagenome_avi_scores"]
          and ("alphagenome_avi_scores", A.OPS) not in w.grants)


def test_gencode_ingestion_coordinates_and_context():
    import pyarrow as pa
    import pyarrow.feather as pf
    from pipeline.gencode_client import (
        GENCODE_V46_SHA256,
        annotate_variant_genomic_context,
        import_gencode,
        verify_gencode_sha256,
    )

    rows = _synthetic_gencode_rows()
    table = pa.Table.from_pylist(rows)
    with tempfile.TemporaryDirectory() as tmp:
        feather_path = Path(tmp) / "gencode_synth.feather"
        pf.write_feather(table, str(feather_path))

        # Checksum verification must fail closed on mismatch
        bad_sha_failed = False
        try:
            verify_gencode_sha256(feather_path, expected=GENCODE_V46_SHA256)
        except RuntimeError:
            bad_sha_failed = True
        check("pinned SHA-256 verification fails closed on mismatched feather", bad_sha_failed)

        conn = _sqlite_conn()
        n = import_gencode(
            feather_path=feather_path,
            verify_checksum=False,
            conn=conn,
            log=lambda _m: None,
        )
        check("gencode import wrote expected features from feather", n > 15, n)

        # Verify non-MANE and lncRNA excluded
        tids = {r[0] for r in conn.execute("SELECT DISTINCT transcript_id FROM gencode_features WHERE transcript_id IS NOT NULL")}
        check("MANE Select won for BRCA1, longest fallback won for LDLR, lncRNA skipped",
              tids == {"ENST_BRCA1_MANE", "ENST_LDLR_LONG", "ENST_SINGLE1",
                       "ENST00000641515.2", "ENST00000327044.7", "ENST_HBB"}, tids)

        # Verify zero-CDS UTR fallback stored as 'exon' (not 'five_prime_utr')
        single_types = {r[0] for r in conn.execute("SELECT DISTINCT feature_type FROM gencode_features WHERE gene_symbol = 'SINGLE1'")}
        check("zero-CDS UTR fallback emits exon, not five_prime_utr",
              "five_prime_utr" not in single_types and "exon" in single_types, single_types)

        # Verify 0-based -> 1-based conversion on OR4F5 (+) and NOC2L (-)
        or4f5_ex2 = dict(conn.execute(
            "SELECT * FROM gencode_features WHERE gene_symbol = 'OR4F5' AND feature_type = 'exon' AND exon_number = 2"
        ).fetchone())
        check("OR4F5 (+) exon 2 converted from [65519, 65573) to 1-based 65520..65573 with acceptor=65520",
              or4f5_ex2["start_pos"] == 65520 and or4f5_ex2["end_pos"] == 65573
              and or4f5_ex2["acceptor_pos"] == 65520, or4f5_ex2)
        noc2l_ex1 = dict(conn.execute(
            "SELECT * FROM gencode_features WHERE gene_symbol = 'NOC2L' AND feature_type = 'exon' AND exon_number = 1"
        ).fetchone())
        check("NOC2L (-) exon 1 converted from [959214, 959256) to 1-based 959215..959256 with donor=959215",
              noc2l_ex1["start_pos"] == 959215 and noc2l_ex1["end_pos"] == 959256
              and noc2l_ex1["donor_pos"] == 959215, noc2l_ex1)

        # Verify OR4F5 acceptor (-1 at 65519, -2 at 65518) and NOC2L donor (+1 at 959214, +2 at 959213)
        for chrom, pos, gene, reg, dist in (
            ("chr1", 65519, "OR4F5", "splice_acceptor", 1),
            ("chr1", 65518, "OR4F5", "splice_acceptor", 2),
            ("chr1", 959214, "NOC2L", "splice_donor", 1),
            ("chr1", 959213, "NOC2L", "splice_donor", 2),
        ):
            ctx = annotate_variant_genomic_context(conn, chrom, pos)
            check(f"GRCh38 canonical splice {gene} {chrom}:{pos} -> {reg} (dist={dist})",
                  ctx is not None and ctx["gene_symbol"] == gene and ctx["region_type"] == reg
                  and ctx["distance_to_splice"] == dist, ctx)

        # Verify empty import fails safely without touching live table
        failed = False
        try:
            import_gencode(source=[], conn=conn, log=lambda _m: None)
        except RuntimeError:
            failed = True
        check("empty GENCODE import raises RuntimeError and preserves live table",
              failed and conn.execute("SELECT COUNT(*) FROM gencode_features").fetchone()[0] == n)

        # Verify annotate_variant_genomic_context across all 9 region types
        cases = [
            ("chr17", 10501, "BRCA1", "splice_donor", 1, 1),
            ("chr17", 11999, "BRCA1", "splice_acceptor", 2, 1),
            ("chr17", 10200, "BRCA1", "cds", 1, 300),
            ("chr17", 10050, "BRCA1", "five_prime_utr", 1, 450),
            ("chr17", 12500, "BRCA1", "three_prime_utr", 2, 500),
            ("chr17", 10515, "BRCA1", "splice_region", 1, 15),
            ("chr17", 11200, "BRCA1", "intronic", None, 700),
            ("chr17", 9000, "BRCA1", "promoter", None, 1500),
            ("chr19", 54498, "LDLR", "splice_donor", 1, 2),
            ("chr19", 50502, "LDLR", "splice_acceptor", 2, 2),
            ("chr19", 54900, "LDLR", "five_prime_utr", 1, 400),
            ("chr19", 50100, "LDLR", "three_prime_utr", 2, 400),
            ("chr19", 56000, "LDLR", "promoter", None, 1500),
            ("chr2", 80400, "SINGLE1", "exon", 1, None),
            ("chr2", 79500, "SINGLE1", "promoter", None, None),
        ]
        for chrom, pos, exp_gene, exp_region, exp_exon, exp_dist in cases:
            ctx = annotate_variant_genomic_context(conn, chrom, pos)
            ok = (
                ctx is not None
                and ctx["gene_symbol"] == exp_gene
                and ctx["region_type"] == exp_region
                and ctx["exon_number"] == exp_exon
                and ctx["distance_to_splice"] == exp_dist
            )
            check(f"context {chrom}:{pos} -> {exp_gene} {exp_region}", ok, ctx)

        # Short gene (<2 kb): 3' downstream MUST be intergenic (None), NOT promoter!
        check("short gene (<2 kb) 3' downstream (80900) is intergenic, not promoter",
              annotate_variant_genomic_context(conn, "chr2", 80900) is None)
        check("downstream of + strand 3' end is intergenic (None)",
              annotate_variant_genomic_context(conn, "chr17", 13500) is None)
        check("downstream of - strand 3' end is intergenic (None)",
              annotate_variant_genomic_context(conn, "chr19", 49000) is None)
        conn.close()


def test_alphagenome_validation_nan_notfound_and_scrub():
    from backend.services import alphagenome as AG
    from backend.services import secret_scrub as SS

    # Strict variant validation
    check("validate_variant accepts canonical variant",
          AG.validate_variant("9", 128225994, "g", "a") == ("chr9", 128225994, "G", "A"))
    for label, args in (
        ("bad chrom", ("chr99", 100, "A", "G")),
        ("pos <= 0", ("chr1", 0, "A", "G")),
        ("pos > 250M", ("chr1", 250_000_001, "A", "G")),
        ("bool pos", ("chr1", True, "A", "G")),
        ("bad ref", ("chr1", 100, "N", "G")),
        ("bad alt", ("chr1", 100, "A", "*")),
        ("ref == alt", ("chr1", 100, "A", "A")),
    ):
        rejected = False
        try:
            AG.validate_variant(*args)
        except AG.InvalidVariantError:
            rejected = True
        check(f"validate_variant rejects {label}", rejected)

    # NaN / Inf guard in cdf_to_phred and feature attributions
    tail, phred = AG.cdf_to_phred(0.99)
    check("cdf_to_phred(0.99) -> tail=0.01, phred=20.0",
          tail is not None and phred is not None and abs(tail - 0.01) < 1e-9 and abs(phred - 20.0) < 1e-6)
    check("cdf_to_phred(NaN) -> (None, None) (never Phred 70.0)",
          AG.cdf_to_phred(float("nan")) == (None, None))
    check("cdf_to_phred(Inf) -> (None, None)",
          AG.cdf_to_phred(float("inf")) == (None, None))
    check("compute_top_percentile(NaN) -> None",
          AG.compute_top_percentile(avi_phred=float("nan")) is None)

    class _FakeArr:
        def __init__(self, vals):
            self._vals = vals
            self.size = len(vals)
        def ravel(self):
            return self._vals

    class _FakeAdata:
        def __init__(self, vals, names):
            self.X = _FakeArr(vals)
            self.var_names = names

    imp, top_m, top_v = AG._extract_feature_attributions(
        _FakeAdata([float("nan"), 0.55, float("inf")], ["MERGED_SPLICING", "MAX_ABS_RNA_SEQ", "MAX_ABS_ATAC"])
    )
    check("_extract_feature_attributions skips NaN/Inf weights",
          imp == {"MAX_ABS_RNA_SEQ": 0.55} and top_m == "RNA-seq" and top_v == 0.55, (imp, top_m, top_v))

    # gRPC NOT_FOUND detection
    class _FakeStatus:
        name = "NOT_FOUND"

    class _FakeRpcError(Exception):
        def code(self):
            return _FakeStatus()

    wrapped = ValueError("variant query failed")
    wrapped.__cause__ = _FakeRpcError()
    check("_is_not_found_error detects wrapped gRPC NOT_FOUND", AG._is_not_found_error(wrapped))
    check("_is_not_found_error detects ref-mismatch INVALID_ARGUMENT",
          AG._is_not_found_error(ValueError("Variant: chr9:128225994:A>T reference base does not match the expected reference base: G.")))
    check("_is_not_found_error rejects API-key INVALID_ARGUMENT (never poisons cache)",
          not AG._is_not_found_error(ValueError("StatusCode.INVALID_ARGUMENT: API key not valid. Please pass a valid API key.")))
    check("_is_not_found_error rejects ordinary RuntimeError", not AG._is_not_found_error(RuntimeError("timeout")))

    # Secret scrubbing for ALPHAGENOME_API_KEY and api_key=
    saved_key = os.environ.get("ALPHAGENOME_API_KEY")
    os.environ["ALPHAGENOME_API_KEY"] = "ag_live_secret_token_999"
    try:
        scrubbed_env = SS.scrub_text("failed with ag_live_secret_token_999 here")
        scrubbed_kv = SS.scrub_text("api_key=abc123456789")
        check("secret_scrub redacts ALPHAGENOME_API_KEY from env",
              "ag_live_secret_token_999" not in scrubbed_env and SS.REDACTED in scrubbed_env, scrubbed_env)
        check("secret_scrub redacts api_key= kv pair",
              "abc123456789" not in scrubbed_kv and SS.REDACTED in scrubbed_kv, scrubbed_kv)
    finally:
        if saved_key is None:
            os.environ.pop("ALPHAGENOME_API_KEY", None)
        else:
            os.environ["ALPHAGENOME_API_KEY"] = saved_key

    # Cache-through positive / negative / transient tests
    conn = _sqlite_conn()
    calls: list[tuple] = []

    def fake_fetcher(chrom, pos, ref, alt):
        calls.append((chrom, pos, ref, alt))
        if pos == 10200:
            return {
                "avi_phred": 22.5,
                "avi_raw": 0.91,
                "avi_quantile": 0.005623,
                "top_modality": "MERGED_SPLICING",
                "top_feature_importance": 0.72,
                "feature_importances": {"MERGED_SPLICING": 0.72, "MAX_ABS_RNA_SEQ": 0.21},
            }
        if pos == 10201:
            return None
        raise ConnectionError("transient")

    res1 = AG.get_avi_score(conn, "17", 10200, "g", "a", fetcher=fake_fetcher)
    res2 = AG.get_avi_score(conn, "chr17", 10200, "G", "A", fetcher=fake_fetcher)
    check("positive cache-through fetches once, caches, formats modality + splicing Atlas URL",
          len(calls) == 1 and res1["found"] is True and res1["top_modality"] == "Splicing"
          and "section:SPLICE_JUNCTIONS" in res1["atlas_url"] and "section:RNA_SEQ" in res1["atlas_url"]
          and res2["avi_phred"] == 22.5, (calls, res1))

    miss1 = AG.get_avi_score(conn, "chr17", 10201, "C", "T", fetcher=fake_fetcher)
    miss2 = AG.get_avi_score(conn, "chr17", 10201, "C", "T", fetcher=fake_fetcher)
    check("not-found variant negative-cached (found=FALSE) and never refetched",
          len(calls) == 2 and miss1["found"] is False and miss2["found"] is False)

    err1 = AG.get_avi_score(conn, "chr17", 10202, "A", "T", fetcher=fake_fetcher)
    err2 = AG.get_avi_score(conn, "chr17", 10202, "A", "T", fetcher=fake_fetcher)
    check("transient error NOT negative-cached", err1 is None and err2 is None and len(calls) == 4)
    conn.close()


def test_candidate_selection_strand_promoter_rarity_and_fail_fast():
    from backend.services import alphagenome as AG
    from pipeline import alphagenome_client as AC
    from pipeline.gencode_client import import_gencode

    conn = _sqlite_conn()
    import_gencode(source=_synthetic_gencode_rows(), conn=conn, log=lambda _m: None)

    variants = [
        # Tier 1: ClinVar VUS (high quality)
        (1, "chr1", 1000, "A", "G", "rs101", "0/1", "heterozygous", 35, 99),
        # Tier 1: Already cached -> excluded BEFORE counting toward limit
        (1, "chr1", 1001, "C", "T", "rs102", "0/1", "heterozygous", 35, 99),
        # Tier 1: Low depth / hom_ref / indel -> excluded
        (1, "chr1", 1002, "G", "A", "rs103", "0/1", "heterozygous", 12, 99),
        (1, "chr1", 1003, "T", "C", "rs104", "0/0", "homozygous_ref", 40, 99),
        (1, "chr1", 1004, "AT", "A", "rs105", "0/1", "heterozygous", 40, 99),
        # Tier 2a: Intronic canonical splice donor on BRCA1 (+ strand, donor=10500, +1=10501) -> INCLUDED
        (1, "chr17", 10501, "G", "A", "rs201", "0/1", "heterozygous", 30, 90),
        # Exonic base 1 bp INSIDE OR4F5 exon 2 (+ strand, acceptor=65520, exonic 65521) -> NOT Tier 2a!
        (1, "chr1", 65521, "C", "T", "rs_exonic_inside", "0/1", "heterozygous", 30, 90),
        # Intronic canonical splice donor on NOC2L (- strand, donor=959215, intronic 959214) -> INCLUDED Tier 2a
        (1, "chr1", 959214, "G", "A", "rs_noc2l_donor", "0/1", "heterozygous", 30, 90),
        # Tier 2b: AlphaMissense ambiguous SNV (rare)
        (1, "chr3", 5000, "C", "G", "rs202", "0/1", "heterozygous", 30, 90),
        # Tier 2b: AlphaMissense pathogenic, but COMMON in gnomAD (AF=0.05) -> excluded
        (1, "chr3", 5001, "C", "T", "rs203", "0/1", "heterozygous", 30, 90),
        # Tier 2c: Priority panel (BRCA1 promoter chr17:9000, unknown AF -> rank 1)
        (1, "chr17", 9000, "A", "C", "rs204", "0/1", "heterozygous", 30, 90),
        # Tier 2c: Priority panel (LDLR 5'UTR chr19:54900, gnomAD found=FALSE -> confirmed rare rank 0 -> before rs204!)
        (1, "chr19", 54900, "G", "T", "rs205", "0/1", "heterozygous", 30, 90),
        # Tier 2c: Priority panel (BRCA1 CDS chr17:10200) marked ClinVar Benign -> EXCLUDED from Tier 2!
        (1, "chr17", 10200, "C", "A", "rs_cv_benign", "0/1", "heterozygous", 30, 90),
        # Tier 2c: Priority panel (HBB short gene 30000..30800): 3' downstream at 30900 -> EXCLUDED (promoter clamped!)
        (1, "chr11", 30900, "G", "T", "rs_hbb_3p", "0/1", "heterozygous", 30, 90),
        # Hidden APOE site (ClinVar VUS) -> excluded while APOE is hidden
        (1, "chr19", 44908684, "T", "C", "rs429358", "0/1", "heterozygous", 40, 99),
        # Mitochondrial chrM site (ClinVar VUS) -> excluded from Atlas candidates (HUD-517)
        (1, "chrM", 100, "A", "G", "rs_chrm_skip", "0/1", "heterozygous", 40, 99),
    ]
    conn.executemany(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        variants,
    )
    for pos, sig in ((1000, "Uncertain significance"), (1001, "Conflicting classifications"),
                     (1002, "Uncertain significance"), (1003, "Uncertain significance"),
                     (1004, "Uncertain significance")):
        ref, alt = next((v[3], v[4]) for v in variants if v[1] == "chr1" and v[2] == pos)
        conn.execute(
            "INSERT INTO clinvar_annotations (chrom, pos, ref, alt, clinical_significance, gene_symbol) "
            "VALUES ('chr1', ?, ?, ?, ?, 'TEST1')",
            [pos, ref, alt, sig],
        )
    conn.execute(
        "INSERT INTO clinvar_annotations (chrom, pos, ref, alt, clinical_significance, gene_symbol) "
        "VALUES ('chr17', 10200, 'C', 'A', 'Benign', 'BRCA1')"
    )
    conn.execute(
        "INSERT INTO clinvar_annotations (chrom, pos, ref, alt, clinical_significance, gene_symbol) "
        "VALUES ('chr19', 44908684, 'T', 'C', 'Uncertain significance', 'APOE')"
    )
    conn.execute(
        "INSERT INTO clinvar_annotations (chrom, pos, ref, alt, clinical_significance, gene_symbol) "
        "VALUES ('chrM', 100, 'A', 'G', 'Uncertain significance', 'MT-ND1')"
    )
    conn.execute(
        "INSERT INTO alphagenome_avi_scores (chrom, pos, ref, alt, found, avi_phred, fetched_at) "
        "VALUES ('chr1', 1001, 'C', 'T', 1, 12.0, '2026-12-05T00:00:00Z')"
    )
    conn.execute("INSERT INTO gnomad_frequencies VALUES ('chr3', 5001, 'C', 'T', 1, 0.05, 0.05)")
    conn.execute("INSERT INTO gnomad_frequencies VALUES ('chr19', 54900, 'G', 'T', 0, NULL, NULL)")
    conn.execute("INSERT INTO alphamissense_scores VALUES ('chr3', 5000, 'C', 'G', 'T1', 'p.A1G', 0.45, 'ambiguous')")
    conn.execute("INSERT INTO alphamissense_scores VALUES ('chr3', 5001, 'C', 'T', 'T1', 'p.A2V', 0.90, 'likely_pathogenic')")
    conn.commit()

    cands = AC.select_avi_candidates(conn, 1, limit=20)
    rsids = [c["rsid"] for c in cands]
    check("strand-aware Tier 2a excludes exonic inside-boundary SNV and includes intronic donor",
          "rs_exonic_inside" not in rsids and "rs201" in rsids and "rs_noc2l_donor" in rsids, rsids)
    check("short-gene 3' downstream HBB SNV and ClinVar Benign SNV excluded from Tier 2",
          "rs_hbb_3p" not in rsids and "rs_cv_benign" not in rsids, rsids)
    check("confirmed-rare Tier 2c (rs205) ordered before unknown-AF Tier 2c (rs204)",
          rsids.index("rs205") < rsids.index("rs204"), rsids)
    check("exact candidate order across Tier 1 -> 2a -> 2b -> 2c",
          rsids == ["rs101", "rs_noc2l_donor", "rs201", "rs202", "rs205", "rs204"], rsids)

    # Fail fast immediately when API key is set but SDK and uv runner are both unavailable
    saved_key = os.environ.get("ALPHAGENOME_API_KEY")
    saved_create = AC.create_atlas_client
    saved_find = AC.find_avi_runner_script
    os.environ["ALPHAGENOME_API_KEY"] = "test_key_failfast"
    AC.create_atlas_client = lambda *a, **k: (_ for _ in ()).throw(AG.SdkUnavailableError("no sdk"))
    AC.find_avi_runner_script = lambda: None
    try:
        ff = AC.seed_alphagenome_avi(conn, 1, rate_limit_s=10.0, log=lambda _m: None)
        check("seed_alphagenome_avi fails fast with 0 sleeps when SDK + uv runner unavailable",
              ff["skipped"] is True and ff["candidates"] == 0 and ff["errors"] == 0, ff)
    finally:
        AC.create_atlas_client = saved_create
        AC.find_avi_runner_script = saved_find
        if saved_key is None:
            os.environ.pop("ALPHAGENOME_API_KEY", None)
        else:
            os.environ["ALPHAGENOME_API_KEY"] = saved_key
    conn.close()


def test_wgs_stage_depth_gate_and_twin_genome_top50_apoe():
    from backend.services import wgs_stages as W
    from pipeline.gencode_client import import_gencode

    conn = _sqlite_conn()
    import_gencode(source=_synthetic_gencode_rows(), conn=conn, log=lambda _m: None)
    conn.execute("INSERT INTO genome_qc_reports (user_id, platform) VALUES (1, 'wgs')")
    conn.execute("INSERT INTO genome_qc_reports (user_id, platform) VALUES (2, 'wgs')")

    # Seed Twin 1 (52 non-APOE high-impact SNVs + 1 top-ranked APOE SNV + 1 low-depth SNV)
    # and Twin 2 (the exact same 52 non-APOE SNVs + 1 low-depth SNV, NO APOE SNV)
    for i in range(52):
        pos = 200000 + i * 10
        phred = round(16.0 + i * 0.1, 2)  # 16.0 .. 21.1
        for uid in (1, 2):
            conn.execute(
                "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
                "VALUES (?, 'chr17', ?, 'G', 'A', ?, '0/1', 'heterozygous', 35, 95)",
                [uid, pos, f"rs_non_{i}"],
            )
        conn.execute(
            "INSERT INTO alphagenome_avi_scores "
            "(chrom, pos, ref, alt, found, avi_phred, avi_raw, top_percentile, top_modality, top_feature_importance, atlas_url, model_version, fetched_at) "
            "VALUES ('chr17', ?, 'G', 'A', 1, ?, 0.8, 1.0, 'RNA-seq', 0.6, "
            "'https://deepmind.google.com/science/alphagenome/atlas?q=chr17:' || ? || ':G%3EA&m=variant&lItems=avi', "
            "'alphagenome-atlas-v1', '2026-12-05T00:00:00Z')",
            [pos, phred, pos],
        )

    # Low-depth SNV (DP=10) cached in AVI -> must be excluded by DP >= 20 gate!
    for uid in (1, 2):
        conn.execute(
            "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
            "VALUES (?, 'chr17', 300000, 'C', 'T', 'rs_shallow', '0/1', 'heterozygous', 10, 99)",
            [uid],
        )
    conn.execute(
        "INSERT INTO alphagenome_avi_scores "
        "(chrom, pos, ref, alt, found, avi_phred, avi_raw, top_percentile, top_modality, top_feature_importance, atlas_url, model_version, fetched_at) "
        "VALUES ('chr17', 300000, 'C', 'T', 1, 29.0, 0.99, 0.1, 'Splicing', 0.9, "
        "'https://deepmind.google.com/science/alphagenome/atlas?q=chr17:300000:C%3ET&m=variant&lItems=avi', "
        "'alphagenome-atlas-v1', '2026-12-05T00:00:00Z')"
    )

    # Twin 1 ALSO carries a top-ranked APOE hit (Phred 35.0)
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
        "VALUES (1, 'chr19', 44908684, 'T', 'C', 'rs429358', '0/1', 'heterozygous', 40, 99)"
    )
    conn.execute(
        "INSERT INTO alphagenome_avi_scores "
        "(chrom, pos, ref, alt, found, avi_phred, avi_raw, top_percentile, top_modality, top_feature_importance, atlas_url, model_version, fetched_at) "
        "VALUES ('chr19', 44908684, 'T', 'C', 1, 35.0, 0.99, 0.03, 'ChIP-TF', 0.95, "
        "'https://deepmind.google.com/science/alphagenome/atlas?q=chr19:44908684:T%3EC&m=variant&lItems=avi', "
        "'alphagenome-atlas-v1', '2026-12-05T00:00:00Z')"
    )
    conn.commit()

    W.run_stage(conn, 1, log=lambda _m: None)
    W.run_stage(conn, 2, log=lambda _m: None)

    rva1 = next(a for a in W.load(conn, 1)["analyses"] if a["analysis"] == "rare_variant_annotation")
    rva2 = next(a for a in W.load(conn, 2)["analyses"] if a["analysis"] == "rare_variant_annotation")

    check("Twin-genome >50-hit APOE indistinguishability: exact same 50 top_hits, counts, and reason when APOE hidden",
          rva1["status"] == rva2["status"] == "assessed"
          and rva1["reason"] == rva2["reason"]
          and rva1["detail"] == rva2["detail"]
          and len(rva1["detail"]["top_hits"]) == 50
          and rva1["detail"]["n_high_impact"] == 52
          and rva1["detail"]["n_scored"] == 52,
          (rva1["detail"]["n_high_impact"], len(rva1["detail"]["top_hits"]), rva1["detail"] == rva2["detail"]))
    check("shallow DP=10 SNV excluded and depth/gq + SNV-only scope surfaced",
          all(h["rsid"] != "rs_shallow" for h in rva1["detail"]["top_hits"])
          and rva1["detail"]["top_hits"][0]["depth"] == 35
          and rva1["detail"]["top_hits"][0]["genotype_quality"] == 95
          and "snv" in (rva1["detail"].get("scope") or "").lower()
          and "indel" in (rva1["detail"].get("scope") or "").lower()
          and "_non_apoe_top_hits" not in rva1["detail"]
          and "_non_apoe_high_impact" not in rva1["detail"]
          and "_non_apoe_scored" not in rva1["detail"],
          rva1["detail"]["top_hits"][0])

    # When user 1 opts in to APOE, APOE hit appears at rank 1 and n_high_impact == 53
    conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, 'genome.apoe_disclosure', '\"show\"')")
    conn.commit()
    rva1_show = next(a for a in W.load(conn, 1)["analyses"] if a["analysis"] == "rare_variant_annotation")
    check("APOE shown: rs429358 appears at rank 1, n_high_impact == 53, internal keys stripped",
          rva1_show["detail"]["top_hits"][0]["rsid"] == "rs429358"
          and rva1_show["detail"]["n_high_impact"] == 53
          and "_non_apoe_top_hits" not in rva1_show["detail"],
          rva1_show["detail"]["top_hits"][0])
    conn.close()


def test_mcp_cross_tenant_isolation_apoe_and_query_sql():
    import dna_server as D
    from backend.mcp_tools import TOOLS
    from pipeline.gencode_client import import_gencode

    conn = _sqlite_conn()
    import_gencode(source=_synthetic_gencode_rows(), conn=conn, log=lambda _m: None)
    # User 1 carries chr17:10501 G>A (cached in alphagenome_avi_scores) AND chr17:10200 C>T (uncached)
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
        "VALUES (1, 'chr17', 10501, 'G', 'A', 'rs5551', '0/1', 'heterozygous', 40, 99)"
    )
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
        "VALUES (1, 'chr17', 10200, 'C', 'T', 'rs5552', '0/1', 'heterozygous', 40, 99)"
    )
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
        "VALUES (1, 'chr19', 44908684, 'T', 'C', 'rs429358', '0/1', 'heterozygous', 40, 99)"
    )
    # User 2 carries an unrelated variant rs_attacker (chr1:5000 C>A) whose alt
    # matches User 1's cached chr17:10501 G>A, so we can test the partial-arg splice attack!
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
        "VALUES (2, 'chr1', 5000, 'C', 'A', 'rs_attacker', '0/1', 'heterozygous', 40, 99)"
    )
    conn.execute(
        "INSERT INTO alphagenome_avi_scores "
        "(chrom, pos, ref, alt, found, avi_phred, avi_raw, top_percentile, top_modality, top_feature_importance, atlas_url, model_version, fetched_at) "
        "VALUES ('chr17', 10501, 'G', 'A', 1, 21.5, 0.88, 0.71, 'Splicing', 0.68, "
        "'https://deepmind.google.com/science/alphagenome/atlas?q=chr17:10501:G%3EA&m=variant&lItems=avi', "
        "'alphagenome-atlas-v1', '2026-12-05T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO wgs_analyses (user_id, analysis, status, reason, platform, detail) "
        "VALUES (1, 'rare_variant_annotation', 'assessed', 'secret APOE hit', 'wgs', '{\"top_hits\":[{\"rsid\":\"rs429358\"}]}')"
    )
    conn.execute(
        "INSERT INTO wgs_analyses (user_id, analysis, status, reason, platform, detail) "
        "VALUES (1, 'carrier_panel', 'assessed', '27 genes', 'wgs', '{}')"
    )
    conn.commit()

    class _NoCloseConn:
        def __init__(self, inner):
            self._inner = inner
        def __getattr__(self, name):
            return getattr(self._inner, name)
        def close(self):
            pass

    saved_get_db = D.get_db
    saved_db_url = D.DATABASE_URL
    D.DATABASE_URL = "sqlite:///:memory:"
    D.get_db = lambda: _NoCloseConn(conn)
    saved_key = os.environ.pop("ALPHAGENOME_API_KEY", None)

    try:
        # --- User 1 (carrier) ---
        tok1 = D.set_caller_email("synthetic@example.test", user_id=1)
        try:
            raw = TOOLS["lookup_variants"](mode="rsid", rsid="rs5551")
            data = json.loads(raw)
            check("User 1 lookup_variants(mode='rsid') includes alphagenome_avi + genomic_context",
                  (data.get("alphagenome_avi") or {}).get("avi_phred") == 21.5
                  and (data.get("genomic_context") or {}).get("gene_symbol") == "BRCA1", data)

            ag_data = json.loads(TOOLS["lookup_variants"](mode="alphagenome", rsid="rs5551"))
            check("User 1 lookup_variants(mode='alphagenome') returns scored payload WITHOUT fetched_at",
                  ag_data.get("status") == "scored"
                  and ag_data.get("user_carried") is True
                  and ag_data.get("avi_phred") == 21.5
                  and "fetched_at" not in ag_data, ag_data)

            un_data = json.loads(TOOLS["lookup_variants"](mode="alphagenome", chrom="chr17", pos=10200, ref="C", alt="T"))
            check("User 1 carried uncached variant with missing API key -> unavailable",
                  un_data.get("status") == "unavailable" and un_data.get("user_carried") is True, un_data)

            # APOE gating with uppercase CHR19 & rsid
            apoe_upper = json.loads(TOOLS["lookup_variants"](mode="alphagenome", chrom="CHR19", pos=44908684, ref="T", alt="C"))
            apoe_rs = json.loads(TOOLS["lookup_variants"](mode="alphagenome", rsid="rs429358"))
            check("APOE hidden for both CHR19 uppercase coords and rs429358",
                  apoe_upper.get("status") == "hidden_by_preference"
                  and apoe_rs.get("status") == "hidden_by_preference", (apoe_upper, apoe_rs))

            # Invalid variant inputs return clean Error string
            bad_chrom = TOOLS["lookup_variants"](mode="alphagenome", chrom="chr99", pos=100, ref="A", alt="G")
            bad_ref = TOOLS["lookup_variants"](mode="alphagenome", chrom="chr1", pos=100, ref="A", alt="A")
            check("invalid chrom/alleles return clean Error strings",
                  bad_chrom.startswith("Error:") and bad_ref.startswith("Error:"), (bad_chrom, bad_ref))

            # query_sql on wgs_analyses hides rare_variant_annotation while APOE is hidden!
            sql_res = json.loads(TOOLS["query_sql"](action="query", sql="SELECT analysis, status FROM wgs_analyses"))
            analyses_seen = {r["analysis"] for r in sql_res["rows"]}
            check("query_sql hides rare_variant_annotation in wgs_analyses while APOE is hidden",
                  "rare_variant_annotation" not in analyses_seen and "carrier_panel" in analyses_seen, sql_res)
        finally:
            D.reset_caller_email(tok1)

        # --- User 2 (bystander who does NOT carry chr17:10501 G>A) ---
        tok2 = D.set_caller_email("bystander@example.test", user_id=2)
        try:
            probe = json.loads(TOOLS["lookup_variants"](mode="alphagenome", chrom="chr17", pos=10501, ref="G", alt="A"))
            check("cross-tenant oracle closed: User 2 probing User 1's cached variant gets not_carried and zero AVI fields",
                  probe.get("status") == "not_carried"
                  and probe.get("user_carried") is False
                  and "avi_phred" not in probe
                  and "fetched_at" not in probe
                  and "deepmind.google.com/science/alphagenome/atlas" in (probe.get("atlas_url") or "")
                  and (probe.get("genomic_context") or {}).get("gene_symbol") == "BRCA1", probe)

            # Partial-argument splice attack: attacker's rsid + victim's chrom/pos/ref
            splice_partial = TOOLS["lookup_variants"](
                mode="alphagenome", rsid="rs_attacker", chrom="chr17", pos=10501, ref="G"
            )
            check("partial-arg carried_row splice attack rejected cleanly with zero AVI leakage",
                  isinstance(splice_partial, str)
                  and splice_partial.startswith("Error:")
                  and "21.5" not in splice_partial
                  and "avi_phred" not in splice_partial, splice_partial)

            # Full victim coords + attacker's rsid must still verify exact 4-tuple ownership
            splice_full = json.loads(TOOLS["lookup_variants"](
                mode="alphagenome", rsid="rs_attacker", chrom="chr17", pos=10501, ref="G", alt="A"
            ))
            check("full victim coords + attacker rsid returns not_carried with zero AVI leakage",
                  splice_full.get("status") == "not_carried"
                  and splice_full.get("user_carried") is False
                  and "avi_phred" not in splice_full
                  and "fetched_at" not in splice_full, splice_full)
        finally:
            D.reset_caller_email(tok2)
    finally:
        if saved_key is not None:
            os.environ["ALPHAGENOME_API_KEY"] = saved_key
        D.get_db = saved_get_db
        D.DATABASE_URL = saved_db_url
        conn.close()


def test_uv_batch_bisect_env_allowlist_and_readonly_nosync():
    import shutil
    import subprocess
    import types
    from backend.services import alphagenome as AG

    with tempfile.TemporaryDirectory() as td:
        plugin_root = Path(td) / "plugin"
        scripts_dir = plugin_root / "scripts"
        (plugin_root / ".venv").mkdir(parents=True)
        scripts_dir.mkdir(parents=True)
        fake_script = scripts_dir / "alphagenome_atlas_avi.py"
        fake_script.write_text("# synthetic runner\n", encoding="utf-8")

        recorded_cmds: list[list[str]] = []
        recorded_envs: list[dict[str, str]] = []
        missing_variant = "chrM:500:C>T"
        bad_ref_variant = "chr2:200:G>A"
        (plugin_root / "pyproject.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")

        def fake_run(cmd, *, capture_output=False, text=False, timeout=None, check=False, env=None):
            recorded_cmds.append(list(cmd))
            recorded_envs.append(dict(env or {}))
            in_file = Path(cmd[cmd.index("--input_file") + 1])
            out_file = Path(cmd[cmd.index("--output") + 1])
            lines = [ln.strip() for ln in in_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if missing_variant in lines:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="grpc.StatusCode.NOT_FOUND: no entry")
            if bad_ref_variant in lines:
                return types.SimpleNamespace(
                    returncode=1,
                    stdout="",
                    stderr="StatusCode.INVALID_ARGUMENT: reference base does not match the expected reference base",
                )
            rows = []
            for ln in lines:
                chrom, pos_s, alleles = ln.split(":")
                ref, alt = alleles.split(">")
                rows.append({
                    "chromosome": chrom,
                    "position": int(pos_s),
                    "ref": ref,
                    "alt": alt,
                    "avi_phred": 20.0,
                    "avi_quantile": 0.99,
                    "avi_raw": 0.85,
                    "top_modality": "RNA_SEQ",
                    "top_feature_importance": 0.65,
                    "fi_RNA_SEQ": 0.65,
                })
            out_file.write_text(json.dumps(rows), encoding="utf-8")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        saved_run = subprocess.run
        saved_which = shutil.which
        saved_access = os.access
        saved_env = {
            k: os.environ.get(k)
            for k in ("ALPHAGENOME_API_KEY", "DATABASE_URL", "JWT_SECRET_KEY", "R2_SECRET_ACCESS_KEY")
        }
        try:
            subprocess.run = fake_run
            shutil.which = lambda name: "/usr/bin/uv" if name == "uv" else saved_which(name)
            os.access = lambda p, mode: False if Path(p) == plugin_root and mode == os.W_OK else saved_access(p, mode)
            os.environ["ALPHAGENOME_API_KEY"] = "ag_secret_test_key_12345"
            os.environ["DATABASE_URL"] = "postgresql://secret:pw@127.0.0.1:5432/prod"
            os.environ["JWT_SECRET_KEY"] = "super_secret_jwt_key"
            os.environ["R2_SECRET_ACCESS_KEY"] = "super_secret_r2_key"

            batch = [
                ("chr1", 100, "A", "G"),
                ("chrM", 500, "C", "T"),
                ("chr2", 200, "G", "A"),
                ("chr3", 300, "T", "C"),
            ]
            res = AG.fetch_batch_via_uv(batch, script_path=fake_script)

            check("fetch_batch_via_uv bisects NOT_FOUND and INVALID_ARGUMENT so valid variants score and invalid variants return None",
                  res[("chrM", 500, "C", "T")] is None
                  and res[("chr2", 200, "G", "A")] is None
                  and res[("chr1", 100, "A", "G")] is not None
                  and res[("chr3", 300, "T", "C")] is not None
                  and abs(res[("chr1", 100, "A", "G")]["avi_phred"] - 20.0) < 0.01,
                  {k: (None if v is None else v.get("avi_phred")) for k, v in res.items()})
            check("read-only plugin dir passes --python 3.14 --no-sync --project <root> right after uv run",
                  bool(recorded_cmds)
                  and all(c[:7] == ["/usr/bin/uv", "run", "--python", "3.14", "--no-sync", "--project", str(plugin_root)]
                          for c in recorded_cmds),
                  recorded_cmds[:2])
            check("allowlisted env passes ALPHAGENOME_API_KEY/PATH and strips DB/JWT/R2 secrets",
                  bool(recorded_envs)
                  and all(
                      e.get("ALPHAGENOME_API_KEY") == "ag_secret_test_key_12345"
                      and "DATABASE_URL" not in e
                      and "JWT_SECRET_KEY" not in e
                      and "R2_SECRET_ACCESS_KEY" not in e
                      for e in recorded_envs
                  ),
                  sorted(recorded_envs[0].keys()) if recorded_envs else [])

            # Auth/API-key INVALID_ARGUMENT must raise immediately without bisecting or negative-caching (HUD-517)
            api_key_calls = 0

            def fake_bad_key_run(cmd, **_kw):
                nonlocal api_key_calls
                api_key_calls += 1
                return types.SimpleNamespace(
                    returncode=1,
                    stdout="",
                    stderr="StatusCode.INVALID_ARGUMENT: API key not valid. Please pass a valid API key.",
                )

            subprocess.run = fake_bad_key_run
            bad_key_raised = False
            try:
                AG.fetch_batch_via_uv([("chr1", 100, "A", "G"), ("chr2", 200, "G", "A")], script_path=fake_script)
            except RuntimeError:
                bad_key_raised = True
            check("API-key INVALID_ARGUMENT raises RuntimeError in 1 call (never bisects/poisons cache)",
                  bad_key_raised and api_key_calls == 1, (bad_key_raised, api_key_calls))
        finally:
            subprocess.run = saved_run
            shutil.which = saved_which
            os.access = saved_access
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def _run() -> int:
    tests = [
        test_migration_and_rls_registrations,
        test_gencode_ingestion_coordinates_and_context,
        test_alphagenome_validation_nan_notfound_and_scrub,
        test_candidate_selection_strand_promoter_rarity_and_fail_fast,
        test_wgs_stage_depth_gate_and_twin_genome_top50_apoe,
        test_mcp_cross_tenant_isolation_apoe_and_query_sql,
        test_uv_batch_bisect_env_allowlist_and_readonly_nosync,
    ]
    for fn in tests:
        print(f"\n{fn.__name__}")
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            check(f"{fn.__name__} raised", False, repr(exc))
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
