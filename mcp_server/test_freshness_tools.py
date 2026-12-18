"""HUD-340: the MCP tools say when their figure was measured and whether that
is too old to treat as current. In-memory SQLite, same pattern as
test_blood_tools.py. Run directly; exits non-zero on failure."""

import json
import os
import sqlite3
import sys
import tempfile
from datetime import timedelta

os.environ.setdefault("FULLDNA_SQL_ALLOW_SQLITE", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

ME, ME_ID = "alice@example.com", 1


def _days_ago(n):
    return (D._local_today() - timedelta(days=n)).isoformat()


def _conn(weight_days, bp_days, lab_days):
    # Each tool closes the connection it is given, so hand out a new one per call.
    path = os.path.join(tempfile.mkdtemp(), "t.db")
    c = sqlite3.connect(path)
    c.executescript(
        """
        CREATE TABLE withings_measurements (
            id INTEGER PRIMARY KEY, user_id INTEGER, date TEXT, timestamp TEXT,
            weight REAL, fat_mass REAL, fat_free_mass REAL, fat_ratio REAL,
            muscle_mass REAL, bone_mass REAL, hydration REAL, pulse_wave_velocity REAL,
            is_outlier BOOLEAN DEFAULT FALSE);
        CREATE TABLE withings_blood_pressure (
            id INTEGER PRIMARY KEY, user_id INTEGER, date TEXT, timestamp TEXT,
            systolic INTEGER, diastolic INTEGER, heart_rate INTEGER);
        CREATE TABLE blood_test_reports (
            id INTEGER PRIMARY KEY, user_email TEXT, user_id INTEGER,
            test_date TEXT, lab_name TEXT, filename TEXT, created_at TEXT);
        CREATE TABLE blood_test_results (
            id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT,
            reference_low REAL, reference_high REAL, flag TEXT,
            canonical_id TEXT, original_name TEXT, unresolved TEXT,
            value_comparator TEXT, flag_critical BOOLEAN);
        """
    )
    w = _days_ago(weight_days)
    c.execute("INSERT INTO withings_measurements (user_id, date, timestamp, weight, fat_ratio) VALUES (?,?,?,?,?)",
              (ME_ID, w, w + "T07:00:00", 80.0, 18.0))
    b = _days_ago(bp_days)
    c.execute("INSERT INTO withings_blood_pressure (user_id, date, timestamp, systolic, diastolic, heart_rate) VALUES (?,?,?,?,?,?)",
              (ME_ID, b, b + "T07:00:00", 118, 76, 60))
    t = _days_ago(lab_days)
    c.execute("INSERT INTO blood_test_reports VALUES (1,?,?,?,?,?,?)", (ME, ME_ID, t, "Acme", "r.pdf", t))
    c.execute("INSERT INTO blood_test_results (report_id, biomarker_name, biomarker_category, value, unit) VALUES (1,'RDW','Haem',13.1,'%')")
    c.commit()
    c.close()

    def fresh():
        n = sqlite3.connect(path)
        n.row_factory = sqlite3.Row
        return n

    D.get_db = fresh
    D.set_caller_email(ME, ME_ID)


def _fresh(out, last_days, stale, limit):
    f = out["freshness"]
    assert f["days_ago"] == last_days, f
    assert f["out_of_date"] is stale, f
    assert f["out_of_date_after_days"] == limit, f
    assert f["last_measured"] == _days_ago(last_days), f


def test_old_figures_are_marked_out_of_date():
    _conn(weight_days=31, bp_days=91, lab_days=366)
    _fresh(json.loads(D.get_withings_latest()), 31, True, 30)
    _fresh(json.loads(D.get_withings_summary()), 31, True, 30)
    _fresh(json.loads(D.get_withings_body_composition(days=400)), 31, True, 30)
    _fresh(json.loads(D.get_blood_pressure_latest()), 91, True, 90)
    _fresh(json.loads(D.get_latest_blood_test()), 366, True, 365)
    _fresh(json.loads(D.get_blood_test_summary()), 366, True, 365)


def test_recent_figures_are_not():
    _conn(weight_days=30, bp_days=90, lab_days=365)
    _fresh(json.loads(D.get_withings_latest()), 30, False, 30)
    _fresh(json.loads(D.get_blood_pressure_latest()), 90, False, 90)
    _fresh(json.loads(D.get_latest_blood_test()), 365, False, 365)
    _fresh(json.loads(D.get_blood_test_summary()), 365, False, 365)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
