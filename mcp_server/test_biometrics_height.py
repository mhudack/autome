#!/usr/bin/env python3
"""Verify height_cm and BMI are exposed alongside weight in MCP biometrics tools."""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

import dna_server as D


def _make_db(height_cm):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE user_profile (
            user_id INTEGER PRIMARY KEY,
            date_of_birth TEXT,
            height_cm REAL,
            education TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE withings_measurements (
            id INTEGER PRIMARY KEY,
            user_id INTEGER,
            date TEXT,
            timestamp INTEGER,
            weight REAL,
            fat_mass REAL,
            fat_free_mass REAL,
            fat_ratio REAL,
            muscle_mass REAL,
            bone_mass REAL,
            hydration REAL,
            pulse_wave_velocity REAL,
            is_outlier BOOLEAN DEFAULT FALSE
        )
    """)
    if height_cm is not None:
        conn.execute("INSERT INTO user_profile (user_id, height_cm) VALUES (1, ?)", (height_cm,))
    conn.execute(
        """INSERT INTO withings_measurements
           (user_id, date, timestamp, weight, fat_mass, fat_free_mass, fat_ratio, muscle_mass)
           VALUES (1, '2026-11-20', 1795100000, 80.0, 12.0, 68.0, 15.0, 64.5)"""
    )
    conn.commit()
    return conn


class _NoClose:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, *a, **kw):
        return self._conn.execute(*a, **kw)

    def close(self):
        pass


def test_height_and_bmi_exposed():
    orig_get_db = D.get_db
    orig_uid = D.current_user_id
    orig_today = D._local_today
    from datetime import date

    try:
        D.current_user_id = lambda: 1
        D._local_today = lambda: date(2026, 11, 21)

        # With height set (180 cm, 80 kg -> BMI 24.7)
        db = _make_db(180.0)
        D.get_db = lambda: _NoClose(db)

        summary = json.loads(D.get_withings_summary())
        assert summary["height_cm"] == 180.0, summary
        assert summary["bmi"] == 24.7, summary

        latest = json.loads(D.get_withings_latest())
        assert latest["height_cm"] == 180.0, latest
        assert latest["bmi"] == 24.7, latest

        trend = json.loads(D.get_withings_weight_trend(days=30))
        assert trend["height_cm"] == 180.0, trend
        assert trend["statistics"]["latest_bmi"] == 24.7, trend

        comp = json.loads(D.get_withings_body_composition(days=30))
        assert comp["height_cm"] == 180.0, comp

        # Without height set -> None cleanly
        db2 = _make_db(None)
        D.get_db = lambda: _NoClose(db2)
        latest2 = json.loads(D.get_withings_latest())
        assert latest2["height_cm"] is None and latest2["bmi"] is None, latest2
    finally:
        D.get_db = orig_get_db
        D.current_user_id = orig_uid
        D._local_today = orig_today


if __name__ == "__main__":
    test_height_and_bmi_exposed()
    print("all passed")
