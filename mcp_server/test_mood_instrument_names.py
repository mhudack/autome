#!/usr/bin/env python3
"""HUD-297: the MCP mood tools name each questionnaire plainly and clinically.

The app shows "Low mood check" / "Anxiety check"; the tools keep their field
names (phq9, gad7, total_score, ...) and add plain_name / clinical_name so the
AI can read a score against the right instrument.

    .venv/bin/python mcp_server/test_mood_instrument_names.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_mcp_tenancy as T  # noqa: E402

TABLES = """
CREATE TABLE mood_phq9_responses (id INTEGER PRIMARY KEY, user_id INTEGER, response_date DATE, total_score INTEGER,
    q1 INTEGER, q2 INTEGER, q3 INTEGER, q4 INTEGER, q5 INTEGER, q6 INTEGER, q7 INTEGER, q8 INTEGER, q9 INTEGER);
CREATE TABLE mood_gad7_responses (id INTEGER PRIMARY KEY, user_id INTEGER, response_date DATE, total_score INTEGER,
    q1 INTEGER, q2 INTEGER, q3 INTEGER, q4 INTEGER, q5 INTEGER, q6 INTEGER, q7 INTEGER);
"""
NAMES = {
    "phq9": {"plain_name": "Low mood check", "clinical_name": "PHQ-9"},
    "gad7": {"plain_name": "Anxiety check", "clinical_name": "GAD-7"},
}


def _fresh(rows=True):
    T._clear_caller()
    conn = T._seed()
    T.D.get_db = lambda: T._KeepOpen(conn)  # noqa: E731
    conn.executescript(TABLES)
    if rows:
        d = T.D._local_today().isoformat()
        conn.execute("INSERT INTO mood_phq9_responses (user_id, response_date, total_score) VALUES (1, ?, 8)", (d,))
        conn.execute("INSERT INTO mood_gad7_responses (user_id, response_date, total_score) VALUES (1, ?, 12)", (d,))
        conn.commit()
    return conn


def _payload(name, args=None):
    resp = T._call(name, args or {}, T.ALICE)
    assert "result" in resp, resp
    return T._payload(resp)


def test_summary_keeps_its_fields_and_adds_names():
    _fresh()
    r = _payload("get_mood", {"view": "summary"})
    assert r["instruments"] == NAMES
    assert r["phq9"]["plain_name"] == "Low mood check" and r["phq9"]["clinical_name"] == "PHQ-9"
    assert r["gad7"]["plain_name"] == "Anxiety check" and r["gad7"]["clinical_name"] == "GAD-7"
    assert r["phq9"]["total_score"] == 8 and r["phq9"]["severity"] == "Mild"
    assert r["gad7"]["total_score"] == 12 and r["gad7"]["severity"] == "Moderate"
    assert r["phq9"]["days_since"] == 0 and r["phq9_due"] is False and r["gad7_due"] is False


def test_summary_without_responses_still_names_the_instruments():
    _fresh(rows=False)
    r = _payload("get_mood", {"view": "summary"})
    assert r["phq9"] is None and r["gad7"] is None and r["phq9_due"] is True
    assert r["instruments"] == NAMES


def test_history_keeps_its_fields_and_adds_names():
    _fresh()
    r = _payload("get_mood", {"view": "history", "days": 365})
    assert r["instruments"] == NAMES and r["months_queried"] == 12
    assert r["phq9"]["plain_name"] == "Low mood check" and r["gad7"]["clinical_name"] == "GAD-7"
    assert r["phq9"]["count"] == 1 and r["phq9"]["average_score"] == 8.0
    assert r["phq9"]["history"][0]["score"] == 8 and r["gad7"]["history"][0]["score"] == 12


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
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
