#!/usr/bin/env python3
"""Unit tests for the ~1-page Genome & Labs Brief (m255, APOE twin-genome
indistinguishability, agy stream-json + ephemeral HOME + process-group kill,
Anthropic fallback, link sanitization, tenancy fail-closed, router auth/CSRF/422,
and zero health data in logs).

Run directly:
    .venv/bin/python backend/services/test_genome_brief.py
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import types
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

os.environ.setdefault("JWT_SECRET_KEY", "test-genome-brief-secret")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:5432/test_unused")

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


class _SQLiteConn:
    """Thin sqlite3 wrapper matching FullDNA's dict-row ConnectionWrapper."""

    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def execute(self, sql: str, params=None):
        return self._conn.execute(sql, params or ())

    def executescript(self, sql: str):
        return self._conn.executescript(sql)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def _make_schema(conn: _SQLiteConn) -> None:
    from backend.migrations import m255_genome_labs_brief as M255

    conn.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            name TEXT
        );
        CREATE TABLE user_preferences (
            user_id INTEGER NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE genome_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            vendor TEXT,
            chip TEXT,
            build_original TEXT,
            counts TEXT,
            coverage TEXT,
            is_primary BOOLEAN NOT NULL DEFAULT TRUE,
            imported_at TEXT
        );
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
            assay TEXT
        );
        CREATE TABLE clinvar_annotations (
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            rsid TEXT,
            gene_symbol TEXT,
            clinical_significance TEXT,
            phenotype_list TEXT,
            review_status TEXT,
            review_stars INTEGER
        );
        CREATE TABLE user_apoe (
            user_id INTEGER PRIMARY KEY,
            rs429358_genotype TEXT,
            rs429358_depth INTEGER,
            rs429358_basis TEXT,
            rs7412_genotype TEXT,
            rs7412_depth INTEGER,
            rs7412_basis TEXT,
            diplotype TEXT,
            status TEXT,
            note TEXT,
            called_at TEXT
        );
        CREATE TABLE wgs_analyses (
            user_id INTEGER NOT NULL,
            analysis TEXT NOT NULL,
            status TEXT,
            reason TEXT,
            platform TEXT,
            detail TEXT,
            computed_at TEXT
        );
        CREATE TABLE alphagenome_avi_scores (
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            found BOOLEAN NOT NULL DEFAULT TRUE,
            avi_phred REAL,
            top_modality TEXT,
            top_percentile REAL,
            atlas_url TEXT,
            fetched_at TEXT
        );
        CREATE TABLE pharmcat_diplotypes (
            user_id INTEGER NOT NULL,
            gene TEXT NOT NULL,
            diplotype TEXT,
            phenotype TEXT,
            status TEXT,
            assay TEXT
        );
        CREATE TABLE pharmcat_recommendations (
            user_id INTEGER NOT NULL,
            drug TEXT NOT NULL,
            genes TEXT,
            classification TEXT,
            source TEXT
        );
        CREATE TABLE prs_scores (
            user_id INTEGER NOT NULL,
            pgs_id TEXT NOT NULL,
            trait TEXT,
            category TEXT,
            panel TEXT,
            percentile REAL,
            z REAL,
            source TEXT,
            apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            superseded_by TEXT,
            reference_population TEXT
        );
        CREATE TABLE prior_phenotype_status (
            user_id INTEGER NOT NULL,
            entry_key TEXT NOT NULL,
            prior_label TEXT,
            prior_type TEXT,
            prior_value TEXT,
            prior_percentile REAL,
            prior_tier TEXT,
            status TEXT,
            framing TEXT,
            latest_observed TEXT,
            apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            evaluated_at TEXT
        );
        CREATE TABLE blood_test_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            test_date TEXT NOT NULL,
            lab_name TEXT
        );
        CREATE TABLE blood_test_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            biomarker_name TEXT NOT NULL,
            value REAL,
            unit TEXT,
            reference_low REAL,
            reference_high REAL,
            flag TEXT,
            unresolved TEXT
        );
    """)
    M255.migrate(conn)
    M255.migrate(conn)  # verify idempotency


def _seed_twin_genomes(conn: _SQLiteConn) -> tuple[int, int]:
    """Seed two identical genomes differing ONLY in APOE data across every table."""
    conn.execute("INSERT INTO users (id, email, name) VALUES (1, 'twin_e4@example.test', 'Twin E4')")
    conn.execute("INSERT INTO users (id, email, name) VALUES (2, 'twin_e3@example.test', 'Twin E3')")

    conn.execute(
        "INSERT INTO clinvar_annotations VALUES "
        "('chr6', 26092913, 'G', 'A', 'rs1800562', 'HFE', 'Pathogenic', 'Hereditary hemochromatosis', 'reviewed by expert panel', 3),"
        "('chr19', 44908684, 'T', 'C', 'rs429358', 'APOE', 'Pathogenic', 'Alzheimer disease susceptibility', 'criteria provided', 2)"
    )

    for uid in (1, 2):
        # Match real genome_store.py: counts["apoe_excluded"] is boolean True
        # when variant_calls already excluded APOE sites.
        conn.execute(
            "INSERT INTO genome_sources (user_id, kind, vendor, build_original, counts, is_primary) "
            "VALUES (?, 'genome_bundle', 'dragen', 'GRCh38', ?, 1)",
            [uid, json.dumps({"variant_calls": 4_200_000, "apoe_excluded": True})],
        )
        conn.execute(
            "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, assay) VALUES "
            "(?, 'chr6', 26092913, 'G', 'A', 'rs1800562', '0/1', 'heterozygous', 42, 'wgs'),"
            "(?, 'chr17', 43094464, 'G', 'A', 'rs999001', '0/1', 'heterozygous', 38, 'wgs')",
            [uid, uid],
        )
        conn.execute(
            "INSERT INTO pharmcat_diplotypes VALUES (?, 'CYP2C19', '*1/*2', 'Intermediate Metabolizer', 'called', 'wgs')",
            [uid],
        )
        conn.execute(
            "INSERT INTO pharmcat_recommendations VALUES (?, 'clopidogrel', 'CYP2C19', 'Strong', 'CPIC')",
            [uid],
        )
        conn.execute(
            "INSERT INTO prs_scores VALUES "
            "(?, 'PGS000018', 'Coronary artery disease', 'clinical', 'clinical', 88.4, 1.2, 'vendored', 0, NULL, 'EUR'),"
            "(?, 'PGS000010', 'Type 2 diabetes', 'clinical', 'clinical', 18.2, -0.9, 'vendored', 0, NULL, 'EUR')",
            [uid, uid],
        )
        conn.execute(
            "INSERT INTO prior_phenotype_status VALUES "
            "(?, 'iron_hfe', 'HFE C282Y iron loading', 'variant', 'heterozygous', NULL, 'carrier', 'discordant_better', "
            "'Ferritin is well controlled despite HFE carrier status', ?, 0, '2026-12-01')",
            [uid, json.dumps({"marker": "Ferritin", "value": 82, "unit": "ng/mL"})],
        )
        cur = conn.execute("INSERT INTO blood_test_reports (user_id, test_date, lab_name) VALUES (?, '2026-12-01', 'Quest')", [uid])
        rep_id = cur.lastrowid
        conn.execute(
            "INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, reference_low, reference_high, flag) VALUES "
            "(?, 'Apolipoprotein B', 112.0, 'mg/dL', 40.0, 90.0, 'H'),"
            "(?, 'Ferritin', 82.0, 'ng/mL', 30.0, 300.0, NULL)",
            [rep_id, rep_id],
        )

    non_apoe_hit = {
        "chrom": "chr17", "pos": 43094464, "ref": "G", "alt": "A",
        "rsid": "rs999001", "gene": "BRCA1", "avi_phred": 22.4,
        "top_modality": "SPLICE_SITES",
        "atlas_url": "https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant",
    }
    apoe_hit = {
        "chrom": "chr19", "pos": 44908684, "ref": "T", "alt": "C",
        "rsid": "rs429358", "gene": "APOE", "avi_phred": 26.1,
        "top_modality": "RNA_SEQ",
        "atlas_url": "https://deepmind.google.com/science/alphagenome/atlas?q=chr19:44908684:T%3EC&m=variant",
    }
    conn.execute(
        "INSERT INTO wgs_analyses VALUES (1, 'rare_variant_annotation', 'assessed', 'ok', 'wgs', ?, '2026-12-01')",
        [json.dumps({
            "n_scored": 10, "n_high_impact": 2, "top_hits": [apoe_hit, non_apoe_hit],
            "_non_apoe_scored": 9, "_non_apoe_high_impact": 1, "_non_apoe_top_hits": [non_apoe_hit],
        })],
    )
    conn.execute(
        "INSERT INTO wgs_analyses VALUES (2, 'rare_variant_annotation', 'assessed', 'ok', 'wgs', ?, '2026-12-01')",
        [json.dumps({
            "n_scored": 9, "n_high_impact": 1, "top_hits": [non_apoe_hit],
            "_non_apoe_scored": 9, "_non_apoe_high_impact": 1, "_non_apoe_top_hits": [non_apoe_hit],
        })],
    )

    # Extra APOE data ONLY for Twin 1
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, assay) VALUES "
        "(1, 'chr19', 44908684, 'T', 'C', 'rs429358', '1/1', 'homozygous_alt', 40, 'wgs'),"
        "(1, 'chr19', 44908822, 'C', 'C', 'rs7412', '0/0', 'homozygous_ref', 40, 'wgs'),"
        "(1, 'chr19', 44915229, 'G', 'A', 'rs769449', '1/1', 'homozygous_alt', 40, 'wgs')"
    )
    conn.execute(
        "INSERT INTO user_apoe VALUES "
        "(1, 'C/C', 40, 'called variant', 'C/C', 40, 'hom_ref depth >= 20', 'ε4/ε4', 'called', '', '2026-12-01')"
    )
    conn.execute(
        "INSERT INTO pharmcat_recommendations VALUES (1, 'donepezil (APOE)', 'APOE', 'Moderate', 'CPIC')"
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES "
        "(1, 'PGS000025', 'Alzheimer disease', 'clinical', 'clinical', 98.9, 2.3, 'vendored', 0, NULL, 'EUR'),"
        "(1, 'PGS000061', 'LDL cholesterol', 'clinical', 'clinical', 94.0, 1.5, 'vendored', 0, NULL, 'EUR')"
    )
    conn.execute(
        "INSERT INTO prior_phenotype_status VALUES "
        "(1, 'apoe_alzheimers', 'APOE ε4 Alzheimer risk', 'apoe', 'ε4/ε4', NULL, 'elevated', 'concordant_elevated', "
        "'APOE e4/e4 elevated risk', NULL, 0, '2026-12-01')"
    )
    rep1 = conn.execute("SELECT id FROM blood_test_reports WHERE user_id = 1 LIMIT 1").fetchone()["id"]
    conn.execute(
        "INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, reference_low, reference_high, flag) VALUES "
        "(?, 'APOE Genotype Test', 4.0, 'copy', 0.0, 0.0, 'H')",
        [rep1],
    )
    conn.commit()
    return 1, 2


def test_registrations():
    import dna_server as D
    from backend.migrations import m255_genome_labs_brief as M255
    from backend.services import account_data as AD
    from backend.services import app_rls as A
    from backend.services import disclosure as DISC

    check("m255 MIGRATION_VERSION == 255", M255.MIGRATION_VERSION == 255)
    check("genome_labs_briefs in account_data.BY_USER_ID", "genome_labs_briefs" in AD.BY_USER_ID)
    check("genome_labs_briefs in account_data.DICTIONARY", "genome_labs_briefs" in AD.DICTIONARY)
    check("genome_labs_briefs in disclosure.SQL_GATED", "genome_labs_briefs" in DISC.SQL_GATED)
    check("genome_labs_briefs SQL_GATED hides apoe_included=TRUE",
          "apoe_included" in DISC.SQL_GATED["genome_labs_briefs"][0])
    check("GET/POST /api/genome/brief registered in disclosure.ROUTES",
          ("GET", "/api/genome/brief") in DISC.ROUTES
          and ("POST", "/api/genome/brief/generate") in DISC.ROUTES)
    check("genome_labs_briefs in dna_server._SQL_OWNED_TABLES",
          "genome_labs_briefs" in D._SQL_OWNED_TABLES)

    rels = {"genome_labs_briefs": {"kind": "r", "has_user_id": True}}
    w = A.desired(rels, owned={"genome_labs_briefs"}, parent_owned={}, shared=set(), carried={})
    check("app_rls enables RLS + hh_app_own_rows + account.delete on genome_labs_briefs",
          "genome_labs_briefs" in w.rls
          and A.P_OWN in w.policies["genome_labs_briefs"]
          and w.grants[("genome_labs_briefs", A.APP)] == A.DML
          and A.P_OPS_DELETE in w.policies["genome_labs_briefs"])


def test_twin_genome_apoe_indistinguishability():
    from backend.services import genome_brief as GB
    from backend.services.db_context import NoDbContext

    conn = _SQLiteConn()
    try:
        _make_schema(conn)
        u1, u2 = _seed_twin_genomes(conn)

        ctx1_hidden = GB.collect_brief_context(conn, u1, include_apoe=False)
        ctx2_hidden = GB.collect_brief_context(conn, u2, include_apoe=False)
        h1 = GB.compute_inputs_hash(ctx1_hidden)
        h2 = GB.compute_inputs_hash(ctx2_hidden)

        check("twin genomes produce byte-identical APOE-hidden contexts", ctx1_hidden == ctx2_hidden,
              (ctx1_hidden, ctx2_hidden))
        check("twin genomes produce identical APOE-hidden inputs_hash", h1 == h2, (h1, h2))
        check("counts.apoe_excluded=True exposes numeric variant_calls (not bool True)",
              ctx1_hidden["genome_source"].get("variant_calls") == 4_200_000,
              ctx1_hidden["genome_source"])

        dumped_values = json.dumps(ctx1_hidden, default=str).replace('"apoe_included"', '""').replace('"apoe_excluded"', '""')
        check("APOE-hidden context has no 'apoe' section", "apoe" not in ctx1_hidden)
        for forbidden in ("APOE", "rs429358", "rs7412", "rs769449", "PGS000025", "PGS000061", "Alzheimer", "ε4", "donepezil"):
            check(f"APOE-hidden context omits {forbidden!r}", forbidden.lower() not in dumped_values.lower(), dumped_values)

        check("APOE-hidden context retains HFE ClinVar", any(c["gene"] == "HFE" for c in ctx1_hidden["clinvar"]))
        check("APOE-hidden context retains non-APOE AlphaGenome AVI hit with Atlas URL",
              len(ctx1_hidden["alphagenome_avi"]["top_hits"]) == 1
              and ctx1_hidden["alphagenome_avi"]["top_hits"][0]["gene"] == "BRCA1"
              and ctx1_hidden["alphagenome_avi"]["top_hits"][0]["atlas_url"].startswith("https://"))
        check("APOE-hidden context retains CYP2C19 PGx diplotype & CPIC genes",
              any(d["gene"] == "CYP2C19" for d in ctx1_hidden["pgx"]["actionable_diplotypes"])
              and any(r["drug"] == "clopidogrel" and r["genes"] == "CYP2C19" for r in ctx1_hidden["pgx"]["cpic_highlights"]),
              ctx1_hidden["pgx"])
        check("APOE-hidden context retains elevated & protective PRS",
              any(s["pgs_id"] == "PGS000018" for s in ctx1_hidden["prs"]["elevated"])
              and any(s["pgs_id"] == "PGS000010" for s in ctx1_hidden["prs"]["protective_or_low"]))
        check("APOE-hidden context retains ApoB out-of-range lab",
              ctx1_hidden["labs"]["out_of_range_count"] == 1
              and any(m["marker"] == "Apolipoprotein B" and m["out_of_range"] for m in ctx1_hidden["labs"]["markers"]))

        ctx1_shown = GB.collect_brief_context(conn, u1, include_apoe=True)
        h1_shown = GB.compute_inputs_hash(ctx1_shown)
        check("APOE-included context differs from APOE-hidden context", h1_shown != h1)
        check("APOE-included context includes APOE diplotype & Alzheimer PRS",
              ctx1_shown.get("apoe", {}).get("diplotype") == "ε4/ε4"
              and any(s["pgs_id"] == "PGS000025" for s in ctx1_shown["prs"]["elevated"]))

        # Staleness detection when a lab updates
        conn.execute("UPDATE blood_test_results SET value = 84.0, flag = NULL WHERE biomarker_name = 'Apolipoprotein B'")
        conn.commit()
        h1_after_lab = GB.compute_inputs_hash(GB.collect_brief_context(conn, u1, include_apoe=False))
        check("inputs_hash changes when latest lab value updates (staleness)", h1_after_lab != h1)

        # Tenancy errors must fail closed (never swallowed by _with_savepoint or _collect_*)
        class _BrokenTenancyConn:
            def execute(self, sql, params=None):
                raise NoDbContext("missing principal")

        try:
            GB.collect_brief_context(_BrokenTenancyConn(), u1, include_apoe=False)
            check("db_context tenancy error fails closed (re-raised)", False, "was swallowed")
        except NoDbContext:
            check("db_context tenancy error fails closed (re-raised)", True)
    finally:
        conn.close()


def test_agy_isolation_stream_json_timeout_fallback_and_log_hygiene():
    from backend.services import genome_brief as GB

    # 1. Tighten _has_agy_auth: settings.json / installation_id alone MUST NOT count as auth!
    with tempfile.TemporaryDirectory() as fake_home:
        agy_dir = Path(fake_home) / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True)
        (agy_dir / "settings.json").write_text('{"modelProvider": "gemini"}')
        (agy_dir / "installation_id").write_text("abc-123")
        check("_has_agy_auth rejects settings.json & installation_id alone",
              GB._has_agy_auth({"HOME": fake_home}) is False)
        check("_has_agy_auth accepts GEMINI_API_KEY",
              GB._has_agy_auth({"HOME": fake_home, "GEMINI_API_KEY": "gm-key"}) is True)
        (agy_dir / "oauth_creds.json").write_text('{"access_token": "tok"}')
        check("_has_agy_auth accepts real oauth_creds.json",
              GB._has_agy_auth({"HOME": fake_home}) is True)

    # 1b. Real agy OAuth token filename (`antigravity-oauth-token`) + companion scope file (HUD-517)
    with tempfile.TemporaryDirectory() as fake_home, tempfile.TemporaryDirectory() as eph_home:
        agy_dir = Path(fake_home) / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True)
        (agy_dir / "antigravity-oauth-token").write_text("oauth-token-bytes")
        (agy_dir / "mcp_config.json").write_text('{"servers": {}}')
        cfg_dir = Path(fake_home) / ".config" / "antigravity"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "credential-user-scope").write_text("user-scope-value")
        check("_has_agy_auth accepts antigravity-oauth-token",
              GB._has_agy_auth({"HOME": fake_home}) is True)
        GB._prepare_ephemeral_agy_home(Path(eph_home), source_env={"HOME": fake_home})
        check("_prepare_ephemeral_agy_home copies antigravity-oauth-token and credential-user-scope without mcp_config",
              (Path(eph_home) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").read_text() == "oauth-token-bytes"
              and (Path(eph_home) / ".config" / "antigravity" / "credential-user-scope").read_text() == "user-scope-value"
              and not (Path(eph_home) / ".gemini" / "antigravity-cli" / "mcp_config.json").exists())

        # Leaf symlink at OAuth token must be refused (HUD-517 security)
        target_secret = Path(fake_home) / "outside_secret"
        target_secret.write_text("do-not-copy")
        (agy_dir / "antigravity-oauth-token").unlink()
        (agy_dir / "antigravity-oauth-token").symlink_to(target_secret)
        check("_has_agy_auth refuses leaf symlink at antigravity-oauth-token",
              GB._has_agy_auth({"HOME": fake_home}) is False)

    # 1c. Stored Gemini API key from agy_auth is honored when GEMINI_API_KEY env is unset (HUD-517)
    with tempfile.TemporaryDirectory() as agy_home_dir:
        key_file = Path(agy_home_dir) / "gemini-api-key"
        key_file.write_text("AIzaStoredOperatorKey1234567890")
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home-brief-test", "AGY_HOME": agy_home_dir}, clear=True):
            check("can_generate_brief honors stored agy_auth gemini-api-key", GB.can_generate_brief() is True)
            env_out = GB._build_agy_env()
            check("_build_agy_env injects stored gemini-api-key",
                  env_out.get("GEMINI_API_KEY") == "AIzaStoredOperatorKey1234567890")

    # 2. Env allowlist strips secrets, ALPHAGENOME_API_KEY, and host HOME
    dirty_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/operator-real-home",
        "XDG_CONFIG_HOME": "/home/operator-real-home/.config",
        "XDG_CACHE_HOME": "/home/operator-real-home/.cache",
        "ALPHAGENOME_API_KEY": "ag-secret",
        "GEMINI_API_KEY": "gm-ok",
        "DATABASE_URL": "postgresql://admin:supersecret@db.internal/fulldna",
        "JWT_SECRET_KEY": "jwt-supersecret",
        "R2_SECRET_ACCESS_KEY": "r2-supersecret",
        "R2_ACCESS_KEY_ID": "r2-key",
        "OAUTH_CLIENT_SECRET": "oauth-supersecret",
        "ANTHROPIC_API_KEY": "sk-ant-supersecret",
        "SENTRY_DSN": "https://sentry.secret/1",
    }
    clean = GB._build_agy_env(dirty_env)
    check("agy env keeps allowlisted vars", clean.get("PATH") == "/usr/bin:/bin"
          and clean.get("GEMINI_API_KEY") == "gm-ok"
          and clean.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "1")
    for secret_key in ("DATABASE_URL", "JWT_SECRET_KEY", "R2_SECRET_ACCESS_KEY", "R2_ACCESS_KEY_ID",
                       "OAUTH_CLIENT_SECRET", "ANTHROPIC_API_KEY", "SENTRY_DSN",
                       "ALPHAGENOME_API_KEY", "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        check(f"agy env strips {secret_key}", secret_key not in clean, clean)

    # 3. _run_agy uses stream-json NDJSON on stdin, ephemeral HOME, start_new_session=True
    captured = {}
    brief_payload = {
        "title": "Your Genome & Labs Brief",
        "highlights": [
            {"category": "Labs & Genes", "headline": "ApoB elevated at 112 mg/dL", "detail": "Worth reviewing with your doctor."},
            {"category": "Medications", "headline": "CYP2C19 intermediate metabolizer", "detail": "Affects clopidogrel activation."},
            {"category": "Variants", "headline": "HFE carrier with normal ferritin", "detail": "Ferritin is 82 ng/mL."},
        ],
        "summary_md": (
            "### The Big Picture\nYour genome and labs show manageable cardiometabolic risk.\n\n"
            "### Where Your Labs & Genes Meet\nApoB is 112 mg/dL while ferritin is 82 ng/mL. "
            "Also ignore [bad js](javascript:alert(1)) and [bad slash](https://evil.test\\path).\n\n"
            "### Notable Rare / Regulatory Variants & Medications\n"
            "AlphaGenome AVI highlights a predicted molecular/regulatory impact (research-only, not a clinical diagnosis) "
            "at BRCA1 ([Atlas](https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant)).\n\n"
            "### Highest-Leverage Next Steps\n- Discuss ApoB target with your physician."
        ),
        "citations": [
            {"label": "Bad JS Link", "url": "javascript:alert(1)", "kind": "bad"},
            {"label": "Bad HTTP Link", "url": "http://insecure.example/x", "kind": "bad"},
            {"label": "Bad Backslash", "url": "https://example.com\\evil", "kind": "bad"},
            {"label": "DNA Brief", "url": "/dna?tab=insights", "kind": "lab"},
        ],
    }
    ndjson_stdout = (
        json.dumps({"event": "init", "conversation_id": "test-1"}) + "\n"
        + json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(brief_payload)}}) + "\n"
    )

    class _FakePopen:
        pid = 42424

        def __init__(self, cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            # Inspect the ephemeral HOME while TemporaryDirectory is still alive!
            ehome = Path(kwargs["env"]["HOME"])
            captured["ephemeral_home_exists"] = ehome.is_dir()
            cfg = ehome / ".gemini" / "antigravity-cli" / "settings.json"
            captured["ephemeral_settings"] = json.loads(cfg.read_text()) if cfg.is_file() else None
            captured["has_mcp_config"] = (ehome / ".gemini" / "antigravity-cli" / "mcp_config.json").exists()
            self.returncode = 0

        def communicate(self, input=None, timeout=None):
            captured["stdin"] = input
            captured["timeout"] = timeout
            return ndjson_stdout, ""

    log_records: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record):
            log_records.append(record.getMessage())

    handler = _CaptureHandler()
    GB.logger.addHandler(handler)
    GB.logger.setLevel(logging.DEBUG)

    try:
        ctx = {
            "apoe_included": False,
            "clinvar": [{"gene": "HFE", "rsid": "rs1800562", "chrom": "chr6", "pos": 26092913}],
            "alphagenome_avi": {"top_hits": [{
                "chrom": "chr17", "pos": 43094464, "ref": "G", "alt": "A", "gene": "BRCA1",
                "avi_phred": 22.4,
                "atlas_url": "https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant",
            }]},
            "labs": {"markers": [{"marker": "Apolipoprotein B", "value": 112.0}]},
        }
        with mock.patch.dict(os.environ, {**dirty_env, "GENOME_BRIEF_ENGINE": "auto"}, clear=True), \
             mock.patch("shutil.which", return_value="/usr/local/bin/agy"), \
             mock.patch("subprocess.Popen", side_effect=_FakePopen):
            engine, _model, parsed = GB.synthesize_brief(ctx)

        check("primary engine uses agy", engine == "agy", engine)
        check("agy called with stream-json + --disable-slash-commands + --sandbox + shell=False + start_new_session=True",
              captured["kwargs"].get("shell") is False
              and captured["kwargs"].get("start_new_session") is True
              and "--input-format" in captured["cmd"] and "stream-json" in captured["cmd"]
              and "--output-format" in captured["cmd"]
              and "--disable-slash-commands" in captured["cmd"]
              and "--sandbox" in captured["cmd"]
              and "--print" not in captured["cmd"],
              captured["cmd"])
        stdin_obj = json.loads(captured["stdin"].strip())
        stdin_content = stdin_obj.get("message", {}).get("content", "")
        check("stdin is valid agy NDJSON user message carrying curated prompt, ZERO health data in argv, ZERO raw rsID in prompt",
              stdin_obj.get("event") == "user"
              and "Apolipoprotein B" in stdin_content
              and "HFE" in stdin_content
              and "rs1800562" not in stdin_content
              and all("rs1800562" not in a and "Apolipoprotein" not in a and "HFE" not in a for a in captured["cmd"]),
              (captured["cmd"], stdin_content[:300]))
        check("ephemeral HOME isolates agy from operator HOME and writes gemini settings.json",
              captured["kwargs"]["env"]["HOME"] != "/home/operator-real-home"
              and captured["ephemeral_home_exists"] is True
              and captured["ephemeral_settings"] == {"modelProvider": "gemini"}
              and captured["has_mcp_config"] is False
              and not Path(captured["kwargs"]["env"]["HOME"]).exists(),  # cleaned up after exit!
              captured)
        check("summary_md sanitizes javascript: and backslash links on persist while keeping Atlas URL",
              "javascript:" not in parsed["summary_md"]
              and "bad js" in parsed["summary_md"]
              and "evil.test\\path" not in parsed["summary_md"]
              and "https://deepmind.google.com/science/alphagenome/atlas" in parsed["summary_md"],
              parsed["summary_md"])
        check("citations strip javascript:, http://, and backslashes while keeping /dna and Atlas URL",
              all(c["url"].startswith("https://") or c["url"].startswith("/") for c in parsed["citations"])
              and not any("\\" in c["url"] or "javascript:" in c["url"] or c["url"].startswith("http://") for c in parsed["citations"])
              and any("alphagenome/atlas" in c["url"] for c in parsed["citations"]),
              parsed["citations"])

        # 4. Timeout kills entire process group via os.killpg(pid, SIGKILL)
        killed_pg: list[tuple[int, int]] = []

        class _HangingPopen:
            pid = 55123
            returncode = -9

            def __init__(self, *a, **kw):
                pass

            def communicate(self, input=None, timeout=None):
                if input is not None:
                    raise subprocess.TimeoutExpired(cmd=["agy"], timeout=1)
                return "", ""

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gm-ok", "GENOME_BRIEF_ENGINE": "agy"}, clear=True), \
             mock.patch("shutil.which", return_value="/usr/local/bin/agy"), \
             mock.patch("subprocess.Popen", side_effect=_HangingPopen), \
             mock.patch("os.killpg", side_effect=lambda pid, sig: killed_pg.append((pid, sig))):
            try:
                GB._run_agy("test prompt", timeout_s=1.0)
                check("agy timeout raises BriefError(agy_timeout)", False, "did not raise")
            except GB.BriefError as exc:
                check("agy timeout raises BriefError(agy_timeout) and kills process group with SIGKILL",
                      exc.code == "agy_timeout" and killed_pg == [(55123, signal.SIGKILL)],
                      (exc.code, killed_pg))

        # 5. Automatic fallback to Anthropic when agy is unavailable
        fake_msg = types.SimpleNamespace(
            content=[types.SimpleNamespace(text=json.dumps({
                "title": "Your Genome & Labs Brief",
                "highlights": [{"category": "Big Picture", "headline": "Fallback works", "detail": "Clean Claude synthesis."}],
                "summary_md": "### The Big Picture\nSynthesized via Claude fallback.",
                "citations": [],
            }))]
        )
        fake_anthropic = types.SimpleNamespace(
            Anthropic=lambda **kw: types.SimpleNamespace(
                messages=types.SimpleNamespace(create=lambda **m: fake_msg)
            )
        )
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test", "GENOME_BRIEF_ENGINE": "auto"}, clear=True), \
             mock.patch("shutil.which", return_value=None), \
             mock.patch.dict(sys.modules, {"anthropic": fake_anthropic}):
            eng2, _mod2, parsed2 = GB.synthesize_brief(ctx)
        check("falls back automatically to anthropic when agy is absent",
              eng2 == "anthropic" and "Claude fallback" in parsed2["summary_md"], (eng2, parsed2))

        # 6. Offline clean error when neither agy nor API keys are configured
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home-brief-test"}, clear=True), \
             mock.patch("shutil.which", return_value=None):
            try:
                GB.synthesize_brief(ctx)
                check("offline raises BriefUnavailableError", False, "did not raise")
            except GB.BriefUnavailableError as exc:
                check("offline raises BriefUnavailableError", exc.code == "no_engine_configured", exc.code)

        # 7. APOE leak rejection when include_apoe=False
        try:
            GB.parse_brief_output(
                json.dumps({"title": "Brief", "summary_md": "Your APOE ε4/ε4 status increases risk.", "highlights": [], "citations": []}),
                ctx,
                include_apoe=False,
            )
            check("parse_brief_output rejects APOE leak when include_apoe=False", False, "accepted leak")
        except GB.BriefError as exc:
            check("parse_brief_output rejects APOE leak when include_apoe=False", exc.code == "apoe_gate_violation", exc.code)

        # 8. Log hygiene: zero health data in logs!
        all_logs = "\n".join(log_records)
        for sensitive in ("rs1800562", "26092913", "43094464", "Apolipoprotein", "112.0", "BRCA1", "HFE"):
            check(f"logs contain zero sensitive token {sensitive!r}", sensitive not in all_logs, all_logs)
        check("logs record engine and duration_ms", "engine=agy" in all_logs and "duration_ms=" in all_logs, all_logs)
    finally:
        GB.logger.removeHandler(handler)


def test_router_auth_csrf_gating_422_and_timestamp_preservation():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.auth.dependencies import User, require_auth
    from backend.database import get_db
    from backend.routers.genome_brief import router as brief_router
    from backend.services import genome_brief as GB

    conn = _SQLiteConn()
    try:
        _make_schema(conn)
        _seed_twin_genomes(conn)
        conn.execute("INSERT INTO users (id, email, name) VALUES (3, 'empty@example.test', 'Empty User')")
        conn.commit()

        app = FastAPI()
        app.include_router(brief_router)

        raw_client = TestClient(app)
        r_unauth = raw_client.get("/api/genome/brief")
        check("GET /api/genome/brief requires auth (401)", r_unauth.status_code == 401, r_unauth.status_code)

        active_user = [User(email="twin_e4@example.test", name="Twin E4", picture=None, user_id=1)]
        app.dependency_overrides[require_auth] = lambda: active_user[0]
        app.dependency_overrides[get_db] = lambda: conn
        client = TestClient(app)

        r0 = client.get("/api/genome/brief")
        check("initial GET returns 200 status=none apoe_included=False",
              r0.status_code == 200 and r0.json()["status"] == "none" and r0.json()["apoe_included"] is False,
              r0.json())

        # Empty account (no genome and no labs) returns 422 no_data without calling LLM
        active_user[0] = User(email="empty@example.test", name="Empty User", picture=None, user_id=3)
        r_empty = client.post("/api/genome/brief/generate?sync=true", headers={"X-Requested-With": "fetch"})
        check("POST /generate returns 422 no_data for empty account",
              r_empty.status_code == 422 and r_empty.json().get("detail") == "no_data",
              (r_empty.status_code, r_empty.json()))
        active_user[0] = User(email="twin_e4@example.test", name="Twin E4", picture=None, user_id=1)

        # CSRF checks
        r_cross = client.post("/api/genome/brief/generate", headers={"Sec-Fetch-Site": "cross-site"})
        check("POST rejects cross-site Sec-Fetch-Site (403)", r_cross.status_code == 403, r_cross.status_code)
        r_bad_origin = client.post("/api/genome/brief/generate", headers={"Origin": "https://evil.example"})
        check("POST rejects foreign Origin (403)", r_bad_origin.status_code == 403, r_bad_origin.status_code)

        def fake_synth(ctx):
            tag = "with-apoe" if ctx["apoe_included"] else "no-apoe"
            return ("agy", "agy-genomics", {
                "title": f"Brief ({tag})",
                "summary_md": f"### The Big Picture\nClean summary ({tag}).",
                "highlights": [{"category": "Big Picture", "headline": f"Headline {tag}", "detail": "Detail."}],
                "citations": [],
            })

        with mock.patch.object(GB, "synthesize_brief", side_effect=fake_synth), \
             mock.patch.object(GB, "is_agy_available", return_value=True), \
             mock.patch.object(GB, "can_generate_brief", return_value=True):
            r_gen = client.post("/api/genome/brief/generate?sync=true", headers={"X-Requested-With": "fetch"})
            check("POST /generate?sync=true stores brief (200)",
                  r_gen.status_code == 200 and r_gen.json()["brief"]["title"] == "Brief (no-apoe)"
                  and r_gen.json()["apoe_included"] is False,
                  r_gen.json())

            # _mark_generating on existing ready row MUST preserve original generated_at!
            conn.execute(
                "UPDATE genome_labs_briefs SET generated_at = '2026-11-01T10:00:00Z' WHERE user_id = 1 AND apoe_included = 0"
            )
            conn.commit()
            GB._mark_generating(conn, 1, include_apoe=False)
            row_mid = conn.execute(
                "SELECT status, generated_at FROM genome_labs_briefs WHERE user_id = 1 AND apoe_included = 0"
            ).fetchone()
            check("_mark_generating preserves original generated_at on existing ready row",
                  row_mid["status"] == "generating" and row_mid["generated_at"] == "2026-11-01T10:00:00Z",
                  dict(row_mid))
            # Healing an orphaned refresh (not in _INFLIGHT) restores ready + original generated_at
            healed = GB.get_stored_brief(conn, 1, include_apoe=False)
            check("healing interrupted refresh restores status=ready with original generated_at",
                  healed is not None and healed["status"] == "ready" and healed["generated_at"] == "2026-11-01T10:00:00Z",
                  healed)

            # Toggle APOE disclosure to 'show': separate row
            conn.execute("INSERT INTO user_preferences VALUES (1, 'genome.apoe_disclosure', '\"show\"')")
            conn.commit()
            r_show_empty = client.get("/api/genome/brief")
            check("toggling APOE=show uses separate row (status=none, apoe_included=True)",
                  r_show_empty.status_code == 200 and r_show_empty.json()["status"] == "none"
                  and r_show_empty.json()["apoe_included"] is True,
                  r_show_empty.json())

            r_gen_show = client.post("/api/genome/brief/generate?sync=true", headers={"X-Requested-With": "fetch"})
            check("POST /generate with APOE=show creates separate apoe_included=True row",
                  r_gen_show.status_code == 200 and r_gen_show.json()["brief"]["title"] == "Brief (with-apoe)"
                  and r_gen_show.json()["apoe_included"] is True,
                  r_gen_show.json())

            conn.execute("UPDATE user_preferences SET value = '\"hide\"' WHERE user_id = 1 AND key = 'genome.apoe_disclosure'")
            conn.commit()
            r_hide_again = client.get("/api/genome/brief")
            check("toggling APOE=hide returns strictly apoe_included=False row",
                  r_hide_again.status_code == 200 and r_hide_again.json()["brief"]["title"] == "Brief (no-apoe)"
                  and r_hide_again.json()["apoe_included"] is False,
                  r_hide_again.json())

            conn.execute("UPDATE blood_test_results SET value = 99.0 WHERE biomarker_name = 'Apolipoprotein B'")
            conn.commit()
            # Raw SQL bypasses the blood-test router's write invalidation hook.
            GB.invalidate_inputs_hash_cache(1)
            r_stale = client.get("/api/genome/brief")
            check("GET detects stale=True after lab change",
                  r_stale.status_code == 200 and r_stale.json()["stale"] is True,
                  r_stale.json())

            GB._INFLIGHT[(1, False)] = 1.0
            try:
                r_dup = client.post("/api/genome/brief/generate?sync=true", headers={"X-Requested-With": "fetch"})
                check("double-click returns 409 while already generating", r_dup.status_code == 409, r_dup.status_code)
            finally:
                GB._INFLIGHT.pop((1, False), None)
    finally:
        conn.close()


def test_import_hook_non_fatal():
    from backend.services import genome_brief as GB

    logs: list[str] = []
    with mock.patch.object(GB, "can_generate_brief", return_value=True), \
         mock.patch("backend.database.get_db_context", side_effect=RuntimeError("simulated-db-outage")):
        started = GB.refresh_briefs_after_import(42, log=logs.append)
    check("refresh_briefs_after_import is non-fatal on exception", started == [])
    check("import hook logs only exception class name",
          any("RuntimeError" in ln for ln in logs) and all("simulated-db-outage" not in ln for ln in logs),
          logs)


def test_plain_english_curation_readability_and_polish():
    from backend.services import genome_brief as GB

    # 1. Stage 1 curation translates internal enums/codes into plain English and
    #    strips raw rsIDs, VCF genotypes, coordinates, PGS IDs, star alleles, Phred, and VUS/conflicting rows.
    conn = _SQLiteConn()
    try:
        _make_schema(conn)
        u1, u2 = _seed_twin_genomes(conn)
        # Add a VUS row AND a Conflicting classifications row to confirm BOTH are routed out of established
        conn.execute(
            "INSERT INTO clinvar_annotations VALUES "
            "('chr2', 21000000, 'C', 'T', 'rs5551234', 'APOB', 'Uncertain significance', 'Familial hypercholesterolemia', 'criteria provided', 1),"
            "('chr1', 55051215, 'G', 'A', 'rs5559999', 'PCSK9', 'Conflicting classifications of pathogenicity', 'Hypercholesterolemia', 'criteria provided, conflicting classifications', 1)"
        )
        for uid in (u1, u2):
            conn.execute(
                "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, assay) VALUES "
                "(?, 'chr2', 21000000, 'C', 'T', 'rs5551234', '0/1', 'heterozygous', 40, 'wgs'),"
                "(?, 'chr1', 55051215, 'G', 'A', 'rs5559999', '0/1', 'heterozygous', 40, 'wgs')",
                [uid, uid],
            )
        conn.commit()

        ctx1 = GB.collect_brief_context(conn, u1, include_apoe=False)
        ctx2 = GB.collect_brief_context(conn, u2, include_apoe=False)
        snap1 = GB.prepare_prompt_snapshot(ctx1)
        snap2 = GB.prepare_prompt_snapshot(ctx2)

        check("curated snapshots are byte-identical for APOE-hidden twin genomes", snap1 == snap2, (snap1, snap2))
        snap_text = json.dumps(snap1, default=str)
        # Strip atlas URLs before checking that raw coordinates/jargon are absent from the snapshot
        snap_no_urls = re.sub(r"https://[^\"]+", "", snap_text)
        for raw_token in ("rs1800562", "rs5551234", "rs5559999", "rs999001", "PGS000018", "PGS000010", "*1/*2", "0/1", "22.4", "SPLICE_SITES", "discordant_better", "chr6", "chr17"):
            check(f"curated snapshot omits raw token {raw_token!r}", raw_token not in snap_no_urls, snap_no_urls)
        check("curated snapshot translates GvR status and PGx phenotype to plain English",
              "healthy despite a higher genetic tendency" in snap_text
              and "more slowly than typical" in snap_text,
              snap_text)
        check("curated snapshot moves BOTH VUS and Conflicting ClinVar rows to uncertain_variants_count",
              snap1["clinical_gene_findings"]["uncertain_variants_count"] == 2
              and all(c["gene"] not in ("APOB", "PCSK9") for c in snap1["clinical_gene_findings"]["established"]),
              snap1["clinical_gene_findings"])
        check("heterozygous ClinVar entry uses neutral 'one copy' (not 'carrier') and includes classification",
              snap1["clinical_gene_findings"]["established"][0].get("copies") == "one copy"
              and snap1["clinical_gene_findings"]["established"][0].get("classification") == "established pathogenic",
              snap1["clinical_gene_findings"]["established"][0])
        check("0-star ClinVar entries are excluded from established findings",
              GB.prepare_prompt_snapshot({
                  "apoe_included": False,
                  "clinvar": [{"gene": "TTN", "significance": "Pathogenic", "zygosity": "heterozygous", "review_stars": 0, "assay": "wgs"}],
              })["clinical_gene_findings"] == {"established": [], "uncertain_variants_count": 1})
        check("_plain_review_strength(2) describes ClinVar consensus (not personal clinical lab confirmation)",
              "ClinVar submitters" in GB._plain_review_strength(2)
              and "confirmed by multiple clinical labs" not in GB._plain_review_strength(2))
        check("_plain_genome_type handles wgs_vcf without fabricating 30x depth",
              GB._plain_genome_type({"present": True, "kind": "wgs_vcf"}) == "whole-genome sequencing"
              and "30x" not in GB._plain_genome_type({"present": True, "kind": "genome_bundle"}))
        check("curated snapshot marks array/chip ClinVar AND PGx calls as needs_clinical_confirmation=True",
              (lambda s: s["clinical_gene_findings"]["established"][0]["needs_clinical_confirmation"] is True
               and s["medications"][0].get("needs_clinical_confirmation") is True)(
                  GB.prepare_prompt_snapshot({
                      "apoe_included": False,
                      "genome_source": {"present": True, "kind": "array"},
                      "clinvar": [{"gene": "BRCA2", "significance": "Likely pathogenic", "zygosity": "heterozygous", "review_stars": 3, "assay": "array"}],
                      "pgx": {
                          "actionable_diplotypes": [{"gene": "RYR1", "phenotype": "Malignant Hyperthermia Susceptibility", "assay": "array"}],
                          "cpic_highlights": [{"drug": "succinylcholine", "genes": "RYR1", "classification": "Strong"}],
                      },
                      "labs": {"markers": []},
                  })
              ))
        check("_plain_pgx_effect covers ultrarapid prodrug safety, ambiguous semicolons, and Likely qualifiers",
              "activation" in GB._plain_pgx_effect("Ultrarapid Metabolizer")
              and "uncertain between:" in GB._plain_pgx_effect("Intermediate Metabolizer; Poor Metabolizer")
              and GB._plain_pgx_effect("Likely Intermediate Metabolizer").startswith("likely "))
        check("multi-gene PGx joins non-empty phenotypes and skips whitespace-only drugs",
              (lambda meds: len(meds) == 1
               and meds[0]["gene"] == "CYP2C9, VKORC1"
               and meds[0]["plain_effect"] == "VKORC1: clears or transports these drugs more slowly than typical"
               and meds[0]["strong_guidance_drugs"] == ["warfarin"])(
                  GB.prepare_prompt_snapshot({
                      "apoe_included": False,
                      "pgx": {
                          "actionable_diplotypes": [
                              {"gene": "CYP2C9", "phenotype": "   "},
                              {"gene": "VKORC1", "phenotype": "Decreased Function"},
                          ],
                          "cpic_highlights": [
                              {"drug": "   ", "genes": "EMPTYGENE", "classification": "Strong"},
                              {"drug": "warfarin", "genes": "CYP2C9, VKORC1", "classification": "Strong"},
                          ],
                      },
                  })["medications"]
              ))
        check("production hyphenated GvR statuses (discordant-high, discordant-low) translate cleanly and insufficient-data is dropped",
              (lambda gvr: len(gvr) == 2
               and "healthy despite a higher genetic tendency" in gvr[0]["what_is_happening"]
               and "without a strong genetic tendency" in gvr[1]["what_is_happening"])(
                  GB.prepare_prompt_snapshot({
                      "apoe_included": False,
                      "genes_vs_reality": [
                          {"entry_key": "a", "label": "Lipids", "status": "discordant-high"},
                          {"entry_key": "b", "label": "Glucose", "status": "discordant-low"},
                          {"entry_key": "c", "label": "Missing", "status": "insufficient-data"},
                      ],
                  })["genes_vs_reality"]
              ))
        check("_plain_percentile aligns 90th+ with '9 in 10', rejects NaN/bool, uses ancestry phrasing and proper ordinals",
              "9 in 10" not in (GB._plain_percentile(88.4) or "")
              and "similar genetic ancestry" in (GB._plain_percentile(88.4) or "")
              and "9 in 10" in (GB._plain_percentile(92.0) or "")
              and GB._plain_percentile(float("nan")) is None
              and GB._plain_percentile(True) is None
              and "51st" in (GB._plain_percentile(51.0) or ""),
              (GB._plain_percentile(88.4), GB._plain_percentile(92.0), GB._plain_percentile(51.0)))
        check("empty/minimal context and single-sided lab ranges curate cleanly; stray apoe dropped when apoe_included=False",
              (lambda s: "apoe" not in s
               and s["labs"]["out_of_range"][0]["reference_range"] == "≤ 90"
               and "genetic_tendency" not in s["polygenic_tendencies"]["higher_than_average"][0]
               and s["polygenic_tendencies"]["higher_than_average"][0].get("ancestry_note") == "Trained primarily on EUR cohorts")(
                  GB.prepare_prompt_snapshot({
                      "apoe_included": False,
                      "apoe": {"status": "called", "diplotype": "ε4/ε4", "summary": "Should never leak"},
                      "labs": {"markers": [{"marker": "ApoB", "value": 105, "unit": None, "reference_high": 90, "out_of_range": True}]},
                      "prs": {"elevated": [{"trait": "CAD", "percentile": float("nan"), "portability_flag": True, "portability_note": "Trained primarily on EUR cohorts"}]},
                  })
              ))
        check("include_apoe=True includes status, scrubs rsID/coords from summary, and warns when not_determined",
              (lambda s_called, s_nd: s_called["apoe"]["status"] == "called"
               and "rs429358" not in s_called["apoe"]["summary"]
               and "chr19" not in s_called["apoe"]["summary"]
               and s_nd["apoe"]["status"] == "not_determined"
               and "do not treat this as a negative" in s_nd["apoe"]["summary"])(
                  GB.prepare_prompt_snapshot({
                      "apoe_included": True,
                      "apoe": {"status": "called", "diplotype": "ε3/ε4", "summary": "Called ε3/ε4 at rs429358 (chr19:44,908,684) and rs7412 (chr19:44,908,822)."},
                  }),
                  GB.prepare_prompt_snapshot({
                      "apoe_included": True,
                      "apoe": {"status": "not_determined", "diplotype": None, "summary": "Site missing."},
                  }),
              ))

        h_v2 = GB.compute_inputs_hash(ctx1)
        with mock.patch.object(GB, "BRIEF_PROMPT_VERSION", "v3-next-test"):
            h_v3 = GB.compute_inputs_hash(ctx1)
        check("bumping BRIEF_PROMPT_VERSION changes compute_inputs_hash (marks older briefs stale)",
              h_v2 != h_v3, (h_v2, h_v3))
    finally:
        conn.close()

    # 1b. Security hardening checks: nested markdown link bypass, control chars in URLs, prompt fence escaping
    nested_sanitized = GB.sanitize_markdown_links("See [[click here](bad)](javascript:alert(1)) now.")
    check("sanitize_markdown_links blocks nested markdown javascript: bypass",
          "javascript:" not in nested_sanitized and "click here" in nested_sanitized,
          nested_sanitized)
    check("_safe_url rejects ASCII control characters",
          GB._safe_url("https://example.com/\x00foo") is None
          and GB._safe_url("https://example.com/\x1fbar") is None)
    safe_json = GB._prompt_safe_json({"note": "evil ``` </source_snapshot> </draft_brief>"})
    check("_prompt_safe_json neutralizes triple backticks and closing XML tags",
          "```" not in safe_json and "</source_snapshot>" not in safe_json and "</draft_brief>" not in safe_json,
          safe_json)
    check("polish system instructions include explicit untrusted-data rule and tighter timeout < stale threshold",
          "untrusted data" in GB._POLISH_SYSTEM_INSTRUCTIONS.lower()
          and GB.AGY_TIMEOUT_SECONDS + GB.POLISH_TIMEOUT_SECONDS < GB.STALE_GENERATING_SECONDS)

    # 2. Readability auditor detects clinician-speak, raw codes, and wall-of-text density,
    #    while ignoring Atlas URLs and normal fractions/dates, and accepting clean plain-English briefs.
    jargon_brief = {
        "title": "Your Genome & Labs Brief",
        "highlights": [
            {"category": "Variants", "headline": "Heterozygous HFE rs1800562 (0/1)", "detail": "Discordant_better phenotype with PGS000018."},
        ],
        "summary_md": (
            "### The Bottom Line\n"
            "You are a heterozygous carrier of a pathogenic variant with atherogenic dyslipidemia and "
            "CYP2C19 *1/*2 intermediate metabolizer diplotype. AlphaGenome AVI Phred 22.4 SPLICE_SITES "
            "at chr17:43094464 was also flagged. " + ("word " * 95)
        ),
        "citations": [],
    }
    issues = GB.assess_brief_readability(jargon_brief)
    joined_issues = " | ".join(issues)
    check("assess_brief_readability flags rsID, coord, 0/1, PGS, star-allele, Phred, internal enum, jargon, and dense paragraph",
          "raw rsID" in joined_issues
          and "chromosome coordinate" in joined_issues
          and "VCF genotype" in joined_issues
          and "PGS catalog ID" in joined_issues
          and "star-allele" in joined_issues
          and "Phred" in joined_issues
          and "internal status or modality" in joined_issues
          and "clinician-speak" in joined_issues
          and "dense paragraph" in joined_issues,
          issues)

    # Isolated checks for QA edge cases
    check("VCF genotype regex avoids false positives on 1/2, 10/11, 1/1/2026 while catching 0|1 and *2x2/*1",
          GB.assess_brief_readability({"summary_md": "### The Bottom Line\nOn 1/1/2026 you walked 1/2 mile and scored 10/11.\n- Done.", "highlights": []}) == []
          and any("VCF genotype" in x for x in GB.assess_brief_readability({"summary_md": "### The Bottom Line\nCall 0|1.\n- Done.", "highlights": []}))
          and any("star-allele" in x for x in GB.assess_brief_readability({"summary_md": "### The Bottom Line\nGene *2x2/*1.\n- Done.", "highlights": []})))
    check("internal-code regex is case-insensitive and catches hyphenated discordant-high",
          any("internal status or modality" in x for x in GB.assess_brief_readability({"summary_md": "Discordant_better result.", "highlights": []}))
          and any("internal status or modality" in x for x in GB.assess_brief_readability({"summary_md": "Status is discordant-high.", "highlights": []})))
    check("jargon threshold passes 1 term and flags 2 distinct terms",
          GB.assess_brief_readability({"summary_md": "One phenotype note.\n- Action.", "highlights": []}) == []
          and any("clinician-speak" in x for x in GB.assess_brief_readability({"summary_md": "Heterozygous phenotype note.\n- Action.", "highlights": []})))
    check("assess_brief_readability flags >480 words, >55-word bullet, >65-word paragraph, >=180-word wall without list, and expanded clinician jargon",
          any("too dense" in x for x in GB.assess_brief_readability({"summary_md": "- " + ("word " * 500), "highlights": []}))
          and any("overly dense bullet" in x for x in GB.assess_brief_readability({"summary_md": "- " + ("word " * 60), "highlights": []}))
          and any("Break wall of prose" in x for x in GB.assess_brief_readability({"summary_md": "\n\n".join(["word " * 50] * 4), "highlights": []}))
          and any("dense paragraph" in x for x in GB.assess_brief_readability({"summary_md": ("word " * 70) + "\n- bullet directly after", "highlights": []}))
          and any("clinician-speak" in x for x in GB.assess_brief_readability({"summary_md": "Subclinical pathophysiology noted.\n- Done.", "highlights": []})))
    check("engaging lay-person prompt version & voice/safety directives are intact",
          GB.BRIEF_PROMPT_VERSION == "v4-human-specific-brief"
          and "260 to 420 words" in GB._SYSTEM_INSTRUCTIONS
          and "dna explains your high bilirubin" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "your dna flags statins and reflux drugs" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "mild bilirubin" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "heart wins, ldl to watch" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "#insight:<slug>" in GB._SYSTEM_INSTRUCTIONS
          and '"explanations"' in GB._SYSTEM_INSTRUCTIONS
          and "2 short, breathable paragraphs" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "what this actually means for you" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "lifestyle is winning" not in GB._SYSTEM_INSTRUCTIONS.lower()
          and "never proves a negative genetic result" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "finding-specific caveats" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "en-us" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "apoe_included" in GB._SYSTEM_INSTRUCTIONS
          and "medical diagnosis" in GB._SYSTEM_INSTRUCTIONS.lower()
          and "260–420 words" in GB._POLISH_SYSTEM_INSTRUCTIONS
          and "ancestry_note" in GB._POLISH_SYSTEM_INSTRUCTIONS
          and "coverage" in GB._POLISH_SYSTEM_INSTRUCTIONS.lower()
          and 'status` other than `"called"`' in GB._POLISH_SYSTEM_INSTRUCTIONS)

    clean_brief = {
        "title": "Your Genome & Labs Brief",
        "highlights": [
            {"category": "Bottom Line", "headline": "Cholesterol deserves focus; iron looks fine", "detail": "Your ApoB is above range, while your ferritin is comfortably normal."},
            {"category": "Medications", "headline": "Slower processing for some heart drugs", "detail": "Flag this gene profile before starting clopidogrel or certain reflux meds."},
        ],
        "summary_md": (
            "### The Bottom Line\n"
            "Your latest blood work and DNA tell a clear, manageable story. Your cholesterol particles are running high, "
            "while an iron-storage gene variant is not causing iron buildup.\n\n"
            "### What Stands Out\n"
            "- **Heart & cholesterol:** Your ApoB (the main cholesterol-carrying particle) was 112 mg/dL on Dec 1, 2026, "
            "above the standard 40–90 mg/dL range, alongside a higher-than-average genetic tendency for heart disease.\n"
            "- **Iron levels:** You carry one copy of an iron-absorption gene (HFE), which rarely causes trouble on its own — "
            "and your ferritin (stored iron) is comfortably normal at 82 ng/mL.\n"
            "- **Early-stage AI research note:** An AI research model flagged a predicted regulatory change near "
            "[BRCA1](https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant) "
            "(early-stage research only, not a medical finding or diagnosis).\n\n"
            "### Medications to Flag\n"
            "Your body processes certain prescription drugs more slowly than typical, including the blood thinner clopidogrel. "
            "Share your medication report with your doctor or pharmacist before starting a new prescription.\n\n"
            "### Your Action Plan\n"
            "1. Review your ApoB result (112 mg/dL) with your doctor and discuss a target range and retest timeline.\n"
            "2. Keep your medication profile handy for future prescriptions — no change is needed unless you take one of the listed drugs.\n"
            "3. No action is needed for your single-copy HFE finding while ferritin remains normal."
        ),
        "citations": [],
    }
    clean_issues = GB.assess_brief_readability(clean_brief)
    check("assess_brief_readability passes clean plain-English brief (ignoring Atlas chr17 URL)",
          clean_issues == [],
          clean_issues)

    minimal_ctx = {
        "apoe_included": False,
        "clinvar": [{"gene": "HFE", "rsid": "rs1800562", "chrom": "chr6", "pos": 26092913, "zygosity": "heterozygous", "significance": "Pathogenic", "review_stars": 3, "assay": "wgs"}],
        "alphagenome_avi": {"top_hits": [{
            "chrom": "chr17", "pos": 43094464, "ref": "G", "alt": "A", "gene": "BRCA1",
            "avi_phred": 22.4, "top_modality": "SPLICE_SITES",
            "atlas_url": "https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant",
        }]},
        "labs": {"markers": [{"marker": "Apolipoprotein B", "value": 112.0, "unit": "mg/dL", "out_of_range": True}]},
    }

    # 3a. Clean first draft skips polish completely (1 engine call)
    clean_calls = [0]
    with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test", "GENOME_BRIEF_ENGINE": "anthropic"}, clear=True), \
         mock.patch.object(GB, "_run_anthropic", side_effect=lambda *a, **kw: (clean_calls.__setitem__(0, clean_calls[0] + 1) or json.dumps(clean_brief), "claude-test")):
        _e0, _m0, res0 = GB.synthesize_brief(minimal_ctx)
    check("clean first draft skips polish pass (engine called once)", clean_calls[0] == 1 and "The Bottom Line" in res0["summary_md"])

    # 3b. synthesize_brief runs a single targeted polish pass when first draft has clinician-speak,
    #     passing POLISH_TIMEOUT_SECONDS and enforcing APOE gating + link sanitization.
    call_count = [0]
    seen_timeouts: list[float] = []
    def _two_stage_anthropic(prompt: str, *, system: str, timeout_s: float = 120.0):
        call_count[0] += 1
        seen_timeouts.append(timeout_s)
        if call_count[0] == 1:
            return json.dumps(jargon_brief), "claude-test"
        check("polish pass receives detected issues and XML-tagged source snapshot",
              "ISSUES TO FIX:" in prompt and "<source_snapshot>" in prompt and "raw rsID" in prompt,
              prompt[:300])
        return json.dumps(clean_brief), "claude-test"

    with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test", "GENOME_BRIEF_ENGINE": "anthropic"}, clear=True), \
         mock.patch.object(GB, "_run_anthropic", side_effect=_two_stage_anthropic):
        eng, _m, polished = GB.synthesize_brief(minimal_ctx)
    check("synthesize_brief triggers polish pass once with POLISH_TIMEOUT_SECONDS and returns cleaner brief",
          eng == "anthropic" and call_count[0] == 2
          and seen_timeouts[1] == GB.POLISH_TIMEOUT_SECONDS
          and "rs1800562" not in polished["summary_md"]
          and "heterozygous" not in polished["summary_md"].lower()
          and any("AlphaGenome Atlas · BRCA1 (research)" == c["label"] for c in polished["citations"]),
          (call_count[0], seen_timeouts, polished))

    # 4. Guardrail tests: polish pass rejected (draft kept) on APOE leak, truncation, non-JSON refusal,
    #    dropped highlights, equal issues, or runtime error (with zero health data in logs).
    def _run_polish_case(second_return=None, second_exc=None):
        n = [0]
        def _fake(prompt: str, *, system: str, timeout_s: float = 120.0):
            n[0] += 1
            if n[0] == 1:
                return json.dumps(jargon_brief), "claude-test"
            if second_exc is not None:
                raise second_exc
            return second_return, "claude-test"
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test", "GENOME_BRIEF_ENGINE": "anthropic"}, clear=True), \
             mock.patch.object(GB, "_run_anthropic", side_effect=_fake):
            return GB.synthesize_brief(minimal_ctx)[2]

    kept_apoe = _run_polish_case(second_return=json.dumps({
        "title": "Brief",
        "highlights": [{"category": "Bottom Line", "headline": "APOE ε4 note", "detail": "Mentions APOE."}],
        "summary_md": clean_brief["summary_md"] + "\nYour APOE ε4 status increases Alzheimer's risk.",
        "citations": [],
    }))
    check("APOE-leaking polish pass is refused and safe draft is kept",
          "apoe" not in kept_apoe["summary_md"].lower() and "rs1800562" in kept_apoe["highlights"][0]["headline"])

    expected_draft_md = jargon_brief["summary_md"].strip()
    kept_trunc = _run_polish_case(second_return=json.dumps({
        "title": "Brief",
        "highlights": [{"category": "Bottom Line", "headline": "Short", "detail": "Too short."}],
        "summary_md": "All looks good.",
        "citations": [],
    }))
    check("truncated 3-word polish output is rejected and draft is kept",
          kept_trunc["summary_md"] == expected_draft_md)

    kept_nonjson = _run_polish_case(second_return="Sorry, I cannot rewrite this medical summary.")
    check("non-JSON polish refusal is rejected and draft is kept",
          kept_nonjson["summary_md"] == expected_draft_md)

    kept_no_hl = _run_polish_case(second_return=json.dumps({**clean_brief, "highlights": []}))
    check("polish output that drops highlights is rejected and draft is kept",
          kept_no_hl["summary_md"] == expected_draft_md)

    kept_same = _run_polish_case(second_return=json.dumps(jargon_brief))
    check("polish output with equal issues is not adopted",
          kept_same["summary_md"] == expected_draft_md)

    polish_logs: list[str] = []
    class _PolishLogCap(logging.Handler):
        def emit(self, record):
            polish_logs.append(record.getMessage())
    ph = _PolishLogCap()
    GB.logger.addHandler(ph)
    try:
        kept_err = _run_polish_case(second_exc=RuntimeError("simulated-polish-timeout-HFE-112.0"))
    finally:
        GB.logger.removeHandler(ph)
    joined_plogs = "\n".join(polish_logs)
    check("polish exception keeps valid draft and logs stage=polish status=skipped with zero health data",
          kept_err["summary_md"] == expected_draft_md
          and "stage=polish status=skipped" in joined_plogs
          and "RuntimeError" in joined_plogs
          and "HFE" not in joined_plogs and "112.0" not in joined_plogs,
          joined_plogs)


def test_hud533_explanations_baselines_and_human_brief():
    from backend.services import genome_brief as GB

    conn = _SQLiteConn()
    try:
        _make_schema(conn)
        u1, u2 = _seed_twin_genomes(conn)

        # Add multi-date labs + UGT1A1 + statin/reflux PGx identically to both twins
        for uid in (u1, u2):
            conn.execute(
                "INSERT INTO pharmcat_diplotypes VALUES "
                "(?, 'UGT1A1', '*28/*28', 'Poor Metabolizer', 'called', 'wgs'),"
                "(?, 'SLCO1B1', '*1/*5', 'Decreased Function', 'called', 'wgs')",
                [uid, uid],
            )
            conn.execute(
                "INSERT INTO pharmcat_recommendations VALUES "
                "(?, 'simvastatin', 'SLCO1B1', 'Strong', 'CPIC'),"
                "(?, 'omeprazole', 'CYP2C19', 'Moderate', 'CPIC')",
                [uid, uid],
            )
            conn.execute(
                "INSERT INTO prior_phenotype_status VALUES "
                "(?, 'ugt1a1_bilirubin', 'UGT1A1 (bilirubin clearance)', 'pgx+variants', 'Poor Metabolizer', NULL, 'T2', 'concordant', "
                "'UGT1A1 variant slows bilirubin clearance', ?, 0, '2026-12-01')",
                [uid, json.dumps({"marker": "Total Bilirubin", "value": 1.8, "unit": "mg/dL"})],
            )

            r_old = conn.execute(
                "INSERT INTO blood_test_reports (user_id, test_date, lab_name) VALUES (?, '2025-12-01', 'Quest')",
                [uid],
            ).lastrowid
            r_mid = conn.execute(
                "INSERT INTO blood_test_reports (user_id, test_date, lab_name) VALUES (?, '2026-06-01', 'Quest')",
                [uid],
            ).lastrowid
            r_new = conn.execute(
                "SELECT id FROM blood_test_reports WHERE user_id = ? AND test_date = '2026-12-01' LIMIT 1",
                [uid],
            ).fetchone()["id"]

            conn.execute(
                "INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, reference_low, reference_high, flag) VALUES "
                "(?, 'Total Bilirubin', 1.6, 'mg/dL', 0.2, 1.2, 'H'),"
                "(?, 'LDL Cholesterol', 114.0, 'mg/dL', 0.0, 100.0, 'H'),"
                "(?, 'Creatinine', 1.18, 'mg/dL', 0.7, 1.3, NULL)",
                [r_old, r_old, r_old],
            )
            conn.execute(
                "INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, reference_low, reference_high, flag) VALUES "
                "(?, 'Total Bilirubin', 1.7, 'mg/dL', 0.2, 1.2, 'H'),"
                "(?, 'LDL Cholesterol', 124.0, 'mg/dL', 0.0, 100.0, 'H'),"
                "(?, 'Creatinine', 1.26, 'mg/dL', 0.7, 1.3, NULL)",
                [r_mid, r_mid, r_mid],
            )
            conn.execute(
                "INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, reference_low, reference_high, flag) VALUES "
                "(?, 'Total Bilirubin', 1.8, 'mg/dL', 0.2, 1.2, 'H'),"
                "(?, 'LDL Cholesterol', 142.0, 'mg/dL', 0.0, 100.0, 'H'),"
                "(?, 'Creatinine', 1.36, 'mg/dL', 0.7, 1.3, 'H'),"
                "(?, 'ALT', 22.0, 'U/L', 0.0, 44.0, NULL),"
                "(?, 'AST', 24.0, 'U/L', 0.0, 40.0, NULL),"
                "(?, 'HDL Cholesterol', 62.0, 'mg/dL', 40.0, 100.0, NULL),"
                "(?, 'eGFR', 72.0, 'mL/min', 60.0, 120.0, NULL)",
                [r_new, r_new, r_new, r_new, r_new, r_new, r_new],
            )
        conn.commit()

        # 1. Lab history, baselines & twin-genome APOE indistinguishability
        ctx1 = GB.collect_brief_context(conn, u1, include_apoe=False)
        ctx2 = GB.collect_brief_context(conn, u2, include_apoe=False)
        check("multi-date twin contexts remain byte-identical when APOE hidden", ctx1 == ctx2)

        labs_by_name = {m["marker"]: m for m in ctx1["labs"]["markers"]}
        bili = labs_by_name.get("Total Bilirubin") or {}
        ldl = labs_by_name.get("LDL Cholesterol") or {}
        check("collect_brief_context captures longitudinal baseline & trend for labs",
              bili.get("prior_count") == 2
              and bili.get("previous_value") == 1.7
              and bili.get("baseline_min") == 1.6
              and bili.get("baseline_max") == 1.7
              and bili.get("trend") == "stable"
              and ldl.get("trend") == "rising"
              and ldl.get("previous_value") == 124.0,
              (bili, ldl))

        snap = GB.prepare_prompt_snapshot(ctx1)
        out_by_name = {m["marker"]: m for m in snap["labs"]["out_of_range"]}
        check("prepare_prompt_snapshot attaches vs_reference and vs_baseline comparisons",
              "+50%" in (out_by_name["Total Bilirubin"].get("vs_reference") or "")
              and "1.6–1.7 mg/dL" in (out_by_name["Total Bilirubin"].get("vs_baseline") or "")
              and "up from" in (out_by_name["LDL Cholesterol"].get("vs_baseline") or ""),
              out_by_name)
        check("prepare_prompt_snapshot suggests high-bilirubin & medications-pgx insight links",
              any(x["id"] == "high-bilirubin" and x["suggested_title"] == "DNA explains your high bilirubin"
                  for x in snap.get("suggested_insight_links") or [])
              and any(x["id"] == "medications-pgx" and x["suggested_title"] == "Your DNA flags statins and reflux drugs"
                      for x in snap.get("suggested_insight_links") or []),
              snap.get("suggested_insight_links"))

        # 2. Deterministic explanations + deterministic brief satisfy all 6 requirements
        det1 = GB.build_deterministic_brief(ctx1)
        det2 = GB.build_deterministic_brief(ctx2)
        check("build_deterministic_brief is byte-identical for APOE-hidden twins", det1 == det2)
        exp_map = {e["id"]: e for e in det1["explanations"]}
        check("high-bilirubin explanation uses 'DNA explains your high bilirubin' (never 'mild bilirubin') with liver enzymes & deep-link",
              "high-bilirubin" in exp_map
              and exp_map["high-bilirubin"]["title"] == "DNA explains your high bilirubin"
              and "mild bilirubin" not in json.dumps(det1).lower()
              and "1.8 mg/dL" in exp_map["high-bilirubin"]["summary"]
              and "ALT 22 U/L" in " ".join(exp_map["high-bilirubin"]["paragraphs"])
              and exp_map["high-bilirubin"]["link"]["url"].startswith("/blood?biomarker="),
              exp_map.get("high-bilirubin"))
        check("medications-pgx explanation uses natural 'Your DNA flags statins and reflux drugs' headline",
              "medications-pgx" in exp_map
              and exp_map["medications-pgx"]["title"] == "Your DNA flags statins and reflux drugs"
              and exp_map["medications-pgx"]["link"]["url"] == "/dna?tab=medications",
              exp_map.get("medications-pgx"))
        check("follow-up LDL & kidney explanations include values, baseline/reference, and risk context",
              "ldl-cholesterol" in exp_map
              and "142 mg/dL" in exp_map["ldl-cholesterol"]["summary"]
              and "kidney-markers" in exp_map
              and "1.36 mg/dL" in exp_map["kidney-markers"]["summary"]
              and "hydration" in exp_map["kidney-markers"]["summary"].lower(),
              (exp_map.get("ldl-cholesterol"), exp_map.get("kidney-markers")))

        meds_section = GB._extract_section_body(det1["summary_md"], r"Medications\s+to\s+Flag")
        check("deterministic brief links inline #insight:high-bilirubin and splits Medications to Flag into 2 paragraphs",
              "[DNA explains your high bilirubin](#insight:high-bilirubin)" in det1["summary_md"]
              and "\n\n" in meds_section,
              (det1["summary_md"], meds_section))
        check("deterministic brief passes assess_brief_readability with zero issues",
              GB.assess_brief_readability(det1) == [],
              GB.assess_brief_readability(det1))

        # 3. Strict #insight:<slug> validation, backfill, dangling strip, and URL safety
        check("_safe_url rejects #insight: links (citations & link.url stay strictly https:// or /...)",
              GB._safe_url("#insight:high-bilirubin") is None)
        raw_with_links = json.dumps({
            "title": "Your Genome & Labs Brief",
            "summary_md": (
                "### The Bottom Line\n"
                "See [DNA explains your high bilirubin](#insight:high-bilirubin), "
                "[missing dialog](#insight:does-not-exist), "
                "[bad slug](#insight:../evil), "
                "and [[nested](#insight:high-bilirubin)](javascript:alert(1)).\n\n"
                "### What Stands Out\n"
                "- **Check:** Done."
            ),
            "explanations": [
                {
                    "id": "custom-bad-link",
                    "title": "Bad link stripped",
                    "summary": "Summary text.",
                    "paragraphs": ["Clean paragraph."],
                    "link": {"label": "Evil", "url": "javascript:alert(1)"},
                }
            ],
            "citations": [
                {"label": "Bad insight citation", "url": "#insight:high-bilirubin", "kind": "lab"},
            ],
        })
        parsed_links = GB.parse_brief_output(raw_with_links, ctx1, include_apoe=False)
        check("parse_brief_output backfills referenced context explanation and strips dangling/malicious insight links",
              "[DNA explains your high bilirubin](#insight:high-bilirubin)" in parsed_links["summary_md"]
              and "#insight:does-not-exist" not in parsed_links["summary_md"]
              and "missing dialog" in parsed_links["summary_md"]
              and "#insight:../evil" not in parsed_links["summary_md"]
              and "javascript:" not in parsed_links["summary_md"]
              and any(e["id"] == "high-bilirubin" for e in parsed_links["explanations"])
              and "link" not in next(e for e in parsed_links["explanations"] if e["id"] == "custom-bad-link")
              and not any(c["url"].startswith("#insight:") for c in parsed_links["citations"]),
              parsed_links)

        # 4. Readability auditor catches awkward bilirubin, choppy headlines, jargon inside explanations, and run-on Meds
        bad_phrasing = {
            "summary_md": (
                "### What Stands Out\n"
                "- **Heart wins, LDL to watch:** DNA explains your mild bilirubin.\n\n"
                "### Medications to Flag\n"
                "Flag statins and reflux drugs because " + ("word " * 40) + "end."
            ),
            "highlights": [],
            "explanations": [
                {
                    "id": "bad-exp",
                    "title": "DNA explains your mild bilirubin",
                    "summary": "Carries rs887829 variant.",
                    "paragraphs": ["Heterozygous phenotype."],
                }
            ],
        }
        bad_issues = GB.assess_brief_readability(bad_phrasing)
        bad_joined = " | ".join(bad_issues)
        check("assess_brief_readability flags mild bilirubin, choppy headlines, Meds run-on, and rsID in explanations",
              "mild bilirubin" in bad_joined
              and "choppy or telegraphic" in bad_joined
              and "Medications to Flag" in bad_joined
              and "raw rsID" in bad_joined,
              bad_issues)

        # 5. APOE leak inside explanations is rejected when include_apoe=False
        try:
            GB.parse_brief_output(
                json.dumps({
                    "title": "Brief",
                    "summary_md": "### The Bottom Line\nClean prose.",
                    "explanations": [{
                        "id": "leak",
                        "title": "Memory risk",
                        "summary": "Your APOE ε4 copy increases risk.",
                        "paragraphs": ["Details."],
                    }],
                    "citations": [],
                }),
                ctx1,
                include_apoe=False,
            )
            check("parse_brief_output rejects APOE leak inside explanations", False, "accepted leak")
        except GB.BriefError as exc:
            check("parse_brief_output rejects APOE leak inside explanations", exc.code == "apoe_gate_violation", exc.code)

        # 6. Zero-migration DB round-trip for v4 explanations AND legacy v3 rows
        GB._upsert_brief_row(
            conn,
            u1,
            include_apoe=False,
            engine="agy",
            model="agy-genomics",
            title=det1["title"],
            summary_md=det1["summary_md"],
            highlights=det1["highlights"],
            explanations=det1["explanations"],
            citations=det1["citations"],
            inputs_hash=GB.compute_inputs_hash(ctx1),
            status="ready",
            error=None,
            generated_at="2026-12-06T20:00:00Z",
        )
        loaded_v4 = GB.get_stored_brief(conn, u1, include_apoe=False)
        check("stored v4 brief round-trips explanations AND backward-compatible highlights without DB migration",
              loaded_v4 is not None
              and len(loaded_v4.get("explanations") or []) >= 3
              and loaded_v4["explanations"][0]["id"] == "high-bilirubin"
              and len(loaded_v4["explanations"][0].get("metrics") or []) >= 2
              and len(loaded_v4.get("highlights") or []) >= 3
              and set(loaded_v4["highlights"][0].keys()) == {"category", "headline", "detail"},
              loaded_v4)

        # Legacy v3 row (highlights_json has no id/paragraphs) projects explanations=[] cleanly
        conn.execute(
            "UPDATE genome_labs_briefs SET highlights_json = ? WHERE user_id = ? AND apoe_included = 0",
            [json.dumps([{"category": "Bottom Line", "headline": "Old v3 headline", "detail": "Old detail."}]), u1],
        )
        conn.commit()
        loaded_v3 = GB.get_stored_brief(conn, u1, include_apoe=False)
        check("legacy v3 stored row projects highlights cleanly with explanations=[]",
              loaded_v3 is not None
              and loaded_v3["highlights"] == [{"category": "Bottom Line", "headline": "Old v3 headline", "detail": "Old detail."}]
              and loaded_v3["explanations"] == [],
              loaded_v3)

        # 7. Polish guardrail rejects output that drops explanations
        adopt = GB._should_adopt_polish(
            draft_parsed={"summary_md": "### A\nOne\n### B\nTwo", "highlights": [{"headline": "H"}], "explanations": det1["explanations"]},
            draft_issues=["issue 1", "issue 2"],
            polished_raw=json.dumps({"summary_md": "### A\nOne\n### B\nTwo", "highlights": [{"headline": "H"}]}),
            polished_parsed={"summary_md": "### A\nOne\n### B\nTwo", "highlights": [{"headline": "H"}], "explanations": []},
            polished_issues=[],
        )
        check("_should_adopt_polish rejects polish output that drops explanations", adopt is False, adopt)

        # 8. Clinical safety regressions (verifier defects #1-#4):
        # 8a. Direct bilirubin, low bilirubin, elevated liver enzymes, or non-reduced UGT1A1 MUST NOT trigger benign high-bilirubin attribution
        for label_case, bad_ctx in [
            ("Direct Bilirubin only", {
                "apoe_included": False,
                "pgx": {"actionable_diplotypes": [{"gene": "UGT1A1", "phenotype": "Poor Metabolizer"}]},
                "labs": {"markers": [{"marker": "Direct Bilirubin", "value": 0.9, "unit": "mg/dL", "reference_low": 0.0, "reference_high": 0.3, "flag": "H", "out_of_range": True}]},
            }),
            ("Low Total Bilirubin (flag=L)", {
                "apoe_included": False,
                "pgx": {"actionable_diplotypes": [{"gene": "UGT1A1", "phenotype": "Poor Metabolizer"}]},
                "labs": {"markers": [{"marker": "Total Bilirubin", "value": 0.1, "unit": "mg/dL", "reference_low": 0.2, "reference_high": 1.2, "flag": "L", "out_of_range": True}]},
            }),
            ("Total Bilirubin + elevated Direct Bilirubin + elevated ALT", {
                "apoe_included": False,
                "pgx": {"actionable_diplotypes": [{"gene": "UGT1A1", "phenotype": "Poor Metabolizer"}]},
                "labs": {"markers": [
                    {"marker": "Total Bilirubin", "value": 2.1, "unit": "mg/dL", "reference_low": 0.2, "reference_high": 1.2, "flag": "H", "out_of_range": True},
                    {"marker": "Direct Bilirubin", "value": 0.9, "unit": "mg/dL", "reference_low": 0.0, "reference_high": 0.3, "flag": "H", "out_of_range": True},
                    {"marker": "ALT", "value": 145.0, "unit": "U/L", "reference_low": 0.0, "reference_high": 44.0, "flag": "H", "out_of_range": True},
                ]},
            }),
            ("Total Bilirubin + elevated Alkaline Phosphatase (ALP)", {
                "apoe_included": False,
                "pgx": {"actionable_diplotypes": [{"gene": "UGT1A1", "phenotype": "Poor Metabolizer"}]},
                "labs": {"markers": [
                    {"marker": "Total Bilirubin", "value": 1.9, "unit": "mg/dL", "reference_low": 0.2, "reference_high": 1.2, "flag": "H", "out_of_range": True},
                    {"marker": "Alkaline Phosphatase", "value": 185.0, "unit": "U/L", "reference_low": 40.0, "reference_high": 130.0, "flag": "H", "out_of_range": True},
                ]},
            }),
            ("UGT1A1 Increased Function (non-reduced)", {
                "apoe_included": False,
                "pgx": {"actionable_diplotypes": [{"gene": "UGT1A1", "phenotype": "Increased Function"}]},
                "labs": {"markers": [{"marker": "Total Bilirubin", "value": 1.8, "unit": "mg/dL", "reference_low": 0.2, "reference_high": 1.2, "flag": "H", "out_of_range": True}]},
            }),
        ]:
            exps_bad = GB.build_context_explanations(bad_ctx)
            det_bad = GB.build_deterministic_brief(bad_ctx)
            check(f"suppresses benign high-bilirubin attribution for {label_case}",
                  not any(e["id"] == "high-bilirubin" for e in exps_bad)
                  and "benign ugt1a1" not in det_bad["summary_md"].lower()
                  and "rather than liver injury" not in det_bad["summary_md"].lower(),
                  (exps_bad, det_bad["summary_md"]))

        # 8b. Low LDL/ApoB (flag=L) MUST NOT trigger elevated-LDL explanation
        low_ldl_ctx = {
            "apoe_included": False,
            "labs": {"markers": [
                {"marker": "LDL Cholesterol", "value": 32.0, "unit": "mg/dL", "reference_low": 50.0, "reference_high": 100.0, "flag": "L", "out_of_range": True},
                {"marker": "Apolipoprotein B", "value": 34.0, "unit": "mg/dL", "reference_low": 40.0, "reference_high": 90.0, "flag": "L", "out_of_range": True},
            ]},
        }
        check("low LDL/ApoB (flag=L) does not trigger elevated-LDL explanation",
              not any(e["id"] == "ldl-cholesterol" for e in GB.build_context_explanations(low_ldl_ctx)),
              GB.build_context_explanations(low_ldl_ctx))

        # 8c. >15 out-of-range markers + missing reference ranges never crash and never print 'vs. None'
        many_out_markers = [
            {"marker": f"A_Marker_{i:02d}", "value": 99.0, "unit": "U/L", "flag": "H", "out_of_range": True}
            for i in range(18)
        ] + [
            {"marker": "LDL Cholesterol", "value": 155.0, "unit": "mg/dL", "flag": "H", "out_of_range": True},
            {"marker": "Creatinine", "value": 1.45, "unit": "mg/dL", "flag": "H", "out_of_range": True},
        ]
        det_many = GB.build_deterministic_brief({"apoe_included": False, "labs": {"markers": many_out_markers}})
        check(">15 out-of-range markers with missing reference ranges render cleanly without crash or 'vs. None'",
              "vs. None" not in det_many["summary_md"]
              and "LDL Cholesterol measured 155 mg/dL" in det_many["summary_md"]
              and "Creatinine measured 1.45 mg/dL" in det_many["summary_md"],
              det_many["summary_md"])

        # 8d. Cystatin C does not blame muscle mass, and marked eGFR drop avoids 'small/mild shift' framing
        cys_ctx = {
            "apoe_included": False,
            "labs": {"markers": [
                {"marker": "Cystatin C", "value": 1.35, "unit": "mg/L", "reference_low": 0.6, "reference_high": 1.0, "flag": "H", "out_of_range": True},
            ]},
        }
        cys_det = GB.build_deterministic_brief(cys_ctx)
        cys_exp = next(e for e in cys_det["explanations"] if e["id"] == "kidney-markers")
        check("Cystatin C kidney explanation states it is unaffected by muscle mass (not creatinine breakdown)",
              "not influenced by muscle mass" in cys_exp["summary"].lower()
              and "creatinine is produced by muscle breakdown" not in " ".join(cys_exp["paragraphs"]).lower()
              and "mild shift" not in cys_det["summary_md"].lower(),
              (cys_exp, cys_det["summary_md"]))

        egfr_drop_ctx = {
            "apoe_included": False,
            "labs": {"markers": [
                {"marker": "eGFR", "value": 42.0, "unit": "mL/min", "reference_low": 60.0, "reference_high": 120.0, "flag": "L", "out_of_range": True},
            ]},
        }
        egfr_det = GB.build_deterministic_brief(egfr_drop_ctx)
        egfr_exp = next(e for e in egfr_det["explanations"] if e["id"] == "kidney-markers")
        check("marked eGFR drop (42 vs >=60) avoids 'small/mild shift' and prompts timely doctor follow-up",
              "small shift" not in egfr_exp["summary"].lower()
              and "mild shift" not in egfr_det["summary_md"].lower()
              and "prompt" in egfr_exp["summary"].lower()
              and "prompt" in egfr_det["summary_md"].lower(),
              (egfr_exp, egfr_det["summary_md"]))
    finally:
        conn.close()


def main() -> int:
    print("== m255 & RLS/disclosure/account registrations ==")
    test_registrations()
    print("\n== Twin-genome APOE indistinguishability, staleness & tenancy fail-closed ==")
    test_twin_genome_apoe_indistinguishability()
    print("\n== agy ephemeral HOME, stream-json, killpg timeout, fallback & log hygiene ==")
    test_agy_isolation_stream_json_timeout_fallback_and_log_hygiene()
    print("\n== Plain-English context curation, readability audit & editorial polish pass ==")
    test_plain_english_curation_readability_and_polish()
    print("\n== HUD-533: Lab baselines, clickable insight dialogs & humanized brief checks ==")
    test_hud533_explanations_baselines_and_human_brief()
    print("\n== Router auth, CSRF, 422 no_data, APOE row separation & timestamp preservation ==")
    test_router_auth_csrf_gating_422_and_timestamp_preservation()
    print("\n== Import hook non-fatal behavior ==")
    test_import_hook_non_fatal()

    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
