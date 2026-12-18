#!/usr/bin/env python3
"""Prior versus phenotype: the concordance rules and the map's shape.

    .venv/bin/python backend/services/test_prior_phenotype.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import prior_phenotype as PP  # noqa: E402


def _obs(values, low=None, high=5.0):
    return [{"value": v, "low": low, "high": high, "date": f"2026-0{i+1}-01"} for i, v in enumerate(values)]


def test_rules():
    assert PP.classify("high", _obs([3, 3.5, 4]), "higher")[0] == "discordant-high"
    assert PP.classify("low", _obs([6, 6.5, 7]), "higher")[0] == "discordant-low"
    assert PP.classify("high", _obs([6, 6.5, 7]), "higher")[0] == "concordant"
    assert PP.classify("low", _obs([3, 3.5, 4]), "higher")[0] == "concordant"
    assert PP.classify("high", _obs([3, 3.5]), "higher")[0] == "insufficient-data", "two readings is not three"
    assert PP.classify(None, _obs([3, 3.5, 4]), "higher")[0] == "insufficient-data"
    assert PP.classify("high", _obs([3, 3.5, 4], high=None), "higher")[0] == "insufficient-data", "no range, no judgement"
    # Only the last three decide: an old abnormal value does not keep a discordance alive.
    assert PP.classify("high", _obs([7, 3, 3.5, 4]), "higher")[0] == "discordant-high"
    assert PP.classify("mid", _obs([3, 3.5, 4]), "higher")[0] == "concordant"


def test_levels_trend_framing():
    assert PP.prior_level_from_percentile(95) == "high" and PP.prior_level_from_percentile(5) == "low"
    assert PP.prior_level_from_percentile(50) == "mid" and PP.prior_level_from_percentile(None) is None
    assert PP.trend_of([1, 1.2]) == "rising" and PP.trend_of([1, 0.8]) == "falling" and PP.trend_of([1, 1.05]) == "flat"
    assert "monitor" in PP.FRAMING["discordant-high"] and "not the genes" in PP.FRAMING["discordant-low"]


def test_map_shape():
    cfg = PP.load_map()
    keys = {e["key"] for e in cfg["entries"]}
    for k in (
        "ugt1a1_bilirubin", "slco1b1_lipids", "lpa_variants", "mthfr_homocysteine",
        "pnpla3_liver", "vitd_variants",
        "ldl_prs", "cad_prs", "sbp_prs", "t2d_prs", "bmi_prs", "af_prs", "hfe", "glaucoma_prs", "vte", "migraine_prs",
    ):
        assert k in keys, k
    hfe = next(e for e in cfg["entries"] if e["key"] == "hfe")
    assert {s["rsid"] for s in hfe["prior"]["sites"]} == {"rs1800562", "rs1799945"}
    assert {o["canonical_id"] for o in hfe["observed"]} == {"ferritin", "transferrin_saturation"}
    assert PP.entries_for_biomarker("ldl_cholesterol")[0]["key"] in ("slco1b1_lipids", "ldl_prs")
    assert any(e["key"] == "ldl_prs" for e in PP.entries_for_biomarker("ldl_cholesterol"))
    assert any(e["key"] == "ugt1a1_bilirubin" for e in PP.entries_for_biomarker("bilirubin"))
    assert any(e["key"] == "mthfr_homocysteine" for e in PP.entries_for_biomarker("homocysteine"))
    assert PP.entries_for_pgs("PGS000061")[0]["key"] == "ldl_prs"


def test_pgx_min_copies_and_context_only():
    """Verify PharmCAT PGx priors, depth backing, multiallelic risk-allele
    counting end-to-end through site_calls, min_copies/require_site_min,
    positive_only, date-grouped multi-analyte panels, strand ambiguity,
    medication overlay framing, and context_only markers."""
    import json
    import sqlite3
    # Multiallelic ALT matching & fail-closed on missing alt / partial no-call
    assert PP._count_risk_copies({"genotype": "0/1", "alt": "A"}, "A") == 1
    assert PP._count_risk_copies({"genotype": "0/1", "alt": "C"}, "A") == 0
    assert PP._count_risk_copies({"genotype": "1/2", "alt": "C,A"}, "A") == 1
    assert PP._count_risk_copies({"genotype": "1/1", "alt": "A"}, "A") == 2
    assert PP._count_risk_copies({"genotype": "0/1"}, "A") is None, "must fail closed without alt"
    assert PP._count_risk_copies({"genotype": "./1", "alt": "A"}, "A") is None, "partial no-call must fail closed"

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.create_function("now", 0, lambda: "2026-11-25")
    conn.executescript("""
        CREATE TABLE pharmcat_diplotypes (user_id INTEGER, gene TEXT, diplotype TEXT, phenotype TEXT,
            status TEXT, n_positions_missing INTEGER DEFAULT 0, missing_depth_ok INTEGER DEFAULT 1);
        CREATE TABLE prs_scores (user_id INTEGER, pgs_id TEXT, percentile REAL, calibrated INTEGER,
            evidence_tier TEXT, ancestry_method TEXT, coverage REAL, apoe_excluded INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, rsid TEXT, ref TEXT,
            alt TEXT, genotype TEXT, zygosity TEXT, depth INTEGER, genotype_quality INTEGER, call_confidence TEXT,
            call_origin TEXT, allele_balance REAL, assay TEXT, no_call_reason TEXT, strand_ambiguous INTEGER);
        CREATE TABLE user_locus_depth (user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER,
            call_status TEXT, gq INTEGER, filter TEXT, source TEXT);
        CREATE TABLE genome_sources (id INTEGER PRIMARY KEY, user_id INTEGER, kind TEXT, vendor TEXT, chip TEXT,
            is_primary INTEGER, coverage TEXT, counts TEXT, build_in TEXT, imported_at TEXT);
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            canonical_id TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL, unresolved TEXT);
        CREATE TABLE prior_phenotype_status (user_id INTEGER, entry_key TEXT, prior_label TEXT, prior_type TEXT,
            prior_value TEXT, prior_percentile REAL, prior_tier TEXT, prior_available INTEGER, observed TEXT,
            latest_observed TEXT, trend TEXT, status TEXT, rule TEXT, framing TEXT, map_version TEXT,
            evaluated_at TEXT, apoe_excluded INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, entry_key, apoe_excluded));
        INSERT INTO pharmcat_diplotypes VALUES
            (1, 'UGT1A1', '*28/*28', 'Poor Metabolizer', 'called', 0, 1),
            (1, 'SLCO1B1', '*1/*15', 'Decreased Function', 'called', 0, 1),
            (2, 'UGT1A1', '*1/*1', 'Normal Metabolizer', 'called', 0, 1),
            (2, 'SLCO1B1', '*1/*1', 'Normal Function', 'called', 0, 1),
            -- User 3: unconfirmed --missing-to-ref normal SLCO1B1 + ambiguous UGT1A1 + UGT1A1 intermediate
            (3, 'SLCO1B1', '*1/*1', 'Normal Function', 'called', 5, 0),
            (3, 'UGT1A1', '*1/*28', 'Intermediate Metabolizer', 'called', 0, 1),
            -- User 4: compound ambiguous PharmCAT phenotype
            (4, 'UGT1A1', '*1/*28', 'Normal Metabolizer; Poor Metabolizer', 'called', 0, 1),
            (4, 'SLCO1B1', '*1/*15', 'Decreased Function', 'called', 0, 1);

        -- User 1:
        --   MTHFR C677T 1/1 but NON-RISK ALT 'C' (G>C, risk is A) -> must count 0 copies!
        --   HFE C282Y/H63D biallelic (1 + 1, C282Y >= 1) -> high!
        --   PNPLA3 I148M het (1 copy) -> high!
        --   LPA 0 copies (hom_ref via depth) -> positive_only so available=False!
        INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, depth) VALUES
            (1, 'chr1', 11796321, 'rs1801133', 'G', 'C', '1/1', 30),
            (1, 'chr6', 26092913, 'rs1800562', 'G', 'A', '0/1', 30),
            (1, 'chr6', 26090951, 'rs1799945', 'C', 'G', '0/1', 30),
            (1, 'chr22', 43928847, 'rs738409', 'C', 'G', '0/1', 30);
        INSERT INTO user_locus_depth (user_id, chrom, pos, depth) VALUES
            (1, 'chr6', 160589086, 30),
            (1, 'chr6', 160540105, 30),
            (1, 'chr19', 19268740, 30),
            (1, 'chr19', 54173068, 30),
            (1, 'chr4', 87310240, 30),
            (1, 'chr4', 87310241, 30);

        -- User 2: HFE H63D/H63D without C282Y -> must be LOW (not biallelic C282Y risk)
        INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, depth) VALUES
            (2, 'chr6', 26090951, 'rs1799945', 'C', 'G', '1/1', 30);
        INSERT INTO user_locus_depth (user_id, chrom, pos, depth) VALUES
            (2, 'chr6', 26092913, 30),
            (3, 'chr2', 233759924, 30),
            (3, 'chr12', 21178615, 30),
            (4, 'chr2', 233759924, 30),
            (4, 'chr6', 160589086, 30),
            (4, 'chr6', 160540105, 30),
            (4, 'chr1', 11796321, 30),
            (4, 'chr22', 43928847, 30),
            (4, 'chr19', 19268740, 30),
            (4, 'chr19', 54173068, 30),
            (4, 'chr4', 87310240, 30),
            (4, 'chr4', 87310241, 30),
            (4, 'chr6', 26092913, 30),
            (4, 'chr6', 26090951, 30);

        -- User 5: array genome with strand-ambiguous palindromic PNPLA3 C/G
        INSERT INTO genome_sources (user_id, kind, vendor, is_primary) VALUES (5, 'array', '23andMe', 1);
        INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, assay, strand_ambiguous) VALUES
            (5, 'chr22', 43928847, 'rs738409', 'C', 'G', '0/1', 'array', 1);

        -- User 1 labs on ONE draw date:
        --   Bilirubin HIGH, ALT HIGH (also tests context_only), AST normal, GGT normal
        --   LDL-C HIGH, non-HDL normal (same draw! must NOT mask LDL-C as discordant-high!)
        --   Ferritin HIGH, TSAT normal (same draw! must NOT mask ferritin as discordant-high!)
        INSERT INTO blood_test_reports VALUES (10, 1, '2026-11-01');
        INSERT INTO blood_test_results (report_id, biomarker_name, canonical_id, value, unit, reference_low, reference_high) VALUES
            (10, 'Bilirubin', 'bilirubin', 36.0, 'umol/L', 0.0, 21.0),
            (10, 'ALT', 'alt', 65.0, 'U/L', 0.0, 41.0),
            (10, 'AST', 'ast', 22.0, 'U/L', 0.0, 40.0),
            (10, 'GGT', 'ggt', 24.0, 'U/L', 0.0, 60.0),
            (10, 'LDL Cholesterol', 'ldl_cholesterol', 4.1, 'mmol/L', 0.0, 3.0),
            (10, 'Non-HDL Cholesterol', 'non_hdl_cholesterol', 2.8, 'mmol/L', 0.0, 3.4),
            (10, 'Ferritin', 'ferritin', 450.0, 'ug/L', 30.0, 300.0),
            (10, 'Transferrin Saturation', 'transferrin_saturation', 35.0, '%', 15.0, 45.0),
            (10, 'Homocysteine', 'homocysteine', 9.2, 'umol/L', 0.0, 15.0);

        -- User 4 labs: SLCO1B1 *1/*15 with CONTROLLED (normal) LDL-C -> must stay concordant/actionable, NEVER discordant-high
        INSERT INTO blood_test_reports VALUES (40, 4, '2026-11-01');
        INSERT INTO blood_test_results (report_id, biomarker_name, canonical_id, value, unit, reference_low, reference_high) VALUES
            (40, 'LDL Cholesterol', 'ldl_cholesterol', 2.1, 'mmol/L', 0.0, 3.0);
    """)

    class C:
        def execute(self, sql, params=()):
            return conn.execute(sql.replace("COALESCE(apoe_excluded, false)", "COALESCE(apoe_excluded, 0)"), params)
        def commit(self):
            conn.commit()

    full = PP.load_map()
    subset_keys = ("ugt1a1_bilirubin", "slco1b1_lipids", "lpa_variants", "mthfr_homocysteine", "pnpla3_liver", "hfe")
    subset = {**full, "entries": [e for e in full["entries"] if e["key"] in subset_keys]}
    old_map = PP.load_map
    PP.load_map = lambda: subset
    try:
        PP.run_stage(C(), 1)
        PP.run_stage(C(), 4)
    finally:
        PP.load_map = old_map

    rows = {r["entry_key"]: dict(r) for r in conn.execute("SELECT * FROM prior_phenotype_status WHERE user_id = 1").fetchall()}
    ugt = rows["ugt1a1_bilirubin"]
    ugt_val = json.loads(ugt["prior_value"])
    ugt_lat = json.loads(ugt["latest_observed"])
    assert ugt["status"] == "concordant", ugt
    assert ugt_val["pgx"]["diplotype"] == "*28/*28" and ugt_val["kind"] == "explains" and ugt_val["level"] == "high"
    assert ugt_val["observation_count"] == 1, "ALT context_only must not enter judged_all"
    assert ugt_lat["ALT"]["context_only"] is True and ugt_lat["total bilirubin"]["value"] == 36.0

    # SLCO1B1 *1/*15 + elevated LDL-C + normal non-HDL on same draw -> concordant with medication framing
    slco = rows["slco1b1_lipids"]
    slco_val = json.loads(slco["prior_value"])
    assert slco["status"] == "concordant" and slco_val["pgx"]["diplotype"] == "*1/*15"
    assert slco_val["kind"] == "medication" and slco_val["level"] == "high"
    assert "pharmacogenomic relevance" in slco["framing"]

    # MTHFR non-risk multiallelic ALT 'C' (1/1) must count 0 copies -> level='low' end-to-end!
    mthfr = rows["mthfr_homocysteine"]
    mthfr_val = json.loads(mthfr["prior_value"])
    assert mthfr["status"] == "concordant" and mthfr_val["level"] == "low"
    assert mthfr_val["sites"][0]["copies"] == 0 and mthfr_val["sites"][0]["alleles"] == "C/C", mthfr_val

    # HFE biallelic C282Y/H63D + ferritin HIGH + TSAT normal on same draw -> concordant (NOT discordant-high!)
    hfe = rows["hfe"]
    hfe_val = json.loads(hfe["prior_value"])
    assert hfe["status"] == "concordant" and hfe_val["level"] == "high", hfe
    assert hfe_val["sites"][0]["alleles"] == "G/A", hfe_val

    # PNPLA3 + ALT HIGH, AST/GGT normal on ONE draw date (consecutive=2) -> insufficient-data (NOT discordant-high!)
    pnpla3 = rows["pnpla3_liver"]
    assert pnpla3["status"] == "insufficient-data" and pnpla3["prior_tier"] == "T2", pnpla3

    # LPA positive_only: 0 copies must stay unavailable (never discordant-low!)
    lpa = rows["lpa_variants"]
    assert not lpa["prior_available"] and lpa["status"] == "insufficient-data", lpa

    # User 4: SLCO1B1 *1/*15 with controlled/normal LDL-C must stay concordant (never discordant-high!)
    rows4 = {r["entry_key"]: dict(r) for r in conn.execute("SELECT * FROM prior_phenotype_status WHERE user_id = 4").fetchall()}
    assert rows4["slco1b1_lipids"]["status"] == "concordant", rows4["slco1b1_lipids"]
    # User 4: compound ambiguous UGT1A1 ('Normal Metabolizer; Poor Metabolizer') must NOT promote to T1 high
    assert not rows4["ugt1a1_bilirubin"]["prior_available"], rows4["ugt1a1_bilirubin"]

    # Cross-user isolation & edge cases via prior_for:
    spec_by_key = {e["key"]: e["prior"] for e in subset["entries"]}
    p2_ugt = PP.prior_for(C(), 2, spec_by_key["ugt1a1_bilirubin"])
    assert p2_ugt["available"] is True and p2_ugt["level"] == "low" and p2_ugt["value"]["pgx"]["diplotype"] == "*1/*1"
    # User 2: SLCO1B1 *1/*1 on positive_only entry -> available=False (never discordant-low)
    p2_slco = PP.prior_for(C(), 2, spec_by_key["slco1b1_lipids"])
    assert p2_slco["available"] is False and p2_slco["level"] is None, p2_slco
    # User 2: HFE H63D/H63D without C282Y -> level='low'
    p2_hfe = PP.prior_for(C(), 2, spec_by_key["hfe"])
    assert p2_hfe["available"] is True and p2_hfe["level"] == "low", p2_hfe
    # User 3: unconfirmed --missing-to-ref SLCO1B1 normal & UGT1A1 Intermediate Metabolizer
    p3_slco = PP.prior_for(C(), 3, spec_by_key["slco1b1_lipids"])
    assert p3_slco["available"] is False and "pgx" not in p3_slco["value"], p3_slco
    p3_ugt = PP.prior_for(C(), 3, spec_by_key["ugt1a1_bilirubin"])
    assert p3_ugt["available"] is False and "pgx" not in p3_ugt["value"], p3_ugt
    # User 5: strand-ambiguous palindromic array PNPLA3 must NOT promote
    p5_pnpla3 = PP.prior_for(C(), 5, spec_by_key["pnpla3_liver"])
    assert p5_pnpla3["available"] is False and p5_pnpla3["value"]["sites"][0].get("strand_ambiguous") is True, p5_pnpla3


def test_history_reads_the_real_columns():
    """HUD-139: _history selected a diagnosed_date column the table never had.
    Build the table from database.py's own DDL so the query runs against it."""
    import re
    import sqlite3
    src = (Path(__file__).resolve().parent.parent / "database.py").read_text()
    ddl = re.search(r"CREATE TABLE IF NOT EXISTS personal_medical_history \((.*?)\n        \);", src, re.S).group(1)
    ddl = re.sub(r"--[^\n]*", "", ddl).replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(f"CREATE TABLE personal_medical_history ({ddl}, user_id INTEGER)")
    conn.execute("INSERT INTO personal_medical_history (user_id, condition, diagnosed_year) VALUES (1, 'Venous thromboembolism', 2019)")
    conn.execute("INSERT INTO personal_medical_history (user_id, condition, diagnosed_year) VALUES (1, 'Venous thromboembolism', NULL)")
    conn.execute("INSERT INTO personal_medical_history (user_id, condition, diagnosed_year) VALUES (2, 'Venous thromboembolism', 2001)")
    conn.execute("INSERT INTO personal_medical_history (user_id, condition, diagnosed_year) VALUES (1, 'Asthma', 2000)")
    spec = {"source": "history", "condition": "venous thromboembolism", "label": "VTE history"}
    obs = PP._read(conn, 1, spec)
    assert sorted(o["date"] for o in obs) == ["", "2019-01-01"], obs
    assert all(o["value"] == 1.0 for o in obs)
    assert PP._read(conn, 3, spec) == [], "another user's rows must not leak"
    assert [o["date"] for o in PP.observations_for(conn, 1, spec)] != [], "the failure used to be swallowed into []"
    assert "user_email TEXT" in ddl, "user_id comes from m099, which adds it to every table with user_email"


def test_history_is_a_fact_not_a_reading():
    """HUD-139: a diagnosis next to normal D-dimers must not read as 'measurements normal'."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE personal_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, condition TEXT, diagnosed_year INTEGER)")
    conn.execute("INSERT INTO personal_medical_history (user_id, condition, diagnosed_year) VALUES (1, 'venous thromboembolism', 2019)")
    obs = PP._read(conn, 1, {"source": "history", "condition": "venous thromboembolism"})
    ddimer = _obs([0.2, 0.2, 0.2], low=0, high=0.5)
    high = {"available": True, "level": "high"}
    # What run_stage feeds judge: history is left out of the readings.
    assert PP.judge(high, ddimer, False, "higher")[0] == "discordant-high"
    assert PP.judge(high, ddimer, True, "higher") == ("concordant", "prior high; diagnosis on record")
    assert PP.judge({"available": False, "level": None}, [], True, "higher")[0] == "insufficient-data"
    assert obs and obs[0]["unit"] == "diagnosis"


def test_tenancy_errors_are_recognized_and_reraised():
    """HUD-491: `_is_tenancy_error` imported db_context from the wrong package,
    the ImportError was swallowed, and it answered False for everything. So a
    query refused for want of a principal was treated as "no data"."""
    from backend.services import db_context
    for exc in (db_context.NoDbContext("x"), db_context.PrincipalChanged("x"), db_context.PrincipalConflict("x")):
        assert PP._is_tenancy_error(exc) is True, type(exc).__name__
    assert PP._is_tenancy_error(RuntimeError("relation does not exist")) is False

    class Refusing:
        def __init__(self, exc):
            self.exc = exc

        def execute(self, sql, params=None):
            raise self.exc

    try:
        PP._run_pgx_query(Refusing(db_context.NoDbContext("no principal")), "SELECT 1", 1, "CYP2D6")
        raise AssertionError("a tenancy error was swallowed")
    except db_context.NoDbContext:
        pass
    # An ordinary failure is still not an outage: reported as not-ok, no raise.
    ok, row = PP._run_pgx_query(Refusing(RuntimeError("relation does not exist")), "SELECT 1", 1, "CYP2D6")
    assert ok is False and row is None, (ok, row)

    # observations_for: the same rule, with and without savepoints.
    spec = {"source": "blood", "canonical_id": "ldl_cholesterol"}
    for exc in (db_context.NoDbContext("x"), db_context.PrincipalChanged("x")):
        try:
            PP.observations_for(Refusing(exc), 1, spec)
            raise AssertionError("observations_for swallowed a tenancy error")
        except type(exc):
            pass
    assert PP.observations_for(Refusing(RuntimeError("relation does not exist")), 1, spec) == []
    import inspect
    assert "try:" not in inspect.getsource(PP._is_tenancy_error), "no try may hide a failure in the tenancy check"


class _OnlyFails:
    """Raises `exc` on statements containing `needle`; records the rest."""
    def __init__(self, needle, exc):
        self.needle, self.exc, self.sql = needle, exc, []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if self.needle in sql:
            raise self.exc

        class R:
            def fetchone(self_inner):
                return None

            def fetchall(self_inner):
                return []
        return R()


def test_tenancy_error_on_the_query_is_reraised():
    """Each raise site on its own (qa-engineer, HUD-491): a fake that fails
    everything lets one site cover for the other."""
    from backend.services import db_context
    conn = _OnlyFails("FROM pharmcat", db_context.NoDbContext("no principal"))
    try:
        PP._run_pgx_query(conn, "SELECT 1 FROM pharmcat_diplotypes", 1, "CYP2D6")
        raise AssertionError("swallowed")
    except db_context.NoDbContext:
        pass
    assert conn.sql[0].startswith("SAVEPOINT") and len(conn.sql) == 2, conn.sql
    assert not any("ROLLBACK TO SAVEPOINT" in q for q in conn.sql), conn.sql

    conn = _OnlyFails("FROM blood", db_context.PrincipalChanged("x"))
    try:
        PP.observations_for(conn, 1, {"source": "blood", "canonical_id": "ldl_cholesterol"})
        raise AssertionError("observations_for swallowed it under a savepoint")
    except db_context.PrincipalChanged:
        pass
    assert not any("ROLLBACK TO SAVEPOINT" in q for q in conn.sql), conn.sql


def test_tenancy_error_on_the_savepoint_is_reraised():
    from backend.services import db_context
    conn = _OnlyFails("SAVEPOINT prior_pgx", db_context.NoDbContext("no principal"))
    try:
        PP._run_pgx_query(conn, "SELECT 1 FROM pharmcat_diplotypes", 1, "CYP2D6")
        raise AssertionError("swallowed")
    except db_context.NoDbContext:
        pass
    assert conn.sql == ["SAVEPOINT prior_pgx"], conn.sql   # the SELECT never ran
    # A connection that simply has no savepoints still runs the query.
    conn = _OnlyFails("SAVEPOINT prior_pgx", RuntimeError("no savepoints here"))
    ok, row = PP._run_pgx_query(conn, "SELECT 1 FROM pharmcat_diplotypes", 1, "CYP2D6")
    assert ok is True and row is None and len(conn.sql) == 2, (ok, row, conn.sql)


def test_liver_prior_four_genes_and_callable_blocks():
    """HUD-507: pnpla3_liver includes PNPLA3, TM6SF2, MBOAT7 (REF='T' risk,
    min_copies=2), and protective HSD17B13 TA insertion, backed by
    user_callable_blocks ranges."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, rsid TEXT, ref TEXT,
            alt TEXT, genotype TEXT, zygosity TEXT, depth INTEGER, genotype_quality INTEGER, call_confidence TEXT,
            call_origin TEXT, allele_balance REAL, assay TEXT, no_call_reason TEXT, strand_ambiguous INTEGER);
        CREATE TABLE user_locus_depth (user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER,
            call_status TEXT, gq INTEGER, filter TEXT, source TEXT);
        CREATE TABLE user_callable_blocks (user_id INTEGER, chrom TEXT, start_pos INTEGER, end_pos INTEGER,
            min_depth INTEGER, gq INTEGER, call_status TEXT, filter TEXT, source TEXT);
        CREATE TABLE genome_sources (id INTEGER PRIMARY KEY, user_id INTEGER, kind TEXT, vendor TEXT, chip TEXT,
            is_primary INTEGER, coverage TEXT, counts TEXT, build_in TEXT, imported_at TEXT);

        -- User 10: all 4 sites covered via callable blocks; PNPLA3 C/C, TM6SF2 C/C,
        -- MBOAT7 het T/C (1 copy of risk REF T, below min_copies=2), HSD17B13 het T/TA (protective).
        -- Must resolve as available=True, level='low' (NOT high, NOT insufficient-data!).
        INSERT INTO user_callable_blocks VALUES
            (10, 'chr22', 43928000, 43929000, 38, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (10, 'chr19', 19268000, 19269000, 40, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (10, 'chr19', 54172000, 54174000, 35, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (10, 'chr4',  87310000, 87311000, 42, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block');
        INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity, depth) VALUES
            (10, 'chr19', 54173068, 'rs641738', 'T', 'C', '0/1', 'heterozygous', 35),
            (10, 'chr4',  87310240, 'rs72613567', 'T', 'TA', '0/1', 'heterozygous', 42);

        -- User 11: TM6SF2 E167K het (1 risk copy) -> level='high'
        INSERT INTO user_callable_blocks VALUES
            (11, 'chr22', 43928000, 43929000, 38, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (11, 'chr19', 54172000, 54174000, 35, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (11, 'chr4',  87310000, 87311000, 42, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block');
        INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity, depth) VALUES
            (11, 'chr19', 19268740, 'rs58542926', 'C', 'T', '0/1', 'heterozygous', 33),
            (11, 'chr19', 54173068, 'rs641738', 'T', 'C', '1/1', 'homozygous_alt', 35);

        -- User 12: MBOAT7 hom_ref T/T (2 copies of GRCh38 REF risk allele T) -> level='high'
        INSERT INTO user_callable_blocks VALUES
            (12, 'chr22', 43928000, 43929000, 38, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (12, 'chr19', 19268000, 19269000, 40, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (12, 'chr19', 54172000, 54174000, 35, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (12, 'chr4',  87310000, 87311000, 42, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block');
    """)

    spec = next(e["prior"] for e in PP.load_map()["entries"] if e["key"] == "pnpla3_liver")
    assert [s["rsid"] for s in spec["sites"]] == ["rs738409", "rs58542926", "rs641738", "rs72613567"]

    p10 = PP.prior_for(conn, 10, spec)
    assert p10["available"] is True and p10["level"] == "low", p10
    assert p10["value"].get("protective_copies") == 1, p10
    by_rs = {s["rsid"]: s for s in p10["value"]["sites"]}
    assert by_rs["rs738409"]["status"] == "hom_ref" and by_rs["rs738409"]["copies"] == 0
    assert by_rs["rs58542926"]["status"] == "hom_ref" and by_rs["rs58542926"]["copies"] == 0
    assert by_rs["rs641738"]["copies"] == 1
    assert by_rs["rs72613567"]["copies"] == 1 and by_rs["rs72613567"].get("effect") == "protective"

    p11 = PP.prior_for(conn, 11, spec)
    assert p11["available"] is True and p11["level"] == "high", p11
    by_rs11 = {s["rsid"]: s for s in p11["value"]["sites"]}
    assert by_rs11["rs641738"]["copies"] == 0, by_rs11["rs641738"]  # MBOAT7 1/1 C/C = 0 risk REF T copies

    p12 = PP.prior_for(conn, 12, spec)
    assert p12["available"] is True and p12["level"] == "high", p12
    by_rs12 = {s["rsid"]: s for s in p12["value"]["sites"]}
    assert by_rs12["rs641738"]["status"] == "hom_ref" and by_rs12["rs641738"]["copies"] == 2

    # HSD17B13 right-aligned alt_pos (87310241 A>AA) counts as 1 protective copy;
    # wrong-base insertions (T>TG or A>AC) must count as 0.
    conn.executescript("""
        INSERT INTO user_callable_blocks VALUES
            (13, 'chr22', 43928000, 43929000, 38, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (13, 'chr19', 19268000, 19269000, 40, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (13, 'chr19', 54172000, 54174000, 35, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block'),
            (13, 'chr4',  87310000, 87311000, 42, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block');
        INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity, depth) VALUES
            (13, 'chr19', 54173068, 'rs641738', 'T', 'C', '1/1', 'homozygous_alt', 35),
            (13, 'chr4',  87310241, 'rs72613567', 'A', 'AA', '0/1', 'heterozygous', 42);
    """)
    p13 = PP.prior_for(conn, 13, spec)
    assert p13["available"] is True and p13["level"] == "low" and p13["value"].get("protective_copies") == 1, p13
    assert PP._count_risk_copies({"status": "variant", "ref": "T", "alt": "TG", "genotype": "0/1"}, "TA", "T") == 0
    assert PP._count_risk_copies({"status": "variant", "ref": "A", "alt": "AC", "genotype": "0/1"}, "TA", "T") == 0
    assert PP._count_risk_copies({"status": "variant", "ref": "TA", "alt": "TAA", "genotype": "0/1"}, "TA", "T") == 1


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
