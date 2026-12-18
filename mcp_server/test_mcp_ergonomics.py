#!/usr/bin/env python3
"""Tests for MCP latency, payload hygiene, clinical safety, and ergonomics fixes:
  1. get_pathogenic_variants uses own_clinvar() matview fast path on Postgres
     with APOE SQL gating before LIMIT, staleness fallback, narrow error
     fallback (not swallowing timeouts/QueryCanceled), rollback verification,
     input bounds, and SQLite/array support.
  2. activation.record_call / empty_result_line returns clinically accurate
     ClinVar guidance for get_pathogenic_variants (and NO_DATA when no genome).
  3. Oura daily rows in get_diary_summary, get_diary_entries, get_oura_daily,
     and single-day get_oura_{sleep,activity,readiness} omit raw_json, user_id,
     and user_email by default, and include exact raw_json when include_raw=True.
  4. _clean_pgx_html & get_pgx_profile strip HTML and decode entities without
     corrupting clinical inequalities (<, <=, >, >=, &lt;, &gt;) or HGVS (G>A),
     and stay linear-time on long whitespace/angle-bracket runs.
  5. get_prs(..., extremes_only=True) filters to scored rows at >=85 / <=15
     (excluding bools, failed coverage gate, null/withheld), orders by distance
     from 50, skips _prior_rows for non-extremes when detail=True, and reports
     n_total / n_scored / n_withheld / n_unscored explicitly.

    .venv/bin/python mcp_server/test_mcp_ergonomics.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"

import dna_server as D  # noqa: E402
from backend.routers import mcp as M  # noqa: E402
from backend.services import activation as A  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        failures.append(name)


class _Cur:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


def _sample_pathogenic_row():
    return {
        "rsid": "rs2", "chrom": "chr13", "pos": 2, "ref": "A", "alt": "G", "genotype": "0/1",
        "zygosity": "heterozygous", "depth": 35, "assay": "wgs", "genotype_quality": 99,
        "call_confidence": "high", "call_origin": "observed", "allele_balance": 0.5,
        "clinical_significance": "Pathogenic", "review_status": "reviewed by expert panel",
        "review_stars": 3, "last_evaluated": "2025-01-01", "phenotype_list": "Hereditary breast cancer",
        "gene_symbol": "BRCA2", "evidence_tier": "T1", "tier_rule": "clinvar: P/LP",
        "af_exac": None, "af_tgp": None, "af_esp": None,
    }


def test_pathogenic_variants_matview_fast_path_and_safety():
    import backend.services.genome_sources as GS
    import backend.services.genome_views as GV

    seen: list[tuple[str, tuple]] = []
    sample = [_sample_pathogenic_row()]

    class FakePgConn:
        def execute(self, sql, params=()):
            seen.append((sql, tuple(params)))
            if "gnomad_frequencies" in sql:
                return _Cur([])
            return _Cur(sample)

        def rollback(self):
            pass

        def close(self):
            pass

    saved = (D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar)
    try:
        D.get_db = lambda: FakePgConn()
        D.current_user_id = lambda: 7
        D._hide_apoe = lambda conn, rows: rows
        D._apoe_hidden = lambda conn: True
        D._on_sqlite = lambda: False
        GS.primary_source = lambda conn, uid: {"kind": "genome_bundle"}
        GV.own_clinvar = lambda: "user_clinvar_variants_own AS user_clinvar_variants"
        out = json.loads(D.get_pathogenic_variants(limit=10, min_review_stars=2))
    finally:
        D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar = saved

    check("returns finding from matview path", len(out) == 1 and out[0]["rsid"] == "rs2", out)
    first_sql, first_params = seen[0]
    check("queries user_clinvar_variants_own", "FROM user_clinvar_variants_own c" in first_sql, first_sql)
    check("selects live variant columns from v", "SELECT v.rsid, v.chrom, v.pos" in first_sql, first_sql)
    check("joins variants by primary key and user_id",
          "JOIN variants v ON v.id = c.variant_id AND v.user_id = c.user_id" in first_sql, first_sql)
    check("selects call quality columns", "v.genotype_quality" in first_sql, first_sql)
    check("applies SQL APOE gate before LIMIT when APOE hidden",
          "rs429358" in first_sql and "APOE" in first_sql and first_sql.index("APOE") < first_sql.index("LIMIT"), first_sql)
    check("binds (user_id, min_review_stars, limit) in exact order", first_params == (7, 2, 10), first_params)

    # Rejects non-integer args cleanly
    check("invalid limit returns error string", D.get_pathogenic_variants(limit="abc").startswith("Error:"))

    # Fallback on missing relation (pgcode 42P01) calls rollback() before fallback
    fallback_sql: list[str] = []
    rollbacks = {"n": 0}

    class MissingRelErr(Exception):
        pgcode = "42P01"

    class FallbackConn:
        def execute(self, sql, params=()):
            fallback_sql.append(sql)
            if "user_clinvar_variants_own" in sql:
                raise MissingRelErr("relation user_clinvar_variants_own does not exist")
            if "gnomad_frequencies" in sql:
                return _Cur([])
            return _Cur(sample)

        def rollback(self):
            rollbacks["n"] += 1

        def close(self):
            pass

    saved2 = (D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar)
    try:
        D.get_db = lambda: FallbackConn()
        D.current_user_id = lambda: 7
        D._hide_apoe = lambda conn, rows: rows
        D._apoe_hidden = lambda conn: False
        D._on_sqlite = lambda: False
        GS.primary_source = lambda conn, uid: {"kind": "genome_bundle"}
        GV.own_clinvar = lambda: "user_clinvar_variants_own AS user_clinvar_variants"
        out2 = json.loads(D.get_pathogenic_variants())
    finally:
        D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar = saved2

    check("falls back cleanly to direct variants JOIN clinvar_annotations",
          len(out2) == 1 and any("JOIN clinvar_annotations c" in s for s in fallback_sql), fallback_sql)
    check("calls rollback() before fallback query", rollbacks["n"] == 1, rollbacks)

    # Statement timeout (QueryCanceled, pgcode 57014) is NOT swallowed into slow live join
    class QueryCanceled(Exception):
        pgcode = "57014"

    class TimeoutConn:
        def execute(self, sql, params=()):
            raise QueryCanceled("canceling statement due to statement timeout")

        def rollback(self):
            pass

        def close(self):
            pass

    saved3 = (D.get_db, D.current_user_id, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar)
    raised = False
    try:
        D.get_db = lambda: TimeoutConn()
        D.current_user_id = lambda: 7
        D._apoe_hidden = lambda conn: False
        D._on_sqlite = lambda: False
        GS.primary_source = lambda conn, uid: {"kind": "genome_bundle"}
        GV.own_clinvar = lambda: "user_clinvar_variants"
        try:
            D.get_pathogenic_variants()
        except QueryCanceled:
            raised = True
    finally:
        D.get_db, D.current_user_id, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar = saved3
    check("does not swallow QueryCanceled (57014) into slow fallback", raised)

    # Stale/unrefreshed matview (0 joined rows while carried variants exist) falls back to live join
    stale_sql: list[str] = []

    class StaleMatviewConn:
        def execute(self, sql, params=()):
            stale_sql.append(sql)
            if "FROM user_clinvar_variants c" in sql:
                return _Cur([])
            if "SELECT 1 FROM variants WHERE user_id = ?" in sql:
                return _Cur([(1,)])
            if "JOIN clinvar_annotations c" in sql:
                return _Cur(sample)
            return _Cur([])

        def rollback(self):
            pass

        def close(self):
            pass

    saved4 = (D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar)
    try:
        D.get_db = lambda: StaleMatviewConn()
        D.current_user_id = lambda: 7
        D._hide_apoe = lambda conn, rows: rows
        D._apoe_hidden = lambda conn: False
        D._on_sqlite = lambda: False
        GS.primary_source = lambda conn, uid: {"kind": "genome_bundle"}
        GV.own_clinvar = lambda: "user_clinvar_variants"
        out_stale = json.loads(D.get_pathogenic_variants())
    finally:
        D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar = saved4
    check("stale/unrefreshed matview falls back to live join and returns finding",
          len(out_stale) == 1 and out_stale[0]["rsid"] == "rs2"
          and any("JOIN clinvar_annotations c" in s for s in stale_sql), out_stale)

    # Fresh matview with 0 pathogenic rows (but benign/VUS rows present) does NOT fall back
    fresh_sql: list[str] = []

    class FreshEmptyConn:
        def execute(self, sql, params=()):
            fresh_sql.append(sql)
            if "SELECT 1 FROM user_clinvar_variants c" in sql:
                return _Cur([(1,)])
            return _Cur([])

        def rollback(self):
            pass

        def close(self):
            pass

    saved5 = (D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar)
    try:
        D.get_db = lambda: FreshEmptyConn()
        D.current_user_id = lambda: 7
        D._hide_apoe = lambda conn, rows: rows
        D._apoe_hidden = lambda conn: False
        D._on_sqlite = lambda: False
        GS.primary_source = lambda conn, uid: {"kind": "genome_bundle"}
        GV.own_clinvar = lambda: "user_clinvar_variants"
        out_fresh = json.loads(D.get_pathogenic_variants())
    finally:
        D.get_db, D.current_user_id, D._hide_apoe, D._apoe_hidden, D._on_sqlite, GS.primary_source, GV.own_clinvar = saved5
    check("fresh matview with 0 pathogenic hits returns [] without running live join",
          out_fresh == [] and not any("JOIN clinvar_annotations c" in s for s in fresh_sql), fresh_sql)


def test_pathogenic_empty_result_message_end_to_end():
    from contextlib import contextmanager
    import backend.services.funnel as F

    class FakeDb:
        def __init__(self, has_val):
            self.has_val = has_val

        def execute(self, sql, params=()):
            if self.has_val is None:
                raise RuntimeError("db unavailable")
            return _Cur([{"has": self.has_val}])

    @contextmanager
    def fake_ctx(val):
        yield FakeDb(val)

    saved = (A.get_db_context, F.note_active)
    try:
        F.note_active = lambda *a, **kw: None

        A.get_db_context = lambda: fake_ctx(True)
        msg = A.record_call(59, "get_genetic_risk", {"kind": "pathogenic"}, [])
        check("has_any=True returns ClinVar-specific empty line",
              msg == A.MATCHED_NOTHING_BY_TOOL["get_genetic_risk:pathogenic"], msg)
        check("explicitly states empty list is NOT a negative result and mentions chip partial coverage",
              "NOT a negative result" in msg and "absence is not reference" in msg
              and "never conclude 'no pathogenic variants' from a chip" in msg
              and "min_review_stars=0" in msg and "wider date range" not in msg, msg)

        msg_non_empty = A.record_call(
            59, "get_genetic_risk", {"kind": "pathogenic"},
            [{"rsid": "rs2", "gene_symbol": "BRCA2", "clinical_significance": "Pathogenic"}],
        )
        check("non-empty list returns None (no empty-result line)", msg_non_empty is None, msg_non_empty)

        A.get_db_context = lambda: fake_ctx(False)
        msg_none = A.record_call(60, "get_genetic_risk", {"kind": "pathogenic"}, [])
        check("has_any=False returns NO_DATA['genome']",
              msg_none == A.NO_DATA["genome"].format(base=A._public_base()), msg_none)

        A.get_db_context = lambda: fake_ctx(None)
        msg_err = A.record_call(60, "get_genetic_risk", {"kind": "pathogenic"}, [])
        check("has_any=None (DB error) returns None", msg_err is None, msg_err)
    finally:
        A.get_db_context, F.note_active = saved


def test_oura_and_diary_raw_json_stripped_end_to_end():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE wiki_pages (id INTEGER PRIMARY KEY, title TEXT, is_daily BOOLEAN, mood TEXT,
            mode TEXT, content TEXT, created_at TEXT, updated_at TEXT, user_id INTEGER);
        CREATE TABLE wiki_blocks (id INTEGER PRIMARY KEY, page_id INTEGER, parent_block_id INTEGER,
            position INTEGER, content TEXT, user_id INTEGER);
        CREATE TABLE wiki_ai_notes (id INTEGER PRIMARY KEY, page_id INTEGER, content TEXT,
            created_at TEXT, updated_at TEXT, user_id INTEGER);
        CREATE TABLE wiki_aliases (alias TEXT, page_id INTEGER, user_id INTEGER);
        CREATE TABLE oura_daily_sleep (id TEXT, day TEXT, score INTEGER, raw_json TEXT, user_id INTEGER, user_email TEXT);
        CREATE TABLE oura_daily_activity (id TEXT, day TEXT, score INTEGER, active_calories INTEGER, raw_json TEXT, user_id INTEGER, user_email TEXT);
        CREATE TABLE oura_daily_readiness (id TEXT, day TEXT, score INTEGER, raw_json TEXT, user_id INTEGER, user_email TEXT);
        CREATE TABLE oura_sleep_sessions (id TEXT, day TEXT, bedtime_start TEXT, bedtime_end TEXT, type TEXT,
            total_sleep_duration INTEGER, awake_time INTEGER, deep_sleep_duration INTEGER, light_sleep_duration INTEGER,
            rem_sleep_duration INTEGER, restless_periods INTEGER, sleep_efficiency INTEGER, average_heart_rate REAL, lowest_heart_rate INTEGER,
            average_hrv REAL, latency INTEGER, time_in_bed INTEGER, raw_json TEXT, user_id INTEGER);
        CREATE TABLE oura_heart_rate (day TEXT, bpm INTEGER, user_id INTEGER);
        CREATE TABLE oura_tags (id TEXT, day TEXT, tag_type_code TEXT, text TEXT, timestamp TEXT, start_date TEXT, end_date TEXT, user_id INTEGER);
        CREATE TABLE oura_daily_stress (day TEXT, stress_high INTEGER, recovery_high INTEGER, day_summary TEXT, timestamp TEXT, user_id INTEGER);
        CREATE TABLE oura_daily_spo2 (user_id INTEGER, id TEXT, day TEXT, spo2_average REAL, breathing_disturbance_index REAL);
        CREATE TABLE strong_workouts (id INTEGER, date TEXT, start_time TEXT, name TEXT, duration_seconds INTEGER,
            exercise_count INTEGER, set_count INTEGER, total_volume REAL, user_id INTEGER);
        CREATE TABLE manual_workouts (id INTEGER, name TEXT, start_time TEXT, end_time TEXT, duration_seconds INTEGER,
            status TEXT, calories INTEGER, notes TEXT, user_id INTEGER);
        CREATE TABLE oura_workouts (id TEXT, day TEXT, activity TEXT, start_datetime TEXT, end_datetime TEXT,
            duration INTEGER, calories REAL, distance REAL, average_heart_rate REAL, max_heart_rate REAL,
            intensity TEXT, source TEXT, user_id INTEGER);
        CREATE TABLE supplement_definitions (id INTEGER, name TEXT, category TEXT, position INTEGER, archived_at TEXT, user_id INTEGER);
        CREATE TABLE supplement_periods (id INTEGER, definition_id INTEGER, brand TEXT, morning_dose TEXT,
            evening_dose TEXT, start_date TEXT, end_date TEXT);
        CREATE TABLE withings_measurements (date TEXT, timestamp TEXT, weight REAL, fat_ratio REAL, fat_mass REAL,
            fat_free_mass REAL, muscle_mass REAL, bone_mass REAL, hydration REAL, user_id INTEGER,
            is_outlier BOOLEAN DEFAULT FALSE);
        CREATE TABLE withings_blood_pressure (date TEXT, timestamp TEXT, systolic INTEGER, diastolic INTEGER,
            heart_rate INTEGER, user_id INTEGER);
        INSERT INTO wiki_pages VALUES (1, '2026-11-19', 1, 'good', 'markdown', 'Good day.', '2026-11-19T07:00:00', '2026-11-19T08:00:00', 1);
        INSERT INTO oura_daily_sleep VALUES ('s1', '2026-11-19', 86, '{"huge": "sleep"}', 1, 'u@example.com');
        INSERT INTO oura_daily_activity VALUES ('a1', '2026-11-19', 98, 704, '{"met": {"items": [1,2,3]}}', 1, 'u@example.com');
        INSERT INTO oura_daily_readiness VALUES ('r1', '2026-11-19', 80, '{"huge": "readiness"}', 1, 'u@example.com');
    """)

    class NoClose:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=()):
            s = sql.replace("start_time::date", "substr(start_time, 1, 10)").replace("is_daily = TRUE", "is_daily = 1")
            return self._inner.execute(s, params)

        def close(self):
            pass

    saved = (D.get_db, D.current_user_id, D._diary_location, D._gratitude_for_days, D._wiki_tool_result)
    try:
        D.get_db = lambda: NoClose(db)
        D.current_user_id = lambda: 1
        D._diary_location = lambda days: {}
        D._gratitude_for_days = lambda conn, days: {}
        D._wiki_tool_result = lambda text: text

        # End-to-end get_diary_summary
        summary = json.loads(D.get_diary_summary(target_date="2026-11-19"))
        expected_scores = {"sleep": 86, "activity": 98, "readiness": 80}
        for key, exp_score in expected_scores.items():
            row = summary["health"]["oura"][key]
            check(f"get_diary_summary {key} omits raw_json, user_id, user_email and keeps exact score {exp_score}",
                  "raw_json" not in row and "user_id" not in row and "user_email" not in row
                  and row["score"] == exp_score, row)

        summary_raw = json.loads(D.get_diary_summary(target_date="2026-11-19", include_raw=True))
        check("get_diary_summary(include_raw=True) includes exact raw_json and still omits user_id/user_email",
              summary_raw["health"]["oura"]["activity"]["raw_json"] == '{"met": {"items": [1,2,3]}}'
              and "user_id" not in summary_raw["health"]["oura"]["activity"]
              and "user_email" not in summary_raw["health"]["oura"]["activity"],
              summary_raw["health"]["oura"]["activity"])

        # End-to-end get_diary_entries
        entries = json.loads(D.get_diary_entries(start_date="2026-11-19", end_date="2026-11-19"))
        entry_act = entries["entries"][0]["health"]["oura"]["activity"]
        check("get_diary_entries omits raw_json/user_id/user_email by default",
              "raw_json" not in entry_act and "user_id" not in entry_act and entry_act["active_calories"] == 704,
              entry_act)
        entries_raw = json.loads(D.get_diary_entries(start_date="2026-11-19", end_date="2026-11-19", include_raw=True))
        check("get_diary_entries(include_raw=True) preserves exact raw_json",
              entries_raw["entries"][0]["health"]["oura"]["activity"]["raw_json"] == '{"met": {"items": [1,2,3]}}',
              entries_raw["entries"][0]["health"]["oura"]["activity"])

        # End-to-end get_oura_daily
        daily = json.loads(D.get_oura_daily(day="2026-11-19"))
        for key, exp_score in expected_scores.items():
            row = daily[key]
            check(f"get_oura_daily {key} omits raw_json/user_id/user_email and keeps score {exp_score}",
                  "raw_json" not in row and "user_id" not in row and "user_email" not in row
                  and row["score"] == exp_score, row)
        daily_raw = json.loads(D.get_oura_daily(day="2026-11-19", include_raw=True))
        check("get_oura_daily(include_raw=True) returns exact raw_json",
              daily_raw["activity"]["raw_json"] == '{"met": {"items": [1,2,3]}}', daily_raw["activity"])

        # Single-day get_oura_{sleep,activity,readiness}
        for fn, key, exp_score, exp_raw in (
            (D.get_oura_sleep, "sleep", 86, '{"huge": "sleep"}'),
            (D.get_oura_activity, "activity", 98, '{"met": {"items": [1,2,3]}}'),
            (D.get_oura_readiness, "readiness", 80, '{"huge": "readiness"}'),
        ):
            d_def = json.loads(fn(day="2026-11-19"))
            check(f"get_oura_{key}(day) omits raw_json/user_id/user_email and keeps score {exp_score}",
                  "raw_json" not in d_def and "user_id" not in d_def and "user_email" not in d_def
                  and d_def["score"] == exp_score, d_def)
            d_raw = json.loads(fn(day="2026-11-19", include_raw=True))
            check(f"get_oura_{key}(day, include_raw=True) returns exact raw_json",
                  d_raw["raw_json"] == exp_raw and "user_id" not in d_raw, d_raw)
        check("missing day returns string message", D.get_oura_sleep(day="2026-01-01") == "No sleep data for 2026-01-01")
        check("_clean_oura_row(None) is None", D._clean_oura_row(None) is None)
    finally:
        D.get_db, D.current_user_id, D._diary_location, D._gratitude_for_days, D._wiki_tool_result = saved
        db.close()


def test_pgx_html_cleaning_and_end_to_end():
    # Clinical inequality & HGVS regression tests (must NEVER delete dosing thresholds!)
    cases = [
        (
            "Keep dose < 40 mg/day; avoid >= 80 mg/day.",
            "Keep dose < 40 mg/day; avoid >= 80 mg/day.",
        ),
        (
            "Prescribe <= 20 mg/day as starting dose; myopathy risk increases at > 20 mg/day.",
            "Prescribe <= 20 mg/day as starting dose; myopathy risk increases at > 20 mg/day.",
        ),
        (
            "Reduce dose to &lt;20 mg/day when INR &gt;3.0.",
            "Reduce dose to <20 mg/day when INR >3.0.",
        ),
        (
            "<ul><li>Prescribe &lt;= 20 mg/day as a starting dose</li>"
            "<li>If &gt; 20 mg/day is needed, consider an alternative statin</li></ul>",
            "Prescribe <= 20 mg/day as a starting dose; If > 20 mg/day is needed, consider an alternative statin",
        ),
        (
            "Start at &lt;50% of standard dose for DPYD c.1905+1G&gt;A carriers.",
            "Start at <50% of standard dose for DPYD c.1905+1G>A carriers.",
        ),
        (
            "<p>Limit simvastatin to &lt;20 mg/day<sup>1</sup>.</p>",
            "Limit simvastatin to <20 mg/day1.",
        ),
        (
            "<ul><li>First item.</li><li>Second item</li></ul> Follow-up note.",
            "First item. Second item Follow-up note.",
        ),
        (
            "&quot;Results in higher systemic concentrations.&quot; VKORC1−1639G&gt;A <em>normal</em>.",
            '"Results in higher systemic concentrations." VKORC1−1639G>A normal.',
        ),
        (
            "Patient has RISK FACTORS: <ol> <li>keep dose low (e.g. add ezetimibe)</li> "
            "<li>contact doctor</li> </ol>",
            "Patient has RISK FACTORS: keep dose low (e.g. add ezetimibe); contact doctor",
        ),
    ]
    for raw, expected in cases:
        got = D._clean_pgx_html(raw)
        check(f"_clean_pgx_html preserves clinical text ({raw[:36]}...)", got == expected, f"got={got!r} exp={expected!r}")
    check("_clean_pgx_html(None) is None", D._clean_pgx_html(None) is None)
    check("_clean_pgx_html('') is ''", D._clean_pgx_html("") == "")

    # Linear-time performance checks (no O(N^2) backtracking on spaces or '<').
    # Timed separately with inputs sized so a quadratic regex takes seconds:
    # `\s+$` on 30k spaces is ~4 s and `<[^>]*>` on 100k '<' is ~2 s, while
    # the current code takes well under 100 ms. 1 s still catches either and
    # tolerates a box busy with the full suite (200 ms flaked in ship.sh's
    # gate, HUD-558).
    def _best_ms(text):  # best of 3: one scheduler stall can't fail the gate
        runs = []
        for _ in range(3):
            t0 = time.monotonic()
            D._clean_pgx_html(text)
            runs.append((time.monotonic() - t0) * 1000)
        return min(runs)
    elapsed_ms = _best_ms("a" + (" " * 30000) + "b")
    check("linear-time on 30k spaces (< 1s)", elapsed_ms < 1000, f"{elapsed_ms:.1f}ms")
    elapsed_ms = _best_ms("<" * 100000)
    check("linear-time on 100k '<' (< 1s)", elapsed_ms < 1000, f"{elapsed_ms:.1f}ms")

    # End-to-end get_pgx_profile on SQLite
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE pharmcat_diplotypes (
            id INTEGER PRIMARY KEY, user_id INTEGER, gene TEXT, diplotype TEXT, phenotype TEXT,
            status TEXT, assay TEXT, n_positions_missing INTEGER, missing_depth_ok INTEGER,
            missing_positions TEXT, generated_at TEXT
        );
        CREATE TABLE pharmcat_recommendations (
            id INTEGER PRIMARY KEY, user_id INTEGER, drug TEXT, source TEXT, genes TEXT,
            classification TEXT, recommendation TEXT, implications TEXT, coverage_note TEXT
        );
        INSERT INTO pharmcat_diplotypes VALUES
            (1, 1, 'SLCO1B1', '*1/*15', 'Decreased Function', 'called', 'wgs', 0, 1, NULL, '2026-10-10');
        INSERT INTO pharmcat_recommendations VALUES
            (1, 1, 'simvastatin', 'CPIC', 'SLCO1B1', 'Strong',
             '<ol><li>Prescribe &lt;= 20 mg/day</li><li>Avoid &gt;= 40 mg/day</li></ol>',
             '&quot;Increased risk for myopathy.&quot;', NULL),
            (2, 1, 'pravastatin', 'CPIC', 'SLCO1B1', 'Moderate', NULL, NULL, NULL);
    """)

    class NoClose:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=()):
            return self._inner.execute(sql, params)

        def close(self):
            pass

    saved = (D.get_db, D.current_user_id, D._pgx_coverage)
    try:
        D.get_db = lambda: NoClose(db)
        D.current_user_id = lambda: 1
        D._pgx_coverage = lambda conn, uid, genes: {}
        out = json.loads(D.get_pgx_profile(gene="SLCO1B1"))
    finally:
        D.get_db, D.current_user_id, D._pgx_coverage = saved
        db.close()

    by_drug = {r["drug"]: r for r in out["recommendations"]}
    check("get_pgx_profile cleans recommendation HTML & entities end-to-end",
          by_drug["simvastatin"]["recommendation"] == "Prescribe <= 20 mg/day; Avoid >= 40 mg/day",
          by_drug["simvastatin"])
    check("get_pgx_profile cleans implications entities end-to-end",
          by_drug["simvastatin"]["implications"] == '"Increased risk for myopathy."',
          by_drug["simvastatin"])
    check("get_pgx_profile preserves None recommendation/implications",
          by_drug["pravastatin"]["recommendation"] is None and by_drug["pravastatin"]["implications"] is None,
          by_drug["pravastatin"])


def test_get_prs_extremes_only_boundaries_and_counts():
    import backend.services.prs_stage as PS
    import backend.services.genome_sources as GS

    fake_scores = {
        "panels": {"screening": 9},
        "n_retired": 0,
        "ancestry": {"superpopulation": "EUR"},
        "portability_caveat": None,
        "scores": [
            {"pgs_id": "PGS_MID", "trait": "Mid", "panel": "screening", "percentile": 50.0, "score_id": "PGS_MID"},
            {"pgs_id": "PGS_85", "trait": "EdgeHigh", "panel": "screening", "percentile": 85.0, "score_id": "PGS_85"},
            {"pgs_id": "PGS_15", "trait": "EdgeLow", "panel": "screening", "percentile": 15.0, "score_id": "PGS_15"},
            {"pgs_id": "PGS_849", "trait": "JustInHigh", "panel": "screening", "percentile": 84.9, "score_id": "PGS_849"},
            {"pgs_id": "PGS_151", "trait": "JustInLow", "panel": "screening", "percentile": 15.1, "score_id": "PGS_151"},
            {"pgs_id": "PGS_HI", "trait": "Top", "panel": "screening", "percentile": 97.5, "score_id": "PGS_HI", "apoe_excluded": True},
            {"pgs_id": "PGS_LO", "trait": "Bot", "panel": "screening", "percentile": 1.8, "score_id": "PGS_LO"},
            {"pgs_id": "PGS_WITH", "trait": "Withheld", "panel": "screening", "percentile": None, "status": "withheld", "score_id": "PGS_WITH"},
            {"pgs_id": "PGS_FAIL", "trait": "LowCov", "panel": "screening", "percentile": 99.0, "coverage_gate_passed": False, "score_id": "PGS_FAIL"},
            {"pgs_id": "PGS_BOOL", "trait": "BoolBug", "panel": "screening", "percentile": False, "score_id": "PGS_BOOL"},
        ],
    }

    prior_calls: list[str] = []

    class DummyConn:
        def close(self):
            pass

    saved = (D.get_db, D.current_user_id, D._prior_rows, PS.load_scores, GS.is_array_primary)
    try:
        D.get_db = lambda: DummyConn()
        D.current_user_id = lambda: 1
        D._prior_rows = lambda conn, pgs_id=None: prior_calls.append(pgs_id) or []
        PS.load_scores = lambda *a, **kw: fake_scores
        GS.is_array_primary = lambda *a, **kw: False

        full = json.loads(D.get_prs(panel="all"))
        check("default returns all 10 rows with no extremes_only key", full["n"] == 10 and "extremes_only" not in full, full)

        ext = json.loads(D.get_prs(panel="all", extremes_only=True, detail=True))
        ids = [r["pgs_id"] for r in ext["scores"]]
        check("extremes_only includes exact 85.0/15.0 boundaries, excludes 84.9/15.1/withheld/failed-gate/bool, sorted by distance from 50",
              ids == ["PGS_LO", "PGS_HI", "PGS_85", "PGS_15"], ids)
        check("reports exact n_total/n_scored/n_withheld/n_unscored breakdown",
              ext["n"] == 4 and ext["n_total"] == 10 and ext["n_scored"] == 7
              and ext["n_withheld"] == 1 and ext["n_unscored"] == 2 and ext["extremes_only"] is True, ext)
        check("detail=True + extremes_only=True queries _prior_rows only for kept extreme scores",
              prior_calls == ["PGS_LO", "PGS_HI", "PGS_85", "PGS_15"], prior_calls)

        # Zero extremes matched
        PS.load_scores = lambda *a, **kw: {**fake_scores, "scores": [fake_scores["scores"][0], fake_scores["scores"][7]]}
        zero = json.loads(D.get_prs(panel="all", extremes_only=True))
        check("zero extremes matched reports n=0, n_scored=1, n_withheld=1",
              zero["n"] == 0 and zero["n_total"] == 2 and zero["n_scored"] == 1 and zero["n_withheld"] == 1
              and zero["scores"] == [], zero)

        # stored is None
        PS.load_scores = lambda *a, **kw: None
        check("stored is None with extremes_only=True returns []", json.loads(D.get_prs(panel="all", extremes_only=True)) == [])
    finally:
        D.get_db, D.current_user_id, D._prior_rows, PS.load_scores, GS.is_array_primary = saved


def test_mcp_schemas_and_remote_parity():
    check("get_genetic_risk exposes min_review_stars",
          "min_review_stars" in M.TOOL_DESCRIPTIONS["get_genetic_risk"]["inputSchema"]["properties"])
    check("get_genetic_risk exposes extremes_only",
          "extremes_only" in M.TOOL_DESCRIPTIONS["get_genetic_risk"]["inputSchema"]["properties"])
    for tool in ("get_biometrics", "get_diary"):
        check(f"{tool} exposes detail",
              "detail" in M.TOOL_DESCRIPTIONS[tool]["inputSchema"]["properties"])

    import remote_server as R
    for name in ("get_genetic_risk", "get_biometrics", "get_diary"):
        check(f"remote_server exposes {name}", hasattr(R, name))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
