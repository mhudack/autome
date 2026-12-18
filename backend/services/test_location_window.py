#!/usr/bin/env python3
"""The visits window: a visit the phone never closed is closed by the next
arrival, and a still-open one only counts within 36 hours of its arrival.
Fixtures use invented locations and visit times.

    .venv/bin/python backend/services/test_location_window.py
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import location as L  # noqa: E402


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, user_id INTEGER, resolved_place TEXT, "
                 "arrival_utc TIMESTAMP, departure_utc TIMESTAMP, lat REAL, lon REAL, source TEXT)")
    return conn


def _add(conn, place, arrival, departure=None, uid=1):
    conn.execute("INSERT INTO visits (user_id, resolved_place, arrival_utc, departure_utc, lat, lon, source) "
                 "VALUES (?, ?, ?, ?, 0, 0, 'phone')", (uid, place, arrival, departure))


def _window(conn, start, end, uid=1):
    rows = conn.execute(L.visits_window_sql("?"), L.visits_window_params(uid, start, end)).fetchall()
    return [(r["resolved_place"], r["effective_departure_utc"], bool(r["departure_inferred"])) for r in rows]


def test_old_open_visits_are_closed_by_the_next_arrival():
    conn = _db()
    aug = datetime(2001, 8, 1, 12)
    _add(conn, "Town A", aug)                                   # never closed
    _add(conn, "Town B", aug + timedelta(days=3))                # never closed
    _add(conn, "Town C", aug + timedelta(days=6))                 # never closed
    day = datetime(2001, 9, 1, 0)
    _add(conn, "home", day + timedelta(hours=6), day + timedelta(hours=7, minutes=30))
    _add(conn, "Cafe", day + timedelta(hours=7, minutes=45), day + timedelta(hours=10, minutes=15))
    _add(conn, "Park", day + timedelta(hours=10, minutes=30))  # open, closed by the next arrival
    _add(conn, "home", day + timedelta(hours=12), day + timedelta(hours=13, minutes=30))
    _add(conn, "Station", day + timedelta(hours=13, minutes=50))  # still open, today
    rows = _window(conn, day, day + timedelta(days=1))
    places = [p for p, _, _ in rows]
    assert places == ["home", "Cafe", "Park", "home", "Station"], places
    park = rows[2]
    assert park[1] == str(day + timedelta(hours=12)) and park[2] is True, "closed by the next arrival, marked inferred"
    assert rows[4][1] is None and rows[4][2] is False, "the last visit is genuinely open"


def test_a_never_closed_visit_counts_only_within_36_hours():
    conn = _db()
    day = datetime(2001, 9, 1, 0)
    _add(conn, "Town D", day - timedelta(hours=30))   # last visit on record, open: still there
    assert [p for p, _, _ in _window(conn, day, day + timedelta(days=1))] == ["Town D"]
    conn = _db()
    _add(conn, "Town D", day - timedelta(hours=40))   # too old to still be current
    assert _window(conn, day, day + timedelta(days=1)) == []


def test_a_reported_departure_is_kept_over_the_next_arrival():
    conn = _db()
    day = datetime(2001, 9, 1, 0)
    _add(conn, "A", day + timedelta(hours=1), day + timedelta(hours=2))
    _add(conn, "B", day + timedelta(hours=5))
    rows = _window(conn, day, day + timedelta(days=1))
    assert rows[0] == ("A", str(day + timedelta(hours=2)), False)


def test_other_users_visits_are_invisible():
    conn = _db()
    day = datetime(2001, 9, 1, 0)
    _add(conn, "hers", day + timedelta(hours=1), uid=2)
    assert _window(conn, day, day + timedelta(days=1)) == []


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
