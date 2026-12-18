#!/usr/bin/env python3
"""Workout heart-rate summary (HUD-318): a sparse Apple Health series is
detected, and Oura's series replaces the summary only when it covers the
window better.

    .venv/bin/python backend/services/test_workout_hr.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import workout_hr as W  # noqa: E402

T0 = datetime(2026, 10, 19, 8, 20, tzinfo=timezone.utc)
T1 = T0 + timedelta(minutes=30)


def _series(minutes, bpm, step=6, start=T0):
    return [(start + timedelta(seconds=i * step), bpm) for i in range(minutes * 60 // step)]


def test_sparse_detection():
    assert W.is_sparse(0, T0, T1, 1800)
    assert W.is_sparse(6, T0, T1, 1800), "the Oct 19 ride: 6 samples in 30 min"
    assert not W.is_sparse(30, T0, T1, 1800)
    assert not W.is_sparse(300, T0, T1, None)
    assert W.is_sparse(5, T0, None, 1800), "end derived from duration"


def test_oura_wins_when_denser():
    dev = [(T0 + timedelta(minutes=4 + i), 86) for i in range(6)]
    oura = _series(30, 120)[:300]
    oura[10] = (oura[10][0], 134)
    assert W.pick_summary(oura, dev, T0, T1, 1800) == (120, 134)


def test_device_stands_when_denser_or_tied():
    dev = _series(30, 100, step=30)
    assert W.pick_summary(_series(10, 130, step=30), dev, T0, T1, 1800) is None
    assert W.pick_summary(_series(30, 130, step=30), dev, T0, T1, 1800) is None


def test_no_oura_in_window_is_none():
    outside = _series(30, 130, start=T0 + timedelta(hours=3))
    assert W.pick_summary(outside, [], T0, T1, 1800) is None
    assert W.pick_summary([], [], T0, T1, 1800) is None


def test_partial_oura_coverage_does_not_win():
    dev = [(T0 + timedelta(minutes=4 + i), 86) for i in range(6)]
    last_ten = _series(10, 150, start=T0 + timedelta(minutes=20))
    assert W.pick_summary(last_ten, dev, T0, T1, 1800) is None


def test_no_end_and_no_duration_has_no_window():
    assert W.window(T0, None, None) is None
    assert W.pick_summary(_series(30, 120), [], T0, None, None) is None


def test_average_rounds():
    oura = [(T0 + timedelta(minutes=i), b) for i, b in enumerate([100, 101] * 15)]
    assert W.pick_summary(oura, [], T0, T1, 1800) == (100, 101)


class _R:
    def __init__(self, rows): self.rows = rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows


class FakeConn:
    def __init__(self, oura, device, uid=1):
        self.oura, self.device, self.uid, self.updates = oura, device, uid, []

    def execute(self, sql, params=()):
        if sql.lstrip().startswith("SELECT start_time"):
            return _R([{"start_time": T0.replace(tzinfo=None), "end_time": T1.replace(tzinfo=None),
                        "duration_seconds": 1800}] if params[1] == self.uid else [])
        if "workout_hr_samples" in sql:
            return _R([{"ts_utc": t.replace(tzinfo=None), "bpm": b} for t, b in self.device])
        if "oura_heart_rate" in sql:
            assert params[0] == self.uid and "user_id" in sql
            return _R([{"timestamp": t.isoformat(), "bpm": b} for t, b in self.oura])
        if sql.lstrip().startswith("UPDATE"):
            self.updates.append(params)
            return _R([])
        raise AssertionError(sql)


def test_refresh_writes_oura_numbers():
    dev = [(T0 + timedelta(minutes=4 + i), 86) for i in range(6)]
    conn = FakeConn(_series(30, 120), dev)
    assert W.refresh_summary(conn, 1, 1052)
    assert conn.updates == [(120, 120, 1052, 1)], conn.updates


def test_refresh_leaves_dense_device_alone():
    conn = FakeConn(_series(10, 130, step=30), _series(30, 100, step=30))
    assert not W.refresh_summary(conn, 1, 7)
    assert conn.updates == []


def test_refresh_other_user_sees_nothing():
    conn = FakeConn(_series(30, 120), [])
    assert not W.refresh_summary(conn, 2, 1052)


def test_empty_series_asked_again_once():
    now = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
    ago = lambda h: now - timedelta(hours=h)  # noqa: E731
    assert W.should_ask_again(0, None, now)
    assert not W.should_ask_again(1, ago(1), now)
    assert W.should_ask_again(1, ago(25), now)
    assert not W.should_ask_again(2, ago(100), now)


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
