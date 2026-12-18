#!/usr/bin/env python3
"""Unit & integration tests for deterministic cross-record correlations.

Covers every guardrail and regression from security, QA, and geneticist reviews:
  - Statistical primitives (Spearman, exact n=4/5 permutation p, NaN/Inf rejection,
    tie-corrected Mann-Whitney U, BH-FDR over ALL evaluated hypotheses, split-half stability)
  - Fast-moving daily/lagged correlations (alcohol -> HRV, silence-is-not-zero,
    habits-off gating, GLP-1 gating, manual_workouts activity_type & local timezone)
  - Labs & longitudinal interventions (supplement before/on deltas, pre-draw exposure blocks,
    word-boundary biomarker matching rejecting Fasting Glucose / Non-HDL Cholesterol, URL encoding)
  - Genetics x labs & behavior:
      * Real Postgres variants schema (no fake `quality` column)
      * Recessive inheritance (UGT1A1, HFE C282Y/H63D compound het, MTHFR C677T, GC)
      * MTHFR never matches Folate; missing lab ref range never reports green "Not expressed"
      * CYP1A2 rs762551 GRCh38 REF=C / ALT=A + no-call `./.` rejection
      * Strand-ambiguous palindromic HFE H63D rejection + low DP exclusion
      * PRS gate_scores (pgsc_calc withheld, PGS000019/PGS000061, apoe_excluded _xAPOE,
        superseded_by exclusion, Vitamin D quantitative polarity)
  - Two-user isolation, baseline diffing (new/reversed/same-day persistence/window isolation),
    router validation (window_days, non-hex keys, pin/dismiss atomicity), and empty cold start.

Run: .venv/bin/python backend/services/test_correlations.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402

from backend.services import correlations as C  # noqa: E402
from backend.routers import correlations as CR  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class PgStyleSQLiteConn:
    """SQLite wrapper translating Postgres casts (`::text`, `::date`, `::jsonb`) and `%s` -> `?`."""

    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row

    def execute(self, sql: str, params=()):
        s = sql
        for cast in ("::text", "::date", "::jsonb", "::numeric"):
            s = s.replace(cast, "")
        s = s.replace("%s", "?")
        return self._conn.execute(s, list(params))

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


def _make_schema(conn: PgStyleSQLiteConn) -> None:
    """Mirrors real Postgres column names (no fabricated `variants.quality`)."""
    stmts = [
        """CREATE TABLE user_preferences (
            user_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, key)
        )""",
        """CREATE TABLE oura_sleep_sessions (
            id TEXT, user_id INTEGER, day TEXT, type TEXT,
            total_sleep_duration REAL, deep_sleep_duration REAL, rem_sleep_duration REAL,
            average_hrv REAL, lowest_heart_rate REAL, latency REAL, sleep_efficiency REAL
        )""",
        """CREATE TABLE oura_daily_sleep (user_id INTEGER, day TEXT, score REAL)""",
        """CREATE TABLE oura_daily_readiness (user_id INTEGER, day TEXT, score REAL)""",
        """CREATE TABLE oura_daily_activity (user_id INTEGER, day TEXT, steps REAL, active_calories REAL, total_calories REAL)""",
        """CREATE TABLE oura_daily_stress (user_id INTEGER, day TEXT, stress_high REAL, recovery_high REAL)""",
        """CREATE TABLE food_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, log_date TEXT,
            servings REAL DEFAULT 1,
            calories REAL, protein REAL, fiber REAL, alcohol_drinks REAL, caffeine REAL
        )""",
        """CREATE TABLE user_addresses (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, address TEXT,
            postcode TEXT, timezone TEXT, is_primary INTEGER DEFAULT 1
        )""",
        """CREATE TABLE manual_workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, start_time TEXT,
            timezone TEXT, activity_type TEXT DEFAULT 'strength_training',
            duration_seconds REAL, status TEXT
        )""",
        """CREATE TABLE withings_measurements (user_id INTEGER, date TEXT, weight REAL, fat_mass REAL, is_outlier BOOLEAN DEFAULT FALSE)""",
        """CREATE TABLE withings_blood_pressure (user_id INTEGER, date TEXT, systolic REAL, diastolic REAL)""",
        """CREATE TABLE weather_daily (user_id INTEGER, date TEXT, sunshine_duration REAL, precipitation_sum REAL, cloud_cover_mean REAL)""",
        """CREATE TABLE mood_state_of_mind (user_id INTEGER, recorded_at TEXT, valence REAL)""",
        """CREATE TABLE habits (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, archived_at TEXT)""",
        """CREATE TABLE habit_completions (id INTEGER PRIMARY KEY AUTOINCREMENT, habit_id INTEGER, completion_date TEXT)""",
        """CREATE TABLE glp1_doses (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, local_date TEXT, dose_mg REAL, status TEXT)""",
        """CREATE TABLE supplement_definitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, kind TEXT DEFAULT 'supplement',
            active_ingredients TEXT, target_biomarkers TEXT, position INTEGER DEFAULT 0, archived_at TEXT
        )""",
        """CREATE TABLE supplement_periods (
            id INTEGER PRIMARY KEY AUTOINCREMENT, definition_id INTEGER, start_date TEXT, end_date TEXT,
            morning_dose TEXT, evening_dose TEXT
        )""",
        """CREATE TABLE phenoage_results (user_id INTEGER, as_of_date TEXT, phenoage REAL, delta REAL)""",
        """CREATE TABLE variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, rsid TEXT, chrom TEXT, pos INTEGER,
            ref TEXT, alt TEXT, genotype TEXT, depth INTEGER,
            genotype_quality INTEGER, call_confidence TEXT, call_origin TEXT,
            allele_balance REAL, strand_ambiguous INTEGER DEFAULT 0
        )""",
        """CREATE TABLE pharmcat_diplotypes (
            user_id INTEGER, gene TEXT, diplotype TEXT, phenotype TEXT,
            status TEXT DEFAULT 'called', n_positions_missing INTEGER DEFAULT 0,
            missing_depth_ok INTEGER DEFAULT 1
        )""",
        """CREATE TABLE prs_scores (
            user_id INTEGER, pgs_id TEXT, trait TEXT, category TEXT, percentile REAL,
            coverage REAL, coverage_flag INTEGER DEFAULT 0, coverage_gate_passed INTEGER DEFAULT 1,
            portability_flag INTEGER DEFAULT 0, portability_note TEXT,
            calibrated INTEGER DEFAULT 1, source TEXT DEFAULT 'vendored',
            apoe_excluded INTEGER DEFAULT 0, reference_population TEXT DEFAULT 'EUR',
            superseded_by TEXT
        )""",
    ]
    for s in stmts:
        conn.execute(s)
    conn.commit()


def test_math_primitives() -> None:
    sp_pos = C.spearman_corr([1, 2, 3, 4, 5, 6, 7, 8], [10, 20, 30, 40, 50, 60, 70, 80])
    check("spearman perfect positive r == 1.0", sp_pos is not None and abs(sp_pos["r"] - 1.0) < 1e-9, str(sp_pos))
    check("spearman exact n=4 |r|=1 p == 2/24", abs(C.spearman_corr([1, 2, 3, 4], [2, 4, 6, 8])["p"] - (2 / 24)) < 1e-6)
    check("spearman exact n=5 |r|=1 p == 2/120", abs(C.spearman_corr([1, 2, 3, 4, 5], [2, 4, 6, 8, 10])["p"] - (2 / 120)) < 1e-6)
    check("spearman rejects NaN", C.spearman_corr([1.0, float("nan"), 3.0, 4.0], [1.0, 2.0, 3.0, 4.0]) is None)
    check("spearman rejects Inf", C.spearman_corr([1.0, float("inf"), 3.0, 4.0], [1.0, 2.0, 3.0, 4.0]) is None)
    check("spearman rejects constant input", C.spearman_corr([5, 5, 5, 5, 5], [1, 2, 3, 4, 5]) is None)

    mw = C.mann_whitney_u([55, 56, 58, 60, 62, 64, 65, 66], [35, 38, 40, 41, 42, 43, 44, 45])
    check("mann_whitney detects strong negative delta", mw is not None and mw["delta"] < -15 and mw["p"] < 0.005, str(mw))
    check("mann_whitney rejects NaN", C.mann_whitney_u([1.0, float("nan"), 3.0], [4.0, 5.0, 6.0]) is None)
    check("mann_whitney rejects constant groups", C.mann_whitney_u([5, 5, 5], [5, 5, 5]) is None)

    q = C.benjamini_hochberg([0.001, 0.04, 0.5, 0.01])
    check("BH exact values & monotonicity", abs(q[0] - 0.004) < 1e-9 and abs(q[3] - 0.02) < 1e-9 and abs(q[1] - (0.04 * 4 / 3)) < 1e-9, str(q))

    dated_consistent = [(f"2026-01-{i+1:02d}", float(i % 5), float((i % 5) * 2)) for i in range(24)]
    check("split-half continuous consistent", C.split_half_stability_continuous(dated_consistent, 0.9) == "consistent")
    dated_bin_ok = [(f"2026-01-{i+1:02d}", i % 2 == 0, 60.0 if i % 2 == 0 else 40.0) for i in range(24)]
    check("split-half binary consistent", C.split_half_stability_binary(dated_bin_ok, 20.0) == "consistent")
    check("split-half binary delta=0 -> insufficient_split", C.split_half_stability_binary(dated_bin_ok, 0.0) == "insufficient_split")

    # Word-boundary biomarker matching
    check("word_boundary 'ast' does NOT match 'Fasting Glucose'", not C._word_boundary_match("ast", "Fasting Glucose"))
    check("word_boundary 'hdl cholesterol' does NOT match 'Non-HDL Cholesterol'", not C._word_boundary_match("hdl cholesterol", "Non-HDL Cholesterol"))
    check("word_boundary 'hdl cholesterol' matches 'HDL Cholesterol'", C._word_boundary_match("hdl cholesterol", "HDL Cholesterol"))
    check("biomarker URL encodes parentheses and percent",
          C._biomarker_url("Lipoprotein(a)") == "/blood?biomarker=Lipoprotein%28a%29"
          and C._biomarker_url("Lymphocyte %") == "/blood?biomarker=Lymphocyte%20%25")


def test_fast_moving_gating_and_silence() -> None:
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    C.invalidate_cache(1)

    # Cold start empty DB
    empty = C.compute_correlations(conn, 1, window_days=180, refresh=True)
    check("empty DB returns 0 findings without error", empty["summary"]["total"] == 0 and empty["findings"] == [])

    today = date.today()
    conn.execute("INSERT INTO habits (id, user_id, name) VALUES (10, 1, 'Evening walk')")
    conn.execute("INSERT INTO habits (id, user_id, name) VALUES (11, 1, 'No Alcohol')")

    # 30 logged food days + 15 UNLOGGED food days (with low HRV — proves silence is NOT alcohol-free!)
    for i in range(45):
        d = (today - timedelta(days=50 - i)).isoformat()
        next_d = (today - timedelta(days=49 - i)).isoformat()
        is_logged = i < 30
        is_drink = is_logged and (i % 3 == 0)
        is_walk = i < 30 and (i % 2 == 0)
        if not is_logged:
            # Unlogged food days have low HRV (35ms); if mistakenly treated as alcohol-free they'd wash out the delta!
            hrv, rhr, sleep_score = 35.0, 62.0, 68.0
        else:
            hrv = (41.0 + (i % 3)) if is_drink else (59.0 + (i % 4))
            rhr = 59.0 if is_drink else 51.0
            sleep_score = 86.0 if is_walk else 74.0
            conn.execute(
                "INSERT INTO food_log (user_id, log_date, calories, protein, fiber, alcohol_drinks, caffeine) "
                "VALUES (1, ?, 2200, 150, 30, ?, ?)",
                [d, 3.0 if is_drink else 0.0, 220.0 if (i % 2 == 0) else 80.0],
            )
            if is_walk:
                conn.execute("INSERT INTO habit_completions (habit_id, completion_date) VALUES (10, ?)", [d])
            else:
                conn.execute("INSERT INTO habit_completions (habit_id, completion_date) VALUES (11, ?)", [d])
        conn.execute(
            "INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, deep_sleep_duration, "
            "rem_sleep_duration, average_hrv, lowest_heart_rate, latency, sleep_efficiency) "
            "VALUES (?, 1, ?, 'long_sleep', 27000, 5400, 6000, ?, ?, 480, 90)",
            [f"s-{i}", next_d, hrv, rhr],
        )
        conn.execute("INSERT INTO oura_daily_sleep (user_id, day, score) VALUES (1, ?, ?)", [next_d, sleep_score])
        conn.execute("INSERT INTO oura_daily_readiness (user_id, day, score) VALUES (1, ?, ?)", [next_d, 70.0 if is_drink else 86.0])

    # Seed manual_workouts: 18:30 UTC in America/New_York = 14:30 local (NOT evening!), plus running (NOT strength!)
    conn.execute(
        "INSERT INTO manual_workouts (user_id, start_time, timezone, activity_type, status) "
        "VALUES (1, ?, 'America/New_York', 'strength_training', 'completed')",
        [f"{(today - timedelta(days=5)).isoformat()}T18:30:00Z"],
    )
    conn.execute(
        "INSERT INTO manual_workouts (user_id, start_time, timezone, activity_type, status) "
        "VALUES (1, ?, 'Europe/London', 'running', 'completed')",
        [f"{(today - timedelta(days=4)).isoformat()}T20:00:00Z"],
    )

    # Seed GLP-1 doses (5 weekly doses)
    for w in range(5):
        dd = (today - timedelta(days=48 - w * 7)).isoformat()
        conn.execute("INSERT INTO glp1_doses (user_id, local_date, dose_mg, status) VALUES (1, ?, 2.5, 'taken')", [dd])
    conn.commit()

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, _uid, _unit="si": []
    try:
        # 1. Default: habits ON, GLP-1 OFF
        res = C.compute_correlations(conn, 1, window_days=180, refresh=True)
        by_id = {f["id"]: f for f in res["findings"]}
        alc = next((f for fid, f in by_id.items() if "alcohol" in fid and "->hrv" in fid), None)
        check("alcohol -> HRV found over ONLY the 30 logged food days (15 unlogged days excluded; silence != 0)",
              alc is not None and alc["sample_size"] == 30,
              str(alc["sample_size"] if alc else None))
        check("alcohol -> HRV negative direction & bad tone",
              alc is not None and alc["effect_value"] < 0 and alc["tone"] == "bad",
              str(alc["effect_value"] if alc else None))
        check("positive habit found, negative habit skipped",
              "fast:habit:10->sleep_score:lag1" in by_id and not any("habit:11" in fid for fid in by_id))
        check("GLP-1 findings absent when glp1.enabled is false",
              not any("glp1" in fid for fid in by_id))

        # Verify workout timezone & activity_type in _load_daily_streams directly
        daily, _, _, _ = C._load_daily_streams(conn, 1, 180, habits_disabled=False, glp1_enabled=False)
        ny_day = (today - timedelta(days=5)).isoformat()
        run_day = (today - timedelta(days=4)).isoformat()
        check("18:30 UTC workout in America/New_York is NOT classified as evening_workout",
              daily[ny_day].get("strength_workout") is True and daily[ny_day].get("evening_workout") is False,
              str(daily.get(ny_day)))
        check("running workout is NOT classified as strength_workout",
              not daily.get(run_day, {}).get("strength_workout"))

        # 2. Turn habits OFF -> zero habit findings
        conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, 'habits.enabled', 'false')")
        conn.commit()
        res_no_hab = C.compute_correlations(conn, 1, window_days=180, refresh=False)
        check("habits.enabled=false hides habit correlations (cache key respects pref)",
              not any("habit:" in f["id"] for f in res_no_hab["findings"]))

        # 3. Turn GLP-1 ON -> glp1_post_dose loaded
        conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, 'glp1.enabled', 'true')")
        conn.commit()
        daily_g, counts_g, _, _ = C._load_daily_streams(conn, 1, 180, habits_disabled=True, glp1_enabled=True)
        check("glp1.enabled=true loads glp1_post_dose days", counts_g.get("glp1") == 5 and any("glp1_post_dose" in s for s in daily_g.values()))
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def test_labs_genetics_apoe_and_clinical_rules() -> None:
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    C.invalidate_cache(1)
    C.invalidate_cache(2)

    today = date.today()
    # Seed 15 caffeine days for CYP1A2 check
    for i in range(15):
        d = (today - timedelta(days=20 - i)).isoformat()
        conn.execute(
            "INSERT INTO food_log (user_id, log_date, calories, protein, alcohol_drinks, caffeine) "
            "VALUES (1, ?, 2100, 140, 0, 200)",
            [d],
        )

    # Supplement + 5 longitudinal draws for weight -> Triglycerides & Rosuvastatin -> ApoB
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (1, 1, 'Rosuvastatin', 'prescription')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (1, '2026-06-01', NULL, '10 mg')")
    # Archived supplement with an open period (soft-deleted entry made by mistake): MUST NOT emit findings (HUD-531)
    conn.execute(
        "INSERT INTO supplement_definitions (id, user_id, name, kind, archived_at) "
        "VALUES (2, 1, 'Atorvastatin', 'prescription', '2026-06-02 00:00:00')"
    )
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (2, '2026-06-01', NULL, '20 mg')")
    draw_specs = [
        ("2025-06-01", 82.0, 120.0, 110.0),
        ("2025-09-01", 85.0, 132.0, 108.0),
        ("2025-12-01", 88.0, 148.0, 112.0),
        ("2026-03-01", 91.0, 165.0, 115.0),
        ("2026-08-01", 79.0, 95.0, 64.0),
    ]
    for draw_d, wt, _tg, _apob in draw_specs:
        base_dt = date.fromisoformat(draw_d)
        for k in range(5, 35, 3):
            wd = (base_dt - timedelta(days=k)).isoformat()
            conn.execute("INSERT INTO withings_measurements (user_id, date, weight, fat_mass) VALUES (1, ?, ?, 15.0)", [wd, wt])

    fake_trends = [
        {
            "biomarker_name": "Apolipoprotein B",
            "unit": "mg/dL",
            "data_points": [
                {"date": d, "value": apob, "flag": "H" if apob > 90 else "N", "range_high": 90.0}
                for d, _, _, apob in draw_specs
            ],
        },
        {
            "biomarker_name": "Triglycerides",
            "unit": "mg/dL",
            "data_points": [
                {"date": d, "value": tg, "flag": "H" if tg > 150 else "N", "range_high": 150.0}
                for d, _, tg, _ in draw_specs
            ],
        },
        {
            "biomarker_name": "Total Bilirubin",
            "unit": "mg/dL",
            "data_points": [{"date": "2026-08-01", "value": 1.7, "flag": "H", "range_high": 1.2}],
        },
        # High Folate (sorts before Homocysteine) — MUST NOT trigger MTHFR!
        {
            "biomarker_name": "Folate",
            "unit": "ng/mL",
            "data_points": [{"date": "2026-08-01", "value": 24.0, "flag": "H", "range_high": 20.0}],
        },
        # Missing reference range & flag on Lipoprotein(a) — MUST NOT falsely claim "In range"
        {
            "biomarker_name": "Lipoprotein(a)",
            "unit": "nmol/L",
            "data_points": [{"date": "2026-08-01", "value": 180.0, "flag": ""}],
        },
        # Low Vitamin D for quantitative PRS polarity test
        {
            "biomarker_name": "25-OH Vitamin D",
            "unit": "ng/mL",
            "data_points": [{"date": "2026-08-01", "value": 18.0, "flag": "L", "range_low": 30.0}],
        },
    ]

    # User 1 genetics:
    # - UGT1A1 rs887829 T/T (homozygous recessive -> fires Explains lab)
    # - HFE rs1799945 C/G ONLY (simple H63D carrier -> MUST NOT fire!)
    # - MTHFR rs1801133 G/A (heterozygote -> MUST NOT fire!)
    # - LPA rs10455872 A/G (dominant/additive -> fires; missing ref range -> Context, NOT green In range!)
    # - CYP1A2 rs762551 GRCh38 REF=C, ALT=A, genotype 0/1 (C/A -> slower-inducible!)
    # - Low-depth (DP=5) GC rs2282679 G/G -> MUST be excluded by call_quality!
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (1, 'rs887829', 'chr2', 233759924, 'C', 'T', '1/1', 30, 99)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (1, 'rs1799945', 'chr6', 26090951, 'C', 'G', '0/1', 30, 99)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (1, 'rs1801133', 'chr1', 11796321, 'G', 'A', '0/1', 30, 99)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (1, 'rs10455872', 'chr6', 160589086, 'A', 'G', '0/1', 30, 99)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (1, 'rs762551', 'chr15', 74749576, 'C', 'A', '0/1', 30, 99)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (1, 'rs2282679', 'chr4', 71742666, 'T', 'G', '1/1', 5, 12)")

    # PRS rows:
    # 1. Calibrated non-APOE CAD PRS >= 90th (PGS000018, 92nd) -> allowed, ApoB is in range (64) -> "In range so far · monitor" (neutral!)
    conn.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) VALUES (1, 'PGS000018', 'Coronary artery disease', 'clinical', 92.0, 0.96, 'vendored', 0)")
    # 2. Alzheimer's PGS000025 -> MUST be hidden
    conn.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) VALUES (1, 'PGS000025', 'Alzheimer disease', 'clinical', 95.0, 0.98, 'vendored', 0)")
    # 3. Unvetted pgsc_calc score -> MUST be withheld when APOE is hidden!
    conn.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) VALUES (1, 'PGS999999', 'Triglycerides', 'clinical', 94.0, 0.95, 'pgsc_calc', 0)")
    # 4. Quantitative 25-OH Vitamin D PRS at 6th percentile (low tail) + low lab (18 ng/mL) -> Concordant (low)
    conn.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) VALUES (1, 'PGS002222', '25-hydroxyvitamin D', 'clinical', 6.0, 0.95, 'vendored', 0)")
    # 5. Dual PGS000019 (region-weighted CAD): full row + apoe_excluded row -> hidden user must never get full PGS000019
    conn.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) VALUES (1, 'PGS000019', 'LDL cholesterol', 'clinical', 96.0, 0.99, 'vendored', 0)")
    conn.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) VALUES (1, 'PGS000019', 'LDL cholesterol', 'clinical', 93.0, 0.95, 'vendored', 1)")

    # User 2: CYP1A2 rs762551 no-call './.' -> MUST NOT report "Faster-inducible"
    for i in range(15):
        d = (today - timedelta(days=20 - i)).isoformat()
        conn.execute("INSERT INTO food_log (user_id, log_date, calories, caffeine) VALUES (2, ?, 2000, 180)", [d])
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (2, 'rs762551', 'chr15', 74749576, 'C', 'A', './.', 30, 99)")
    conn.commit()

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, uid, _unit="si": fake_trends if uid == 1 else []
    try:
        res = C.compute_correlations(conn, 1, window_days=180, refresh=True)
        by_id = {f["id"]: f for f in res["findings"]}

        check("Rosuvastatin -> ApoB found", "labs:supp:1->apolipoprotein b" in by_id, str(sorted(by_id)))
        check(
            "archived supplement with open period is excluded (HUD-531)",
            not any(fid.startswith("labs:supp:2->") for fid in by_id),
            str(sorted(by_id)),
        )
        check("weight -> Triglycerides found", "labs:weight_to_labs->triglycerides" in by_id, str(sorted(by_id)))
        check("UGT1A1 T/T explains elevated bilirubin", "gen:ugt1a1->bilirubin" in by_id and "Explains lab" in by_id["gen:ugt1a1->bilirubin"]["effect_label"])
        check("UGT1A1 carries non-diagnostic Gilbert caveat", bool(by_id["gen:ugt1a1->bilirubin"]["caveat"]))
        check("simple HFE H63D carrier does NOT fire", "gen:hfe->ferritin" not in by_id)
        check("heterozygous MTHFR C677T does NOT fire (and never matches Folate)", "gen:mthfr->homocysteine" not in by_id)
        check("low-depth DP=5 GC variant is excluded by call_quality", "gen:gc->vitamin_d" not in by_id)
        check("LPA with missing ref range reports Context (neutral), NOT green In range",
              "gen:lpa->lpa" in by_id and "no reference range" in by_id["gen:lpa->lpa"]["effect_label"] and by_id["gen:lpa->lpa"]["tone"] == "neutral",
              str(by_id.get("gen:lpa->lpa", {}).get("effect_label")))
        check("CYP1A2 GRCh38 C/A reports slower-inducible metabolism",
              "gen:cyp1a2->caffeine_sleep" in by_id and "Slower-inducible" in by_id["gen:cyp1a2->caffeine_sleep"]["effect_label"])
        check("APOE-gated Alzheimer PGS000025 is excluded", not any("PGS000025" in fid for fid in by_id))
        check("unvetted pgsc_calc PGS999999 is withheld when APOE is hidden", not any("PGS999999" in fid for fid in by_id))
        check("full PGS000019 (with APOE) is withheld; _xAPOE served instead",
              not any(fid.startswith("gen:prs:PGS000019->") for fid in by_id)
              and any("PGS000019_xAPOE" in fid for fid in by_id),
              str([k for k in by_id if "PGS000019" in k]))
        cad = by_id.get("gen:prs:PGS000018->apob / ldl")
        check("high CAD PRS with normal ApoB reports neutral 'In range so far · monitor'",
              cad is not None and "monitor" in cad["effect_label"] and cad["tone"] == "neutral",
              str(cad["effect_label"] if cad else None))
        vitd = by_id.get("gen:prs:PGS002222->25-oh vitamin d")
        check("low quantitative Vitamin D PRS + low lab reports Concordant (low) bad",
              vitd is not None and "Concordant (low)" in vitd["effect_label"] and vitd["tone"] == "bad",
              str(vitd["effect_label"] if vitd else None))

        # User 2: no-call ./. at CYP1A2 MUST NOT produce a finding
        res2 = C.compute_correlations(conn, 2, window_days=180, refresh=True)
        check("no-call ./. at CYP1A2 produces zero findings (never 'Fast metabolizer')",
              res2["summary"]["total"] == 0, str([f["id"] for f in res2["findings"]]))

        # Router window_days validation & pin/dismiss state atomicity
        user1 = type("U", (), {"user_id": 1})()
        bad_win = False
        try:
            CR.get_correlations(window_days=7, refresh=False, include_dismissed=False, user=user1, conn=conn)
        except HTTPException as e:
            bad_win = e.status_code == 400
        check("router rejects invalid window_days=7 with 400", bad_win)

        f0 = res["findings"][0]
        CR.update_correlation_state(CR.CorrelationStateUpdate(key=f0["key"], action="pin"), user=user1, conn=conn)
        CR.update_correlation_state(CR.CorrelationStateUpdate(key=f0["key"], action="dismiss"), user=user1, conn=conn)
        after_d = C.compute_correlations(conn, 1, window_days=180, refresh=False, include_dismissed=True)
        hit_d = next(f for f in after_d["findings"] if f["key"] == f0["key"])
        check("dismissing a pinned finding unpins it atomically", hit_d["dismissed"] is True and hit_d["pinned"] is False)

        # Baseline diffing: same-day refresh preserves Reversed badge
        yesterday = (today - timedelta(days=1)).isoformat()
        fake_base = {f0["key"]: {"d": -int(f0.get("direction_sign") or 1), "e": 0.2, "f": yesterday, "s": yesterday}}
        tagged1, nb1, _ = C._apply_status_and_baseline([dict(f0)], set(), set(), fake_base, today.isoformat())
        tagged2, _, _ = C._apply_status_and_baseline([dict(f0)], set(), set(), nb1, today.isoformat())
        check("Reversed status persists across same-day refresh",
              tagged1[0]["status"] == "reversed" and tagged2[0]["status"] == "reversed")
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def test_edge_cases_and_fail_closed_regressions() -> None:
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    for uid in (10, 11, 12, 13):
        C.invalidate_cache(uid)

    today = date.today()

    # 1. Superseded-only pgsc_calc PRS row + coverage_gate_passed=0 row -> MUST fail closed (0 PRS findings)
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded, superseded_by) "
        "VALUES (10, 'PGS888888', 'Triglycerides', 'clinical', 97.0, 0.99, 'pgsc_calc', 0, 'PGS888889')"
    )
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, coverage_gate_passed, source, apoe_excluded) "
        "VALUES (10, 'PGS777777', 'Triglycerides', 'clinical', 96.0, 0.72, 0, 'vendored', 0)"
    )
    # Vitamin D PRS with missing lab reference range -> neutral Context, NEVER green Aligned
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, coverage_gate_passed, source, apoe_excluded) "
        "VALUES (10, 'PGS002222', '25-hydroxyvitamin D', 'clinical', 6.0, 0.95, 1, 'vendored', 0)"
    )

    # 2. HFE compound het: strand_ambiguous=1 on rs1799945 suppresses it (user 11);
    #    non-ambiguous rs1799945 + rs1800562 with normal ferritin + elevated TSAT fires Expressed (user 12)
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality, strand_ambiguous) VALUES (11, 'rs1800562', 'chr6', 26092913, 'G', 'A', '0/1', 30, 99, 0)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality, strand_ambiguous) VALUES (11, 'rs1799945', 'chr6', 26090951, 'C', 'G', '0/1', 30, 99, 1)")

    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality, strand_ambiguous) VALUES (12, 'rs1800562', 'chr6', 26092913, 'G', 'A', '0/1', 30, 99, 0)")
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality, strand_ambiguous) VALUES (12, 'rs1799945', 'chr6', 26090951, 'C', 'G', '0/1', 30, 99, 0)")
    # UGT1A1 with elevated ALT -> "Context (check liver enzymes)", bad tone; DP=12 demoted -> preliminary
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality, strand_ambiguous) VALUES (12, 'rs887829', 'chr2', 233759924, 'C', 'T', '1/1', 12, 30, 0)")

    # 3. User 13: US address -> units.labs resolves 'us'; food_log servings=2.0 scales caffeine to 240 mg/day;
    #    cardio-only workouts do NOT produce strength_to_labs
    conn.execute("INSERT INTO user_addresses (user_id, address, postcode, timezone, is_primary) VALUES (13, '123 Main St, New York, NY, USA', '10001', 'America/New_York', 1)")
    for i in range(15):
        d = (today - timedelta(days=20 - i)).isoformat()
        conn.execute("INSERT INTO food_log (user_id, log_date, servings, calories, caffeine) VALUES (13, ?, 2.0, 1000, 120)", [d])
    conn.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) VALUES (13, 'rs762551', 'chr15', 74749576, 'C', 'A', '0/1', 30, 99)")
    for draw_i in range(5):
        draw_d = date(2025, 6 + draw_i, 1)
        for k in range(2, 20, 3):
            wd = (draw_d - timedelta(days=k)).isoformat()
            conn.execute("INSERT INTO manual_workouts (user_id, start_time, timezone, activity_type, status) VALUES (13, ?, 'UTC', 'running', 'completed')", [f"{wd}T10:00:00Z"])
    conn.commit()

    trends_10 = [
        {"biomarker_name": "Triglycerides", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 210.0, "flag": "H", "range_high": 150.0}]},
        {"biomarker_name": "25-OH Vitamin D", "unit": "ng/mL", "data_points": [{"date": "2026-08-01", "value": 12.0, "flag": ""}]},
    ]
    trends_12 = [
        {"biomarker_name": "Ferritin", "unit": "ng/mL", "data_points": [{"date": "2026-08-01", "value": 120.0, "flag": "N", "range_high": 300.0}]},
        {"biomarker_name": "Transferrin Saturation", "unit": "%", "data_points": [{"date": "2026-08-01", "value": 58.0, "flag": "H", "range_high": 45.0}]},
        {"biomarker_name": "Total Bilirubin", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 1.8, "flag": "H", "range_high": 1.2}]},
        {"biomarker_name": "ALT", "unit": "U/L", "data_points": [{"date": "2026-08-01", "value": 85.0, "flag": "H", "range_high": 40.0}]},
    ]
    trends_13 = [
        {"biomarker_name": "HbA1c", "unit": "%", "data_points": [{"date": f"2025-{6+i:02d}-01", "value": 5.0 + 0.1 * i, "flag": "N"} for i in range(5)]},
    ]

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, uid, _unit="si": {10: trends_10, 12: trends_12, 13: trends_13}.get(uid, [])
    try:
        r10 = C.compute_correlations(conn, 10, window_days=180, refresh=True)
        by10 = {f["id"]: f for f in r10["findings"]}
        check("superseded-only pgsc_calc row is never resurrected", not any("PGS888888" in k for k in by10))
        check("coverage_gate_passed=0 row is excluded", not any("PGS777777" in k for k in by10))
        vit10 = by10.get("gen:prs:PGS002222->25-oh vitamin d")
        check("Vitamin D PRS with missing ref range reports neutral Context (no reference range)",
              vit10 is not None and "no reference range" in vit10["effect_label"] and vit10["tone"] == "neutral",
              str(vit10["effect_label"] if vit10 else None))

        r11 = C.compute_correlations(conn, 11, window_days=180, refresh=True)
        check("strand_ambiguous HFE H63D suppresses compound het",
              not any(f["id"] == "gen:hfe->ferritin" for f in r11["findings"]))

        r12 = C.compute_correlations(conn, 12, window_days=180, refresh=True)
        by12 = {f["id"]: f for f in r12["findings"]}
        hfe12 = by12.get("gen:hfe->ferritin")
        check("HFE compound het detects elevated TSAT despite normal Ferritin",
              hfe12 is not None and "Expressed" in hfe12["effect_label"] and hfe12["outcome"] == "Transferrin Saturation",
              str(hfe12))
        ugt12 = by12.get("gen:ugt1a1->bilirubin")
        check("UGT1A1 with elevated ALT warns to check liver enzymes & demoted DP=12 caps confidence to preliminary",
              ugt12 is not None and "check liver enzymes" in ugt12["effect_label"] and ugt12["tone"] == "bad" and ugt12["confidence"] == "preliminary",
              str(ugt12))

        check("_user_lab_unit resolves 'us' from real user_addresses schema", C._user_lab_unit(conn, 13) == "us")
        r13 = C.compute_correlations(conn, 13, window_days=180, refresh=True)
        by13 = {f["id"]: f for f in r13["findings"]}
        cyp13 = by13.get("gen:cyp1a2->caffeine_sleep")
        check("food_log servings=2.0 multiplies caffeine to 240 mg/day",
              cyp13 is not None and cyp13["effect_value"] == 240.0,
              str(cyp13["effect_value"] if cyp13 else None))
        check("cardio-only workouts do NOT trigger strength_to_labs",
              not any("strength_to_labs" in k for k in by13))

        # window_days=90 does NOT persist baseline; recency trim keeps newest entries at cap
        conn.execute("DELETE FROM user_preferences WHERE user_id = 13 AND key = 'correlations.baseline'")
        conn.commit()
        C.compute_correlations(conn, 13, window_days=90, refresh=True)
        row90 = conn.execute("SELECT value FROM user_preferences WHERE user_id = 13 AND key = 'correlations.baseline'").fetchone()
        check("window_days=90 does not persist correlations.baseline", row90 is None)

        big_base = {f"{i:016x}": {"d": 1, "e": 0.5, "f": "2026-01-01", "s": f"2026-01-{(i % 28) + 1:02d}"} for i in range(65)}
        big_base["ffffffffffffffff"] = {"d": 1, "e": 0.5, "f": "2026-11-26", "s": "2026-11-26"}
        C._save_baseline(conn, 13, big_base)
        saved_row = conn.execute("SELECT value FROM user_preferences WHERE user_id = 13 AND key = 'correlations.baseline'").fetchone()
        saved_dict = json.loads(saved_row["value"]) if saved_row else {}
        check("recency trim keeps newest entry and caps at MAX_BASELINE_ENTRIES",
              "ffffffffffffffff" in saved_dict and len(saved_dict) <= C.MAX_BASELINE_ENTRIES,
              str(len(saved_dict)))
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def test_archived_supplements_and_cache_invalidation() -> None:
    """HUD-531: archived definitions (open or closed periods) never emit findings,
    unarchived stopped definitions still emit historical findings, and cache
    invalidation immediately drops archived findings on refresh=False."""
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    uid = 20
    C.invalidate_cache(uid)
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind, archived_at) VALUES (201, ?, 'Rosuvastatin', 'prescription', NULL)", [uid])
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (201, '2026-06-01', '2026-09-01', '10 mg')")
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind, archived_at) VALUES (202, ?, 'Atorvastatin', 'prescription', '2026-06-02 00:00:00')", [uid])
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (202, '2026-06-01', NULL, '20 mg')")
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind, archived_at) VALUES (203, ?, 'Simvastatin', 'prescription', '2026-09-05 00:00:00')", [uid])
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (203, '2026-06-01', '2026-09-01', '20 mg')")
    conn.commit()

    fake_trends = [
        {
            "biomarker_name": "Apolipoprotein B",
            "unit": "mg/dL",
            "data_points": [
                {"date": "2026-03-01", "value": 115.0, "flag": "H", "range_high": 90.0},
                {"date": "2026-08-01", "value": 64.0, "flag": "N", "range_high": 90.0},
            ],
        },
    ]
    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, u, _unit="si": fake_trends if u == uid else []
    try:
        r1 = C.compute_correlations(conn, uid, window_days=180, refresh=False)
        ids1 = {f["id"] for f in r1["findings"]}
        check("unarchived stopped supplement with closed period emits finding", "labs:supp:201->apolipoprotein b" in ids1, str(sorted(ids1)))
        check("archived supplement with open period excluded", not any(fid.startswith("labs:supp:202->") for fid in ids1), str(sorted(ids1)))
        check("archived supplement with closed period excluded", not any(fid.startswith("labs:supp:203->") for fid in ids1), str(sorted(ids1)))

        # Archive 201 and invalidate cache -> next refresh=False call immediately drops it
        conn.execute("UPDATE supplement_definitions SET archived_at = '2026-10-01 00:00:00' WHERE id = 201 AND user_id = ?", [uid])
        conn.commit()
        C.invalidate_cache(uid)
        r2 = C.compute_correlations(conn, uid, window_days=180, refresh=False)
        ids2 = {f["id"] for f in r2["findings"]}
        check("invalidate_cache immediately drops newly archived supplement on refresh=False",
              not r2["cached"] and "labs:supp:201->apolipoprotein b" not in ids2, str(sorted(ids2)))

        # Revive 202 (archived_at -> NULL) and invalidate -> finding returns
        conn.execute("UPDATE supplement_definitions SET archived_at = NULL WHERE id = 202 AND user_id = ?", [uid])
        conn.commit()
        C.invalidate_cache(uid)
        r3 = C.compute_correlations(conn, uid, window_days=180, refresh=False)
        ids3 = {f["id"] for f in r3["findings"]}
        check("reviving archived definition restores finding after invalidate_cache",
              "labs:supp:202->apolipoprotein b" in ids3, str(sorted(ids3)))
    finally:
        C._load_blood_trends = orig_loader
        C.invalidate_cache(uid)
        conn.close()


def test_composite_wearable_deduplication() -> None:
    """HUD-532: suppress redundant composite wearable scores (Readiness, Sleep score) when
    direct physiological components (HRV, Resting HR, Deep sleep) correlate for the same
    exposure, while preserving distinct physiological signals and keeping composites when
    no underlying component correlates."""
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    for uid in (30, 31):
        C.invalidate_cache(uid)
    today = date.today()

    # User 30: alcohol moves HRV, Resting HR, Deep sleep, Sleep score, AND Readiness.
    # -> HRV, Resting HR, Deep sleep survive; Sleep score & Readiness are suppressed!
    for i in range(32):
        d = (today - timedelta(days=36 - i)).isoformat()
        next_d = (today - timedelta(days=35 - i)).isoformat()
        drinks = 3.0 if (i % 3 == 0) else 0.0
        is_drink = drinks > 0
        hrv = (40.0 + (i % 3)) if is_drink else (60.0 + (i % 4))
        rhr = (60.0 + (i % 2)) if is_drink else (50.0 + (i % 2))
        deep_sec = 3600.0 if is_drink else 6000.0
        sleep_sc = 70.0 if is_drink else 88.0
        ready_sc = 66.0 if is_drink else 87.0
        conn.execute(
            "INSERT INTO food_log (user_id, log_date, calories, protein, alcohol_drinks, caffeine) "
            "VALUES (30, ?, 2200, 140, ?, 100)",
            [d, drinks],
        )
        conn.execute(
            "INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, deep_sleep_duration, "
            "rem_sleep_duration, average_hrv, lowest_heart_rate, latency, sleep_efficiency) "
            "VALUES (?, 30, ?, 'long_sleep', 27000, ?, 5400, ?, ?, 480, 90)",
            [f"u30-{i}", next_d, deep_sec, hrv, rhr],
        )
        conn.execute("INSERT INTO oura_daily_sleep (user_id, day, score) VALUES (30, ?, ?)", [next_d, sleep_sc])
        conn.execute("INSERT INTO oura_daily_readiness (user_id, day, score) VALUES (30, ?, ?)", [next_d, ready_sc])

    # User 31: alcohol ONLY moves Readiness (HRV, RHR, sleep stages, sleep_score are flat/noisy).
    # -> Readiness MUST survive!
    for i in range(32):
        d = (today - timedelta(days=36 - i)).isoformat()
        next_d = (today - timedelta(days=35 - i)).isoformat()
        is_drink = (i % 3 == 0)
        hrv = 55.0 + (i % 5)  # unrelated to alcohol
        rhr = 52.0 + (i % 4)
        ready_sc = 64.0 if is_drink else 88.0
        conn.execute(
            "INSERT INTO food_log (user_id, log_date, calories, protein, alcohol_drinks, caffeine) "
            "VALUES (31, ?, 2200, 140, ?, 100)",
            [d, 3.0 if is_drink else 0.0],
        )
        conn.execute(
            "INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, deep_sleep_duration, "
            "rem_sleep_duration, average_hrv, lowest_heart_rate, latency, sleep_efficiency) "
            "VALUES (?, 31, ?, 'long_sleep', 27000, 5400, 5400, ?, ?, 480, 90)",
            [f"u31-{i}", next_d, hrv, rhr],
        )
        conn.execute("INSERT INTO oura_daily_sleep (user_id, day, score) VALUES (31, ?, ?)", [next_d, 80.0 + (i % 5)])
        conn.execute("INSERT INTO oura_daily_readiness (user_id, day, score) VALUES (31, ?, ?)", [next_d, ready_sc])
    conn.commit()

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, _uid, _unit="si": []
    try:
        r30 = C.compute_correlations(conn, 30, window_days=180, refresh=True)
        ids30 = {f["id"] for f in r30["findings"]}
        check("alcohol -> HRV survives composite dedupe", any("alcohol" in i and "->hrv:" in i for i in ids30), str(sorted(ids30)))
        check("alcohol -> Resting HR survives alongside HRV", any("alcohol" in i and "->rhr:" in i for i in ids30), str(sorted(ids30)))
        check("alcohol -> Deep sleep survives composite dedupe", any("alcohol" in i and "->deep_sleep_min:" in i for i in ids30), str(sorted(ids30)))
        check("alcohol -> Readiness is suppressed when HRV/RHR present", not any("alcohol" in i and "->readiness_score:" in i for i in ids30), str(sorted(ids30)))
        check("alcohol -> Sleep score is suppressed when Deep sleep present", not any("alcohol" in i and "->sleep_score:" in i for i in ids30), str(sorted(ids30)))

        r31 = C.compute_correlations(conn, 31, window_days=180, refresh=True)
        ids31 = {f["id"] for f in r31["findings"]}
        check("alcohol -> Readiness survives when no underlying component correlates",
              any("alcohol" in i and "->readiness_score:" in i for i in ids31), str(sorted(ids31)))

        # Direct unit check: cross-variant dedupe (alcohol_any->hrv suppresses alcohol_dose->readiness_score)
        cross = C._dedupe_composite_outcomes([
            {"id": "fast:alcohol_any->hrv:lag1"},
            {"id": "fast:alcohol_dose->readiness_score:lag1"},
            {"id": "fast:alcohol_any->rhr:lag1"},
        ])
        cross_ids = [x["id"] for x in cross]
        check("cross-variant dedupe keeps HRV & RHR and drops Readiness",
              cross_ids == ["fast:alcohol_any->hrv:lag1", "fast:alcohol_any->rhr:lag1"], str(cross_ids))
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def test_active_ingredient_continuity_and_readable_lab_supplements() -> None:
    """HUD-532: active-ingredient continuity across sibling brands & dose changes +
    human-readable Lab x Supplement insights (NAC -> GGT normal vs. elevated)."""
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    for uid in (40, 41, 42, 43):
        C.invalidate_cache(uid)

    # User 40: Continuous Omega-3 across Super EPA Pro -> Super EPA (NO off-ingredient baseline!)
    # MUST NOT produce a bogus baseline-vs-on-regimen ApoB or Triglycerides finding.
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (401, 40, 'Super EPA Pro', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (401, '2025-01-01', '2026-05-31', '2 caps')")
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (402, 40, 'Super EPA', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (402, '2026-06-01', NULL, '2 caps')")
    # Dose change on same product (NAC 600 mg -> 1200 mg) with NO off-NAC draw
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (403, 40, 'NAC', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (403, '2025-01-01', '2026-05-31', '600 mg')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (403, '2026-06-01', NULL, '1200 mg')")

    # User 41: Short 15-day gap between Super EPA Pro & Super EPA with a draw INSIDE the 35-day washout window
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (411, 41, 'Super EPA Pro', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (411, '2025-01-01', '2026-04-30', '2 caps')")
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (412, 41, 'Super EPA', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (412, '2026-06-01', NULL, '2 caps')")

    # User 42: Genuine off-Omega-3 baseline (2024-11-01) -> Super EPA Pro -> Super EPA + on draw (2026-08-01),
    # PLUS NAC with genuine baseline (GGT 15 -> 21 U/L, ref <= 60, comfortably in normal range!)
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (421, 42, 'Super EPA Pro', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (421, '2025-01-01', '2026-05-31', '2 caps')")
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (422, 42, 'Super EPA', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (422, '2026-06-01', NULL, '2 caps')")
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (423, 42, 'NAC', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (423, '2026-05-01', NULL, '600 mg')")

    # User 43: NAC with genuine baseline where GGT rises ABOVE normal range (50 -> 72 U/L, ref <= 60, flag H)
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (431, 43, 'N-Acetyl Cysteine', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (431, '2026-05-01', NULL, '600 mg')")
    conn.commit()

    trends_40 = [
        {
            "biomarker_name": "Apolipoprotein B",
            "unit": "mg/dL",
            "data_points": [
                {"date": "2025-09-01", "value": 98.0, "flag": "H", "range_high": 90.0},
                {"date": "2026-03-01", "value": 95.0, "flag": "H", "range_high": 90.0},
                {"date": "2026-08-01", "value": 76.0, "flag": "N", "range_high": 90.0},
            ],
        },
        {
            "biomarker_name": "Triglycerides",
            "unit": "mg/dL",
            "data_points": [
                {"date": "2025-09-01", "value": 140.0, "flag": "N", "range_high": 150.0},
                {"date": "2026-03-01", "value": 135.0, "flag": "N", "range_high": 150.0},
                {"date": "2026-08-01", "value": 98.0, "flag": "N", "range_high": 150.0},
            ],
        },
        {
            "biomarker_name": "GGT",
            "unit": "U/L",
            "data_points": [
                {"date": "2026-03-01", "value": 15.0, "flag": "N", "range_high": 60.0},
                {"date": "2026-08-01", "value": 24.0, "flag": "N", "range_high": 60.0},
            ],
        },
    ]
    trends_41 = [
        {
            "biomarker_name": "Triglycerides",
            "unit": "mg/dL",
            "data_points": [
                {"date": "2026-05-15", "value": 145.0, "flag": "N", "range_high": 150.0},  # 15d post-stop (< 35d washout!)
                {"date": "2026-08-01", "value": 95.0, "flag": "N", "range_high": 150.0},
            ],
        },
    ]
    trends_42 = [
        {
            "biomarker_name": "Triglycerides",
            "unit": "mg/dL",
            "data_points": [
                {"date": "2024-11-01", "value": 175.0, "flag": "H", "range_high": 150.0},
                {"date": "2025-09-01", "value": 130.0, "flag": "N", "range_high": 150.0},
                {"date": "2026-08-01", "value": 115.0, "flag": "N", "range_high": 150.0},
            ],
        },
        {
            "biomarker_name": "GGT",
            "unit": "U/L",
            "data_points": [
                {"date": "2026-03-01", "value": 15.0, "flag": "N", "range_high": 60.0},
                {"date": "2026-08-01", "value": 21.0, "flag": "N", "range_high": 60.0},
            ],
        },
    ]
    trends_43 = [
        {
            "biomarker_name": "GGT",
            "unit": "U/L",
            "data_points": [
                {"date": "2026-03-01", "value": 50.0, "flag": "N", "range_high": 60.0},
                {"date": "2026-08-01", "value": 72.0, "flag": "H", "range_high": 60.0},
            ],
        },
    ]

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, uid, _unit="si": {
        40: trends_40, 41: trends_41, 42: trends_42, 43: trends_43
    }.get(uid, [])
    try:
        r40 = C.compute_correlations(conn, 40, window_days=180, refresh=True)
        check("Super EPA Pro -> Super EPA continuous use produces ZERO bogus ApoB/TG findings",
              len(r40["findings"]) == 0, str([f["id"] for f in r40["findings"]]))

        r41 = C.compute_correlations(conn, 41, window_days=180, refresh=True)
        check("draw inside omega-3 washout buffer (15d < 35d) produces ZERO bogus baseline findings",
              len(r41["findings"]) == 0, str([f["id"] for f in r41["findings"]]))

        r42 = C.compute_correlations(conn, 42, window_days=180, refresh=True)
        by42 = {f["id"]: f for f in r42["findings"]}
        om = by42.get("labs:ing:omega_3->triglycerides")
        check("genuine off-ingredient baseline merges Super EPA Pro + Super EPA into one Omega-3 (EPA/DHA) finding",
              om is not None
              and "Omega-3 (EPA/DHA)" in om["headline"]
              and om.get("merged_products") == ["Super EPA Pro", "Super EPA"]
              and not any("labs:supp:421" in k or "labs:supp:422" in k for k in by42),
              str(om))

        nac_ok = by42.get("labs:supp:423->ggt")
        check("NAC -> GGT (+40% inside normal range) uses plain-English headline, neutral tone, and in_range status",
              nac_ok is not None
              and "within the normal range" in nac_ok["headline"].lower()
              and "on-regimen vs. baseline" not in nac_ok["headline"]
              and nac_ok["tone"] == "neutral"
              and nac_ok.get("range_status") == "in_range"
              and "60" in (nac_ok.get("range_label") or ""),
              str(nac_ok))
        detail42 = (nac_ok.get("detail") or "").lower() if nac_ok else ""
        check("NAC -> GGT detail explains what GGT is, reference range, glutathione cycle, and alcohol/liver confounders",
              nac_ok is not None
              and "\n\n" in (nac_ok.get("detail") or "")
              and "gamma-glutamyl transferase" in detail42
              and "glutathione" in detail42
              and "alcohol" in detail42,
              detail42[:300])

        r43 = C.compute_correlations(conn, 43, window_days=180, refresh=True)
        nac_hi = next((f for f in r43["findings"] if "->ggt" in f["id"]), None)
        check("NAC -> GGT rising ABOVE normal range reports bad tone, high range_status, and clinician review note",
              nac_hi is not None
              and nac_hi["tone"] == "bad"
              and nac_hi.get("range_status") == "high"
              and "elevated" in nac_hi["headline"].lower()
              and "clinician" in (nac_hi.get("detail") or "").lower(),
              str(nac_hi))
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def test_friendly_genome_lab_copy_and_importance_ranking() -> None:
    """HUD-532: friendly Genome x Lab & PRS x Lab headlines/multi-paragraph details,
    strict APOE gating across new fields, and deterministic importance + novelty ranking
    with clinical-urgency priority and diversity-aware top-4 ordering."""
    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    for uid in (50, 51):
        C.invalidate_cache(uid)

    today = date.today()
    recent_draw = (today - timedelta(days=10)).isoformat()
    older_draw = (today - timedelta(days=200)).isoformat()

    # User 50: rich multi-domain record:
    # 1) UGT1A1 PharmCAT *80+*28/*80+*28 (Poor Metabolizer) + elevated Bilirubin + elevated ALT (highest clinical urgency!)
    conn.execute(
        "INSERT INTO pharmcat_diplotypes (user_id, gene, diplotype, phenotype, status, n_positions_missing, missing_depth_ok) "
        "VALUES (50, 'UGT1A1', '*80+*28/*80+*28', 'Poor Metabolizer', 'called', 0, 1)"
    )
    # 2) Low MI PRS (5th percentile) + in-range ApoB 0.9 g/L (reassuring static baseline fact)
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) "
        "VALUES (50, 'PGS000018', 'Myocardial infarction', 'clinical', 5.0, 0.97, 'vendored', 0)"
    )
    # 3) High Triglycerides PRS (93rd percentile -> '93rd') + elevated Triglycerides
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) "
        "VALUES (50, 'PGS000688', 'Triglycerides', 'clinical', 93.0, 0.96, 'vendored', 0)"
    )
    # 4) Low Vitamin D PRS (6th percentile) + in-range Vitamin D
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) "
        "VALUES (50, 'PGS002222', '25-hydroxyvitamin D', 'clinical', 6.0, 0.95, 'vendored', 0)"
    )
    # 5) NAC -> GGT +40% inside normal range (recent draw)
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (501, 50, 'NAC', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (501, ?, NULL, '600 mg')", [(today - timedelta(days=60)).isoformat()])
    # 6) Alcohol -> HRV and Alcohol -> RHR (well-known daily drivers; 2 signals from same exposure)
    for i in range(30):
        d = (today - timedelta(days=34 - i)).isoformat()
        next_d = (today - timedelta(days=33 - i)).isoformat()
        is_drink = (i % 3 == 0)
        conn.execute(
            "INSERT INTO food_log (user_id, log_date, calories, protein, alcohol_drinks, caffeine) "
            "VALUES (50, ?, 2200, 140, ?, 100)",
            [d, 3.0 if is_drink else 0.0],
        )
        conn.execute(
            "INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, deep_sleep_duration, "
            "rem_sleep_duration, average_hrv, lowest_heart_rate, latency, sleep_efficiency) "
            "VALUES (?, 50, ?, 'long_sleep', 27000, 5400, 5400, ?, ?, 480, 90)",
            [f"u50-{i}", next_d, 40.0 if is_drink else 62.0, 61.0 if is_drink else 50.0],
        )

    # User 51: 5th-percentile MI PRS + ELEVATED ApoB (1.2 g/L, flag H) -> MUST warn (bad tone, not immunity!)
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) "
        "VALUES (51, 'PGS000018', 'Myocardial infarction', 'clinical', 5.0, 0.97, 'vendored', 0)"
    )
    conn.commit()

    trends_50 = [
        {"biomarker_name": "Bilirubin", "unit": "umol/L", "data_points": [{"date": recent_draw, "value": 24.5, "flag": "H", "range_high": 21.0}]},
        {"biomarker_name": "ALT", "unit": "U/L", "data_points": [{"date": recent_draw, "value": 74.0, "flag": "H", "range_high": 45.0}]},
        {"biomarker_name": "Apolipoprotein B", "unit": "g/L", "data_points": [{"date": older_draw, "value": 0.9, "flag": "N", "range_high": 1.0}]},
        {"biomarker_name": "Triglycerides", "unit": "mg/dL", "data_points": [{"date": recent_draw, "value": 185.0, "flag": "H", "range_high": 150.0}]},
        {"biomarker_name": "25-OH Vitamin D", "unit": "ng/mL", "data_points": [{"date": older_draw, "value": 42.0, "flag": "N", "range_low": 30.0, "range_high": 100.0}]},
        {
            "biomarker_name": "GGT",
            "unit": "U/L",
            "data_points": [
                {"date": older_draw, "value": 15.0, "flag": "N", "range_high": 60.0},
                {"date": recent_draw, "value": 21.0, "flag": "N", "range_high": 60.0},
            ],
        },
    ]
    trends_51 = [
        {"biomarker_name": "Apolipoprotein B", "unit": "g/L", "data_points": [{"date": recent_draw, "value": 1.2, "flag": "H", "range_high": 1.0}]},
    ]

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, uid, _unit="si": {50: trends_50, 51: trends_51}.get(uid, [])
    try:
        r50 = C.compute_correlations(conn, 50, window_days=180, refresh=True)
        findings50 = r50["findings"]
        by50 = {f["id"]: f for f in findings50}

        # 1. UGT1A1 clean headline + diplotype in technical_label + ALT named in multi-paragraph detail
        ugt = by50.get("gen:ugt1a1->bilirubin")
        check("UGT1A1 headline is clean plain-English without raw diplotype clutter",
              ugt is not None
              and "*80+*28" not in ugt["headline"]
              and "liver enzyme" in ugt["headline"].lower()
              and ugt.get("technical_label") == "*80+*28/*80+*28 · Poor Metabolizer",
              str(ugt["headline"] if ugt else None))
        check("UGT1A1 detail is multi-paragraph and names elevated ALT",
              ugt is not None and "\n\n" in (ugt.get("detail") or "") and "ALT" in (ugt.get("detail") or ""),
              str(ugt.get("detail") if ugt else None)[:240])

        # 2. MI PRS (5th percentile) x ApoB 0.9 g/L friendly expanded insight
        mi = by50.get("gen:prs:PGS000018->apob / ldl")
        check("MI PRS 5th percentile x ApoB has clean headline, 5th ordinal, and non-immunity multi-paragraph detail",
              mi is not None
              and "PGS000018" not in mi["headline"]
              and "5th percentile" in (mi.get("technical_label") or "")
              and "\n\n" in (mi.get("detail") or "")
              and "immunity" in (mi.get("detail") or "").lower()
              and "0.9 g/L" in (mi.get("detail") or ""),
              str(mi))

        # 3. Triglycerides PRS uses proper English ordinal ('93rd percentile')
        tg = by50.get("gen:prs:PGS000688->triglycerides")
        check("Triglycerides PRS uses 93rd percentile ordinal and multi-paragraph detail",
              tg is not None and "93rd percentile" in (tg.get("technical_label") or "") and "\n\n" in (tg.get("detail") or ""),
              str(tg.get("technical_label") if tg else None))

        # 4. Importance + Novelty ranking checks
        check("every finding carries integer importance_score (1-100) and novelty_score (5-100)",
              all(isinstance(f.get("importance_score"), int) and 1 <= f["importance_score"] <= 100
                  and isinstance(f.get("novelty_score"), int) and 5 <= f["novelty_score"] <= 100
                  for f in findings50))
        nac50 = by50.get("labs:supp:501->ggt")
        check("clinical urgency (UGT1A1 + elevated ALT) outranks in-range NAC->GGT and low-risk MI PRS",
              ugt is not None and nac50 is not None and mi is not None
              and ugt["importance_score"] > nac50["importance_score"] > mi["importance_score"],
              f"ugt={ugt['importance_score'] if ugt else None} nac={nac50['importance_score'] if nac50 else None} mi={mi['importance_score'] if mi else None}")
        check("UGT1A1 + elevated liver enzyme ranks #1 overall",
              findings50[0]["id"] == "gen:ugt1a1->bilirubin",
              str([(f["id"], f["importance_score"]) for f in findings50[:5]]))
        top4_cats = {f["category"] for f in findings50[:4]}
        top4_exps = [C._exposure_diversity_key(f) for f in findings50[:4]]
        check("top 4 ordering spans all 3 categories and avoids duplicate alcohol slots",
              len(top4_cats) == 3 and top4_exps.count("fast:alcohol") <= 1,
              f"cats={top4_cats} exps={top4_exps}")
        check("freshness_label uses factual US date format",
              bool(ugt and ugt.get("freshness_label") and ugt["freshness_label"].startswith("Updated ")),
              str(ugt.get("freshness_label") if ugt else None))

        # 5. Novelty boost for 'new' / 'reversed' status vs 'steady'
        sample_f = dict(nac50)
        sample_f["status"] = "steady"
        imp_steady, nov_steady, _ = C._score_finding_importance(sample_f, event_date_iso=older_draw, today_iso=today.isoformat())
        sample_f["status"] = "new"
        imp_new, nov_new, fresh_new = C._score_finding_importance(sample_f, event_date_iso=recent_draw, today_iso=today.isoformat())
        check("recent + new finding gets strictly higher novelty & importance than older steady finding",
              nov_new > nov_steady and imp_new > imp_steady and (fresh_new or "").startswith("New"),
              f"steady=({imp_steady},{nov_steady}) new=({imp_new},{nov_new},{fresh_new})")

        # 6. Low MI PRS + ELEVATED ApoB -> bad tone & warns low PRS never makes elevated ApoB safe
        r51 = C.compute_correlations(conn, 51, window_days=180, refresh=True)
        mi51 = next((f for f in r51["findings"] if "PGS000018" in f["id"]), None)
        check("low MI PRS + elevated ApoB warns with bad tone (never dismisses elevated ApoB)",
              mi51 is not None and mi51["tone"] == "bad" and "Discordant" in mi51["effect_label"]
              and "immunity" in (mi51.get("detail") or "").lower(),
              str(mi51))

        # 7. APOE safety net scans new fields (detail, technical_label, merged_products)
        check("_finding_mentions_apoe catches APOE in detail/technical_label/merged_products",
              C._finding_mentions_apoe({"detail": "Carries APOE e4 allele"})
              and C._finding_mentions_apoe({"technical_label": "APOE rs429358"})
              and C._finding_mentions_apoe({"merged_products": ["APOE Formula"]})
              and not C._finding_mentions_apoe({"technical_label": "PGS000019_xAPOE · 93rd percentile", "qualifiers": ["Calculated without the APOE region"]}))
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def test_review_fixes_ugt1a1_creatine_and_prs_edge_cases() -> None:
    """HUD-532 review fixes (#54 geneticist, #55 QA):
    - Every SI.SUPPLEMENT_BIOMARKER_RULES key is present in _CANONICAL_INGREDIENT_DISPLAY (incl. creatine).
    - UGT1A1 with no liver enzymes on file never asserts liver enzymes are normal.
    - UGT1A1 with elevated ALP or elevated Direct Bilirubin warns clinician review.
    - UGT1A1 with markedly elevated bilirubin (> 2.5x ULN) warns clinician review.
    - Extreme PRS floats clamp to 1st..99th percentile; BP 120-129 is neutral range_status=None.
    """
    from backend.services import supplement_insights as SI

    missing_display = [k for k, _, _ in SI.SUPPLEMENT_BIOMARKER_RULES if k not in C._CANONICAL_INGREDIENT_DISPLAY]
    check("every SI.SUPPLEMENT_BIOMARKER_RULES key is covered by _CANONICAL_INGREDIENT_DISPLAY",
          missing_display == [] and C._CANONICAL_INGREDIENT_DISPLAY.get("creatine") == "Creatine",
          str(missing_display))

    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    for uid in (60, 61, 62, 63, 64):
        C.invalidate_cache(uid)
        conn.execute(
            "INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, depth, genotype_quality) "
            "VALUES (?, 'rs887829', 'chr2', 233759924, 'C', 'T', '1/1', 30, 99)",
            [uid],
        )

    # User 64: extreme PRS (0.2 -> 1st percentile) + CAD x LDL + BP 124 mmHg (elevated 120-129)
    # + single-product "APOE NAC" supplement (SEC-01: MUST be suppressed via links scan when APOE hidden)
    today = date.today()
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) "
        "VALUES (64, 'PGS000018', 'Coronary artery disease', 'clinical', 0.2, 0.97, 'vendored', 0)"
    )
    conn.execute(
        "INSERT INTO prs_scores (user_id, pgs_id, trait, category, percentile, coverage, source, apoe_excluded) "
        "VALUES (64, 'PGS002257', 'Systolic blood pressure', 'clinical', 99.8, 0.96, 'vendored', 0)"
    )
    for i in range(5):
        conn.execute(
            "INSERT INTO withings_blood_pressure (user_id, date, systolic, diastolic) VALUES (64, ?, 124.0, 78.0)",
            [(today - timedelta(days=i + 1)).isoformat()],
        )
    conn.execute("INSERT INTO supplement_definitions (id, user_id, name, kind) VALUES (641, 64, 'APOE NAC', 'supplement')")
    conn.execute("INSERT INTO supplement_periods (definition_id, start_date, end_date, morning_dose) VALUES (641, '2026-05-01', NULL, '600 mg')")
    conn.commit()

    # 60: elevated Total Bilirubin ONLY (no liver enzymes on file)
    trends_60 = [
        {"biomarker_name": "Total Bilirubin", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 1.8, "flag": "H", "range_high": 1.2}]},
    ]
    # 61: elevated Total Bilirubin + elevated Alkaline phosphatase (ALP)
    trends_61 = [
        {"biomarker_name": "Total Bilirubin", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 1.8, "flag": "H", "range_high": 1.2}]},
        {"biomarker_name": "Alkaline phosphatase", "unit": "U/L", "data_points": [{"date": "2026-08-01", "value": 165.0, "flag": "H", "range_high": 120.0}]},
    ]
    # 62: elevated Total Bilirubin + elevated Direct Bilirubin (conjugated -> NOT Gilbert's!)
    trends_62 = [
        {"biomarker_name": "Total Bilirubin", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 1.9, "flag": "H", "range_high": 1.2}]},
        {"biomarker_name": "Direct Bilirubin", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 0.7, "flag": "H", "range_high": 0.3}]},
    ]
    # 63: markedly elevated Total Bilirubin (> 2.5x ULN: 4.0 vs 1.2)
    trends_63 = [
        {"biomarker_name": "Total Bilirubin", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 4.0, "flag": "H", "range_high": 1.2}]},
        {"biomarker_name": "ALT", "unit": "U/L", "data_points": [{"date": "2026-08-01", "value": 24.0, "flag": "N", "range_high": 45.0}]},
    ]
    # 64: in-range LDL Cholesterol for CAD PRS + GGT for single-product "APOE NAC" leak test
    trends_64 = [
        {"biomarker_name": "LDL Cholesterol", "unit": "mg/dL", "data_points": [{"date": "2026-08-01", "value": 88.0, "flag": "N", "range_high": 100.0}]},
        {
            "biomarker_name": "GGT",
            "unit": "U/L",
            "data_points": [
                {"date": "2026-03-01", "value": 15.0, "flag": "N", "range_high": 60.0},
                {"date": "2026-08-01", "value": 24.0, "flag": "N", "range_high": 60.0},
            ],
        },
    ]

    orig_loader = C._load_blood_trends
    C._load_blood_trends = lambda _conn, uid, _unit="si": {
        60: trends_60, 61: trends_61, 62: trends_62, 63: trends_63, 64: trends_64
    }.get(uid, [])
    try:
        u60 = next(f for f in C.compute_correlations(conn, 60, refresh=True)["findings"] if f["id"] == "gen:ugt1a1->bilirubin")
        check("UGT1A1 with NO liver enzymes on file does NOT assert liver enzymes are normal",
              "not currently on file" in (u60.get("detail") or "").lower()
              and "not elevated on record" not in (u60.get("detail") or "").lower()
              and "liver enzymes on file are not elevated" not in u60["summary"].lower(),
              u60["summary"])

        u61 = next(f for f in C.compute_correlations(conn, 61, refresh=True)["findings"] if f["id"] == "gen:ugt1a1->bilirubin")
        check("UGT1A1 with elevated ALP routes to bad liver-enzyme warning",
              u61["tone"] == "bad" and "check liver enzymes" in u61["effect_label"] and "Alkaline phosphatase" in (u61.get("detail") or ""),
              str(u61["effect_label"]))

        u62 = next(f for f in C.compute_correlations(conn, 62, refresh=True)["findings"] if f["id"] == "gen:ugt1a1->bilirubin")
        check("UGT1A1 with elevated Direct Bilirubin warns clinician without calling it an enzyme",
              u62["tone"] == "bad" and "check liver panel" in u62["effect_label"]
              and "direct bilirubin" in u62["headline"].lower()
              and "enzyme" not in u62["headline"].lower(),
              str(u62["headline"]))

        u63 = next(f for f in C.compute_correlations(conn, 63, refresh=True)["findings"] if f["id"] == "gen:ugt1a1->bilirubin")
        check("UGT1A1 with markedly elevated bilirubin (>2.5x ULN) warns bad and avoids 'mildly elevated'",
              u63["tone"] == "bad" and "markedly elevated" in u63["effect_label"]
              and "mildly elevated" not in u63["headline"].lower(),
              str(u63["headline"]))

        by64 = {f["id"]: f for f in C.compute_correlations(conn, 64, refresh=True)["findings"]}
        cad64 = by64.get("gen:prs:PGS000018->apob / ldl")
        check("extreme low PRS 0.2 clamps to 1st percentile and interpolates matched CAD + LDL Cholesterol",
              cad64 is not None
              and "1st percentile" in (cad64.get("technical_label") or "")
              and "0th" not in (cad64.get("detail") or "")
              and "100%" not in (cad64.get("detail") or "")
              and "coronary artery disease" in (cad64.get("detail") or "").lower()
              and "LDL Cholesterol" in (cad64.get("detail") or ""),
              str(cad64))
        bp64 = by64.get("gen:prs:PGS002257->blood pressure")
        check("extreme high PRS 99.8 clamps to 99th percentile and BP 120-129 uses neutral range_status=None",
              bp64 is not None
              and "99th percentile" in (bp64.get("technical_label") or "")
              and bp64.get("range_status") is None
              and "120–129" in (bp64.get("range_label") or ""),
              str(bp64))
        check("SEC-01: single-product 'APOE NAC' supplement is suppressed when APOE is hidden (links scanned)",
              not any("labs:supp:641" in fid for fid in by64)
              and C._finding_mentions_apoe({"links": [{"label": "APOE NAC", "path": "/supplements/641"}]}),
              str(sorted(by64)))
    finally:
        C._load_blood_trends = orig_loader
        conn.close()


def _run() -> int:
    test_math_primitives()
    test_fast_moving_gating_and_silence()
    test_labs_genetics_apoe_and_clinical_rules()
    test_edge_cases_and_fail_closed_regressions()
    test_archived_supplements_and_cache_invalidation()
    test_composite_wearable_deduplication()
    test_active_ingredient_continuity_and_readable_lab_supplements()
    test_friendly_genome_lab_copy_and_importance_ranking()
    test_review_fixes_ugt1a1_creatine_and_prs_edge_cases()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
