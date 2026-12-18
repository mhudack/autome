#!/usr/bin/env python3
"""Tests for Peloton MCP tool exposure (HUD-574).

Verifies every Peloton MCP surface on an in-memory SQLite fixture:
  - get_workouts(source='all') matches & deduplicates Peloton + Apple Health + Oura
  - get_workouts(source='peloton') preserves matched biometrics & HR hierarchy
  - get_workouts(source='peloton', detail='full') includes performance_graph, zone2_minutes, sync
  - get_workouts(activity_type=...) filters Peloton disciplines & activities
  - get_workouts(source='healthkit'|'oura') annotates matched_peloton_id
  - get_workouts(detail='summary') / get_workout_summary exposes Peloton stats, PRs, disciplines, sync
  - get_workouts(workout_id=..., source='peloton') works by peloton_workout_id and numeric row id
  - get_workouts(workout_id=..., source='oura'|'healthkit') attaches matched_peloton
  - get_exercises(query=...) and get_exercises(exercise_name=...) include Peloton disciplines
  - get_database_stats() reports peloton_workouts count and non-secret peloton_sync metadata
  - strict 2-user tenant isolation across every Peloton MCP read path

    .venv/bin/python mcp_server/test_peloton_mcp.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"

import dna_server as D  # noqa: E402
from backend.mcp_tools import TOOLS  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}: {str(detail)[:600]}")
        failures.append(name)


class _KeepOpen:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


SCHEMA = """
CREATE TABLE manual_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT,
    start_time TEXT NOT NULL,
    end_time TEXT,
    duration_seconds INTEGER,
    notes TEXT,
    timezone TEXT,
    status TEXT,
    calories REAL,
    activity_type TEXT,
    source TEXT,
    source_app TEXT,
    average_heart_rate REAL,
    max_heart_rate INTEGER,
    plan_date TEXT,
    plan_json TEXT
);
CREATE TABLE manual_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workout_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    exercise_name TEXT,
    set_order INTEGER,
    set_type TEXT DEFAULT 'working',
    weight_kg REAL,
    reps INTEGER,
    rpe REAL,
    distance_meters REAL,
    duration_seconds REAL,
    notes TEXT,
    completed_at TEXT,
    is_warmup_exercise INTEGER DEFAULT 0,
    target_weight_kg REAL,
    target_reps INTEGER,
    target_rpe REAL,
    target_duration_seconds REAL,
    target_distance_meters REAL
);
CREATE TABLE manual_exercise_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workout_id INTEGER,
    user_id INTEGER,
    exercise_name TEXT,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE strong_workouts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    date TEXT,
    start_time TEXT,
    name TEXT,
    duration_seconds INTEGER,
    exercise_count INTEGER,
    set_count INTEGER,
    total_volume REAL
);
CREATE TABLE strong_sets (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    workout_id INTEGER,
    exercise_name TEXT,
    weight_kg REAL,
    reps INTEGER
);
CREATE TABLE oura_workouts (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    activity TEXT,
    start_datetime TEXT,
    end_datetime TEXT,
    duration INTEGER,
    distance REAL,
    calories REAL,
    average_heart_rate REAL,
    max_heart_rate INTEGER,
    intensity TEXT,
    label TEXT,
    source TEXT
);
CREATE TABLE oura_heart_rate (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    bpm INTEGER NOT NULL,
    source TEXT
);
CREATE TABLE workout_hr_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    workout_id INTEGER NOT NULL,
    ts_utc TEXT NOT NULL,
    bpm INTEGER NOT NULL
);
CREATE TABLE peloton_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    peloton_workout_id TEXT NOT NULL,
    day TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT,
    timezone TEXT,
    duration_seconds INTEGER,
    fitness_discipline TEXT NOT NULL,
    activity_type TEXT NOT NULL,
    title TEXT NOT NULL,
    instructor_name TEXT,
    ride_id TEXT,
    workout_type TEXT,
    status TEXT,
    is_total_work_personal_record INTEGER DEFAULT 0,
    is_outdoor INTEGER DEFAULT 0,
    total_work_kj REAL,
    avg_output_watts REAL,
    max_output_watts REAL,
    avg_cadence REAL,
    max_cadence REAL,
    avg_resistance REAL,
    max_resistance REAL,
    avg_speed_kmh REAL,
    max_speed_kmh REAL,
    distance_meters REAL,
    calories REAL,
    average_heart_rate REAL,
    max_heart_rate INTEGER,
    leaderboard_rank INTEGER,
    total_leaderboard_users INTEGER,
    strive_score REAL,
    performance_graph_json TEXT,
    raw_json TEXT,
    synced_at TEXT,
    UNIQUE (user_id, peloton_workout_id)
);
CREATE TABLE peloton_sync_state (
    user_id INTEGER NOT NULL,
    data_type TEXT NOT NULL,
    last_sync_at TEXT,
    peloton_user_id TEXT,
    peloton_username TEXT,
    last_workout_created_at INTEGER,
    history_complete INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, data_type)
);
CREATE TABLE user_profile (
    user_id INTEGER PRIMARY KEY,
    hr_zones TEXT,
    zone2_weekly_goal_minutes INTEGER
);
CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, rsid TEXT, zygosity TEXT, chrom TEXT, pos INTEGER, ref TEXT);
CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT);
CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT, flag TEXT);
CREATE TABLE oura_daily_sleep (id INTEGER PRIMARY KEY, user_id INTEGER, day TEXT);
CREATE TABLE withings_measurements (id INTEGER PRIMARY KEY, user_id INTEGER, date TEXT);
CREATE TABLE user_clinvar_variants (id INTEGER PRIMARY KEY, user_id INTEGER);
CREATE TABLE clinvar_annotations (id INTEGER PRIMARY KEY, clinical_significance TEXT);
CREATE TABLE gwas_associations (id INTEGER PRIMARY KEY, rsid TEXT, mapped_trait TEXT);
CREATE TABLE pharmgkb_annotations (id INTEGER PRIMARY KEY, rsid TEXT, drug TEXT);
CREATE TABLE snpedia_annotations (id INTEGER PRIMARY KEY, rsid TEXT);
"""


def _seed() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)

    # User 1 profile with Zone 2 = 120-140 bpm
    conn.execute(
        "INSERT INTO user_profile (user_id, hr_zones, zone2_weekly_goal_minutes) VALUES (?, ?, ?)",
        (1, json.dumps([{"zone": 2, "min_bpm": 120, "max_bpm": 140}]), 180),
    )

    graph_ride = json.dumps({
        "duration": 1800,
        "seconds": [0, 300, 600, 900, 1200, 1500, 1800],
        "output": [160, 210, 225, 240, 230, 250, 180],
        "cadence": [80, 86, 88, 90, 87, 92, 82],
        "resistance": [42, 46, 48, 50, 48, 52, 44],
        "heart_rate": [110, 132, 138, 145, 142, 148, 128],
        "speed_kmh": [30.0, 34.0, 35.5, 36.2, 35.8, 37.0, 31.0],
        "hr_zones": [
            {"zone": 1, "name": "Zone 1", "seconds": 120},
            {"zone": 2, "name": "Zone 2", "seconds": 900},
            {"zone": 3, "name": "Zone 3", "seconds": 780},
        ],
    })

    # User 1: Peloton ride #1 (matched to HealthKit #1 + Oura 'oura-ride-1')
    conn.execute(
        """
        INSERT INTO peloton_workouts (
            id, user_id, peloton_workout_id, day, start_time, end_time, timezone,
            duration_seconds, fitness_discipline, activity_type, title, instructor_name,
            ride_id, workout_type, status, is_total_work_personal_record, is_outdoor,
            total_work_kj, avg_output_watts, max_output_watts,
            avg_cadence, max_cadence, avg_resistance, max_resistance,
            avg_speed_kmh, max_speed_kmh, distance_meters, calories,
            average_heart_rate, max_heart_rate,
            leaderboard_rank, total_leaderboard_users, strive_score,
            performance_graph_json, synced_at
        ) VALUES (
            101, 1, 'pelo-ride-1', '2026-12-12', '2026-12-12T08:00:00+00:00',
            '2026-12-12T08:30:00+00:00', 'Europe/London',
            1800, 'cycling', 'cycling', '30 min Power Zone Ride', 'Matt Wilpers',
            'ride-abc', 'class', 'COMPLETE', 1, 0,
            412.5, 229.0, 315.0,
            88.0, 102.0, 48.0, 58.0,
            35.2, 41.0, 17600.0, 485.0,
            NULL, NULL,
            142, 9500, 34.6,
            ?, '2026-12-12T09:00:00+00:00'
        )
        """,
        (graph_ride,),
    )

    # User 1: Peloton row #2 (unmatched, with Peloton HRM)
    conn.execute(
        """
        INSERT INTO peloton_workouts (
            id, user_id, peloton_workout_id, day, start_time, end_time, timezone,
            duration_seconds, fitness_discipline, activity_type, title, instructor_name,
            ride_id, workout_type, status, is_total_work_personal_record, is_outdoor,
            total_work_kj, avg_output_watts, max_output_watts,
            distance_meters, calories, average_heart_rate, max_heart_rate,
            strive_score, synced_at
        ) VALUES (
            102, 1, 'pelo-row-2', '2026-12-14', '2026-12-14T17:00:00+00:00',
            '2026-12-14T17:20:00+00:00', 'Europe/London',
            1200, 'caesar', 'rowing', '20 min Endurance Row', 'Alex Karwoski',
            'row-xyz', 'class', 'COMPLETE', 0, 0,
            210.0, 175.0, 240.0,
            4650.0, 260.0, 144.0, 162,
            22.1, '2026-12-14T18:00:00+00:00'
        )
        """
    )

    conn.execute(
        """
        INSERT INTO peloton_sync_state (
            user_id, data_type, last_sync_at, peloton_user_id,
            peloton_username, last_workout_created_at, history_complete
        ) VALUES (1, 'workouts', '2026-12-15T10:00:00+00:00', 'pu-1', 'mike_rides', 1797267600, 1)
        """
    )

    # User 1: HealthKit row matching pelo-ride-1 (with Apple Watch HR + 1 out-of-window HR sample)
    conn.execute(
        """
        INSERT INTO manual_workouts (
            id, user_id, name, start_time, end_time, duration_seconds, timezone,
            status, calories, activity_type, source, source_app,
            average_heart_rate, max_heart_rate
        ) VALUES (
            10, 1, 'Cycling', '2026-12-12T08:00:30+00:00', '2026-12-12T08:30:10+00:00',
            1780, 'Europe/London', 'completed', 470, 'cycling', 'healthkit',
            'Peloton', 141.0, 166
        )
        """
    )
    # 4 in-window HR samples + 1 out-of-window sample (must be excluded by [p_start, p_end])
    for ts, bpm in (
        ("2026-12-12T07:45:00+00:00", 85),
        ("2026-12-12T08:05:00+00:00", 132),
        ("2026-12-12T08:06:00+00:00", 136),
        ("2026-12-12T08:07:00+00:00", 140),
        ("2026-12-12T08:08:00+00:00", 144),
    ):
        conn.execute(
            "INSERT INTO workout_hr_samples (user_id, workout_id, ts_utc, bpm) VALUES (1, 10, ?, ?)",
            (ts, bpm),
        )

    # User 1: Unmatched HealthKit run
    conn.execute(
        """
        INSERT INTO manual_workouts (
            id, user_id, name, start_time, end_time, duration_seconds, timezone,
            status, calories, activity_type, source, source_app,
            average_heart_rate, max_heart_rate
        ) VALUES (
            11, 1, 'Outdoor Run', '2026-12-13T07:00:00+00:00', '2026-12-13T07:35:00+00:00',
            2100, 'Europe/London', 'completed', 380, 'running', 'healthkit',
            'Apple Watch', 152.0, 174
        )
        """
    )

    # User 1: Manual strength workout (must NEVER match Peloton)
    conn.execute(
        """
        INSERT INTO manual_workouts (
            id, user_id, name, start_time, end_time, duration_seconds, timezone,
            status, calories, activity_type, source
        ) VALUES (
            12, 1, 'Upper Strength', '2026-12-15T09:00:00+00:00', '2026-12-15T09:50:00+00:00',
            3000, 'Europe/London', 'completed', 290, 'strength_training', 'manual'
        )
        """
    )
    conn.execute(
        "INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
        "VALUES (12, 1, 'Bench Press (Barbell)', 1, 'working', 100.0, 5)"
    )

    # User 1: Oura workout matching pelo-ride-1
    conn.execute(
        """
        INSERT INTO oura_workouts (
            id, user_id, day, activity, start_datetime, end_datetime,
            duration, distance, calories, average_heart_rate, max_heart_rate,
            intensity, label, source
        ) VALUES (
            'oura-ride-1', 1, '2026-12-12', 'cycling', '2026-12-12T08:01:00+00:00',
            '2026-12-12T08:30:00+00:00', 1740, 17200, 450, 134.0, 158,
            'moderate', 'Indoor Cycling', 'autodetected'
        )
        """
    )

    # User 1: Unmatched Oura walk
    conn.execute(
        """
        INSERT INTO oura_workouts (
            id, user_id, day, activity, start_datetime, end_datetime,
            duration, distance, calories, average_heart_rate, max_heart_rate,
            intensity, label, source
        ) VALUES (
            'oura-walk-1', 1, '2026-12-11', 'walking', '2026-12-11T12:00:00+00:00',
            '2026-12-11T12:30:00+00:00', 1800, 2600, 160, 98.0, 112,
            'easy', NULL, 'autodetected'
        )
        """
    )

    # User 2: Separate Peloton workout at SAME timestamp as User 1 (tenancy canary!)
    conn.execute(
        """
        INSERT INTO peloton_workouts (
            id, user_id, peloton_workout_id, day, start_time, end_time, timezone,
            duration_seconds, fitness_discipline, activity_type, title, instructor_name,
            status, is_total_work_personal_record, total_work_kj, avg_output_watts,
            calories, average_heart_rate, max_heart_rate, synced_at
        ) VALUES (
            201, 2, 'pelo-user2-secret', '2026-12-12', '2026-12-12T08:00:00+00:00',
            '2026-12-12T08:30:00+00:00', 'America/New_York',
            1800, 'cycling', 'cycling', 'USER2 SECRET RIDE', 'Cody Rigsby',
            'COMPLETE', 1, 555.0, 308.0,
            600.0, 155.0, 178, '2026-12-12T09:05:00+00:00'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO peloton_sync_state (
            user_id, data_type, last_sync_at, peloton_user_id,
            peloton_username, last_workout_created_at, history_complete
        ) VALUES (2, 'workouts', '2026-12-15T11:00:00+00:00', 'pu-2', 'user2_secret_name', 1797268000, 1)
        """
    )
    conn.commit()
    return conn


def test_peloton_mcp_end_to_end():
    conn = _seed()
    saved = (D.get_db, D._local_today, D._genome_object)
    D.get_db = lambda: _KeepOpen(conn)
    D._local_today = lambda: date(2026, 12, 16)
    D._genome_object = lambda: {"kind": "none"}
    try:
        D.set_caller_email("u1@example.com", 1)

        # 1. Unified get_workouts(source='all') collapses duplicates
        all_out = json.loads(TOOLS["get_workouts"](days=30, source="all"))
        ids_by_src = [(w["source"], w["id"]) for w in all_out["workouts"]]
        check("source='all' returns 5 deduplicated workouts (2 peloton, 1 hk, 1 manual, 1 oura walk)",
              len(all_out["workouts"]) == 5
              and ("peloton", "pelo-ride-1") in ids_by_src
              and ("peloton", "pelo-row-2") in ids_by_src
              and ("healthkit", "11") in ids_by_src
              and ("manual", "12") in ids_by_src
              and ("oura", "oura-walk-1") in ids_by_src
              and ("healthkit", "10") not in ids_by_src
              and ("oura", "oura-ride-1") not in ids_by_src,
              ids_by_src)

        ride = next(w for w in all_out["workouts"] if w["id"] == "pelo-ride-1")
        check("unified Peloton ride carries output, PR, leaderboard, Strive & matched_sources",
              ride["title"] == "30 min Power Zone Ride"
              and ride["instructor_name"] == "Matt Wilpers"
              and ride["total_work_kj"] == 412.5
              and ride["avg_output_watts"] == 229.0
              and ride["max_output_watts"] == 315.0
              and ride["avg_cadence"] == 88.0
              and ride["avg_resistance"] == 48.0
              and ride["avg_speed_kmh"] == 35.2
              and ride["is_total_work_personal_record"] is True
              and ride["leaderboard_rank"] == 142
              and ride["total_leaderboard_users"] == 9500
              and ride["strive_score"] == 34.6
              and ride["matched_sources"] == ["peloton", "healthkit", "oura"]
              and ride["matched_healthkit_id"] == 10
              and ride["matched_oura_id"] == "oura-ride-1",
              ride)
        check("HR hierarchy prefers Apple Watch (141) over Oura (134) when Peloton HRM is absent",
              ride["avg_hr"] == 141.0 and ride["max_hr"] == 166 and ride["hr_source"] == "apple_health",
              ride)
        check("summary counts peloton_workouts=2 and total_peloton_output_kj=622.5",
              all_out["summary"]["peloton_workouts"] == 2
              and all_out["summary"]["healthkit_workouts"] == 1
              and all_out["summary"]["oura_workouts"] == 1
              and all_out["summary"]["manual_workouts"] == 1
              and all_out["summary"]["total_peloton_output_kj"] == 622.5,
              all_out["summary"])

        # 2. source='peloton' preserves matched biometrics; detail='full' includes performance_graph + zone2 + sync
        p_std = json.loads(TOOLS["get_workouts"](days=30, source="peloton"))
        check("source='peloton' returns 2 rides and keeps matched_sources",
              len(p_std["workouts"]) == 2
              and next(w for w in p_std["workouts"] if w["id"] == "pelo-ride-1")["matched_sources"] == ["peloton", "healthkit", "oura"],
              p_std)

        p_full = json.loads(TOOLS["get_workouts"](days=30, source="peloton", detail="full"))
        ride_full = next(w for w in p_full["workouts"] if w["id"] == "pelo-ride-1")
        row_full = next(w for w in p_full["workouts"] if w["id"] == "pelo-row-2")
        check("source='peloton', detail='full' includes performance_graph, hr_zones, zone2_minutes, zone2_source, zone2_range, and sync",
              isinstance(ride_full.get("performance_graph"), dict)
              and len(ride_full["performance_graph"]["output"]) == 7
              and len(ride_full["performance_graph"]["hr_zones"]) == 3
              and ride_full.get("zone2_minutes") == 3
              and ride_full.get("zone2_source") == "apple_health"
              and p_full["zone2_range"] == {"min_bpm": 120, "max_bpm": 140, "rule": "bpm >= min_bpm (Zone 2+)"}
              and row_full["hr_source"] == "peloton"
              and p_full["sync"]["peloton_username"] == "mike_rides"
              and p_full["sync"]["history_complete"] is True,
              (ride_full.get("zone2_minutes"), ride_full.get("zone2_source"), p_full.get("zone2_range"), row_full.get("hr_source")))

        # 3. activity_type filter matches Peloton discipline ('caesar' -> rowing) and normalized activity
        row_only = json.loads(TOOLS["get_workouts"](days=30, source="all", activity_type="rowing"))
        check("activity_type='rowing' returns only Peloton row workout",
              len(row_only["workouts"]) == 1 and row_only["workouts"][0]["id"] == "pelo-row-2",
              row_only["workouts"])

        # 4. source='healthkit' and source='oura' annotate matched_peloton_id
        hk_list = json.loads(TOOLS["get_workouts"](days=30, source="healthkit"))
        hk_10 = next(w for w in hk_list["workouts"] if w["id"] == "10")
        check("source='healthkit' annotates matched_peloton_id on matched ride",
              hk_10.get("matched_peloton_id") == "pelo-ride-1", hk_10)

        oura_list = json.loads(TOOLS["get_workouts"](days=30, source="oura"))
        o_ride = next(w for w in oura_list["workouts"] if w["id"] == "oura-ride-1")
        check("source='oura' annotates matched_peloton_id on matched ride",
              o_ride.get("matched_peloton_id") == "pelo-ride-1", o_ride)

        # 5. detail='summary' / get_workout_summary splits healthkit from manual, notes non-dedup & exposes Peloton stats + sync
        summ = json.loads(TOOLS["get_workouts"](detail="summary"))
        p_sum = summ["peloton"]
        check("get_workout_summary splits healthkit from manual, sets deduplicated=False, and exposes Peloton stats",
              summ["deduplicated"] is False
              and "not deduplicated" in summ["note"].lower()
              and summ["manual"]["workout_count"] == 1
              and summ["healthkit"]["workout_count"] == 2
              and p_sum["workout_count"] == 2
              and p_sum["total_output_kj"] == 622.5
              and p_sum["avg_output_watts"] == 202.0
              and p_sum["pr_count"] == 1
              and p_sum["total_calories"] == 745
              and len(p_sum["top_disciplines"]) == 2
              and p_sum["sync"]["connected"] is True,
              summ)

        # 6. get_workout_detail('peloton', ...) by peloton_workout_id AND numeric row id
        det = json.loads(TOOLS["get_workouts"](source="peloton", workout_id="pelo-ride-1"))
        check("Peloton detail returns graph, aligned HR series, zone2 + zone2_source + rule, matched HK (4 in-window samples) & Oura",
              det["source"] == "peloton"
              and det["workout"]["total_work_kj"] == 412.5
              and det["workout"]["zone2_minutes"] == 3
              and det["workout"]["zone2_source"] == "apple_health"
              and det["zone2_range"] == {"min_bpm": 120, "max_bpm": 140, "rule": "bpm >= min_bpm (Zone 2+)"}
              and det["matched_sources"] == ["peloton", "healthkit", "oura"]
              and det["matched_healthkit"]["id"] == 10
              and det["matched_healthkit"]["hr_sample_count"] == 4
              and det["matched_oura"]["id"] == "oura-ride-1"
              and det["heart_rate_series"]["source"] == "peloton"
              and len(det["heart_rate_series"]["samples"]) == 7
              and isinstance(det["performance_graph"], dict),
              det)

        det_num = json.loads(TOOLS["get_workouts"](source="peloton", workout_id="101"))
        check("Peloton detail also resolves by numeric row id",
              det_num["workout"]["peloton_workout_id"] == "pelo-ride-1", det_num)

        # 7. Oura & HealthKit details attach matched_peloton
        o_det = json.loads(TOOLS["get_workouts"](source="oura", workout_id="oura-ride-1"))
        check("Oura detail includes matched_peloton summary",
              o_det.get("matched_peloton", {}).get("peloton_workout_id") == "pelo-ride-1"
              and o_det["matched_peloton"]["total_work_kj"] == 412.5,
              o_det)

        hk_det = json.loads(TOOLS["get_workouts"](source="healthkit", workout_id="10"))
        check("HealthKit detail surfaces source='healthkit', hr_sample_count, and matched_peloton",
              hk_det["source"] == "healthkit"
              and hk_det["workout"]["hr_sample_count"] == 5
              and hk_det.get("matched_peloton", {}).get("peloton_workout_id") == "pelo-ride-1",
              hk_det)

        # 8. get_exercises (list + history) includes Peloton disciplines and deduplicates Peloton/Oura overlap
        ex_list = json.loads(TOOLS["get_exercises"](query="row"))
        check("get_exercises(query='row') lists Peloton rowing stats",
              any(e["name"] == "rowing" and "peloton" in e["sources"] and e["peloton"]["total_output_kj"] == 210.0
                  for e in ex_list["exercises"]),
              ex_list)

        ex_list_cyc = json.loads(TOOLS["get_exercises"](query="cycling"))
        cyc_entry = next(e for e in ex_list_cyc["exercises"] if e["name"] == "cycling")
        check("list_exercises subtracts matched Peloton/Oura overlap from total_workouts (1, not 2)",
              cyc_entry["total_workouts"] == 1 and cyc_entry.get("matched_oura_overlap") == 1,
              cyc_entry)

        ex_hist = json.loads(TOOLS["get_exercises"](exercise_name="cycling"))
        check("get_exercises(exercise_name='cycling') includes Peloton stats and deduplicates matched Oura in history",
              "peloton" in ex_hist["sources_found"]
              and ex_hist.get("deduplicated_history") is True
              and ex_hist["statistics"]["peloton"]["total_output_kj"] == 412.5
              and ex_hist["statistics"]["peloton"]["pr_count"] == 1
              and len(ex_hist["history"]) == 1
              and ex_hist["history"][0]["source"] == "peloton"
              and ex_hist["history"][0]["workout_id"] == "pelo-ride-1"
              and ex_hist["history"][0].get("matched_oura_id") == "oura-ride-1",
              ex_hist)

        ex_caesar = json.loads(TOOLS["get_exercises"](exercise_name="caesar"))
        check("get_exercises(exercise_name='caesar') hits Peloton fitness_discipline branch",
              "peloton" in ex_caesar["sources_found"]
              and ex_caesar["statistics"]["peloton"]["name"] == "caesar"
              and ex_caesar["history"][0]["workout_id"] == "pelo-row-2",
              ex_caesar)

        # 9. get_database_stats includes peloton_workouts & non-secret sync metadata
        db_stats = json.loads(D.get_database_stats())
        check("get_database_stats reports peloton_workouts=2 and peloton_sync",
              db_stats["peloton_workouts"] == 2
              and db_stats["peloton_sync"]["peloton_username"] == "mike_rides",
              db_stats)

        # 10. Strict tenant isolation: User 1 never sees User 2; User 2 never sees User 1 across ALL tools
        check("User 1 never sees User 2's Peloton workout or username",
              "USER2 SECRET RIDE" not in json.dumps(all_out)
              and "user2_secret_name" not in json.dumps(db_stats))

        u1_cross = json.loads(TOOLS["get_workouts"](source="peloton", workout_id="pelo-user2-secret"))
        check("User 1 cannot fetch User 2's Peloton workout detail",
              "error" in u1_cross, u1_cross)

        D.set_caller_email("u2@example.com", 2)
        u2_list = json.loads(TOOLS["get_workouts"](days=30, source="all"))
        check("User 2 sees only their own Peloton workout (never matched to User 1's HK/Oura)",
              len(u2_list["workouts"]) == 1
              and u2_list["workouts"][0]["id"] == "pelo-user2-secret"
              and u2_list["workouts"][0]["matched_sources"] == ["peloton"]
              and u2_list["workouts"][0]["matched_healthkit_id"] is None
              and u2_list["workouts"][0]["matched_oura_id"] is None,
              u2_list["workouts"])

        u2_sum = json.loads(TOOLS["get_workouts"](detail="summary"))
        u2_ex = json.loads(TOOLS["get_exercises"](exercise_name="cycling"))
        u2_stats = json.loads(D.get_database_stats())
        check("User 2 isolation holds on get_workout_summary, get_exercises, and get_database_stats",
              u2_sum["peloton"]["workout_count"] == 1
              and u2_sum["peloton"]["sync"]["peloton_username"] == "user2_secret_name"
              and u2_ex["statistics"]["peloton"]["workouts"] == 1
              and u2_ex["history"][0]["workout_id"] == "pelo-user2-secret"
              and u2_stats["peloton_workouts"] == 1
              and u2_stats["peloton_sync"]["peloton_username"] == "user2_secret_name"
              and "mike_rides" not in json.dumps(u2_stats),
              (u2_sum["peloton"], u2_ex, u2_stats))

        u2_cross = json.loads(TOOLS["get_workouts"](source="peloton", workout_id="pelo-ride-1"))
        check("User 2 cannot fetch User 1's Peloton workout detail",
              "error" in u2_cross, u2_cross)
        u2_cross_num = json.loads(TOOLS["get_workouts"](source="peloton", workout_id="101"))
        check("User 2 cannot fetch User 1's Peloton workout detail by numeric row id",
              "error" in u2_cross_num, u2_cross_num)
    finally:
        D.get_db, D._local_today, D._genome_object = saved
        conn.close()


def test_peloton_edge_cases_walking_symmetry_and_missing_tables():
    conn = _seed()
    # Add a Peloton walk overlapping User 1's Oura walk ('oura-walk-1' on 2026-12-11 12:00-12:30)
    # AND a Peloton ride with no summary HR (only performance_graph HR) to test hr_source fallback.
    graph_only_hr = json.dumps({
        "duration": 900,
        "seconds": [0, 300, 600, 900],
        "output": [100, 120, 130, 110],
        "heart_rate": [125, 130, 135, 128],
    })
    conn.execute(
        """
        INSERT INTO peloton_workouts (
            id, user_id, peloton_workout_id, day, start_time, end_time, timezone,
            duration_seconds, fitness_discipline, activity_type, title, instructor_name,
            status, total_work_kj, avg_output_watts, performance_graph_json
        ) VALUES
            (103, 1, 'pelo-walk-1', '2026-12-11', '2026-12-11T12:00:00+00:00',
             '2026-12-11T12:30:00+00:00', 'Europe/London',
             1800, 'walking', 'walking', '30 min Power Walk', 'Rebecca Kennedy',
             'COMPLETE', 150.0, 83.0, ?),
            (104, 1, 'pelo-graph-hr-only', '2026-12-15', '2026-12-15T18:00:00+00:00',
             '2026-12-15T18:15:00+00:00', 'Europe/London',
             900, 'cycling', 'cycling', '15 min Low Impact', 'Hannah Corbin',
             'COMPLETE', 110.0, 122.0, ?)
        """,
        (graph_only_hr, graph_only_hr),
    )
    conn.commit()

    saved = (D.get_db, D._local_today, D._genome_object)
    D.get_db = lambda: _KeepOpen(conn)
    D._local_today = lambda: date(2026, 12, 16)
    D._genome_object = lambda: {"kind": "none"}
    try:
        D.set_caller_email("u1@example.com", 1)

        # Edge inputs: limit=0, days=0, whitespace activity_type, unknown source, malformed/huge/Unicode workout_id
        lim0 = json.loads(TOOLS["get_workouts"](days=30, source="all", limit=0))
        check("limit=0 returns empty workouts list", lim0["workouts"] == [], lim0)
        p_lim0 = json.loads(TOOLS["get_workouts"](days=30, source="peloton", detail="full", limit=0))
        check("get_peloton_workouts limit=0 returns empty workouts list", p_lim0["workouts"] == [], p_lim0)
        days0 = json.loads(TOOLS["get_workouts"](days=0, source="all"))
        check("days=0 returns cleanly without error", isinstance(days0["workouts"], list), days0)
        ws_act = json.loads(TOOLS["get_workouts"](days=30, source="all", activity_type="   "))
        check("whitespace activity_type is treated as unfiltered across all sources",
              any(w["source"] == "manual" for w in ws_act["workouts"])
              and any(w["source"] == "peloton" for w in ws_act["workouts"]),
              ws_act["summary"])

        bad_src = json.loads(D.get_workout_detail("bogus", "1"))
        check("unknown source returns error JSON", "error" in bad_src, bad_src)
        empty_id = json.loads(D.get_workout_detail("peloton", "   "))
        check("empty Peloton workout_id returns error JSON", "error" in empty_id, empty_id)
        huge_id = json.loads(D.get_workout_detail("peloton", "99999999999999999999999999999"))
        check("overflowing numeric Peloton workout_id returns error JSON without crashing",
              "error" in huge_id, huge_id)
        uni_id = json.loads(D.get_workout_detail("peloton", "²"))
        check("Unicode-digit Peloton workout_id returns error JSON without crashing",
              "error" in uni_id, uni_id)

        # hr_source backfills from performance_graph HR series in get_peloton_workouts
        p_full = json.loads(TOOLS["get_workouts"](days=30, source="peloton", detail="full"))
        g_ride = next(w for w in p_full["workouts"] if w["id"] == "pelo-graph-hr-only")
        check("get_peloton_workouts backfills avg_hr, max_hr, hr_source='peloton' and zone2_source='peloton' from graph",
              g_ride["avg_hr"] == 129.5
              and g_ride["max_hr"] == 135
              and g_ride["hr_source"] == "peloton"
              and g_ride["zone2_source"] == "peloton",
              g_ride)

        # Oura walking symmetry: Oura walking never matches Peloton walk in source='all', source='oura', or _oura_detail
        all_w = json.loads(TOOLS["get_workouts"](days=30, source="all"))
        oura_w = json.loads(TOOLS["get_workouts"](days=30, source="oura"))
        oura_walk_row = next(w for w in oura_w["workouts"] if w["id"] == "oura-walk-1")
        oura_walk_det = json.loads(D.get_workout_detail("oura", "oura-walk-1"))
        pelo_walk_det = json.loads(D.get_workout_detail("peloton", "pelo-walk-1"))
        check("Oura walking is symmetric: never matched to Peloton walk in source='all', source='oura', _oura_detail, or _peloton_detail",
              any(w["source"] == "oura" and w["id"] == "oura-walk-1" for w in all_w["workouts"])
              and any(w["source"] == "peloton" and w["id"] == "pelo-walk-1" for w in all_w["workouts"])
              and "matched_peloton_id" not in oura_walk_row
              and "matched_peloton" not in oura_walk_det
              and pelo_walk_det["matched_oura"] is None,
              (oura_walk_row, oura_walk_det, pelo_walk_det["matched_oura"]))

        # Graceful missing-table fallback when peloton_workouts / peloton_sync_state do not exist
        min_conn = sqlite3.connect(":memory:")
        min_conn.row_factory = sqlite3.Row
        min_conn.executescript("""
            CREATE TABLE manual_workouts (
                id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, start_time TEXT,
                end_time TEXT, duration_seconds INTEGER, notes TEXT, status TEXT,
                calories REAL, source TEXT, plan_date TEXT, plan_json TEXT
            );
            CREATE TABLE manual_sets (
                id INTEGER PRIMARY KEY, workout_id INTEGER, user_id INTEGER,
                exercise_name TEXT, set_order INTEGER, set_type TEXT, weight_kg REAL, reps INTEGER
            );
            CREATE TABLE strong_sets (
                id INTEGER PRIMARY KEY, user_id INTEGER, workout_id INTEGER,
                exercise_name TEXT, weight_kg REAL, reps INTEGER
            );
            CREATE TABLE oura_workouts (
                id TEXT PRIMARY KEY, user_id INTEGER, day TEXT, activity TEXT,
                start_datetime TEXT, end_datetime TEXT, duration INTEGER, distance REAL,
                calories REAL, average_heart_rate REAL, max_heart_rate INTEGER,
                intensity TEXT, label TEXT, source TEXT
            );
        """)
        D.get_db = lambda: _KeepOpen(min_conn)
        try:
            m_all = json.loads(TOOLS["get_workouts"](days=30, source="all"))
            m_sum = json.loads(TOOLS["get_workouts"](detail="summary"))
            m_det = json.loads(TOOLS["get_workouts"](source="peloton", workout_id="any"))
            check("missing peloton_workouts / peloton_sync_state degrades cleanly to 0 / error",
                  m_all["summary"]["peloton_workouts"] == 0
                  and m_sum["peloton"]["workout_count"] == 0
                  and m_sum["peloton"]["sync"] is None
                  and "error" in m_det,
                  (m_all["summary"], m_sum["peloton"], m_det))
        finally:
            min_conn.close()
    finally:
        D.get_db, D._local_today, D._genome_object = saved
        conn.close()


def _run() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        print(f"\n{fn.__name__}")
        fn()
    print()
    if failures:
        print(f"FAIL: {len(failures)} checks failed: {failures}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
