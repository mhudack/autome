#!/usr/bin/env python3
"""Zone 2 minutes per workout (HUD-227): only samples inside a session's
window count, Oura's series wins a window it covers, a session's own
imported samples count otherwise, and no heart rate is None, not 0.

    .venv/bin/python backend/services/test_zone2_per_workout.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import zone2 as Z  # noqa: E402

BAND = {"min_bpm": 106, "max_bpm": 124}
T0 = datetime(2026, 10, 1, 7, 0, tzinfo=timezone.utc)


def _series(start: datetime, minutes: int, bpm: int, step: int = 30):
    return [(start + timedelta(seconds=i * step), bpm) for i in range(minutes * 60 // step + 1)]


class _Rows:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows


class FakeConn:
    """Answers the two queries with rows for user 1 only, so a call for
    anyone else sees nothing."""
    def __init__(self, oura, device):
        self.oura, self.device, self.sql = oura, device, []

    def execute(self, sql, params):
        self.sql.append(sql)
        uid = params[0]
        if "oura_heart_rate" in sql:
            return _Rows([{"timestamp": ts.isoformat(), "bpm": b} for ts, b in self.oura] if uid == 1 else [])
        if "workout_hr_samples" in sql:
            ids = set(params[1:])
            return _Rows([{"workout_id": w, "ts_utc": ts.replace(tzinfo=None), "bpm": b}
                          for w, ts, b in self.device if w in ids] if uid == 1 else [])
        raise AssertionError(sql)


def test_in_window_only():
    # 20 min in zone inside the session, 30 more in zone just after it.
    oura = _series(T0, 20, 115) + _series(T0 + timedelta(minutes=21), 30, 115)
    conn = FakeConn(oura, [])
    out = Z.minutes_per_workout(conn, 1, {"a": [(T0.isoformat(), (T0 + timedelta(minutes=20)).isoformat(), None)]}, BAND)
    assert out == {"a": 20}, out


def test_zone_2_plus_excludes_only_zone_1():
    # 10 min in each of zones 1-5 (HUD-361): everything at or above the
    # zone 2 floor counts, only zone 1 does not.
    t, oura = T0, []
    for bpm in (90, 115, 130, 150, 170):
        oura += _series(t, 10, bpm)
        t += timedelta(minutes=10)
    out = Z.minutes_per_workout(FakeConn(oura, []), 1, {"a": [(T0, t, None)]}, BAND)
    assert out == {"a": 40}, out


def test_no_hr_is_none():
    conn = FakeConn([], [])
    out = Z.minutes_per_workout(conn, 1, {"a": [(T0, T0 + timedelta(minutes=30), 7)], "b": []}, BAND)
    assert out == {"a": None, "b": None}, out


def test_device_samples_when_oura_absent():
    dev = [(7, ts, b) for ts, b in _series(T0, 15, 120)] + [(8, ts, b) for ts, b in _series(T0, 40, 120)]
    conn = FakeConn([], dev)
    out = Z.minutes_per_workout(conn, 1, {"a": [(T0, T0 + timedelta(minutes=60), 7)]}, BAND)
    assert out == {"a": 15}, "only workout 7's own samples"
    assert sum("workout_hr_samples" in s for s in conn.sql) == 1


def test_scoped_to_person():
    conn = FakeConn(_series(T0, 20, 115), [])
    out = Z.minutes_per_workout(conn, 2, {"a": [(T0, T0 + timedelta(minutes=20), None)]}, BAND)
    assert out == {"a": None}, out


def test_gap_capped_at_a_minute():
    conn = FakeConn([(T0, 115), (T0 + timedelta(minutes=10), 115)], [])
    out = Z.minutes_per_workout(conn, 1, {"a": [(T0, T0 + timedelta(minutes=10), None)]}, BAND)
    assert out == {"a": 1}, out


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
