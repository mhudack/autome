#!/usr/bin/env python3
"""Unit tests for Withings segmental body composition sync, m268, and service (HUD-565)."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.migrations import m268_withings_segmental_body_comp as m268  # noqa: E402
from backend.services import account_data, withings_segmental as ws  # noqa: E402
from mcp_server import dna_server  # noqa: E402
from pipeline import withings_client as wc  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}: {detail}")
        failures.append(name)


class _SqliteCompatConn:
    """Thin wrapper translating %s -> ? so Postgres-style service queries run on SQLite."""
    def __init__(self, raw: sqlite3.Connection):
        self._raw = raw
    def execute(self, sql: str, params=()):
        return self._raw.execute(sql.replace("%s", "?"), params)
    def executescript(self, sql: str):
        return self._raw.executescript(sql)
    def commit(self):
        return self._raw.commit()
    def rollback(self):
        return self._raw.rollback()


def _make_db() -> _SqliteCompatConn:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    conn = _SqliteCompatConn(raw)
    conn.executescript("""
        CREATE TABLE genome_qc_reports (user_id INTEGER, sex_profile TEXT, sex_inferred TEXT, created_at TEXT);
        CREATE TABLE health_questionnaire (id INTEGER PRIMARY KEY, user_id INTEGER, question_key TEXT, answer TEXT, updated_at TEXT);
        CREATE TABLE user_time_zones (user_id INTEGER PRIMARY KEY, tz TEXT);
        CREATE TABLE withings_measurements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            grpid INTEGER NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            weight REAL,
            fat_mass REAL,
            fat_free_mass REAL,
            fat_ratio REAL,
            muscle_mass REAL,
            bone_mass REAL,
            hydration REAL,
            heart_rate INTEGER,
            pulse_wave_velocity REAL,
            extracellular_water REAL,
            intracellular_water REAL,
            visceral_fat REAL,
            basal_metabolic_rate REAL,
            metabolic_age REAL,
            device_model TEXT,
            measure_positions TEXT,
            is_outlier BOOLEAN DEFAULT FALSE,
            outlier_reason TEXT,
            raw_json TEXT,
            UNIQUE (grpid, user_id)
        );
        CREATE TABLE withings_segmental_measurements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            grpid INTEGER NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            position INTEGER NOT NULL,
            segment TEXT NOT NULL,
            fat_free_mass REAL,
            fat_mass REAL,
            muscle_mass REAL,
            fat_ratio REAL,
            device_model TEXT,
            raw_json TEXT,
            UNIQUE (user_id, grpid, position)
        );
    """)
    return conn


def _body_scan_group(grpid: int, ts_epoch: int, *, torso_m: float = 34.5, la_m: float = 4.2, ra_m: float = 4.0) -> dict:
    return {
        "grpid": grpid,
        "date": ts_epoch,
        "model": "Body Scan",
        "modelid": 10,
        "measures": [
            {"type": 1, "value": 8500, "unit": -2},
            {"type": 5, "value": 6800, "unit": -2, "position": 7},
            {"type": 6, "value": 2000, "unit": -2},
            {"type": 8, "value": 1700, "unit": -2, "position": 7},
            {"type": 76, "value": 6450, "unit": -2, "position": 7},
            {"type": 77, "value": 4900, "unit": -2, "position": 7},
            {"type": 88, "value": 350, "unit": -2, "position": 7},
            {"type": 168, "value": 1950, "unit": -2, "position": 7},
            {"type": 169, "value": 2950, "unit": -2, "position": 7},
            {"type": 170, "value": 45, "unit": -1, "position": 7},
            {"type": 226, "value": 1920, "unit": 0, "position": 7},
            {"type": 227, "value": 38, "unit": 0, "position": 7},
            # Segmental: 173=FFM, 174=Fat, 175=Muscle
            {"type": 173, "value": int(round((torso_m + 1.5) * 100)), "unit": -2, "position": 12},
            {"type": 174, "value": 900, "unit": -2, "position": 12},
            {"type": 175, "value": int(round(torso_m * 100)), "unit": -2, "position": 12},
            {"type": 173, "value": int(round((la_m + 0.2) * 100)), "unit": -2, "position": 3},
            {"type": 174, "value": 80, "unit": -2, "position": 3},
            {"type": 175, "value": int(round(la_m * 100)), "unit": -2, "position": 3},
            {"type": 173, "value": int(round((ra_m + 0.2) * 100)), "unit": -2, "position": 2},
            {"type": 174, "value": 75, "unit": -2, "position": 2},
            {"type": 175, "value": int(round(ra_m * 100)), "unit": -2, "position": 2},
            {"type": 173, "value": 1150, "unit": -2, "position": 10},
            {"type": 174, "value": 320, "unit": -2, "position": 10},
            {"type": 175, "value": 1080, "unit": -2, "position": 10},
            {"type": 173, "value": 1140, "unit": -2, "position": 11},
            {"type": 174, "value": 310, "unit": -2, "position": 11},
            {"type": 175, "value": 1070, "unit": -2, "position": 11},
        ],
    }


def test_m268_and_registry_wiring():
    class _FakeConn:
        def __init__(self):
            self.stmts = []
            self.committed = False
        def execute(self, sql, params=None):
            self.stmts.append(sql)
        def commit(self):
            self.committed = True

    c = _FakeConn()
    m268.migrate(c)
    check("m268 version is 268", m268.MIGRATION_VERSION == 268)
    check("m268 starts with lock_timeout", c.stmts[0] == m268.LOCK_TIMEOUT)
    check("m268 committed", c.committed)
    check("m268 creates withings_segmental_measurements",
          any("CREATE TABLE IF NOT EXISTS withings_segmental_measurements" in s for s in c.stmts))
    check("m268 resets measurements history_complete for backfill",
          any("UPDATE withings_sync_state" in s and "history_complete = FALSE" in s for s in c.stmts))
    check("withings_segmental_measurements in account_data.BY_USER_ID",
          "withings_segmental_measurements" in account_data.BY_USER_ID)
    check("withings_segmental_measurements in dna_server._SQL_OWNED_TABLES",
          "withings_segmental_measurements" in dna_server._SQL_OWNED_TABLES)
    for mt in ("168", "169", "170", "173", "174", "175", "226", "227"):
        check(f"DEFAULT_BODY_MEASTYPES includes {mt}", mt in wc.DEFAULT_BODY_MEASTYPES.split(","))


def test_untrusted_payload_validation():
    # Hostile values: huge exponent, bool position, out-of-range position, non-string model, missing grpid
    hostile = {
        "grpid": 9001,
        "date": 1765612800,
        "model": {"unexpected": "dict"},
        "measures": [
            "not-a-dict",
            {"type": 1, "value": 80, "unit": 1000000},            # DoS huge unit -> skipped
            {"type": 1, "value": None, "unit": -2},                # None value -> skipped
            {"type": 1, "value": True, "unit": 0},                 # bool value -> skipped
            {"type": 175, "value": 400, "unit": -2, "position": True},      # bool pos -> skipped
            {"type": 175, "value": 400, "unit": -2, "position": -5},        # negative pos -> skipped
            {"type": 175, "value": 400, "unit": -2, "position": 999999},    # huge pos -> skipped
            {"type": 175, "value": 400, "unit": -2, "position": 99},        # unknown valid pos -> stored as pos_99
            {"type": 174, "value": 0, "unit": -2, "position": 12},          # 0 fat + 0 ffm -> no div-by-zero
            {"type": 173, "value": 0, "unit": -2, "position": 12},
        ],
    }
    parsed = wc._parse_measure_group(hostile)
    check("hostile non-string model becomes None", parsed["device_model"] is None)
    check("hostile huge unit skipped (no weight)", "weight" not in parsed)
    check("hostile bool/negative/huge positions rejected, unknown pos=99 stored as pos_99",
          set(parsed["segments"].keys()) == {12, 99} and parsed["segments"][99]["segment"] == "pos_99",
          parsed["segments"])
    check("0+0 fat_ratio guard returns None", parsed["segments"][12]["fat_ratio"] is None)

    check("missing grpid skipped cleanly", wc._parse_measure_group({"date": 1765612800, "measures": []})["grpid"] is None)
    check("NaN/Inf filtered by _round_or_none",
          ws._round_or_none(float("nan")) is None and ws._round_or_none(float("inf")) is None)


def test_parse_upsert_and_aggregation():
    conn = _make_db()
    conn.execute(
        "INSERT INTO genome_qc_reports (user_id, sex_profile, created_at) VALUES (1, 'male', '2026-01-01'), (2, 'female', '2026-01-01')"
    )
    conn.commit()

    # Two scans on the same day for user 1 (later one wins in daily series) + earlier day
    grp_old = _body_scan_group(1001, 1764547200, torso_m=33.8, la_m=4.0, ra_m=3.9)   # 2025-12-01
    grp_am = _body_scan_group(1002, 1765584000, torso_m=34.1, la_m=4.1, ra_m=4.0)    # 2025-12-13 00:00
    grp_pm = _body_scan_group(1003, 1765612800, torso_m=34.6, la_m=4.3, ra_m=4.1)    # 2025-12-13 08:00
    # Segmental-only group for user 4 (partial: only torso + left_arm -> shares must be None)
    grp_partial = {
        "grpid": 4001,
        "date": 1765612800,
        "model": "Body Scan",
        "measures": [
            {"type": 175, "value": 3000, "unit": -2, "position": 12},
            {"type": 175, "value": 350, "unit": -2, "position": 3},
            {"type": 175, "value": 100, "unit": -2, "position": 99},  # unknown pos filtered from API
        ],
    }
    # Canary scan for user 2
    grp_u2 = _body_scan_group(2001, 1765612800, torso_m=22.0, la_m=2.1, ra_m=2.1)

    wc._upsert_measurement(conn, grp_old, user_id=1)
    wc._upsert_measurement(conn, grp_am, user_id=1)
    wc._upsert_measurement(conn, grp_pm, user_id=1)
    # Re-upsert grp_pm to verify idempotency (no duplicates)
    wc._upsert_measurement(conn, grp_pm, user_id=1)
    wc._upsert_measurement(conn, grp_u2, user_id=2)
    wc._upsert_measurement(conn, grp_partial, user_id=4)
    conn.commit()

    seg_count_u1 = conn.execute(
        "SELECT COUNT(*) FROM withings_segmental_measurements WHERE user_id = 1"
    ).fetchone()[0]
    check("user 1 has 15 segmental rows (3 scans x 5 segments, no duplicates)", seg_count_u1 == 15, seg_count_u1)
    meas_count_u1 = conn.execute(
        "SELECT COUNT(*) FROM withings_measurements WHERE user_id = 1"
    ).fetchone()[0]
    check("user 1 has 3 whole-body rows (no duplicates)", meas_count_u1 == 3, meas_count_u1)

    m_row = conn.execute(
        "SELECT visceral_fat, extracellular_water, intracellular_water, basal_metabolic_rate, metabolic_age, device_model, measure_positions "
        "FROM withings_measurements WHERE user_id = 1 AND grpid = 1003"
    ).fetchone()
    check("whole-body Body Scan extras stored",
          m_row["visceral_fat"] == 4.5
          and m_row["extracellular_water"] == 19.5
          and m_row["intracellular_water"] == 29.5
          and m_row["basal_metabolic_rate"] == 1920.0
          and m_row["metabolic_age"] == 38.0
          and m_row["device_model"] == "Body Scan",
          dict(m_row))
    pos_map = json.loads(m_row["measure_positions"])
    check("measure_positions preserves position=7 on whole-body metrics",
          pos_map.get("muscle_mass") == 7 and pos_map.get("visceral_fat") == 7, pos_map)

    with patch.object(ws, "today_iso", return_value="2025-12-13"):
        res1 = ws.get_segmental_body_comp(conn, 1, days=3650)
        res1_7d = ws.get_segmental_body_comp(conn, 1, days=7)
        res2 = ws.get_segmental_body_comp(conn, 2, days=3650)
        res3 = ws.get_segmental_body_comp(conn, 3, days=3650)
        res4 = ws.get_segmental_body_comp(conn, 4, days=3650)

    check("user 1 has_data=True and male anatomy", res1["has_data"] is True and res1["anatomy"] == "male")
    check("user 1 total_scans=3, daily series deduplicated to 2 days",
          res1["total_scans"] == 3 and len(res1["series"]) == 2,
          (res1["total_scans"], len(res1["series"])))
    check("days=7 cutoff filters out 2025-12-01 scan",
          len(res1_7d["series"]) == 1 and res1_7d["series"][0]["date"] == "2025-12-13",
          [s["date"] for s in res1_7d["series"]])
    check("series entries carry muscle_share_pct & fat_free_share_pct when all 5 segments present",
          res1["series"][0]["segments"]["torso"]["muscle_share_pct"] is not None
          and res1["series"][0]["segments"]["torso"]["fat_free_share_pct"] is not None,
          res1["series"][0]["segments"]["torso"])

    latest = res1["latest"]
    check("latest picks afternoon scan (grpid=1003)", latest["grpid"] == 1003, latest["grpid"])
    check("latest torso muscle=34.6 and position=12",
          latest["segments"]["torso"]["muscle_mass"] == 34.6
          and latest["segments"]["torso"]["position"] == 12,
          latest["segments"]["torso"])
    check("latest torso fat_ratio derived accurately (9.0 / (9.0 + 36.1) * 100 = 20.0%)",
          latest["segments"]["torso"]["fat_ratio"] == 20.0,
          latest["segments"]["torso"]["fat_ratio"])
    check("arms & legs symmetry math exact",
          latest["symmetry"]["arms_muscle_diff_kg"] == 0.2
          and latest["symmetry"]["arms_muscle_pct_diff"] == 4.8
          and latest["symmetry"]["legs_muscle_diff_kg"] == 0.1,
          latest["symmetry"])
    check("whole_body extras returned for user 1",
          res1["whole_body"]["visceral_fat"] == 4.5 and res1["whole_body"]["basal_metabolic_rate"] == 1920.0,
          res1["whole_body"])

    # Strict tenant isolation: user 2 sees only their own 22.0 kg torso, never user 1's 34.6 kg
    check("user 2 isolated with female anatomy and 22.0 kg torso",
          res2["anatomy"] == "female"
          and res2["total_scans"] == 1
          and res2["latest"]["segments"]["torso"]["muscle_mass"] == 22.0,
          (res2["anatomy"], res2["total_scans"], res2["latest"]["segments"]["torso"]))

    # Empty user returns clean has_data=False
    check("user 3 with no data returns has_data=False",
          res3["has_data"] is False and res3["series"] == [] and res3["latest"] is None)

    # Partial segmental-only scan: stored without whole-body row, pos_99 excluded, shares=None, missing-limb symmetry=None
    u4_whole = conn.execute("SELECT COUNT(*) FROM withings_measurements WHERE user_id = 4").fetchone()[0]
    check("segmental-only group writes 0 whole-body rows and 3 segmental rows (incl pos_99)",
          u4_whole == 0
          and conn.execute("SELECT COUNT(*) FROM withings_segmental_measurements WHERE user_id = 4").fetchone()[0] == 3)
    check("partial scan excludes unknown pos_99, omits shares (<5 segments), and sets missing-limb symmetry to None",
          set(res4["latest"]["segments"].keys()) == {"torso", "left_arm"}
          and res4["latest"]["segments"]["torso"]["muscle_share_pct"] is None
          and res4["latest"]["symmetry"]["arms_muscle_diff_kg"] is None,
          res4["latest"])


def test_regional_training_aggregation() -> None:
    raw_conn = sqlite3.connect(":memory:")
    raw_conn.row_factory = sqlite3.Row
    conn = _SqliteCompatConn(raw_conn)
    conn.executescript(
        """
        CREATE TABLE withings_measurements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, grpid INTEGER, date TEXT, timestamp TEXT,
            weight REAL, fat_mass REAL, fat_free_mass REAL, fat_ratio REAL,
            muscle_mass REAL, bone_mass REAL, hydration REAL,
            heart_rate REAL, pulse_wave_velocity REAL,
            extracellular_water REAL, intracellular_water REAL,
            visceral_fat REAL, basal_metabolic_rate REAL, metabolic_age REAL,
            device_model TEXT, measure_positions TEXT, is_outlier BOOLEAN DEFAULT FALSE, raw_json TEXT,
            UNIQUE (grpid, user_id)
        );
        CREATE TABLE withings_segmental_measurements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, grpid INTEGER NOT NULL,
            date TEXT NOT NULL, timestamp TEXT NOT NULL,
            position INTEGER NOT NULL, segment TEXT NOT NULL,
            fat_free_mass REAL, fat_mass REAL, muscle_mass REAL, fat_ratio REAL,
            device_model TEXT, raw_json TEXT,
            UNIQUE (user_id, grpid, position)
        );
        CREATE TABLE genome_qc_reports (
            user_id INTEGER, sex_profile TEXT, sex_inferred TEXT, created_at TEXT
        );
        CREATE TABLE exercise_library (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, name TEXT, category TEXT, muscle_group TEXT
        );
        CREATE TABLE manual_workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, name TEXT, start_time TEXT NOT NULL,
            timezone TEXT, status TEXT NOT NULL
        );
        CREATE TABLE manual_sets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, workout_id INTEGER NOT NULL,
            exercise_name TEXT NOT NULL, set_type TEXT, is_warmup_exercise INTEGER DEFAULT 0,
            weight_kg REAL, reps INTEGER, duration_seconds REAL, distance_meters REAL
        );
        """
    )
    # Minimal segmental scan for user 1 and user 2
    ts_scan = int(datetime(2026, 6, 10, 8, 0, tzinfo=timezone.utc).timestamp())
    wc._upsert_measurement(conn, _body_scan_group(5001, ts_scan, torso_m=34.0), user_id=1)
    wc._upsert_measurement(conn, _body_scan_group(5002, ts_scan, torso_m=22.0), user_id=2)

    # User 1 completed workout on 2026-06-09 (inside 7d window relative to 2026-06-10):
    # - 3 working sets Bench Press (80kg x 10 = 800kg/set): primary chest (torso), secondary shoulders (torso) + triceps (arms)
    #   -> Torso gets 3.0 effective sets (NOT 4.5, no intra-region double count!), Arms gets 1.5 effective sets.
    # - 2 working sets Back Squat (100kg x 5 = 500kg/set): primary quads/glutes (legs), secondary hamstrings (legs) + lower_back (torso)
    #   -> Legs gets 2.0 effective sets, Torso gets +1.0 effective sets (secondary lower_back).
    # - 1 warmup set Bench Press -> MUST be excluded.
    # - 1 in_progress workout -> MUST be excluded.
    # User 2 completed workout on 2026-06-09: 4 sets Bicep Curl -> MUST NOT leak into user 1.
    conn.execute(
        "INSERT INTO manual_workouts (id, user_id, name, start_time, timezone, status) VALUES "
        "(1, 1, 'Upper/Lower', '2026-06-09T18:00:00+00:00', 'UTC', 'completed'), "
        "(2, 1, 'Draft', '2026-06-10T09:00:00+00:00', 'UTC', 'in_progress'), "
        "(3, 2, 'Arms', '2026-06-09T18:00:00+00:00', 'UTC', 'completed')"
    )
    conn.execute(
        "INSERT INTO manual_sets (user_id, workout_id, exercise_name, set_type, is_warmup_exercise, weight_kg, reps) VALUES "
        "(1, 1, 'Bench Press', 'working', 0, 80, 10), "
        "(1, 1, 'Bench Press', 'working', 0, 80, 10), "
        "(1, 1, 'Bench Press', 'working', 0, 80, 10), "
        "(1, 1, 'Bench Press', 'warmup', 0, 40, 10), "
        "(1, 1, 'Back Squat', 'working', 0, 100, 5), "
        "(1, 1, 'Back Squat', 'working', 0, 100, 5), "
        "(1, 2, 'Bicep Curl', 'working', 0, 20, 10), "
        "(2, 3, 'Bicep Curl', 'working', 0, 15, 12), "
        "(2, 3, 'Bicep Curl', 'working', 0, 15, 12), "
        "(2, 3, 'Bicep Curl', 'working', 0, 15, 12), "
        "(2, 3, 'Bicep Curl', 'working', 0, 15, 12)"
    )

    orig_today = ws.today_iso
    ws.today_iso = lambda _conn, _uid: "2026-06-10"
    try:
        res1 = ws.get_segmental_body_comp(conn, 1, days=90)
        res2 = ws.get_segmental_body_comp(conn, 2, days=90)
    finally:
        ws.today_iso = orig_today

    t1 = res1["training"]
    check("training has_data=True for user 1 with 1 workout day",
          t1["has_data"] is True and len(t1["daily"]) == 1 and t1["daily"][0]["date"] == "2026-06-09",
          t1["daily"])
    d1 = t1["daily"][0]
    check("regional sets avoid intra-region double counting (torso=4.0, arms=1.5, legs=2.0)",
          d1["total_sets"] == 5
          and d1["regions"]["torso"]["effective_sets"] == 4.0
          and d1["regions"]["torso"]["direct_sets"] == 3
          and d1["regions"]["arms"]["effective_sets"] == 1.5
          and d1["regions"]["legs"]["effective_sets"] == 2.0,
          d1)
    m7_u1 = {m["id"]: m for m in t1["muscles"]["7"]}
    check("per-muscle 7d matches heatmap taxonomy (chest=3.0, triceps=1.5, quads=2.0, biceps=0.0)",
          m7_u1["chest"]["effective_sets"] == 3.0
          and m7_u1["triceps"]["effective_sets"] == 1.5
          and m7_u1["quads"]["effective_sets"] == 2.0
          and m7_u1["biceps"]["effective_sets"] == 0.0,
          {k: m7_u1[k]["effective_sets"] for k in ("chest", "triceps", "quads", "biceps")})

    # Tenant isolation: user 2 only sees 4.0 arms sets, 0 torso, 0 legs
    d2 = res2["training"]["daily"][0]
    check("training strictly tenant-isolated (user 2 sees only 4.0 arms sets)",
          d2["regions"]["arms"]["effective_sets"] == 4.0
          and d2["regions"]["torso"]["effective_sets"] == 0.0
          and d2["regions"]["legs"]["effective_sets"] == 0.0,
          d2)


if __name__ == "__main__":
    test_m268_and_registry_wiring()
    test_untrusted_payload_validation()
    test_parse_upsert_and_aggregation()
    test_regional_training_aggregation()
    if failures:
        print(f"\n{len(failures)} failed: {failures}")
        sys.exit(1)
    print("\nall passed")
