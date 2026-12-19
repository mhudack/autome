#!/usr/bin/env python3
"""Regression & performance tests for Workout Log / Zone 2 / Peloton matching optimizations.

    .venv/bin/python backend/services/test_workout_log_perf.py
"""
from __future__ import annotations

import inspect
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

from backend.services import fitness_brief as FB  # noqa: E402
from backend.services import peloton_matching as PM  # noqa: E402
from backend.services import zone2 as Z  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _brute_force_match(peloton_rows, healthkit_rows, oura_rows):
    """Exact reference O(N*M) implementation calling match_score on every pair."""
    out = {
        str(p["peloton_workout_id"]): {"healthkit": None, "oura": None}
        for p in peloton_rows
    }

    def _pair(other_list, kind):
        candidates = []
        fallback_by_p = {}
        fallback_by_o = {}
        for p in peloton_rows:
            pid = str(p["peloton_workout_id"])
            for o in other_list:
                oid = str(o["id"])
                sc = PM.match_score(p, o, other_kind=kind)
                if sc is None:
                    continue
                if sc[0] == 2:
                    fallback_by_p.setdefault(pid, []).append((sc, pid, oid, o))
                    fallback_by_o.setdefault(oid, []).append((sc, pid, oid, o))
                else:
                    candidates.append((sc, pid, oid, o))
        for pid, items in fallback_by_p.items():
            if len(items) == 1:
                sc, _pid, oid, o = items[0]
                if len(fallback_by_o.get(oid, ())) == 1:
                    candidates.append((sc, pid, oid, o))
        candidates.sort(key=lambda item: item[0])
        used_p, used_o = set(), set()
        for _sc, pid, oid, o in candidates:
            if pid in used_p or oid in used_o:
                continue
            out[pid][kind] = o
            used_p.add(pid)
            used_o.add(oid)

    _pair(healthkit_rows, "healthkit")
    _pair(oura_rows, "oura")
    return out


def test_peloton_matching_equivalence():
    base = datetime(2025, 1, 1, 7, 0, tzinfo=timezone.utc)
    p_rows = []
    hk_rows = []
    o_rows = []

    # 50 normal rides + overlapping Oura & HealthKit
    for i in range(50):
        st = base + timedelta(days=i * 3, minutes=(i % 7) * 5)
        en = st + timedelta(minutes=30)
        p_rows.append({
            "peloton_workout_id": f"p-{i}",
            "day": st.date().isoformat(),
            "start_time": st.isoformat().replace("+00:00", "Z"),
            "end_time": en.isoformat().replace("+00:00", "Z"),
            "duration_seconds": 1800,
            "activity_type": "cycling",
            "fitness_discipline": "cycling",
        })
        if i % 2 == 0:
            o_rows.append({
                "id": f"o-{i}",
                "day": st.date().isoformat(),
                "start_datetime": (st + timedelta(seconds=45)).isoformat(),
                "end_datetime": (en + timedelta(seconds=30)).isoformat(),
                "duration": 1785,
                "activity": "cycling",
            })
        if i % 5 == 0:
            hk_rows.append({
                "id": 100 + i,
                "date": st.date().isoformat(),
                "start_time": st.isoformat(),
                "end_time": en.isoformat(),
                "duration_seconds": 1800,
                "activity_type": "other",
                "source_bundle_id": "com.onepeloton.callisto",
            })

    # Midnight UTC crossing with local NY date vs UTC date
    p_rows.append({
        "peloton_workout_id": "p-midnight",
        "day": "2026-06-15",
        "start_time": "2026-06-15T23:50:00Z",
        "end_time": "2026-06-16T00:20:00Z",
        "duration_seconds": 1800,
        "activity_type": "cycling",
    })
    o_rows.append({
        "id": "o-midnight",
        "day": "2026-06-16",
        "start_datetime": "2026-06-15T23:52:00+00:00",
        "end_datetime": "2026-06-16T00:21:00+00:00",
        "duration": 1740,
        "activity": "cycling",
    })

    # Timestamp-less unique same-day fallback
    p_rows.append({
        "peloton_workout_id": "p-fallback-uniq",
        "day": "2026-07-01",
        "start_time": None,
        "end_time": None,
        "duration_seconds": 1800,
        "activity_type": "running",
    })
    o_rows.append({
        "id": "o-fallback-uniq",
        "day": "2026-07-01",
        "start_datetime": None,
        "end_datetime": None,
        "duration": 1750,
        "activity": "running",
    })

    # Ambiguous timestamp-less fallback (2 Oura candidates -> must NOT match)
    p_rows.append({
        "peloton_workout_id": "p-fallback-ambig",
        "day": "2026-07-02",
        "start_time": None,
        "end_time": None,
        "duration_seconds": 1800,
        "activity_type": "running",
    })
    o_rows.append({"id": "o-ambig-1", "day": "2026-07-02", "duration": 1800, "activity": "running"})
    o_rows.append({"id": "o-ambig-2", "day": "2026-07-02", "duration": 1810, "activity": "running"})

    # Extra noise Oura rows on unrelated days
    for j in range(40):
        d = date(2024, 1, 1) + timedelta(days=j * 7)
        o_rows.append({
            "id": f"o-noise-{j}",
            "day": d.isoformat(),
            "start_datetime": f"{d.isoformat()}T12:00:00+00:00",
            "end_datetime": f"{d.isoformat()}T12:45:00+00:00",
            "duration": 2700,
            "activity": "strength_training",
        })

    fast = PM.match_peloton_workouts(p_rows, hk_rows, o_rows)
    ref = _brute_force_match(p_rows, hk_rows, o_rows)
    check("bucketed match_peloton_workouts equals brute-force on every row", fast == ref)
    check("midnight-crossing Peloton ride matched Oura",
          fast["p-midnight"]["oura"] is not None and fast["p-midnight"]["oura"]["id"] == "o-midnight")
    check("unique timestamp-less fallback matched",
          fast["p-fallback-uniq"]["oura"] is not None and fast["p-fallback-uniq"]["oura"]["id"] == "o-fallback-uniq")
    check("ambiguous timestamp-less fallback did not match", fast["p-fallback-ambig"]["oura"] is None)

    # match_score public API must not require peloton_workout_id
    sc_no_id = PM.match_score(
        {"start_time": "2026-06-15T08:00:00Z", "end_time": "2026-06-15T08:30:00Z", "duration_seconds": 1800, "activity_type": "cycling"},
        {"start_datetime": "2026-06-15T08:00:30+00:00", "end_datetime": "2026-06-15T08:30:00+00:00", "duration": 1770, "activity": "cycling"},
        other_kind="oura",
    )
    check("match_score works without peloton_workout_id or id keys", sc_no_id is not None and sc_no_id[0] == 1, sc_no_id)


def test_peloton_matching_scale_speed():
    base = datetime(2023, 1, 1, 7, 0, tzinfo=timezone.utc)
    p_rows = [
        {
            "peloton_workout_id": f"p-{i}",
            "day": (base + timedelta(days=i)).date().isoformat(),
            "start_time": (base + timedelta(days=i)).isoformat().replace("+00:00", "Z"),
            "end_time": (base + timedelta(days=i, minutes=30)).isoformat().replace("+00:00", "Z"),
            "duration_seconds": 1800,
            "activity_type": "cycling",
        }
        for i in range(600)
    ]
    o_rows = [
        {
            "id": f"o-{i}",
            "day": (base + timedelta(days=i)).date().isoformat(),
            "start_datetime": (base + timedelta(days=i, seconds=30)).isoformat(),
            "end_datetime": (base + timedelta(days=i, minutes=30, seconds=10)).isoformat(),
            "duration": 1780,
            "activity": "cycling",
        }
        for i in range(900)
    ]
    t0 = time.perf_counter()
    res = PM.match_peloton_workouts(p_rows, [], o_rows)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    matched = sum(1 for v in res.values() if v["oura"] is not None)
    check("600x900 Peloton matching completes in <250ms and matches all 600",
          elapsed_ms < 250.0 and matched == 600, f"{elapsed_ms:.1f}ms matched={matched}")


def test_zone2_per_workout_targeted_days_and_lazy_peloton():
    seen = []

    class _Rows:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class _Conn:
        def execute(self, sql, params):
            seen.append((sql, params))
            if "oura_heart_rate" in sql:
                # Only workout 'a' (2024-01-10) has Oura HR samples.
                t0 = datetime(2024, 1, 10, 8, 0, tzinfo=timezone.utc)
                return _Rows([
                    {"timestamp": (t0 + timedelta(seconds=i * 30)).isoformat(), "bpm": 118}
                    for i in range(21)  # 10 min
                ])
            if "workout_hr_samples" in sql:
                return _Rows([])
            raise AssertionError(sql)

    lazy_calls = []

    def _loader(missing_keys):
        lazy_calls.append(list(missing_keys))
        t1 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
        return {
            "b": [(t1 + timedelta(seconds=i * 30), 122) for i in range(31)]  # 15 min
        }

    windows = {
        "a": [(datetime(2024, 1, 10, 8, 0, tzinfo=timezone.utc), datetime(2024, 1, 10, 8, 10, tzinfo=timezone.utc), 101)],
        "b": [(datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc), datetime(2026, 12, 10, 9, 15, tzinfo=timezone.utc), None)],
    }
    out = Z.minutes_per_workout(_Conn(), 7, windows, {"min_bpm": 106}, peloton_hr_loader=_loader)
    check("minutes_per_workout returns Oura=10 and lazy Peloton=15", out == {"a": 10, "b": 15}, out)
    oura_sql, oura_params = seen[0]
    check("sparse multi-year page uses day IN (...) instead of BETWEEN",
          "day IN (" in oura_sql and "BETWEEN" not in oura_sql, oura_sql)
    check("day IN (...) fetches exact ±1d days (6 days, not 1095)",
          oura_params == (7, "2024-01-09", "2024-01-10", "2024-01-11", "2026-12-09", "2026-12-10", "2026-12-11"),
          oura_params)
    check("workout_hr_samples skipped because wid=101 was already covered by Oura",
          not any("workout_hr_samples" in s for s, _ in seen), [s for s, _ in seen])
    check("peloton_hr_loader only invoked for uncovered key ['b']", lazy_calls == [["b"]], lazy_calls)


def test_zone2_per_workout_postgres_unnest_aggregation():
    seen = []

    class _Rows:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class _FakePgRaw:
        __module__ = "psycopg2.extensions"

    class _FakePgConn:
        def __init__(self):
            self._conn = _FakePgRaw()

        def execute(self, sql, params):
            seen.append((sql, params))
            if "FROM UNNEST" in sql and "oura_heart_rate" in sql:
                # iv_id 0 & 1 belong to multi-interval walk key 'walk' (360s + 240s = 10 min)
                # iv_id 2 belongs to 'single_sample' (0.0s -> 0 min, NOT None!)
                # iv_id 3 belongs to 'peloton_only' (absent -> falls through to lazy loader)
                return _Rows([
                    {"iv_id": 0, "seconds": 360.0},
                    {"iv_id": 1, "seconds": 240.0},
                    {"iv_id": 2, "seconds": 0.0},
                ])
            if "workout_hr_samples" in sql:
                return _Rows([])
            raise AssertionError(sql)

    t0 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    lazy_calls = []

    def _loader(missing):
        lazy_calls.append(list(missing))
        return {"peloton_only": [(t0 + timedelta(seconds=i * 30), 120) for i in range(25)]}

    windows = {
        "walk": [
            (t0, t0 + timedelta(minutes=10), None),
            (t0 + timedelta(hours=3), t0 + timedelta(hours=3, minutes=10), None),
        ],
        "single_sample": [(t0 + timedelta(hours=1), t0 + timedelta(hours=1, minutes=5), 55)],
        "peloton_only": [(t0, t0 + timedelta(minutes=12), None)],
        "empty": [],
    }
    out = Z.minutes_per_workout(_FakePgConn(), 7, windows, {"min_bpm": 106}, peloton_hr_loader=_loader)
    check("pg UNNEST aggregates multi-interval walks=10, single-sample=0, peloton=12, empty=None",
          out == {"walk": 10, "single_sample": 0, "peloton_only": 12, "empty": None}, out)
    sql0, params0 = seen[0]
    check("pg UNNEST scopes oura_heart_rate by user_id, source='workout', and ±14h timestamp bounds",
          "o.user_id = %s" in sql0 and "o.source = 'workout'" in sql0
          and "o.timestamp >= r.s_iso" in sql0 and "o.timestamp <= r.e_iso" in sql0
          and params0[5] == 7 and params0[6] == 106, params0[5:])
    check("pg UNNEST skips workout_hr_samples when only wid=55 was already Oura-resolved",
          not any("workout_hr_samples" in s for s, _ in seen))
    check("pg UNNEST calls lazy loader only for non-empty unresolved key ['peloton_only']",
          lazy_calls == [["peloton_only"]], lazy_calls)
    s_iso, e_iso = Z._utc_iso_bounds(t0, t0 + timedelta(minutes=10))
    check("_utc_iso_bounds uses pure ISO digit margin (±15h) without collation-sensitive '~'",
          "~" not in e_iso and s_iso == "2026-12-09T17:00:00" and e_iso == "2026-12-10T23:10:00",
          (s_iso, e_iso))


def test_zone2_per_workout_bisect_scale_speed():
    t0 = datetime(2026, 1, 1, 7, 0, tzinfo=timezone.utc)
    # 50,000 Oura HR samples (~100 workouts * 500 samples each)
    oura_rows = []
    windows = {}
    for w in range(100):
        st = t0 + timedelta(days=w)
        en = st + timedelta(minutes=30)
        windows[f"w-{w}"] = [(st, en, None)]
        for s in range(0, 1800, 5):
            oura_rows.append({"timestamp": (st + timedelta(seconds=s)).isoformat(), "bpm": 115})

    class _Rows:
        def fetchall(self):
            return oura_rows

    class _Conn:
        def execute(self, sql, params):
            return _Rows()

    start_ts = time.perf_counter()
    out = Z.minutes_per_workout(_Conn(), 1, windows, {"min_bpm": 106})
    elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
    check("100 workouts x 36,000 HR samples finishes in <500ms with exact values",
          elapsed_ms < 500.0 and len(out) == 100 and all(v == 30 for v in out.values()),
          f"{elapsed_ms:.1f}ms sample={list(out.values())[:3]}")


def test_zone2_minutes_by_day_uses_sql_unnest_coverage():
    seen = []
    graph = json.dumps({"seconds": [0, 60, 120, 180, 240, 300], "heart_rate": [120, 125, 130, 135, 132, 128]})

    class _Cur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _Conn:
        def execute(self, sql, params=None):
            seen.append((sql, params))
            if "WITH oura AS" in sql:
                return _Cur([{"day": "2026-12-10", "seconds": 240}])
            if "FROM peloton_workouts" in sql:
                return _Cur([
                    {
                        "peloton_workout_id": "pel-covered",
                        "day": "2026-12-10",
                        "start_time": "2026-12-10T08:00:00Z",
                        "end_time": "2026-12-10T08:05:00Z",
                        "duration_seconds": 300,
                        "performance_graph_json": graph,
                    },
                    {
                        "peloton_workout_id": "pel-uncovered",
                        "day": "2026-12-11",
                        "start_time": "2026-12-11T08:00:00Z",
                        "end_time": "2026-12-11T08:05:00Z",
                        "duration_seconds": 300,
                        "performance_graph_json": graph,
                    },
                ])
            if "FROM UNNEST" in sql:
                # Report idx=0 (pel-covered) as covered, idx=1 as uncovered
                return _Cur([{"idx": 0}])
            return _Cur([])

    out = Z.minutes_by_day(_Conn(), 1, date(2026, 12, 10), date(2026, 12, 11), "UTC", {"min_bpm": 106})
    check("minutes_by_day adds uncovered Peloton ride (5 min) without double-counting covered day (4 min)",
          out == {"2026-12-10": 4, "2026-12-11": 5}, out)
    sqls = [s for s, _ in seen]
    check("minutes_by_day checks coverage in SQL via UNNEST + EXISTS",
          any("FROM UNNEST" in s and "EXISTS (" in s for s in sqls))
    check("minutes_by_day never downloads full oura_heart_rate timestamps into Python",
          not any("SELECT timestamp FROM oura_heart_rate" in s for s in sqls))


def test_workouts_router_lazy_peloton_graph():
    from backend.routers import workouts as W

    list_code = "\n".join(
        line for line in inspect.getsource(W.get_workouts).splitlines()
        if not line.lstrip().startswith("#")
    )
    attach_src = inspect.getsource(W._attach_zone2)
    check("get_workouts bulk Peloton query omits performance_graph_json",
          "performance_graph_json" not in list_code)
    check("_attach_zone2 passes lazy peloton_hr_loader",
          "peloton_hr_loader=" in attach_src and "performance_graph_json" in attach_src)


def test_fitness_brief_vigorous_bounds_scans():
    seen = []

    class _Cur:
        def fetchall(self):
            return []

    class _Conn:
        def execute(self, sql, params):
            seen.append((sql, params))
            return _Cur()

    FB._vigorous_by_day(_Conn(), 7, date(2026, 10, 10), date(2026, 10, 17), "UTC", 150, 165)
    sql, params = seen[0]
    check("_vigorous_by_day bounds manual_workouts by start_time", "w.start_time >=" in sql and "w.start_time <" in sql)
    check("_vigorous_by_day bounds workout_hr_samples by ts_utc", "s.ts_utc >=" in sql and "s.ts_utc <" in sql)
    check("_vigorous_by_day uses NOT EXISTS instead of NOT IN", "NOT EXISTS" in sql and "NOT IN" not in sql)
    check("_vigorous_by_day pads ±1d around start/end", params[1] == "2026-10-09" and params[2] == "2026-10-18", params[:4])


def test_m273_structure():
    from backend.migrations import m273_oura_hr_covering_index as m273

    check("m273 version is 273", m273.MIGRATION_VERSION == 273)
    names = {name for name, _, _ in m273.INDEXES}
    check("m273 ensures covering index and (user_id, day) index",
          "idx_oura_hr_user_source_day_cov" in names and "idx_oura_heart_rate_user_day" in names, names)
    cov = dict((n, pg) for n, pg, _ in m273.INDEXES)["idx_oura_hr_user_source_day_cov"]
    check("covering index includes (timestamp, bpm)", "INCLUDE (timestamp, bpm)" in cov, cov)

    stmts = []

    class _FakeConn:
        def __init__(self):
            self.committed = False

        def execute(self, sql, params=None):
            stmts.append(sql)

        def commit(self):
            self.committed = True

    c = _FakeConn()
    m273.migrate(c)
    check("m273 non-pg path executes 2 CREATE INDEX statements and commits",
          len(stmts) == 2 and all("CREATE INDEX IF NOT EXISTS" in s for s in stmts) and c.committed)
    check("m273 SQL has zero percent chars", all("%" not in s for s in stmts))

    # Exercise Postgres self-healing path (invalid prior index -> DROP CONCURRENTLY -> CREATE CONCURRENTLY,
    # statement_timeout cleared & reset, autocommit restored).
    pg_stmts = []

    class _FakePgCursor:
        def __init__(self):
            self._last = None
            self.closed = False

        def execute(self, sql, params=None):
            pg_stmts.append((sql.strip(), params))
            self._last = (sql, params)

        def fetchone(self):
            sql, params = self._last
            if "to_regclass" in sql:
                return ("oura_heart_rate",)
            if "pg_index" in sql:
                # Simulate first index invalid, second absent
                return (False,) if params == ("idx_oura_hr_user_source_day_cov",) else None
            return None

        def close(self):
            self.closed = True

    class _FakePgRaw:
        __module__ = "psycopg2.extensions"

        def __init__(self):
            self.autocommit = False
            self.cur = _FakePgCursor()

        def cursor(self):
            return self.cur

    class _FakePgWrapper:
        def __init__(self):
            self._conn = _FakePgRaw()
            self.committed = False

        def commit(self):
            self.committed = True

    pg_w = _FakePgWrapper()
    m273.migrate(pg_w)
    pg_sqls = [s for s, _ in pg_stmts]
    check("m273 pg path commits before toggling autocommit and restores autocommit=False",
          pg_w.committed and pg_w._conn.autocommit is False and pg_w._conn.cur.closed)
    check("m273 pg path clears and resets statement_timeout",
          "SET statement_timeout = 0" in pg_sqls and "RESET statement_timeout" in pg_sqls)
    check("m273 pg path drops invalid prior index concurrently before recreating",
          any('DROP INDEX CONCURRENTLY IF EXISTS public."idx_oura_hr_user_source_day_cov"' in s for s in pg_sqls)
          and any('CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_oura_hr_user_source_day_cov"' in s for s in pg_sqls)
          and any('CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_oura_heart_rate_user_day"' in s for s in pg_sqls))


def _run() -> int:
    for name, fn in sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)):
        print(f"=== {name} ===")
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
            print(f"  FAIL {name}: {type(exc).__name__}: {exc}")
    if failures:
        print(f"\nFAILED ({len(failures)}): {failures}")
        return 1
    print("\nALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
