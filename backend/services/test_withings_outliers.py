#!/usr/bin/env python3
"""Unit tests for Withings weight outlier detection, m271, and sync deletion reconciliation (HUD-573)."""

from __future__ import annotations

import ast
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-withings-outliers-secret-key-0123456789")

from backend.migrations import m271_withings_weight_outliers as m271  # noqa: E402
from backend.routers import withings as withings_router  # noqa: E402
from backend.services import body_trend  # noqa: E402
from backend.services import withings_outliers as wo  # noqa: E402
from backend.services import withings_segmental as ws  # noqa: E402
from mcp_server import dna_server  # noqa: E402
from pipeline import withings_client as wc  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:500]}")
        failures.append(name)


def _row(row_id: int, day: str, weight, hour: int = 7, minute: int = 0) -> dict:
    return {
        "id": row_id,
        "date": day,
        "timestamp": f"{day}T{hour:02d}:{minute:02d}:00",
        "weight": weight,
    }


def _make_sqlite_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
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
            is_outlier BOOLEAN NOT NULL DEFAULT FALSE,
            outlier_reason TEXT,
            raw_json TEXT,
            UNIQUE(grpid, user_id)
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
            UNIQUE(user_id, grpid, position)
        );
        CREATE TABLE withings_blood_pressure (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            grpid INTEGER NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            systolic INTEGER,
            diastolic INTEGER,
            heart_rate INTEGER,
            raw_json TEXT,
            UNIQUE(grpid, user_id)
        );
        CREATE TABLE withings_sleep (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            startdate TEXT,
            enddate TEXT,
            lightsleepduration INTEGER,
            deepsleepduration INTEGER,
            remsleepduration INTEGER,
            wakeupduration INTEGER,
            wakeupcount INTEGER,
            durationtosleep INTEGER,
            durationtowakeup INTEGER,
            hr_average INTEGER,
            hr_min INTEGER,
            hr_max INTEGER,
            rr_average INTEGER,
            rr_min INTEGER,
            rr_max INTEGER,
            sleep_score INTEGER,
            snoring INTEGER,
            snoringepisodecount INTEGER,
            raw_json TEXT,
            UNIQUE(date, startdate, user_id)
        );
        CREATE TABLE withings_sync_state (
            data_type TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            last_sync_date TEXT,
            last_sync_time TEXT,
            total_records INTEGER DEFAULT 0,
            history_complete BOOLEAN DEFAULT FALSE,
            history_cursor TEXT,
            PRIMARY KEY (data_type, user_id)
        );
        CREATE TABLE genome_qc_reports (
            user_id INTEGER NOT NULL,
            sex_profile TEXT,
            created_at TEXT
        );
        CREATE TABLE user_profile (
            user_id INTEGER NOT NULL,
            sex TEXT,
            gender TEXT
        );
        CREATE TABLE user_time_zones (
            user_id INTEGER PRIMARY KEY,
            tz TEXT
        );
        """
    )
    return conn


class _NoCloseConn:
    def __init__(self, inner: sqlite3.Connection):
        self._inner = inner

    def execute(self, sql, params=()):
        sql = sql.replace("%s", "?")
        cur = self._inner.execute(sql, params)
        # Provide .scalar() matching backend.database wrapper for router calls
        class _CurWrap:
            def __init__(self, c):
                self._c = c
            def fetchone(self):
                return self._c.fetchone()
            def fetchall(self):
                return self._c.fetchall()
            def scalar(self, default=None):
                r = self._c.fetchone()
                return r[0] if r and r[0] is not None else default
        return _CurWrap(cur)

    def commit(self):
        return self._inner.commit()

    def rollback(self):
        return self._inner.rollback()

    def close(self):
        pass


def _meas_group(grpid: int, day_iso: str, weight_kg: float, hour: int = 7, with_seg: bool = False) -> dict:
    ts = int(datetime.fromisoformat(f"{day_iso}T{hour:02d}:00:00").timestamp())
    measures = [
        {"type": 1, "value": int(round(weight_kg * 1000)), "unit": -3},
        {"type": 6, "value": 1500, "unit": -2},
        {"type": 5, "value": int(round(weight_kg * 0.85 * 100)), "unit": -2},
        {"type": 76, "value": int(round(weight_kg * 0.80 * 100)), "unit": -2},
    ]
    if with_seg:
        measures.extend([
            {"type": 175, "value": 3400, "unit": -2, "position": 12},
            {"type": 174, "value": 900, "unit": -2, "position": 12},
            {"type": 173, "value": 3600, "unit": -2, "position": 12},
        ])
    return {"grpid": grpid, "date": ts, "model": "Body Scan", "measures": measures}


def _bp_group(grpid: int, day_iso: str, sys_mmhg: int = 120, dia_mmhg: int = 78) -> dict:
    ts = int(datetime.fromisoformat(f"{day_iso}T08:00:00").timestamp())
    return {
        "grpid": grpid,
        "date": ts,
        "measures": [
            {"type": 10, "value": sys_mmhg, "unit": 0},
            {"type": 9, "value": dia_mmhg, "unit": 0},
            {"type": 11, "value": 60, "unit": 0},
        ],
    }


def test_classify_child_same_day_and_guest_outliers():
    # Exact real-world scenario: 95 kg adult + 14.6 kg child on same calendar day.
    rows = [
        _row(1, "2026-12-01", 95.6),
        _row(2, "2026-12-04", 95.5),
        _row(3, "2026-12-09", 95.4),
        _row(4, "2026-12-10", 94.5),
        _row(5, "2026-12-12", 96.3),
        _row(6, "2026-12-13", 95.9),
        _row(7, "2026-12-14", 95.0, hour=6),
        _row(8, "2026-12-14", 14.6, hour=10),  # same-day child weigh-in
        _row(9, "2026-12-15", 94.5),
    ]
    res = wo.classify_weight_outliers(rows)
    check("same-day 14.6 kg child flagged as out_of_range",
          res[8] is not None and "weight_out_of_range" in res[8], res)
    check("same-day adult 95.0 kg and all other real weigh-ins preserved",
          all(res[i] is None for i in (1, 2, 3, 4, 5, 6, 7, 9)), res)

    # Unsorted / reversed input yields identical classification
    res_rev = wo.classify_weight_outliers(list(reversed(rows)))
    check("unsorted/reversed input produces identical classification", res_rev == res, (res_rev, res))

    # Partner/guest inside 30..300 kg range (60 kg on a 95 kg user's scale) + heavy guest (125 kg).
    rows_guest = [
        _row(1, "2026-12-01", 95.0),
        _row(2, "2026-12-02", 95.2),
        _row(3, "2026-12-03", 94.8),
        _row(4, "2026-12-04", 60.0),   # partner/guest
        _row(5, "2026-12-05", 95.1),
        _row(6, "2026-12-06", 125.0),  # heavy guest (trailing/latest!)
    ]
    res_g = wo.classify_weight_outliers(rows_guest)
    check("60 kg partner flagged vs 95 kg baseline",
          res_g[4] is not None and "weight_outlier" in res_g[4], res_g)
    check("125 kg trailing guest flagged immediately even as latest reading",
          res_g[6] is not None and "weight_outlier" in res_g[6], res_g)
    check("all 95 kg readings accepted",
          all(res_g[i] is None for i in (1, 2, 3, 5)), res_g)

    # Cold-start outlier on the very first weigh-in.
    rows_cold = [
        _row(1, "2026-12-01", 60.0),
        _row(2, "2026-12-02", 95.0),
        _row(3, "2026-12-03", 95.2),
        _row(4, "2026-12-04", 94.8),
    ]
    res_cold = wo.classify_weight_outliers(rows_cold)
    check("cold-start first-row guest flagged, subsequent real rows accepted",
          res_cold[1] is not None and all(res_cold[i] is None for i in (2, 3, 4)), res_cold)

    # Same-day 4x guest retries must NOT hijack baseline or invert cold-start seed!
    rows_same_day_retries = [
        _row(1, "2026-12-01", 95.0),
        _row(2, "2026-12-02", 95.1),
        _row(3, "2026-12-03", 94.9),
        _row(4, "2026-12-04", 75.0, hour=8, minute=0),
        _row(5, "2026-12-04", 75.1, hour=8, minute=2),
        _row(6, "2026-12-04", 74.9, hour=8, minute=4),
        _row(7, "2026-12-04", 75.0, hour=8, minute=6),
    ]
    res_sdr = wo.classify_weight_outliers(rows_same_day_retries)
    check("4 same-day guest retries cannot trigger short-gap shift or invert cold-start seed",
          all(res_sdr[i] is None for i in (1, 2, 3))
          and all(res_sdr[i] is not None for i in (4, 5, 6, 7)), res_sdr)

    # Recurring interleaved household member must ALL be rejected.
    rows_interleaved = [
        _row(1, "2026-12-01", 95.0),
        _row(2, "2026-12-02", 95.1),
        _row(3, "2026-12-03", 94.9),
        _row(4, "2026-12-04", 60.0, hour=8),
        _row(5, "2026-12-04", 95.2, hour=7),
        _row(6, "2026-12-05", 60.2, hour=8),
        _row(7, "2026-12-05", 94.8, hour=7),
        _row(8, "2026-12-06", 60.1, hour=8),
        _row(9, "2026-12-06", 95.0, hour=7),
    ]
    res_int = wo.classify_weight_outliers(rows_interleaved)
    check("all 3 interleaved 60 kg readings rejected while 95 kg readings stay accepted",
          all(res_int[i] is not None for i in (4, 6, 8))
          and all(res_int[i] is None for i in (1, 2, 3, 5, 7, 9)), res_int)

    # Bimodal cold-start (2 days at 50 kg, 2 days at 100 kg, then sustained 100 kg) must NEVER lock out!
    bimodal = [
        _row(1, "2026-01-01", 50.0),
        _row(2, "2026-01-02", 50.0),
        _row(3, "2026-01-03", 100.0),
        _row(4, "2026-01-04", 100.0),
    ] + [
        _row(10 + i, (date(2026, 3, 10) + timedelta(days=i)).isoformat(), 100.0)
        for i in range(10)
    ]
    res_bi = wo.classify_weight_outliers(bimodal)
    check("bimodal cold-start does not permanently lock out sustained 100 kg series",
          all(res_bi[10 + i] is None for i in range(10)),
          {k: v for k, v in res_bi.items() if v is not None})

    # 4-row bimodal [60, 60, 95, 95] must not flag 100% of rows
    res_bi4 = wo.classify_weight_outliers([
        _row(1, "2026-01-01", 60.0),
        _row(2, "2026-01-02", 60.0),
        _row(3, "2026-01-03", 95.0),
        _row(4, "2026-01-04", 95.0),
    ])
    check("4-row bimodal does not flag all 4 rows",
          any(v is None for v in res_bi4.values()), res_bi4)


def test_classify_preserves_legitimate_changes_and_rejects_post_gap_guests():
    # Gradual weight loss (1 kg/wk for 20 weeks = -20 kg total) must never be flagged.
    start = date(2026, 1, 1)
    gradual = [
        _row(i + 1, (start + timedelta(days=7 * i)).isoformat(), round(100.0 - 1.0 * i, 1))
        for i in range(21)
    ]
    res_grad = wo.classify_weight_outliers(gradual)
    check("gradual 20 kg loss over 20 weeks has 0 false positives",
          all(v is None for v in res_grad.values()), res_grad)

    # Rapid biweekly GLP-1/bariatric start (160 -> 148 -> 138 -> 130 -> 124) must keep Day 0!
    rapid_start = [
        _row(1, "2026-01-01", 160.0),
        _row(2, "2026-01-15", 148.0),
        _row(3, "2026-01-29", 138.0),
        _row(4, "2026-02-12", 130.0),
        _row(5, "2026-02-26", 124.0),
    ]
    res_rs = wo.classify_weight_outliers(rapid_start)
    check("rapid cutter Day-0 starting weight (160 kg) preserved",
          all(v is None for v in res_rs.values()), res_rs)

    # Postpartum confirmed short-gap shift across 3 distinct days (~18% drop, <= 25%) accepted!
    postpartum = [
        _row(1, "2026-05-01", 72.0),
        _row(2, "2026-05-03", 72.2),
        _row(3, "2026-05-05", 72.4),
        _row(4, "2026-05-10", 60.5),  # delivery + diuresis (~19.7% sym diff <= 25%)
        _row(5, "2026-05-12", 60.2),
        _row(6, "2026-05-14", 60.0),
    ]
    res_pp = wo.classify_weight_outliers(postpartum)
    check("confirmed 3-distinct-day postpartum drop accepted",
          all(v is None for v in res_pp.values()), res_pp)

    # Post-gap return within -15% (100 -> 1 year break -> 85.2, 84.6, 85.1, 84.4) must reset baseline
    # so normal dips to 84.4 kg are NOT censored against year-old 100 kg!
    post_gap_within = [
        _row(1, "2025-01-01", 100.0),
        _row(2, "2025-01-02", 100.1),
        _row(3, "2025-01-03", 99.9),
        _row(4, "2025-01-04", 100.0),
        _row(5, "2026-01-10", 88.0),  # within 15% sym diff (100/88 - 1 = 13.6%)
        _row(6, "2026-01-11", 84.6),  # normal dip relative to 88.0 (4.0%), would exceed 15% vs stale 100
        _row(7, "2026-01-12", 85.0),
        _row(8, "2026-01-13", 84.4),
    ]
    res_pgw = wo.classify_weight_outliers(post_gap_within)
    check("post-gap return resets stale baseline so normal dips are not censored",
          all(v is None for v in res_pgw.values()), res_pgw)

    # Real multi-month gaps with legitimate shifts (+19.5% after 142d, -15.1% after 856d).
    rows_gaps = [
        _row(1, "2023-03-28", 75.00),
        _row(2, "2025-07-31", 63.69),  # after 856d
        _row(3, "2025-11-20", 64.50),
        _row(4, "2025-12-02", 64.62, hour=7),
        _row(5, "2025-12-02", 12.18, hour=9),  # child outlier!
        _row(6, "2026-01-14", 63.25),
        _row(7, "2026-06-15", 55.18),  # after 152d
        _row(8, "2026-11-04", 65.95),  # after 142d
    ]
    res_gaps = wo.classify_weight_outliers(rows_gaps)
    check("legitimate long-gap shifts accepted while 12.18 kg same-day outlier rejected",
          res_gaps[5] is not None and all(res_gaps[i] is None for i in (1, 2, 3, 4, 6, 7, 8)), res_gaps)

    # Post-gap DOUBLE guest weigh-in (2 min apart on same day) followed by owner returning!
    rows_post_gap_double = [
        _row(1, "2026-01-01", 95.0),
        _row(2, "2026-01-05", 95.2),
        _row(3, "2026-01-10", 94.8),
        _row(4, "2026-05-10", 60.0, hour=8, minute=0),  # guest retry 1 after 120d gap
        _row(5, "2026-05-10", 60.1, hour=8, minute=2),  # guest retry 2 (2 min later!)
        _row(6, "2026-05-11", 94.9),                    # owner returns!
        _row(7, "2026-05-12", 95.1),
        _row(8, "2026-05-13", 95.0),
    ]
    res_pgd = wo.classify_weight_outliers(rows_post_gap_double)
    check("post-gap double guest weigh-in rejected and owner baseline preserved",
          res_pgd[4] is not None and res_pgd[5] is not None
          and all(res_pgd[i] is None for i in (1, 2, 3, 6, 7, 8)), res_pgd)

    # Post-gap 2-day weekend guest (Sat+Sun) followed by owner Mon-Fri (5 days) rejected too!
    rows_weekend_guest = [
        _row(1, "2026-01-01", 95.0),
        _row(2, "2026-01-05", 95.2),
        _row(3, "2026-01-10", 94.8),
        _row(4, "2026-03-14", 75.0),  # Sat guest after 63d gap
        _row(5, "2026-03-15", 75.1),  # Sun guest
        _row(6, "2026-03-16", 95.0),  # Mon owner returns
        _row(7, "2026-03-17", 94.8),
        _row(8, "2026-03-18", 95.2),
    ]
    res_wg = wo.classify_weight_outliers(rows_weekend_guest)
    check("post-gap weekend guest rejected when owner returns on subsequent days",
          res_wg[4] is not None and res_wg[5] is not None
          and all(res_wg[i] is None for i in (1, 2, 3, 6, 7, 8)), res_wg)

    # Confirmed massive >50% post-gap baseline shift (e.g. bariatric surgery over 1 year).
    rows_bariatric = [
        _row(1, "2025-01-01", 160.0),
        _row(2, "2025-01-05", 160.5),
        _row(3, "2025-01-10", 159.5),
        _row(4, "2026-01-15", 72.0),  # >50% after 1 year, confirmed across 3 distinct days
        _row(5, "2026-01-17", 71.8),
        _row(6, "2026-01-19", 72.2),
    ]
    res_bar = wo.classify_weight_outliers(rows_bariatric)
    check("confirmed >50% post-gap shift accepted",
          all(v is None for v in res_bar.values()), res_bar)

    # Boundary & malformed inputs: 0, negative, +/-inf, NaN, bool, string, huge float, 29.9/30.0/300.0/300.1
    rows_edge = [
        _row(1, "2026-12-01", 30.0),          # exact lower bound -> valid
        _row(2, "2026-12-02", 300.0),         # exact upper bound -> valid (<3 plausible -> both valid)
        _row(3, "2026-12-03", 29.9),          # below floor -> flagged
        _row(4, "2026-12-04", 300.1),         # above ceiling -> flagged
        _row(5, "2026-12-05", 0.0),           # zero -> flagged
        _row(6, "2026-12-06", -10.0),         # negative -> flagged
        _row(7, "2026-12-07", float("nan")),  # NaN -> flagged
        _row(8, "2026-12-08", float("inf")),  # +inf -> flagged
        _row(9, "2026-12-09", float("-inf")), # -inf -> flagged
        _row(10, "2026-12-10", True),         # bool -> flagged
        _row(11, "2026-12-11", "abc"),        # non-numeric -> flagged
        _row(12, "2026-12-12", 1e308),        # huge float -> compact reason
        _row(13, "2026-12-13", None),         # non-weight row -> never flagged
    ]
    res_edge = wo.classify_weight_outliers(rows_edge)
    check("exact bounds 30.0/300.0 and None accepted; invalid/out-of-range flagged with compact reason",
          res_edge[1] is None and res_edge[2] is None and res_edge[13] is None
          and all(res_edge[i] is not None for i in range(3, 13))
          and len(res_edge[12]) < 50, res_edge)

    # Fewer than 3 plausible readings: [95.0, 60.0] -> neither flagged; [95.0, 14.6] -> 14.6 flagged
    res_two = wo.classify_weight_outliers([_row(1, "2026-12-01", 95.0), _row(2, "2026-12-02", 60.0)])
    check("2 plausible readings have no statistical consensus (neither flagged)",
          res_two == {1: None, 2: None}, res_two)

    # O(N) performance check: 5,000 rows should classify in well under 250ms
    perf_rows = [
        _row(i + 1, (date(2012, 1, 1) + timedelta(days=i)).isoformat(), 85.0 + (i % 5) * 0.2)
        for i in range(5000)
    ]
    t0 = time.monotonic()
    perf_res = wo.classify_weight_outliers(perf_rows)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    check("5,000 rows classify in O(N) (<250ms) with 0 false positives",
          elapsed_ms < 250.0 and all(v is None for v in perf_res.values()),
          f"{elapsed_ms:.1f}ms")


def test_body_trend_segmental_and_runtime_query_filtering():
    # body_composition_trend skips rows marked is_outlier=True (even on same day as valid weigh-in)
    rows = [
        {"date": "2026-12-12", "weight": 96.0, "fat_ratio": 15.0, "is_outlier": False},
        {"date": "2026-12-13", "weight": 95.5, "fat_ratio": 15.0, "is_outlier": False},
        {"date": "2026-12-14", "weight": 95.0, "fat_ratio": 14.8, "is_outlier": False},
        {"date": "2026-12-14", "weight": 14.6, "fat_ratio": None, "is_outlier": True},
    ]
    trend = body_trend.body_composition_trend(rows)
    check("body_composition_trend ignores flagged same-day outlier",
          trend["weight_kg"] is not None and 94.5 <= trend["weight_kg"] <= 96.0, trend)

    # Segmental query excludes outlier grpid AND preserves weight=NULL extras/segmental rows
    conn = _make_sqlite_db()
    conn.execute("INSERT INTO genome_qc_reports VALUES (1, 'male', '2026-01-01')")
    wc._upsert_measurement(conn, _meas_group(1001, "2026-12-12", 95.0, with_seg=True), user_id=1)
    wc._upsert_measurement(conn, _meas_group(1002, "2026-12-13", 95.2, with_seg=True), user_id=1)
    wc._upsert_measurement(conn, _meas_group(1003, "2026-12-14", 94.8, with_seg=True), user_id=1)
    wc._upsert_measurement(conn, _meas_group(1004, "2026-12-14", 58.0, hour=10, with_seg=True), user_id=1)
    # Weight-less extras-only row (visceral_fat only) must NOT be flagged
    conn.execute(
        "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight, visceral_fat) "
        "VALUES (1, 1005, '2026-12-14', '2026-12-14T11:00:00', NULL, 5.0)"
    )
    wo.refresh_withings_outliers(conn, 1)
    conn.commit()
    with patch.object(ws, "today_iso", return_value="2026-12-14"):
        seg = ws.get_segmental_body_comp(conn, 1, days=30)
    check("segmental body comp excludes outlier grpid=1004 and keeps weight=NULL extras",
          seg["total_scans"] == 3 and seg["latest"]["grpid"] == 1003
          and seg["whole_body"] is not None and seg["whole_body"]["visceral_fat"] == 5.0,
          (seg["total_scans"], seg["latest"] and seg["latest"]["grpid"], seg["whole_body"]))

    # Runtime filtering on REST router (/summary, /averages, /latest) & MCP tools
    class _User:
        user_id = 1

    import contextlib
    with patch.object(withings_router, "get_db_context", lambda: contextlib.nullcontext(_NoCloseConn(conn))), \
         patch.object(withings_router, "SCALE_READINGS", "(SELECT *, 'withings' AS source FROM withings_measurements) AS scale_readings"), \
         patch.object(withings_router, "today_for", lambda _c, _u: date(2026, 12, 14)):
        summary = withings_router.get_withings_summary(user=_User())
        avgs = withings_router.get_averages(user=_User())
        latest = withings_router.get_latest_measurement(user=_User())
    check("REST /summary, /averages, /latest exclude flagged 58 kg outlier",
          summary["latest_weight"] == 94.8
          and avgs["weight_7d_avg"] == 95.0
          and latest["weight"] == 94.8,
          (summary, avgs, latest))

    with patch.object(dna_server, "get_db", lambda: _NoCloseConn(conn)), \
         patch.object(dna_server, "current_user_id", lambda: 1), \
         patch.object(dna_server, "_local_today", lambda: date(2026, 12, 14)):
        mcp_sum = json.loads(dna_server.get_withings_summary())
        mcp_lat = json.loads(dna_server.get_withings_latest())
    check("MCP get_withings_summary and get_withings_latest exclude flagged 58 kg outlier",
          mcp_sum["latest_weight_kg"] == 94.8 and mcp_lat["weight_kg"] == 94.8,
          (mcp_sum, mcp_lat))


def test_m271_migration_backfill_and_clearing():
    conn = _make_sqlite_db()

    class _FakeConn:
        def __init__(self):
            self.stmts = []
            self.committed = False
        def execute(self, sql, params=None):
            self.stmts.append(sql)
            class _R:
                def fetchall(self):
                    return []
            return _R()
        def commit(self):
            self.committed = True

    fc = _FakeConn()
    m271.migrate(fc)
    check("m271 version is 271", m271.MIGRATION_VERSION == 271)
    check("m271 starts with lock_timeout", fc.stmts[0] == m271.LOCK_TIMEOUT)
    check("m271 adds is_outlier and outlier_reason",
          any("ADD COLUMN IF NOT EXISTS is_outlier" in s for s in fc.stmts)
          and any("ADD COLUMN IF NOT EXISTS outlier_reason" in s for s in fc.stmts))
    check("m271 creates partial outlier index",
          any("idx_withings_meas_user_outlier" in s for s in fc.stmts))
    check("m271 committed", fc.committed)

    # Per-user isolation + refresh clearing path (cleared > 0)
    wc._upsert_measurement(conn, _meas_group(1, "2026-12-01", 95.0), user_id=1)
    wc._upsert_measurement(conn, _meas_group(2, "2026-12-02", 95.2), user_id=1)
    wc._upsert_measurement(conn, _meas_group(3, "2026-12-03", 94.8), user_id=1)
    wc._upsert_measurement(conn, _meas_group(4, "2026-12-04", 14.6), user_id=1)
    wc._upsert_measurement(conn, _meas_group(11, "2026-12-01", 55.0), user_id=2)
    wc._upsert_measurement(conn, _meas_group(12, "2026-12-02", 55.2), user_id=2)
    wc._upsert_measurement(conn, _meas_group(13, "2026-12-03", 54.9), user_id=2)
    wc._upsert_measurement(conn, _meas_group(14, "2026-12-04", 95.0), user_id=2)
    totals = wo.refresh_all_users_outliers(conn)
    conn.commit()
    check("refresh_all_users_outliers flags 1 per user across 2 users",
          totals == {"users": 2, "checked": 8, "flagged": 2, "cleared": 0}, totals)
    u1_out = [r["grpid"] for r in conn.execute("SELECT grpid FROM withings_measurements WHERE user_id = 1 AND is_outlier = 1").fetchall()]
    u2_out = [r["grpid"] for r in conn.execute("SELECT grpid FROM withings_measurements WHERE user_id = 2 AND is_outlier = 1").fetchall()]
    check("per-user baselines isolated (u1 flags 14.6 kg; u2 flags 95.0 kg, keeps 55 kg)",
          u1_out == [4] and u2_out == [14], (u1_out, u2_out))
    totals2 = wo.refresh_all_users_outliers(conn)
    check("re-running refresh_all_users_outliers is a clean no-op",
          totals2["flagged"] == 0 and totals2["cleared"] == 0, totals2)

    # Clearing path: a reading initially flagged as a short-gap -18% jump (79 kg vs 95 kg)
    # gets cleared (cleared == 1) once 2 more distinct days confirm the new baseline!
    wc._upsert_measurement(conn, _meas_group(5, "2026-12-05", 79.0), user_id=1)
    r_flag = wo.refresh_withings_outliers(conn, 1)
    check("unconfirmed -18% jump initially flagged", r_flag["flagged"] == 1, r_flag)
    wc._upsert_measurement(conn, _meas_group(6, "2026-12-06", 79.1), user_id=1)
    wc._upsert_measurement(conn, _meas_group(7, "2026-12-07", 78.9), user_id=1)
    r_clear = wo.refresh_withings_outliers(conn, 1)
    conn.commit()
    row5 = conn.execute("SELECT is_outlier, outlier_reason FROM withings_measurements WHERE user_id = 1 AND grpid = 5").fetchone()
    check("refresh_withings_outliers clears previously flagged row once confirmed",
          r_clear["cleared"] == 1 and not row5["is_outlier"] and row5["outlier_reason"] is None,
          (r_clear, dict(row5)))


def test_sync_reconciles_deleted_measurements_and_safety_guards():
    conn = _make_sqlite_db()
    today = date.today()
    d_old = (today - timedelta(days=60)).isoformat()
    d_rstart = (today - timedelta(days=wc.RECONCILE_DAYS)).isoformat()
    d_before_rstart = (today - timedelta(days=wc.RECONCILE_DAYS + 1)).isoformat()
    d_keep = (today - timedelta(days=5)).isoformat()
    d_del = (today - timedelta(days=3)).isoformat()
    d_today = today.isoformat()

    wc._upsert_measurement(conn, _meas_group(100, d_old, 95.0, with_seg=True), user_id=1)
    wc._upsert_measurement(conn, _meas_group(1000, d_before_rstart, 95.1, with_seg=False), user_id=1)
    wc._upsert_measurement(conn, _meas_group(1001, d_rstart, 95.2, hour=0, with_seg=False), user_id=1)
    wc._upsert_measurement(conn, _meas_group(101, d_keep, 95.1, with_seg=True), user_id=1)
    wc._upsert_measurement(conn, _meas_group(102, d_del, 14.6, with_seg=True), user_id=1)  # deleted in Withings!
    wc._upsert_measurement(conn, _meas_group(201, d_del, 72.0, with_seg=True), user_id=2)  # user 2 canary!
    wc._upsert_blood_pressure(conn, _bp_group(301, d_keep, 120, 78), user_id=1)
    wc._upsert_blood_pressure(conn, _bp_group(302, d_del, 199, 120), user_id=1)          # deleted BP!
    conn.execute(
        "INSERT INTO withings_sync_state (data_type, user_id, last_sync_date, history_complete, history_cursor) VALUES "
        "('measurements', 1, ?, 1, '2009-01-01'), ('blood_pressure', 1, ?, 1, NULL), ('sleep', 1, ?, 1, NULL)",
        (d_today, d_today, d_today),
    )
    conn.commit()

    fetch_calls = []

    class _FakeClient:
        def __init__(self, user_id=None):
            self.user_id = user_id
        def is_authenticated(self):
            return True
        def get_measurements(self, start_date=None, end_date=None):
            fetch_calls.append(("measurements", start_date, end_date))
            return [
                _meas_group(1001, d_rstart, 95.2, hour=0, with_seg=False),
                _meas_group(101, d_keep, 95.1, with_seg=True),
                _meas_group(103, d_today, 94.9, with_seg=True),
                _meas_group(104, d_today, 58.0, hour=11, with_seg=False),
            ]
        def get_blood_pressure(self, start_date=None, end_date=None):
            fetch_calls.append(("blood_pressure", start_date, end_date))
            return [_bp_group(301, d_keep, 120, 78)]
        def get_sleep(self, start_date=None, end_date=None):
            fetch_calls.append(("sleep", start_date, end_date))
            return []

    saved = (wc.WithingsClient, wc.get_connection)
    wc.WithingsClient = _FakeClient
    wc.get_connection = lambda: _NoCloseConn(conn)
    try:
        wc.sync_withings_data(user_id=1)
    finally:
        wc.WithingsClient, wc.get_connection = saved

    expected_fetch_start = (today - timedelta(days=wc.RECONCILE_DAYS + 1)).isoformat()
    expected_fetch_end = (today + timedelta(days=1)).isoformat()
    meas_call = next(c for c in fetch_calls if c[0] == "measurements")
    bp_call = next(c for c in fetch_calls if c[0] == "blood_pressure")
    check("incremental measurements & BP sync fetch padded ±1d around 30d reconcile window",
          meas_call == ("measurements", expected_fetch_start, expected_fetch_end)
          and bp_call == ("blood_pressure", expected_fetch_start, expected_fetch_end),
          (meas_call, bp_call))

    u1_grpids = {
        r["grpid"]: bool(r["is_outlier"])
        for r in conn.execute("SELECT grpid, is_outlier FROM withings_measurements WHERE user_id = 1").fetchall()
    }
    check("deleted grpid=102 removed, boundary grpid=1001 kept, outside-window 1000 & 100 untouched, outlier 104 flagged",
          u1_grpids == {100: False, 1000: False, 1001: False, 101: False, 103: False, 104: True}, u1_grpids)

    u1_seg_grpids = {
        r["grpid"]
        for r in conn.execute("SELECT DISTINCT grpid FROM withings_segmental_measurements WHERE user_id = 1").fetchall()
    }
    check("deleted grpid=102 also removed from withings_segmental_measurements",
          u1_seg_grpids == {100, 101, 103}, u1_seg_grpids)

    u2_grpids = [
        r["grpid"]
        for r in conn.execute("SELECT grpid FROM withings_measurements WHERE user_id = 2").fetchall()
    ]
    check("user 2 rows completely untouched by user 1 reconciliation", u2_grpids == [201], u2_grpids)

    bp_grpids = [
        r["grpid"]
        for r in conn.execute("SELECT grpid FROM withings_blood_pressure WHERE user_id = 1").fetchall()
    ]
    check("deleted blood pressure grpid=302 removed while 301 kept", bp_grpids == [301], bp_grpids)

    # Empty API response DOES delete 1-2 rows (when user truly deleted their only recent weigh-ins)
    conn.execute(
        "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) VALUES "
        "(7, 701, '2026-12-10', '2026-12-10T07:00:00', 80.0), "
        "(7, 702, '2026-12-12', '2026-12-12T07:00:00', 14.5)"
    )
    conn.commit()
    del_small = wc._reconcile_window_deletions(conn, "measurements", [], 7, "2026-12-01", "2026-12-15")
    rem_u7 = conn.execute("SELECT COUNT(*) FROM withings_measurements WHERE user_id = 7").fetchone()[0]
    check("empty API response deletes user's 2 removed weigh-ins cleanly",
          del_small == 2 and rem_u7 == 0, (del_small, rem_u7))

    # Bulk-wipe guard: >50 existing rows blocked on empty list, malformed `[{}]`, AND per-table partial drop
    for g in range(5000, 5000 + wc.MAX_EMPTY_RESPONSE_DELETE + 5):
        conn.execute(
            "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) VALUES (9, ?, '2026-12-10', '2026-12-10T07:00:00', 80.0)",
            (g,),
        )
        conn.execute(
            "INSERT INTO withings_segmental_measurements (user_id, grpid, date, timestamp, position, segment, muscle_mass) "
            "VALUES (9, ?, '2026-12-10', '2026-12-10T07:00:00', 12, 'torso', 34.0)",
            (g,),
        )
    conn.commit()
    d_empty = wc._reconcile_window_deletions(conn, "measurements", [], 9, "2026-12-01", "2026-12-15")
    d_malformed = wc._reconcile_window_deletions(conn, "measurements", [{}], 9, "2026-12-01", "2026-12-15")
    d_partial = wc._reconcile_window_deletions(
        conn, "measurements", [_meas_group(5000, "2026-12-10", 80.0, with_seg=False)], 9, "2026-12-01", "2026-12-15"
    )
    rem_u9_m = conn.execute("SELECT COUNT(*) FROM withings_measurements WHERE user_id = 9").fetchone()[0]
    rem_u9_s = conn.execute("SELECT COUNT(*) FROM withings_segmental_measurements WHERE user_id = 9").fetchone()[0]
    check("bulk-wipe guard blocks empty, malformed [{}], and >=90% / per-table segmental drop",
          d_empty == 0 and d_malformed == 0 and d_partial == 0
          and rem_u9_m == wc.MAX_EMPTY_RESPONSE_DELETE + 5
          and rem_u9_s == wc.MAX_EMPTY_RESPONSE_DELETE + 5,
          (d_empty, d_malformed, d_partial, rem_u9_m, rem_u9_s))

    # Batch delete chunking (>500 stale grpids when >= 20% are kept so it's legitimate reconciliation)
    for g in range(6000, 6700):
        conn.execute(
            "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) VALUES (10, ?, '2026-12-10', '2026-12-10T07:00:00', 80.0)",
            (g,),
        )
    conn.commit()
    keep_150 = [_meas_group(g, "2026-12-10", 80.0) for g in range(6000, 6150)]
    d_chunk = wc._reconcile_window_deletions(conn, "measurements", keep_150, 10, "2026-12-01", "2026-12-15")
    rem_u10 = conn.execute("SELECT COUNT(*) FROM withings_measurements WHERE user_id = 10").fetchone()[0]
    check("chunked deletion handles >500 stale grpids cleanly",
          d_chunk == 550 and rem_u10 == 150, (d_chunk, rem_u10))

    # days=N sync reconciles only [today - N, today] and preserves rows outside
    fetch_days = []

    class _DaysClient(_FakeClient):
        def get_measurements(self, start_date=None, end_date=None):
            fetch_days.append((start_date, end_date))
            return [_meas_group(103, d_today, 94.9, with_seg=True)]

    wc.WithingsClient = _DaysClient
    wc.get_connection = lambda: _NoCloseConn(conn)
    try:
        wc.sync_withings_data(days=7, user_id=1)
    finally:
        wc.WithingsClient, wc.get_connection = saved
    u1_after_days = {
        r["grpid"]
        for r in conn.execute("SELECT grpid FROM withings_measurements WHERE user_id = 1").fetchall()
    }
    check("days=7 sync reconciles last 7d (removes 101 & 104) while preserving older rows (100, 1000, 1001)",
          u1_after_days == {100, 1000, 1001, 103}, u1_after_days)

    # full_sync=True ignores completed history_cursor='2009-01-01' and fetches historical windows
    full_calls = []

    class _FullClient(_FakeClient):
        def get_measurements(self, start_date=None, end_date=None):
            full_calls.append((start_date, end_date))
            return []

    wc.WithingsClient = _FullClient
    wc.get_connection = lambda: _NoCloseConn(conn)
    try:
        wc.sync_withings_data(full_sync=True, user_id=1)
    finally:
        wc.WithingsClient, wc.get_connection = saved
    check("full_sync=True re-fetches multi-year historical windows despite completed history_cursor",
          len(full_calls) >= 5, len(full_calls))

    # last_sync_date > 30 days ago fetches from last_sync_date - 2d (not clipped to 30d)
    old_sync_date = (today - timedelta(days=60)).isoformat()
    conn.execute("UPDATE withings_sync_state SET last_sync_date = ? WHERE user_id = 1", (old_sync_date,))
    conn.commit()
    stale_calls = []

    class _StaleClient(_FakeClient):
        def get_measurements(self, start_date=None, end_date=None):
            stale_calls.append((start_date, end_date))
            return []

    wc.WithingsClient = _StaleClient
    wc.get_connection = lambda: _NoCloseConn(conn)
    try:
        wc.sync_withings_data(user_id=1)
    finally:
        wc.WithingsClient, wc.get_connection = saved
    expected_stale_fetch = (today - timedelta(days=63)).isoformat()  # 60d + 2d inc + 1d pad
    check("last_sync_date 60d ago fetches from 62d+1d pad (not clipped to 30d)",
          stale_calls == [(expected_stale_fetch, expected_fetch_end)],
          (stale_calls, expected_stale_fetch))

    # Untrusted _getmeas_all payloads and BIGINT grpid overflow fail closed
    client = wc.WithingsClient.__new__(wc.WithingsClient)
    for label, resp in (
        ("non-dict body", "bad"),
        ("non-list measuregrps", {"measuregrps": "error"}),
        ("non-advancing pagination offset", {"measuregrps": [], "more": 1, "offset": 0}),
    ):
        calls_n = 0
        def _fake_api(_ep, _act, _p, _resp=resp):
            nonlocal calls_n
            calls_n += 1
            return _resp
        client._api_request = _fake_api
        raised = False
        try:
            client._getmeas_all({})
        except wc.WithingsAPIError:
            raised = True
        check(f"_getmeas_all rejects {label} with WithingsAPIError", raised and calls_n <= 2, (raised, calls_n))

    huge_grp = wc._parse_measure_group({"grpid": 10**30, "date": 1765612800, "measures": [{"type": 1, "value": 80, "unit": 0}]})
    check("signed 64-bit BIGINT overflow grpid rejected as None", huge_grp["grpid"] is None, huge_grp)

    # API failure never deletes anything
    conn.execute(
        "INSERT OR REPLACE INTO withings_measurements (user_id, grpid, date, timestamp, weight) "
        "VALUES (1, 103, ?, ?, 94.9)",
        (d_today, f"{d_today}T07:00:00"),
    )
    conn.commit()

    class _FailingClient(_FakeClient):
        def get_measurements(self, start_date=None, end_date=None):
            raise wc.WithingsAPIError("simulated upstream 500")

    wc.WithingsClient = _FailingClient
    wc.get_connection = lambda: _NoCloseConn(conn)
    try:
        failed = False
        try:
            wc.sync_withings_data(user_id=1)
        except wc.SyncStepError:
            failed = True
    finally:
        wc.WithingsClient, wc.get_connection = saved
    after_fail = {
        r["grpid"]
        for r in conn.execute("SELECT grpid FROM withings_measurements WHERE user_id = 1").fetchall()
    }
    check("failed Withings fetch raises SyncStepError and deletes nothing",
          failed and 103 in after_fail, (failed, after_fail))


def _expr_text(node: ast.AST) -> str:
    """Extract concatenated string literal text from a single SQL expression
    (handles implicit concatenation, `+`, and f-strings, without crossing into
    neighboring statements or comments)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_expr_text(v) for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _expr_text(node.left) + _expr_text(node.right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return _expr_text(node.func.value)
    return ""


def test_every_read_query_filters_is_outlier():
    """Static guard: every SQL SELECT/JOIN against `withings_measurements` or
    `withings_segmental_measurements` in backend/ and mcp_server/ (except explicit
    allowlisted non-analytical queries) must filter `is_outlier` inside the same
    SQL expression so no consumer can silently average an outlier again."""
    ALLOWLIST = (
        ("backend/routers/onboarding.py", "SELECT 1 FROM withings_measurements"),
        ("backend/routers/withings.py", "SELECT 1 FROM withings_measurements"),
        ("backend/services/withings_outliers.py", "FROM withings_measurements"),
    )

    offenders: list[str] = []
    for base in (ROOT / "backend", ROOT / "mcp_server"):
        for py in sorted(base.rglob("*.py")):
            rel = py.relative_to(ROOT).as_posix()
            if "/migrations/" in rel or py.name.startswith("test_"):
                continue
            src = py.read_text(encoding="utf-8", errors="ignore")
            if "withings_measurements" not in src and "withings_segmental_measurements" not in src:
                continue
            try:
                tree = ast.parse(src, filename=rel)
            except SyntaxError:
                continue

            # Walk top-down so a concatenated BinOp/Call expression is evaluated once as a whole.
            def _visit(n: ast.AST) -> None:
                if isinstance(n, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                    text = _expr_text(n)
                    if text and re.search(r"\bSELECT\b", text, re.I) and re.search(
                        r"\b(?:FROM|JOIN)\s+withings_(?:segmental_)?measurements\b",
                        text,
                        re.I,
                    ):
                        if "DELETE FROM" not in text.upper() and "is_outlier" not in text:
                            if not any(rel == a_rel and a_sub in text for a_rel, a_sub in ALLOWLIST):
                                offenders.append(f"{rel}:{getattr(n, 'lineno', 1)}: {text.strip()[:120]}")
                        return
                for child in ast.iter_child_nodes(n):
                    _visit(child)

            _visit(tree)

    check("every SELECT/JOIN on withings_measurements and withings_segmental_measurements filters is_outlier",
          not offenders, offenders)


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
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
