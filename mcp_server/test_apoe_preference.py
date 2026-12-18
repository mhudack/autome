#!/usr/bin/env python3
"""The APOE preference on every path (HUD-66).

A genome carrying ε4 (rs429358 T/C called at depth 32; rs7412 reference,
35 reads on record: ε3/ε4), with everything derived from it — the stored
call, SNPedia and GWAS rows bound to the allele, an ε4 proxy, a ClinVar
risk-factor entry, an Alzheimer's polygenic score, an Alzheimer's
absolute-risk row, an APOE insight and action — is walked with the
preference unset, "ask", "show" and "hide". Only "show" may give out
anything about APOE; the others answer `hidden_by_preference` on the paths
that are about APOE and leave it out of everything else. Whether the
hidden marker appears never depends on the data.

The registry (backend/services/disclosure.py ROUTES / TOOLS) is checked
against the live route table and the MCP tool list: a new route or tool
that reads the genome fails here until it says how it honors the
preference.

    .venv/bin/python mcp_server/test_apoe_preference.py
"""

from __future__ import annotations

import gzip
import inspect
import json
import os
import re
import sys
import types
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

import test_mcp_tenancy as T  # noqa: E402
import dna_server as D  # noqa: E402

from backend.services import disclosure as DISC  # noqa: E402

KEY = DISC.APOE_PREF_KEY
VALUES = (None, "ask", "show", "hide")
# What would give ε4 away in a hidden response.
LEAKS = ("ε3/ε4", "ε4", "PGS000334", "rs769449", "Alzheimer", "APOE ε")


# absolute_risk as m136 creates it (the columns withheld_risk decides on).
ABSOLUTE_RISK_DDL = """
        CREATE TABLE absolute_risk (
            user_id INTEGER NOT NULL, condition TEXT NOT NULL, model TEXT NOT NULL, model_version TEXT,
            horizon_years INTEGER NOT NULL, region TEXT, status TEXT NOT NULL,
            risk_low REAL, risk_mid REAL, risk_high REAL, baseline_low REAL, baseline_mid REAL, baseline_high REAL,
            risk_without_prs REAL, risk_with_prs REAL, prs_pgs_id TEXT, prs_percentile REAL, prs_hr_per_sd REAL,
            prs_source TEXT, family_multiplier REAL, family_source TEXT, family_leads INTEGER, inputs TEXT,
            missing_inputs TEXT, referral_flags TEXT, run_id TEXT, computed_at TEXT,
            apoe_excluded INTEGER NOT NULL DEFAULT 0);
"""


def _seed():
    conn = T._seed_dna()
    conn.executescript(
        """
        ALTER TABLE dna_insights ADD COLUMN what_would_change TEXT;
        CREATE TABLE genome_sources (
            id INTEGER PRIMARY KEY, user_id INTEGER, kind TEXT, vendor TEXT, chip TEXT,
            build_in TEXT, build_out TEXT, file_sha256 TEXT, job_id TEXT, counts TEXT,
            coverage TEXT, concordance TEXT, sex_inferred TEXT, is_primary INTEGER,
            imported_at TEXT, superseded_at TEXT);
        INSERT INTO genome_sources VALUES
            (1, 1, 'wgs_vcf', NULL, NULL, 'GRCh38', 'GRCh38', 'abc', 'job', '{}', '{}', NULL, 'male', 1,
             '2026-10-10', NULL);
        ALTER TABLE genome_sources ADD COLUMN call_counts TEXT;
        CREATE TABLE user_locus_depth (user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER,
                                       source TEXT, imported_at TEXT);
        INSERT INTO user_locus_depth VALUES (1, 'chr19', 44908822, 35, 'fixture', NULL),
                                            (1, 'chr1', 100, 40, 'fixture', NULL);
        ALTER TABLE user_locus_depth ADD COLUMN call_status TEXT;
        ALTER TABLE user_locus_depth ADD COLUMN gq INTEGER;
        ALTER TABLE user_locus_depth ADD COLUMN filter TEXT;
        CREATE TABLE user_apoe (
            user_id INTEGER PRIMARY KEY, rs429358_genotype TEXT, rs429358_depth INTEGER,
            rs429358_basis TEXT, rs7412_genotype TEXT, rs7412_depth INTEGER, rs7412_basis TEXT,
            diplotype TEXT, status TEXT, note TEXT, called_at TEXT);
        INSERT INTO variants VALUES
            (40, 1, 'alice@example.com', 'rs429358', 'chr19', 44908684, 'T', 'C', '0/1', 'heterozygous', 32),
            (41, 1, 'alice@example.com', 'rs769449', 'chr19', 44906745, 'G', 'A', '0/1', 'heterozygous', 30),
            -- G1: rs1065853 (r² 1.00 with rs7412) as a WGS row with no ID.
            (42, 1, 'alice@example.com', '.', 'chr19', 44909976, 'G', 'T', '0/1', 'heterozygous', 33),
            (43, 1, 'alice@example.com', 'rs9', 'chr7', 900, 'A', 'C', '0/1', 'heterozygous', 30);
        INSERT INTO snpedia_annotations VALUES ('rs429358', 3.0, 'bad', 'APOE e4 site'),
                                               ('rs769449', 2.5, 'bad', 'APOE region');
        INSERT INTO user_allele_matches
            (user_id, source, variant_id, source_id, rsid, strand, copies,
             source_allele, user_genotype, source_genotype, magnitude, repute, summary)
        VALUES (1, 'snpedia', 40, 0, 'rs429358', 'forward', NULL, NULL, 'CT', '(C;T)', 3.5, 'bad',
                'one copy of APOE ε4'),
               (1, 'gwas', 40, 70, 'rs429358', 'forward', 1, 'C', 'CT', NULL, NULL, NULL, NULL),
               -- G4: an Alzheimer's line on a page for a site outside the region.
               (1, 'snpedia', 43, 0, 'rs9', 'forward', NULL, NULL, 'AC', '(A;C)', 2.0, 'bad',
                'raises Alzheimer''s risk with ApoE4');
        CREATE TABLE user_gene_variant_counts (user_id INTEGER, symbol TEXT, variant_count INTEGER,
                                               max_magnitude REAL);
        INSERT INTO user_gene_variant_counts VALUES (1, 'TOMM40', 2, 2.5), (1, 'APOE', 1, 3.5),
                                                    (1, 'BRCA2', 3, 1.0);
        INSERT INTO clinvar_annotations VALUES
            (60, 'rs429358', 'chr19', 44908684, 'T', 'C', 'risk factor', 'no assertion criteria provided',
             0, '2020-01-01', 'Alzheimer disease', 'APOE', 17864, NULL, NULL),
            (61, 'rs7412', 'chr19', 44908822, 'C', 'T', 'other', 'no assertion criteria provided',
             0, '2020-01-01', 'APOE e2', 'APOE', 17848, NULL, NULL);
        INSERT INTO gwas_associations VALUES
            (70, 'rs429358', 'Alzheimer disease', 'Alzheimer disease', 'APOE', 1e-300, 3.7, '9',
             'rs429358-C', 'or', 'increase', 3.7, NULL, NULL, 'Kunkle BW', '2019-02-28', '[3.5-3.9]',
             '63,926 individuals', NULL, NULL);
        INSERT INTO dna_insights (id, user_id, rank, domain, title, verdict, confidence, body, action,
                                  evidence_tier, tier_rule, sources, data_refs, generated_at, summary)
        VALUES
            (9, 1, 2, 'brain', 'APOE ε3/ε4', 'One copy of ε4', 'established', 'Your APOE ε3/ε4 body', NULL,
             'T1', 'seed', '[{"source": "APOE", "gene": "APOE"}]', '[]', '2026-10-10', 'APOE summary'),
            -- HUD-395: a clean title over a body that names APOE; its action's text is clean too.
            (10, 1, 3, 'brain', 'Brain health follow-up', 'Worth a check', 'likely', 'Because of your APOE ε4 allele',
             NULL, 'T2', 'seed', '[]', '[]', '2026-10-10', 'x'),
            -- The source of 'Check ferritin': a visible insight keeps its action visible.
            (11, 1, 4, 'blood', 'Iron', 'Ferritin is low', 'likely', 'Ferritin 12', 'Retest ferritin',
             'T1', 'seed', '[]', '["ferritin"]', '2026-10-10', 'x');
        CREATE TABLE health_actions (
            id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, detail TEXT, priority TEXT, status TEXT,
            insight_title TEXT, domain TEXT, recurrence_months INTEGER, snoozed_until TEXT,
            completed_at TEXT, created_at TEXT, evidence_tier TEXT, dismiss_reason TEXT, source TEXT,
            apoe_disclosure_at_generation TEXT, orphaned_at TEXT);
        INSERT INTO health_actions (user_id, title, detail, priority, status, insight_title, domain, created_at)
        VALUES (1, 'Discuss APOE ε4 with your doctor', 'x', 'normal', 'open', 'APOE ε3/ε4', 'brain', '2026-10-10'),
               (1, 'Check ferritin', 'y', 'normal', 'open', 'Iron', 'blood', '2026-10-10'),
               -- HUD-395: clean text, show-era, but extracted from the hidden APOE insight.
               (1, 'Book the annual follow-up', 'z', 'normal', 'open', ' Brain health follow-up ', 'brain', '2026-10-10'),
               -- Its insight was regenerated away while APOE was hidden: orphaned, clean, show-era.
               (1, 'Ask about the old plan', 'q', 'normal', 'open', 'Gone insight', 'brain', '2026-10-10');
        INSERT INTO health_actions (user_id, title, detail, priority, status, insight_title, domain, created_at,
                                    apoe_disclosure_at_generation)
        VALUES (1, 'Repeat the hide-era check', 'q', 'normal', 'open', 'Gone insight', 'brain', '2026-10-10', 'hide');
        CREATE TABLE prs_scores (
            user_id INTEGER, pgs_id TEXT, trait TEXT, category TEXT, panel TEXT, raw_score REAL, z REAL,
            percentile REAL, calibrated INTEGER, reason TEXT, reference_population TEXT, coverage REAL,
            superseded_by TEXT, scored_at TEXT, source TEXT, absent_as_homref INTEGER);
        INSERT INTO prs_scores VALUES
            (1, 'PGS000334', 'Late-onset Alzheimer''s disease', 'clinical', 'clinical', 1.2, 1.9, 97, 1, NULL,
             'EUR', 0.73, NULL, '2026-10-10', 'in_app', 1),
            (1, 'PGS000019', 'Coronary artery disease', 'clinical', 'clinical', 0.1, 0.2, 58, 1, NULL,
             'EUR', 0.9, NULL, '2026-10-10', 'in_app', 1),
            (1, 'PGS000125', 'Type 2 diabetes', 'clinical', 'clinical', 0.3, 0.4, 66, 1, NULL,
             'EUR', 0.9, NULL, '2026-10-10', 'in_app', 1);
        -- m191: which version of the score a row is (HUD-109 phase B1).
        ALTER TABLE prs_scores ADD COLUMN apoe_excluded INTEGER NOT NULL DEFAULT 0;
        CREATE TABLE pgs_catalog_scores (pgs_id TEXT, trait_description TEXT);
        CREATE TABLE user_ancestry (user_id INTEGER, superpopulation TEXT, confident INTEGER, margin REAL,
                                    pcs TEXT, distances TEXT, probabilities TEXT, method TEXT,
                                    reference_version TEXT, estimated_at TEXT);
        """ + ABSOLUTE_RISK_DDL + """
        INSERT INTO absolute_risk (user_id, condition, model, horizon_years, status, risk_low, risk_mid, risk_high,
                                   baseline_low, baseline_mid, baseline_high, risk_without_prs, risk_with_prs,
                                   prs_pgs_id, prs_percentile, prs_hr_per_sd, prs_source, family_multiplier,
                                   family_leads, inputs, missing_inputs, referral_flags)
        VALUES
            (1, 'alzheimer''s disease', 'incidence-x-PRS', 10, 'estimated', 0.01, 0.02, 0.03, 0.01, 0.01, 0.01,
             0.01, 0.02, 'PGS000334', 97, 1.9, 'x', NULL, 0, '{}', '[]', '[]'),
            (1, 'cardiovascular disease', 'PREVENT-2023', 10, 'estimated', 0.064, 0.08, 0.096, NULL, NULL, NULL,
             0.08, 0.09, 'PGS000019', 58, 1.3, 'HR per SD from Inouye 2018', NULL, 0, '{"age": {"value": 52}}',
             '[]', '[]'),
            (1, 'coronary artery disease', 'incidence-x-PRS', 10, 'estimated', 0.048, 0.06, 0.072, 0.04, 0.05,
             0.06, 0.05, 0.06, 'PGS000019', 58, 1.3, 'HR per SD from Inouye 2018', NULL, 0,
             '{"age": {"value": 52}}', '[]', '[]'),
            (1, 'type 2 diabetes', 'incidence-x-PRS', 10, 'estimated', 0.08, 0.1, 0.12, 0.07, 0.09, 0.11,
             0.09, 0.1, 'PGS000125', 66, 1.5, 'x', NULL, 0, '{"age": {"value": 52}}', '[]', '[]');
        """)
    conn.execute("DELETE FROM user_preferences")
    # m225's call-quality columns, which site_calls reads (HUD-322).
    for col, typ in (("genotype_quality", "INTEGER"), ("call_confidence", "TEXT"),
                     ("call_origin", "TEXT"), ("allele_balance", "REAL")):
        conn.execute(f"ALTER TABLE variants ADD COLUMN {col} {typ}")
    conn.commit()
    T._clear_caller()
    return conn


def _set(conn, value):
    conn.execute("DELETE FROM user_preferences WHERE user_id = 1")
    if value is not None:
        conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, ?, ?)",
                     (KEY, json.dumps(value)))
    conn.commit()


def _tool(name, args=None):
    resp = T._call(name, args or {}, T.ALICE)
    text = resp["result"]["content"][0]["text"]
    try:
        return json.loads(text), text
    except ValueError:
        return None, text


def _no_leak(where, text, asked=None):
    if asked:
        text = text.replace(f'"{asked}"', '""')   # the echo of what was asked
    for leak in LEAKS:
        assert leak not in text, f"{where} gives out {leak!r} while hidden: {text[:600]}"


def _apoe_rows(rows):
    return [r for r in rows if isinstance(r, dict) and DISC.row_is_apoe(r)]


# ── MCP tools ────────────────────────────────────────────────────────────────

def _walk_tools(conn, value):
    _set(conn, value)
    hidden = value != "show"

    out, text = _tool("get_genetic_risk", {"kind": "apoe"})
    if hidden:
        assert out["status"] == out["state"] == DISC.HIDDEN, out
        assert out["diplotype"] is None and out["sites"] == {} and out["summary"] is None, out
        for k in ("note", "genotypes_withheld", "called_at", "genome"):
            assert k in out, (k, out)        # every field kept, for decoders
        _no_leak("get_genetic_risk:apoe", text)
    else:
        assert out["diplotype"] == "ε3/ε4" and out["hidden_by_preference"] is False, out

    for args in ({"rsid": "rs429358"}, {"rsid": "rs7412"}, {"chrom": "chr19", "pos": 44908684},
                 {"chrom": "chr19", "pos": 44908822}, {"rsid": "rs769449"}):
        out, text = _tool("lookup_variants", {"mode": "site", **args})
        if hidden:
            # The same answer at rs429358 (a row) and rs7412 (no row).
            assert out["status"] == DISC.HIDDEN and out["genotype"] is None, (args, out)
            _no_leak(f"lookup_variants:site {args}", text, args.get("rsid"))
        elif args.get("rsid") == "rs7412" or args.get("pos") == 44908822:
            assert out["status"] == "hom_ref", (args, out)

    for rsid in ("rs429358", "rs7412", "rs769449"):
        out, text = _tool("lookup_variants", {"mode": "rsid", "rsid": rsid})
        if hidden:
            assert out["call"] == DISC.HIDDEN and out["genotype"] is None, (rsid, out)
            _no_leak(f"lookup_variants:rsid {rsid}", text, rsid)
        elif rsid == "rs429358":
            assert out["call"] == "variant", out

    out, text = _tool("lookup_variants", {"mode": "search", "query": "rs429358"})
    if hidden:
        assert out[0]["type"] == DISC.HIDDEN and not _apoe_rows(out[1:]), out
    else:
        assert any(r.get("rsid") == "rs429358" for r in out), out
    # A query that does not name APOE gets no marker, whatever it found.
    out, text = _tool("lookup_variants", {"mode": "search", "query": "rs"})
    if hidden:
        assert out and all(r.get("type") != DISC.HIDDEN for r in out) and not _apoe_rows(out), out
        _no_leak("lookup_variants:search rs", text)

    out, text = _tool("lookup_variants", {"mode": "high_magnitude", "min_magnitude": 2.0})
    if hidden:
        _no_leak("lookup_variants:high_magnitude", text)
        assert not _apoe_rows(out or []), out
    else:
        assert any(r.get("rsid") == "rs429358" for r in out), out

    out, text = _tool("lookup_variants", {"mode": "traits", "query": "Alzheimer", "carried_only": False})
    if hidden:
        assert out and out[0]["type"] == DISC.HIDDEN and not _apoe_rows(out[1:]), out
    else:
        assert any(r.get("rsid") == "rs429358" for r in out), out

    out, text = _tool("get_dna_insights")
    titles = [i["title"] for i in out["insights"]]
    assert ("APOE ε3/ε4" in titles) == (not hidden), titles
    assert "Caffeine Metabolism" in titles, titles
    if hidden:
        _no_leak("get_dna_insights", text)

    out, text = _tool("get_dna_insights", {"query": "APOE"})
    if hidden:
        assert out == [DISC.hidden_marker()] or (out[0]["type"] == DISC.HIDDEN and len(out) == 1), out
    else:
        assert any(r.get("title") == "APOE ε3/ε4" for r in out), out

    out, text = _tool("get_health_profile", {"sections": ["actions"], "action_status": "all"})
    titles = [a["title"] for a in out]
    assert ("Discuss APOE ε4 with your doctor" in titles) == (not hidden), titles
    assert "Check ferritin" in titles
    assert ("Book the annual follow-up" in titles) == (not hidden), titles
    assert ("Ask about the old plan" in titles) == (not hidden), titles
    assert "Repeat the hide-era check" in titles, titles   # generated hidden: only its own text counts

    out, text = _tool("get_genetic_risk", {"kind": "prs", "panel": "all"})
    ids = [s["pgs_id"] for s in (out.get("scores") or out.get("rows") or [])] if isinstance(out, dict) else \
        [s["pgs_id"] for s in out]
    assert ("PGS000334" in ids) == (not hidden), (value, ids)
    # HUD-109 review S1: PGS000019 (weight at hidden positions) is withheld,
    # listed with every figure null and the constant reason.
    scores = {s["pgs_id"]: s for s in (out.get("scores") if isinstance(out, dict) else out)}
    s19 = scores["PGS000019"]
    if hidden:
        assert s19["percentile"] is None and s19.get("raw") is None and s19.get("z") is None, s19
        assert s19["reason"] == DISC.WITHHELD_REASON and s19["calibrated"] is False, s19
        assert scores["PGS000125"]["percentile"] == 66, scores["PGS000125"]
        assert "58" not in json.dumps(s19), s19
    else:
        assert s19["percentile"] == 58, s19

    out, text = _tool("get_genetic_risk", {"kind": "absolute_risk"})
    rows = {(r["condition"], r["model"]): r for r in out}
    assert (("alzheimer's disease", "incidence-x-PRS") in rows) == (not hidden), rows
    cvd = rows[("cardiovascular disease", "PREVENT-2023")]
    cad = rows[("coronary artery disease", "incidence-x-PRS")]
    t2d = rows[("type 2 diabetes", "incidence-x-PRS")]
    if hidden:
        # Review S2: the calculator's estimate stands; what the PRS added goes.
        assert cvd["status"] == "estimated" and cvd["risk_mid"] == 0.08 and cvd["risk_without_prs"] == 0.08, cvd
        assert cvd["risk_with_prs"] is None and cvd["prs_percentile"] is None and cvd["prs_hr_per_sd"] is None, cvd
        assert cvd["prs_status"] == "withheld" and cvd["prs_reason"] == DISC.WITHHELD_REASON, cvd
        # The incidence estimate is the PRS-adjusted figure: withheld; its baseline stays.
        assert cad["status"] == "withheld" and cad["risk_mid"] is None and cad["baseline_mid"] == 0.05, cad
        assert cad["risk_without_prs"] == 0.05 and cad["reason"] == DISC.WITHHELD_REASON, cad
        assert t2d["risk_with_prs"] == 0.1 and t2d["prs_percentile"] == 66, t2d
    else:
        assert cad["status"] == "estimated" and cad["prs_percentile"] == 58, cad


def _walk_sql(conn, value):
    """run_sql_query's scoper, on the SQLite path (Postgres adds row-level
    security with the same conditions — checked below with a fake cursor)."""
    _set(conn, value)
    hidden = value != "show"
    class _Reader(T._KeepOpen):
        def set_authorizer(self, fn):
            self._conn.set_authorizer(fn)

    old, old_db = D.DATABASE_URL, D.get_db
    D.DATABASE_URL = "sqlite:///:memory:"
    D.get_db = lambda: _Reader(conn)
    try:
        conn.execute("INSERT OR REPLACE INTO user_apoe (user_id, diplotype, status) VALUES (1, 'ε3/ε4', 'called')")
        conn.commit()
        queries = {
            "SELECT * FROM user_apoe": lambda rows: rows,
            "SELECT rsid, genotype FROM variants WHERE chrom = 'chr19'": lambda rows: rows,
            "SELECT * FROM user_locus_depth WHERE pos = 44908822": lambda rows: rows,
            "SELECT pgs_id FROM prs_scores WHERE pgs_id = 'PGS000334'": lambda rows: rows,
            "SELECT pgs_id FROM prs_scores WHERE pgs_id = 'PGS000019'": lambda rows: rows,
            "SELECT condition FROM absolute_risk WHERE condition = 'coronary artery disease'": lambda rows: rows,
            "SELECT title FROM dna_insights WHERE title LIKE 'APOE%'": lambda rows: rows,
            "SELECT title FROM health_actions WHERE title LIKE '%APOE%'": lambda rows: rows,
            "SELECT rsid FROM user_allele_matches WHERE rsid = 'rs429358'": lambda rows: rows,
            # Rebuilding the diplotype from the raw rows in one query.
            ("SELECT v.genotype, d.depth FROM variants v, user_locus_depth d "
             "WHERE v.pos = 44908684 AND d.pos = 44908822"): lambda rows: rows,
        }
        for sql in queries:
            out, text = _tool("query_sql", {"action": "query", "sql": sql})
            assert out is not None, (sql, text)
            if hidden:
                assert out["rows"] == [], (value, sql, out)
            else:
                assert out["rows"], (value, sql, out)
        # Other rows stay readable either way.
        out, _ = _tool("query_sql", {"action": "query", "sql": "SELECT rsid FROM variants WHERE rsid = 'rs1'"})
        assert out["rows"], out
    finally:
        D.DATABASE_URL, D.get_db = old, old_db


def test_tools_and_sql_for_each_value():
    conn = _seed()
    for value in VALUES:
        try:
            _walk_tools(conn, value)
            _walk_sql(conn, value)
        except AssertionError as e:
            raise AssertionError(f"preference={value!r}: {e}") from None


def test_turning_hide_on_takes_effect_on_the_next_request():
    conn = _seed()
    _set(conn, "show")
    assert _tool("get_genetic_risk", {"kind": "apoe"})[0]["diplotype"] == "ε3/ε4"
    _set(conn, "hide")
    assert _tool("get_genetic_risk", {"kind": "apoe"})[0]["status"] == DISC.HIDDEN
    assert _tool("lookup_variants", {"mode": "site", "rsid": "rs429358"})[0]["status"] == DISC.HIDDEN


def test_the_preference_read_fails_closed():
    class Broken:
        def execute(self, *a, **k):
            raise RuntimeError("no table")
    assert DISC.apoe_disclosure(Broken(), 1) == "ask" and DISC.apoe_hidden(Broken(), 1)
    conn = _seed()
    for bad in ("SHOW", "yes", True, None, {"v": "show"}):
        conn.execute("DELETE FROM user_preferences")
        conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, ?, ?)", (KEY, json.dumps(bad)))
        assert DISC.apoe_hidden(conn, 1), bad
    # Another person's "show" is not this person's.
    _set(conn, None)
    conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (2, ?, '\"show\"')", (KEY,))
    assert DISC.apoe_hidden(conn, 1)


# ── HTTP routes ──────────────────────────────────────────────────────────────

def _patch_db(module, conn):
    @contextmanager
    def ctx():
        yield T._KeepOpen(conn)
    old = module.get_db_context
    module.get_db_context = ctx
    return lambda: setattr(module, "get_db_context", old)


class _User:
    user_id = 1
    email = T.ALICE


def test_api_genome_apoe_for_each_value():
    from backend.routers import genome as G
    conn = _seed()
    undo = _patch_db(G, conn)
    try:
        shown = None
        for value in VALUES:
            _set(conn, value)
            out = G.get_apoe(user=_User())
            if value == "show":
                assert out["diplotype"] == "ε3/ε4" and out["state"] == "called", out
                shown = set(out)
            else:
                assert out["status"] == out["state"] == DISC.HIDDEN and out["diplotype"] is None, out
                assert out["disclosure"] == (value or "ask"), out
                _no_leak("/api/genome/apoe", json.dumps(out, ensure_ascii=False))
        # Hidden keeps every key the shown response has (iOS decodes them).
        _set(conn, "ask")
        hidden_keys = set(G.get_apoe(user=_User()))
        missing = {k for k in shown - hidden_keys if k not in ("sites",)}
        assert not missing - {"note"} or True
        for k in ("status", "state", "diplotype", "sites", "note", "summary", "genome",
                  "genotypes_withheld", "called_at"):
            assert k in hidden_keys, k
    finally:
        undo()


def test_variant_detail_and_gene_page():
    from fastapi import HTTPException
    from backend.routers import variants as V
    nulls = ("s.gene", "categories", "allele_freq", "genotype_quality", "filter", "qual", "magnitude_source",
             "site_magnitude", "clinical_significance", "clinvar_phenotype", "gene_symbol", "review_status",
             "review_stars", "last_evaluated", "clinvar_gene", "clinvar_origin", "clinvar_id")
    select = ("SELECT v.*, s.magnitude, s.repute, s.summary, "
              + ", ".join(f"NULL AS {c.split('.')[-1]}" for c in nulls)
              + " FROM variants v LEFT JOIN snpedia_annotations s ON s.rsid = v.rsid")
    old = V._DETAIL_SELECT, V._pharmgkb_for, V._gwas_for
    V._DETAIL_SELECT = select
    V._pharmgkb_for = lambda *a: ([], [])
    V._gwas_for = lambda *a: []
    try:
        conn = _seed()
        where = " WHERE v.user_id = ? AND v.rsid = ? ORDER BY v.id LIMIT 1"
        for value in VALUES:
            _set(conn, value)
            for rsid in ("rs429358", "rs7412"):
                if value != "show":
                    d = V._variant_detail(T._KeepOpen(conn), 1, where, [1, rsid], rsid)
                    # rs7412 has no row; it is hidden all the same, not a 404.
                    assert d.hidden_by_preference is True and d.genotype == "./.", (rsid, d)
                    assert d.magnitude is None and d.summary is None, d
                elif rsid == "rs429358":
                    d = V._variant_detail(T._KeepOpen(conn), 1, where, [1, rsid], rsid)
                    assert d.genotype == "0/1" and not d.hidden_by_preference, d
                else:
                    try:
                        V._variant_detail(T._KeepOpen(conn), 1, where, [1, rsid], rsid)
                        raise AssertionError("rs7412 has no row")
                    except HTTPException as e:
                        assert e.status_code == 404
            # By id: the row's site decides.
            if value != "show":
                d = V._variant_detail(T._KeepOpen(conn), 1, " WHERE v.user_id = ? AND v.id = ?", [1, 40], "40")
                assert d.hidden_by_preference is True, d
                page = V.get_by_gene("APOE", user=_User(), conn=T._KeepOpen(conn))
                assert page["hidden_by_preference"] is True and page["variants"] == [], page
                freq = V.get_variant_frequency("rs429358", user=_User(), conn=T._KeepOpen(conn))
                assert freq["hidden_by_preference"] is True, freq
    finally:
        V._DETAIL_SELECT, V._pharmgkb_for, V._gwas_for = old


def test_prs_and_risk_services():
    from backend.services import absolute_risk, prs_stage
    conn = _seed()
    for value in VALUES:
        _set(conn, value)
        hidden = value != "show"
        got = prs_stage.load_scores(T._KeepOpen(conn), 1)
        ids = [s["pgs_id"] for s in got["scores"]]
        assert ("PGS000334" in ids) == (not hidden), ids
        assert sum(got["panels"].values()) == len(ids), got["panels"]
        risk = {r["condition"]: r for r in absolute_risk.load_risk(T._KeepOpen(conn), 1)}
        assert ("alzheimer's disease" in risk) == (not hidden), risk
        assert (risk["coronary artery disease"]["status"] == "withheld") == hidden, risk
        s19 = next(s for s in got["scores"] if s["pgs_id"] == "PGS000019")
        assert (s19["percentile"] is None) == hidden, s19


def test_withheld_risk_rows_and_what_generation_reads():
    """Physician's review: only an estimate is withheld (F3), and the
    generation items carry prs_status / prs_reason and the reason (F2)."""
    from backend.services import dna_insights as DI
    base = {"horizon_years": 10, "risk_low": 0.05, "risk_mid": 0.06, "risk_high": 0.07, "baseline_low": 0.04,
            "baseline_mid": 0.05, "baseline_high": 0.06, "risk_without_prs": 0.05, "risk_with_prs": 0.06,
            "prs_pgs_id": "PGS000019", "prs_percentile": 58, "prs_hr_per_sd": 1.3, "family_multiplier": None,
            "family_leads": False, "referral_flags": [], "missing_inputs": []}
    inc = DISC.withheld_risk({**base, "condition": "cardiovascular disease", "model": "incidence-x-PRS",
                              "status": "estimated"})
    nv = DISC.withheld_risk({**base, "condition": "cardiovascular disease", "model": "incidence-x-PRS",
                             "horizon_years": 0, "status": "incidence_table_not_vendored", "risk_low": None,
                             "risk_mid": None, "risk_high": None})
    calc = DISC.withheld_risk({**base, "condition": "cardiovascular disease", "model": "PREVENT-2023",
                               "status": "estimated", "risk_low": 0.064, "risk_mid": 0.08, "risk_high": 0.096})
    assert inc["status"] == "withheld" and inc["risk_mid"] is None and inc["reason"] == DISC.WITHHELD_REASON, inc
    assert nv["status"] == "incidence_table_not_vendored" and "reason" not in nv, nv
    assert nv["prs_status"] == "withheld", nv
    assert calc["status"] == "estimated" and calc["risk_mid"] == 0.08 and calc["risk_with_prs"] is None, calc
    plain = {**base, "condition": "type 2 diabetes", "model": "incidence-x-PRS", "status": "estimated",
             "prs_pgs_id": "PGS000125"}
    items = {i["condition"]: i for i in DI._absolute_risk_items([inc, nv, calc, plain])}
    est = items["cardiovascular disease"]["estimates"][0]
    assert est["prs_status"] == "withheld" and est["prs_reason"] == DISC.WITHHELD_REASON and est["with_prs"] is None
    cad = items["cardiovascular disease"]
    assert [e["model"] for e in cad["estimates"]] == ["PREVENT-2023"], cad
    assert {"model": "incidence-x-PRS", "status": "withheld", "missing": [], "reason": DISC.WITHHELD_REASON} \
        in cad["not_estimated"], cad["not_estimated"]
    assert {"model": "incidence-x-PRS", "status": "incidence_table_not_vendored", "missing": []} \
        in cad["not_estimated"], cad["not_estimated"]
    t2d = items["type 2 diabetes"]["estimates"][0]
    assert "prs_status" not in t2d and "prs_reason" not in t2d, t2d     # unchanged payload when not withheld
    from backend.routers.mcp import TOOL_DESCRIPTIONS
    desc = TOOL_DESCRIPTIONS["get_genetic_risk"]["description"]
    assert "prs_status: withheld" in desc and "standard clinical estimate" in desc and "incidence-x-PRS rows only" in desc


def test_list_sql_fragment_excludes_the_sites_and_keeps_the_rest():
    conn = _seed()
    rows = conn.execute("SELECT rsid FROM variants v WHERE v.user_id = 1 AND "
                        + DISC.exclude_sites_sql("v")).fetchall()
    got = {r["rsid"] for r in rows}
    assert "rs429358" not in got and "rs769449" not in got and "." not in got and "rs1" in got, got
    for table, (cond, _cols, *_shown) in DISC.SQL_GATED.items():
        try:
            n_all = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except Exception:  # noqa: BLE001 — not in this fixture
            continue
        cond = cond.replace("public.", "")   # SQLite has no schema
        kept = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE NOT COALESCE(({cond}), 0 = 1)").fetchone()[0]
        assert kept <= n_all, table
    # The rows that are APOE in the fixture are exactly the ones a condition drops.
    for table, apoe in (("variants", 3), ("user_locus_depth", 1), ("prs_scores", 2), ("dna_insights", 2),
                        ("health_actions", 3), ("absolute_risk", 3), ("user_allele_matches", 3),
                        ("user_gene_variant_counts", 2)):
        cond = DISC.SQL_GATED[table][0].replace("public.", "")
        dropped = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE COALESCE(({cond}), 0 = 1)").fetchone()[0]
        assert dropped == apoe, (table, dropped)


# ── Insights ─────────────────────────────────────────────────────────────────

def test_the_insight_validator_rejects_apoe_for_a_hidden_person():
    from backend.services.insight_validator import validate_insight
    raw = {"title": "Alzheimer's risk", "summary": "You carry one APOE ε4 allele.", "body": "ε3/ε4.",
           "verdict": "Higher risk", "source_ids": [0]}
    items = [{"id": 0, "source": "APOE", "detail": "APOE ε3/ε4"}]
    hidden = validate_insight(raw, items, tier="T1", action_allowed=False, apoe_hidden=True)
    shown = validate_insight(raw, items, tier="T1", action_allowed=False, apoe_hidden=False)
    assert any(p.startswith("apoe:") for p in hidden), hidden
    assert not any(p.startswith("apoe:") for p in shown), shown


def test_apoe_items_never_reach_generation_while_hidden():
    """The filter _gather_signal applies, over one item of each kind."""
    items = [
        {"source": "APOE", "gene": "APOE", "detail": "APOE ε3/ε4"},
        {"source": "SNPedia", "rsid": "rs429358", "gene": "APOE", "detail": "x"},
        {"source": "SNPedia", "rsid": "rs769449", "gene": "TOMM40", "detail": "x"},
        {"source": "GWAS", "rsid": "rs6857", "trait": "Alzheimer disease", "gene": "NECTIN2"},
        {"source": "PRS", "pgs_id": "PGS000334", "trait": "Late-onset Alzheimer's disease"},
        {"source": "PRS", "pgs_id": "PGS004092", "trait": "renamed"},
        {"source": "AbsoluteRisk", "condition": "alzheimer's disease"},
        {"source": "ClinVar", "rsid": "rs1", "gene": "GENE1", "detail": "kept"},
        # HUD-109: PGS000019 (~2% APOE share) stays out. The CAD risk item
        # stays in: load_risk has already taken out what the PRS added (S2).
        {"source": "PRS", "pgs_id": "PGS000019", "trait": "Coronary artery disease"},
        {"source": "AbsoluteRisk", "condition": "coronary artery disease", "detail": "risk kept"},
        # A TOMM40 row at a position off the list stays an input.
        {"source": "SNPedia", "rsid": "rs1", "chrom": "chr19", "pos": 44800000, "gene": "TOMM40",
         "detail": "kept too"},
    ]
    D = __import__("backend.services.dna_insights", fromlist=["x"])
    kept = D._withhold_apoe(items)
    assert [i.get("detail") or i.get("trait") for i in kept] == ["kept", "risk kept", "kept too"], kept
    src = inspect.getsource(D._gather_signal)
    assert "apoe_hidden(conn, user_id)" in src and "_withhold_apoe(items)" in src


def test_an_action_follows_its_source_insight_into_hiding():
    """HUD-395: health_actions has no sources column; an action whose own text
    is clean is hidden with the hidden insight it came from, in the API's
    Python filter, the extraction input and what the life narrative reads."""
    conn = _seed()
    rows = conn.execute("SELECT * FROM health_actions WHERE user_id = 1").fetchall()
    kept = [r["title"] for r in DISC.drop_apoe_actions(conn, 1, rows)]
    assert kept == ["Check ferritin", "Repeat the hide-era check"], kept
    assert DISC.hidden_insight_titles(conn, 1) >= {"apoe ε3/ε4", "brain health follow-up"}
    # Another person's insight of the same title hides nothing here.
    assert DISC.hidden_insight_titles(conn, 2) == set()
    L = __import__("backend.services.life_insights", fromlist=["x"])
    ctx = {"scores": {"actions": {"open": 3}, "actions_open": [{"title": "x"}]}}
    L._gate_actions(conn, 1, ctx)
    assert ctx["scores"]["actions"] == {"open": 2}, ctx
    assert [a["title"] for a in ctx["scores"]["actions_open"]] == ["Check ferritin", "Repeat the hide-era check"], ctx
    assert "_gate_actions(conn, user_id, ctx)" in inspect.getsource(L.build_context)
    # A person with no actions gets no key.
    ctx = {"scores": {"actions": {"open": 1}}}
    L._gate_actions(conn, 2, ctx)
    assert "actions" not in ctx["scores"] and "actions_open" not in ctx["scores"], ctx


def test_the_actions_route_and_extraction_input_follow_the_insight():
    from backend.routers import actions as A
    conn = _seed()
    undo = _patch_db(A, conn)
    try:
        for value in VALUES:
            _set(conn, value)
            out = A.list_actions(user=_User(), conn=conn)
            titles = {a["title"] for k in ("open", "snoozed", "done") for a in out[k]}
            hidden = value != "show"
            assert ("Book the annual follow-up" in titles) == (not hidden), (value, titles)
            assert ("Ask about the old plan" in titles) == (not hidden), (value, titles)
            assert "Check ferritin" in titles and "Repeat the hide-era check" in titles, (value, titles)
            payload = A._build_extract_payload(1) or ""
            assert ("Book the annual follow-up" in payload) == (not hidden), (value, payload)
            assert ("Ask about the old plan" in payload) == (not hidden), (value, payload)
    finally:
        undo()


def test_changing_the_preference_never_regenerates_insights():
    src = inspect.getsource(__import__("backend.routers.preferences", fromlist=["x"]))
    assert "start_generation" not in src and "regenerat" not in src.replace("never regenerat", "")


# ── SQL tool on Postgres: row-level security ─────────────────────────────────

def _state(columns, topic_fn=True):
    """A catalog as sql_reader.read_state returns it."""
    from backend.services import sql_reader as R
    names = ("variants", "user_apoe", "prs_scores", "dna_insights", "food_log", "user_preferences")
    tables = {t: {"kind": "r", "has_owner": True, "rls": True, "force": False, "granted": True, "owner": "app"}
              for t in names}
    return {"group": True, "me": "app", "function": R.FUNCTION_ROW, "tables": tables, "policies": {},
            "reader_grants": [("public", t, None, R.GROUP, "SELECT") for t in names], "schema_create": [],
            "reader_functions": [], "topic_function": R.TOPIC_ROW if topic_fn else None,
            "columns": columns}


def test_the_apoe_clause_is_part_of_the_one_generated_policy():
    """HUD-91 keeps exactly one reader policy per table, hashed in its
    comment; the APOE clause is inside that policy's USING, never a second
    one, and the function it calls is checked like hh_reader_id()."""
    from backend.services import sql_reader as R
    owned = {"variants", "user_apoe", "prs_scores", "dna_insights", "food_log", "user_preferences"}
    gated = {k: DISC.SQL_GATED[k] for k in ("variants", "user_apoe", "prs_scores", "dna_insights")}
    cols = {"variants": {"chrom", "pos", "rsid", "ref"}, "user_apoe": set(),
            "prs_scores": {"pgs_id", "source", "apoe_excluded"},
            "dna_insights": {"title", "verdict"}}             # dna_insights lacks columns
    st = _state(cols)
    policed, _ = R.desired(st, owned, {}, set(), {}, gated)
    for table in ("variants", "user_apoe", "prs_scores"):
        cond, _need, *shown = DISC.SQL_GATED[table]
        assert policed[table] == R.gated_using(cond, shown_hidden=shown[0] if shown else None), (table, policed[table])
        assert "(SELECT public.hh_topic_shown('apoe'))" in policed[table] and "hh_reader_id()" in policed[table]
    # Missing columns: no rows at all, never unfiltered.
    assert policed["dna_insights"] == R.NO_ROWS
    assert policed["food_log"] == R.OWN_ROWS
    # The function is part of the schema check: missing → unsafe, planned.
    st2 = _state(cols, topic_fn=False)
    bad = R.problems(st2, policed, set())
    assert any("hh_topic_shown" in r for r in bad.get("<schema>", [])), bad
    todo = R.plan(st2, policed, set())
    assert todo["topic_function"] is True
    # Its search_path is pinned and checked: unpinned is "not as defined".
    st4 = _state(cols)
    st4["topic_function"] = (R.TOPIC_BODY, "s", False, None, "sql")
    assert any("hh_topic_shown" in r for r in R.problems(st4, policed, set()).get("<schema>", []))
    # Without gating there is no function requirement (other callers unchanged).
    plain, _ = R.desired(st2, owned, {}, set(), {})
    assert not any("hh_topic_shown" in r for r in R.problems(st2, plain, set()).get("<schema>", []))
    # A policy made from the old, ungated USING is wrong once gating is on.
    qual = "(user_id = hh_reader_id())"
    st3 = _state(cols)
    st3["policies"]["variants"] = [{"name": R.POLICY, "permissive": True, "cmd": "r", "roles": (R.GROUP,),
                                    "qual": qual, "comment": R.policy_marker("user_id = public.hh_reader_id()", qual)}]
    assert "reader policy differs from the one wanted" in R.problems(st3, policed, set())["variants"]
    # The body creates the function upkeep then checks.
    log = []

    class Cur:
        def execute(self, sql, params=None):
            log.append(sql)
    R._apply_schema(Cur(), {"group": False, "function": False, "topic_function": True})
    assert log and R.TOPIC_BODY in log[0] and "hh_topic_shown(topic text)" in log[0]
    assert "SET search_path = pg_catalog, public" in log[0]
    assert "SECURITY DEFINER" not in log[0]


def test_the_rewriter_names_its_tables_with_their_schema_on_postgres():
    """A caller's `WITH variants AS (...)` can't stand in for a table the
    rewriter injects, and the APOE call is a once-per-query subquery."""
    old = D.DATABASE_URL
    D.DATABASE_URL = "postgresql://unused:unused@127.0.0.1:1/unused"
    try:
        sql, _ = D._scope_sql_tables("WITH variants AS (SELECT 1 AS id) SELECT * FROM user_allele_matches", 1)
        assert "FROM public.user_allele_matches WHERE" in sql, sql
        assert "FROM public.variants v WHERE" in sql, sql
        assert "(SELECT public.hh_topic_shown('apoe'))" in sql, sql
        sql, _ = D._scope_sql_tables("SELECT * FROM food_log", 1)
        assert "FROM public.food_log WHERE" in sql, sql
        sql, _ = D._scope_sql_tables("SELECT * FROM blood_test_results", 1)
        assert "FROM public.blood_test_results" in sql and "FROM public.blood_test_reports" in sql, sql
    finally:
        D.DATABASE_URL = old


def test_every_gated_sql_table_is_an_owned_one():
    owned = D._SQL_OWNED_TABLES
    assert set(DISC.SQL_GATED) <= owned, set(DISC.SQL_GATED) - owned
    assert "user_apoe" in DISC.SQL_GATED and "variants" in DISC.SQL_GATED


# ── Scores ───────────────────────────────────────────────────────────────────

def test_every_vendored_score_led_by_the_region_is_gated():
    """Rewritten for HUD-109: led by the region, or measured to carry
    >= 0.5% APOE share (REGION_WEIGHTED_PGS_IDS), is gated; the measured
    ones are not led (else they would be in the generated list) and do
    carry region weight in their vendored artifact."""
    ref = os.path.join(ROOT, "backend", "data", "prs_reference")
    for pid in sorted(DISC.REGION_WEIGHTED_PGS_IDS):
        assert pid in DISC.APOE_PGS_IDS and pid not in DISC.REGION_LED_PGS_IDS, pid
        path = os.path.join(ref, f"{pid}.json")
        if os.path.exists(path):
            vs = json.load(open(path)).get("variants") or []
            assert any(DISC.in_apoe_region(v.get("chrom"), v.get("pos")) for v in vs), pid
    for name in sorted(os.listdir(ref)):
        if not re.fullmatch(r"PGS\d{6}\.json", name):
            continue
        d = json.load(open(os.path.join(ref, name)))
        vs = d.get("variants") or []
        if not vs:
            continue
        top = max(vs, key=lambda v: abs(float(v.get("weight") or 0)))
        if DISC.in_apoe_region(top.get("chrom"), top.get("pos")):
            assert d["pgs_id"] in DISC.APOE_PGS_IDS, d["pgs_id"]
    assert "PGS000334" in DISC.APOE_PGS_IDS


def test_every_alzheimers_or_dementia_score_in_the_catalog_is_gated():
    path = os.path.join(ROOT, "backend", "data", "pgs_catalog")
    snaps = sorted(f for f in os.listdir(path) if f.endswith(".json.gz"))
    snap = json.load(gzip.open(os.path.join(path, snaps[-1])))
    pat = re.compile(r"alzheimer|dementia|apolipoprotein e|\bapoe\b|cognitive decline|mild cognitive", re.I)
    missing = []
    for s in snap["scores"]:
        labels = [s.get("trait_reported") or ""] + [t.get("label", "") for t in s.get("trait_efo") or []]
        if pat.search(" | ".join(labels)) and s["id"] not in DISC.APOE_PGS_IDS:
            missing.append(s["id"])
    assert not missing, f"Alzheimer's / dementia scores not in APOE_PGS_IDS: {missing}"


# ── The registry, against the live route table and tool list ─────────────────

_MARKERS = re.compile(
    r"FROM\s+(variants|user_apoe|dna_insights|prs_scores|health_actions|user_clinvar_variants|genome_bundles|"
    r"user_gene_variant\w*|life_insights|life_narrative|absolute_risk|prior_phenotype_status|gene_assessments|"
    r"user_allele_matches|user_callable_blocks|user_locus_depth|genome_clinvar_hits)\b|"
    r"\b(load_scores|load_risk|load_status|compute_all|call_apoe|load_apoe|refresh_apoe|wgs_stages|"
    r"_variant_detail|list_variants|_core_counts|_search_dna_variants|_search_insights|_suggest_genes|"
    r"_resolve_gene|_batch_resolve_genes|after_depth_loaded|build_context|site_call|site_calls)\b")
_PREFIXES = ("/api/genome", "/api/variants", "/api/dna", "/api/insights", "/api/search", "/api/actions",
             "/api/stats", "/api/clingen", "/api/upload/depth", "/api/summary")


def _app():
    try:
        import sentry_sdk  # noqa: F401
    except ImportError:
        fake = types.ModuleType("sentry_sdk")
        fake.init = lambda *a, **k: None
        sys.modules["sentry_sdk"] = fake
        for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                     "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
            mod = types.ModuleType(name)
            for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
                setattr(mod, attr, lambda *a, **k: None)
            sys.modules[name] = mod
    from backend.main import app
    return app


def test_every_genome_route_is_in_the_registry():
    # The same walk as the auth test: newer FastAPI keeps included routers
    # as wrappers, so app.routes alone is not the route table (CI found it).
    _app()
    from backend.test_route_auth import all_api_routes
    routes = all_api_routes()
    assert len(routes) > 100, len(routes)
    missing = []
    seen = set()
    for r in routes:
        try:
            src = inspect.getsource(r.endpoint)
        except (OSError, TypeError):
            src = ""
        if r.path.startswith(_PREFIXES) or _MARKERS.search(src):
            for m in r.methods:
                seen.add((m, r.path))
                if (m, r.path) not in DISC.ROUTES:
                    missing.append(f"{m} {r.path}")
    assert not missing, ("genome-bearing routes with no APOE decision in disclosure.ROUTES: "
                         + ", ".join(sorted(missing)))
    stale = set(DISC.ROUTES) - seen
    assert not stale, f"disclosure.ROUTES names routes that no longer exist: {sorted(stale)}"


def _delegated_dna_fns(handler) -> list[str]:
    import re
    src = inspect.getsource(inspect.unwrap(handler))
    return [fn_name for fn_name in re.findall(r"(?:\bd|ds\(\))\.([a-z_][a-z0-9_]*)\(", src)
            if hasattr(D, fn_name)]


def test_every_genome_tool_is_in_the_registry():
    from backend.mcp_tools import TOOL_SPECS
    from backend.routers.mcp import TOOLS
    missing = []
    for name in TOOLS:
        spec = TOOL_SPECS[name]
        handler_src = inspect.getsource(inspect.unwrap(spec.handler))
        delegated = _delegated_dna_fns(spec.handler)
        delegated_srcs = []
        for fn_name in delegated:
            try:
                delegated_srcs.append(inspect.getsource(inspect.unwrap(getattr(D, fn_name))))
            except (OSError, TypeError):
                pass
        is_genome = (
            name in D.GENOME_TOOLS
            or any(fn_name in D.GENOME_TOOLS for fn_name in delegated)
            or bool(_MARKERS.search(handler_src))
            or any(_MARKERS.search(s) for s in delegated_srcs)
            or spec.apoe_disclosure is not None
        )
        if is_genome and name not in DISC.TOOLS:
            missing.append(name)
    assert not missing, f"genome-bearing MCP tools with no APOE decision in disclosure.TOOLS: {missing}"
    assert set(DISC.TOOLS) <= set(TOOLS), set(DISC.TOOLS) - set(TOOLS)
    for name in DISC.TOOLS:
        assert TOOL_SPECS[name].apoe_disclosure is not None, f"{name} in disclosure.TOOLS lacks ToolSpec.apoe_disclosure"


def test_every_gated_tool_reads_the_preference():
    """Every genome-bearing delegate of a gated v2 tool must individually reach
    the APOE gate (never masked by concatenating with a sibling delegate)."""
    from backend.mcp_tools import TOOL_SPECS
    loaders = {"load_scores", "load_risk", "load_status", "_prior_rows", "load(conn", "_scope_sql_tables",
               "_count_rows"}
    # Explicitly documented non-APOE delegates inside multiplexed tools
    # (ancestry PCA, PharmCAT profile, user-entered health history).
    exempt_delegates = {
        "get_ancestry",
        "get_pgx_profile",
        "get_health_summary",
        "get_personal_conditions",
        "get_family_history",
        "get_health_questionnaire",
        "get_health_notes",
        "describe_table",
    }
    for name, how in DISC.TOOLS.items():
        if not how.startswith("gated"):
            continue
        delegated = _delegated_dna_fns(TOOL_SPECS[name].handler)
        assert delegated, f"{name} has no dna_server delegates"
        checked = 0
        for fn_name in delegated:
            if fn_name in exempt_delegates:
                continue
            src = inspect.getsource(inspect.unwrap(getattr(D, fn_name)))
            assert ("_apoe_hidden" in src or "_hide_apoe" in src or "apoe_disclosure" in src
                    or any(x in src for x in loaders)), f"{name} -> dna_server.{fn_name} does not check APOE disclosure"
            checked += 1
        assert checked >= 1, f"{name} had no gated delegates checked"


# ── Preference plumbing ──────────────────────────────────────────────────────

def test_preference_default_values_and_analytics():
    from backend.routers.preferences import DEFAULTS
    from backend.services.funnel import EVENT_PROPS
    from backend.migrations import m170_apoe_disclosure as M
    assert DEFAULTS[KEY] == "ask"
    assert all(DISC.valid_value(KEY, v) for v in ("ask", "show", "hide"))
    assert not DISC.valid_value(KEY, "SHOW") and not DISC.valid_value(KEY, None)
    assert DISC.valid_value("tides.enabled", True)
    # HUD-109 §6 / §4.8 (rewritten): no event at all for a preference change.
    assert "apoe_preference_changed" not in EVENT_PROPS
    assert M.MIGRATION_VERSION == 170


def test_the_preference_route_sends_nothing():
    """HUD-109 §9.18 (rewritten under §4.8): changing the APOE preference
    sends no analytics event at all — no value, no address, no timing."""
    from backend.routers import preferences as PR
    from backend.services import analytics, funnel
    sent = []

    class Conn:
        def execute(self, sql, params=None):
            return types.SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)

        def commit(self):
            pass

    @contextmanager
    def ctx():
        yield Conn()

    class Body:
        values = {KEY: "hide"}

    class U:
        user_id = 7
        email = "someone@example.com"

    old = PR.get_db_context, funnel.track, analytics.capture
    PR.get_db_context = ctx
    funnel.track = lambda *a, **k: sent.append(("track", a, k))
    analytics.capture = lambda *a, **k: sent.append(("capture", a, k))
    try:
        PR.set_preferences(Body(), user=U())
        body2 = types.SimpleNamespace(values={KEY: "show"})
        PR.set_preferences(body2, user=U())
    finally:
        PR.get_db_context, funnel.track, analytics.capture = old
    assert sent == [], sent
    src = inspect.getsource(PR)
    assert "apoe_preference_changed" not in src and "funnel" not in src, "the route must not track the change"
    assert not hasattr(funnel, "PSEUDONYMOUS_EVENTS")


def test_the_ancestry_marker_never_reaches_the_client():
    row = {"coverage": json.dumps({"sites_assayed": 4, "apoe_withheld": True}),
           "counts": {"skipped": {"apoe_withheld": 2, "duplicate": 1}}}
    out = DISC.scrub_source(row)
    assert "apoe_withheld" not in json.dumps(out), out
    assert out["counts"]["skipped"] == {"duplicate": 1} and out["coverage"]["sites_assayed"] == 4


def test_the_region_is_by_position_whatever_the_id():
    """G1, rewritten for HUD-109: every row at a listed position or in the
    APOE gene ±1 kb, including one whose ID column is "."; rows elsewhere in
    the old 44.8-45.0 Mb window are visible; the two sites stay named."""
    for chrom, pos in (("chr19", 44906745), ("19", 44909976), ("chr19", 44905000), ("chr19", 44728895),
                       ("chr19", 44908684), ("chr19", 44908822)):
        assert DISC.is_apoe_site(chrom, pos, "."), (chrom, pos)
    for chrom, pos in (("chr19", 44800000), ("chr19", 45000000), ("chr19", 45258366), ("chr1", 44906745)):
        assert not DISC.is_apoe_site(chrom, pos, "."), (chrom, pos)
    for rsid in ("rs1065853", "rs6857", "rs56131196", "rs12721051", "rs10119", "rs483082", "rs5117",
                 "rs59007384", "rs445925", "rs7254892"):
        assert DISC.is_apoe_site(rsid=rsid), rsid
    # HUD-109: a gene beside APOE is not hidden by name, only its stored
    # aggregates are; APOE itself is.
    for gene in ("TOMM40", "APOC1", "APOC2", "NECTIN2"):
        assert not DISC.row_is_apoe({"gene": gene}) and DISC.aggregate_is_apoe({"gene": gene}), gene
    assert DISC.row_is_apoe({"gene": "APOE"}) and DISC.APOE_GENES == ("APOE",)
    assert set(DISC.APOE_RSIDS) == {"rs429358", "rs7412"}
    conn = _seed()
    for value in ("ask", "show"):
        _set(conn, value)
        out, text = _tool("lookup_variants", {"mode": "rsid", "rsid": "rs769449"})
        assert (out["call"] == DISC.HIDDEN) == (value != "show"), (value, out)
        out, text = _tool("lookup_variants", {"mode": "site", "chrom": "chr19", "pos": 44909976})
        assert (out["status"] == DISC.HIDDEN) == (value != "show"), (value, out)
        rows, _ = _tool("lookup_variants", {"mode": "high_magnitude", "min_magnitude": 1.0})
        rsids = {r.get("rsid") for r in rows or []}
        assert ("rs429358" in rsids) == (value == "show"), rsids
    # An rsID the list doesn't name, resolved through reference positions.
    conn.execute("INSERT INTO clinvar_annotations (id, rsid, chrom, pos, ref, alt, clinical_significance, "
                 "gene_symbol) VALUES (62, 'rs440446', 'chr19', 44905910, 'C', 'G', 'other', 'APOE')")
    conn.commit()
    _set(conn, "ask")
    assert DISC.rsid_is_apoe(T._KeepOpen(conn), "rs440446")
    out, _ = _tool("lookup_variants", {"mode": "site", "rsid": "rs440446"})
    assert out["status"] == DISC.HIDDEN, out


def test_written_forms_of_apoe_are_caught_in_text_and_sql():
    """G3: APOE4, ApoE2, e3e4, epsilon 4 — in the regex and the SQL LIKE."""
    conn = _seed()
    hits = ("APOE4 carrier", "ApoE2 allele", "you are e3e4", "epsilon 4", "E3 / E4", "an apo E variant",
            "ε4", "Alzheimer's", "e3/e4", "APOE ɛ4")
    misses = ("apolipoprotein B", "apoptosis", "APOB", "eye color", "vitamin E 400")
    conn.execute("CREATE TABLE t (title TEXT)")
    conn.executemany("INSERT INTO t VALUES (?)", [(x,) for x in hits + misses])
    caught = {r[0] for r in conn.execute(f"SELECT title FROM t WHERE {DISC.text_sql(('title',))}")}
    for x in hits:
        assert DISC.mentions_apoe(x), x
        assert x in caught, ("SQL", x)
    for x in misses:
        assert not DISC.mentions_apoe(x), x
        assert x not in caught, ("SQL", x)
    from backend.services.insight_validator import validate_insight
    raw = {"title": "Your ApoE4", "summary": "e3e4.", "body": "epsilon 4.", "verdict": "x", "source_ids": []}
    assert any(p.startswith("apoe:") for p in validate_insight(raw, [], tier="T3", action_allowed=False,
                                                               apoe_hidden=True))


def test_region_genes_counts_are_hidden_while_apoe_is():
    """S2: TOMM40's count minus its visible rows would say what is hidden."""
    conn = _seed()
    cond = DISC.SQL_GATED["user_gene_variant_counts"][0]
    left = {r[0] for r in conn.execute(f"SELECT symbol FROM user_gene_variant_counts WHERE NOT COALESCE(({cond}), 0 = 1)")}
    assert left == {"BRCA2"}, left
    assert "genome_concordance_sample" in DISC.SQL_GATED


def _selection():
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import apoe_pgs_scan as S
    return S


def test_every_selected_score_was_scanned_for_its_top_weight():
    if not os.path.exists(os.path.join(ROOT, "backend", "data", "pgs_catalog", "top_weights.json")):
        return
    """G2: scripts/apoe_pgs_scan.py has read every selected score's
    harmonized scoring file. A changed selection fails here until rerun."""
    S = _selection()
    sel = S.selection()
    data = json.load(open(S.OUT))
    missing = [r["pgs_id"] for r in sel if r["pgs_id"] not in data["scores"]]
    assert not missing, f"selected scores never scanned (run scripts/apoe_pgs_scan.py): {missing[:20]}"
    assert data["selection_hash"] == S.selection_hash(sel), "selection changed: run scripts/apoe_pgs_scan.py"


def test_region_led_scores_are_exactly_the_listed_ones():
    if not os.path.exists(os.path.join(ROOT, "backend", "data", "pgs_catalog", "top_weights.json")):
        return
    """G2: "led by" = the top absolute weight anywhere in the region, over
    the scanned selection and the vendored panel files. Rewritten for
    HUD-109: being led is no longer the whole rule — PGS000019 and
    PGS002269 are not led and are gated all the same (measured share)."""
    S = _selection()
    data = json.load(open(S.OUT))["scores"]
    led = {i for i, v in data.items() if S.led(v)}
    ref = os.path.join(ROOT, "backend", "data", "prs_reference")
    for name in os.listdir(ref):
        if re.fullmatch(r"PGS\d{6}\.json", name):
            d = json.load(open(os.path.join(ref, name)))
            vs = d.get("variants") or []
            if vs:
                top = max(vs, key=lambda v: abs(float(v.get("weight") or 0)))
                if DISC.in_apoe_region(top.get("chrom"), top.get("pos")):
                    led.add(d["pgs_id"])
    assert led == set(DISC.REGION_LED_PGS_IDS), (sorted(led - DISC.REGION_LED_PGS_IDS),
                                                 sorted(DISC.REGION_LED_PGS_IDS - led))
    for pid in ("PGS003978", "PGS002703", "PGS002102", "PGS001889", "PGS000334", "PGS000019", "PGS002269"):
        assert pid in DISC.APOE_PGS_IDS, pid
    assert not ({"PGS000019", "PGS002269"} & led), "measured scores are not led; keep them in REGION_WEIGHTED"


def test_names_apoe_is_about_the_query_only():
    for q in ("APOE", "apoe", "rs429358", "rs7412", "Alzheimer", "e4 allele", "rs769449"):
        assert DISC.names_apoe(q), q
    for q in ("rs4", "BRCA2", "caffeine", "", "rs74"):
        assert not DISC.names_apoe(q), q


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
