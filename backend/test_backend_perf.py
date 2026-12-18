#!/usr/bin/env python3
"""Regression & behavior tests for HUD-524 backend/HTTP performance fixes.

Pure Python (no live Postgres required); run with:
    python backend/test_backend_perf.py
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("POSTHOG_PROJECT_TOKEN", "phc_test_placeholder_token")
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" ({detail})"))
    if not cond:
        failures.append(name)


# ── 1. Bearer-token last_used_at throttling + immediate revocation ───────────

def test_mcp_token_touch_throttled_and_revocation_immediate():
    from backend.auth.token_manager import TokenManager

    tm = TokenManager()
    tm._mcp_touch_at.clear()
    revoked_flag = {"revoked": False}
    counts = {"select": 0, "update": 0, "commit": 0}
    lock = threading.Lock()

    class FakeCur:
        def __init__(self, row=None):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeConn:
        def execute(self, sql, params=None):
            with lock:
                if sql.lstrip().upper().startswith("SELECT"):
                    counts["select"] += 1
                    return FakeCur({"revoked_at": "2026-12-06T00:00:00Z" if revoked_flag["revoked"] else None})
                if sql.lstrip().upper().startswith("UPDATE"):
                    counts["update"] += 1
                    return FakeCur()
            return FakeCur()

        def commit(self):
            with lock:
                counts["commit"] += 1

    @contextmanager
    def fake_ctx():
        yield FakeConn()

    # Mint a valid MCP JWT without hitting DB
    from jose import jwt
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "a@example.com",
            "email": "a@example.com",
            "name": "A",
            "token_type": "mcp",
            "jti": "jti-burst-1",
            "iat": now,
            "exp": now + timedelta(days=1),
        },
        tm.secret_key,
        algorithm=tm.algorithm,
    )

    with patch("backend.auth.token_manager.get_db_context", fake_ctx):
        barrier = threading.Barrier(20)
        results = []

        def worker():
            barrier.wait()
            results.append(tm.validate_mcp_token(token))

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        check("all 20 parallel validations succeeded", all(r is not None for r in results))
        check("SELECT revoked_at ran live for every request (20)", counts["select"] == 20, str(counts))
        check("UPDATE last_used_at throttled to exactly 1 write", counts["update"] == 1, str(counts))
        check("COMMIT ran only once for the 1 write", counts["commit"] == 1, str(counts))

        # Revocation must take effect immediately on the very next call
        revoked_flag["revoked"] = True
        check("revoked token refused immediately", tm.validate_mcp_token(token) is None)
    tm._mcp_touch_at.clear()


# ── 2. database.py wrapper, bounded stats, DictRowWrapper, liveness/rollback ─

def test_database_wrapper_and_bounded_stats():
    from backend import database as db

    row = db.DictRowWrapper({"a": 10, "b": 20, "c": 30})
    check("DictRowWrapper key access", row["a"] == 10 and row.get("b") == 20)
    check("DictRowWrapper int index access", row[0] == 10 and row[2] == 30 and row[-1] == 30)
    check("DictRowWrapper no duplicate _row attr", not hasattr(row, "_row"))
    try:
        _ = row[3]
        check("DictRowWrapper out-of-range raises IndexError", False)
    except IndexError:
        check("DictRowWrapper out-of-range raises IndexError", True)

    executed: list[tuple[str, object]] = []

    class FakeCur:
        rowcount = 1
        def execute(self, q, p=None):
            executed.append((q, p))
        def fetchone(self):
            return {"x": 1}
        def fetchall(self):
            return [{"x": 1}]
        def close(self):
            pass

    class FakeConn:
        def cursor(self, cursor_factory=None):
            return FakeCur()
        def rollback(self):
            pass
        def commit(self):
            pass
        def close(self):
            pass

    w = db.ConnectionWrapper(FakeConn())
    db.clear_query_stats()
    w.execute("SELECT strftime('%Y-%m', day), datetime('now') FROM t WHERE a = ? AND b LIKE '%foo%'", (1,))
    q0 = executed[-1][0]
    check("strftime rewritten", "to_char(day::date, 'YYYY-MM')" in q0, q0)
    check("datetime('now') rewritten", "NOW()" in q0, q0)
    check("? -> %s and literal % escaped", "a = %s" in q0 and "%%foo%%" in q0, q0)

    w.execute("INSERT OR IGNORE INTO oura_heart_rate (user_id, timestamp, day, bpm) VALUES (?, ?, ?, ?)", (1, "t", "d", 60))
    q1 = executed[-1][0]
    check("INSERT OR IGNORE rewritten", "ON CONFLICT (user_id, timestamp) DO NOTHING" in q1, q1)

    for i in range(db._QUERY_STATS_MAX_PER_MODULE + 200):
        w.execute("SELECT %s", (i,))
    stats = db.get_query_stats()
    total_recorded = sum(len(v) for v in stats.values())
    check("query_stats bounded at max per module",
          total_recorded == db._QUERY_STATS_MAX_PER_MODULE,
          f"got {total_recorded}")
    check("get_query_stats returns plain lists", all(isinstance(v, list) for v in stats.values()))
    db.clear_query_stats()


def test_pool_liveness_throttle_and_idle_rollback_keeps_discard():
    import psycopg2.extensions
    from backend import database as db

    events: list[str] = []

    class FakeCursor:
        def execute(self, sql):
            events.append(f"sql:{sql}")
        def close(self):
            events.append("cur.close")

    class FakeInfo:
        def __init__(self, status):
            self.transaction_status = status

    class FakePGConn:
        closed = 0
        def __init__(self, status):
            self.info = FakeInfo(status)
        def cursor(self):
            return FakeCursor()
        def rollback(self):
            events.append("rollback")
            self.info.transaction_status = psycopg2.extensions.TRANSACTION_STATUS_IDLE

    class FakePool:
        def __init__(self, conn):
            self.conn = conn
        def getconn(self):
            return self.conn
        def putconn(self, c, close=False):
            events.append(f"putconn:close={close}")

    conn = FakePGConn(psycopg2.extensions.TRANSACTION_STATUS_IDLE)
    pool = FakePool(conn)
    discard_calls = []

    with patch.object(db, "_pool_for_current_principal", return_value=(pool, "owner")), \
         patch("backend.services.db_context.discard", side_effect=lambda c: discard_calls.append(c)):
        db._conn_last_used.clear()
        # First checkout (never seen before) -> probes SELECT 1 and closes cursor
        c1 = db.get_raw_connection()
        check("first checkout probes SELECT 1", "sql:SELECT 1" in events and "cur.close" in events, str(events))

        # Return IDLE connection -> skips rollback, STILL calls discard(conn)
        events.clear()
        db.return_raw_connection(c1)
        check("IDLE return skips rollback", "rollback" not in events, str(events))
        check("IDLE return STILL runs DISCARD ALL", len(discard_calls) == 1)

        # Second checkout immediately (<30s) -> skips SELECT 1
        events.clear()
        c2 = db.get_raw_connection()
        check("fresh checkout skips SELECT 1", "sql:SELECT 1" not in events, str(events))

        # Return INTRANS connection -> runs rollback AND discard(conn)
        events.clear()
        c2.info.transaction_status = psycopg2.extensions.TRANSACTION_STATUS_INTRANS
        db.return_raw_connection(c2)
        check("INTRANS return calls rollback", "rollback" in events, str(events))
        check("INTRANS return calls DISCARD ALL", len(discard_calls) == 2)

        # Forced liveness probe -> runs SELECT 1
        events.clear()
        c3 = db.get_raw_connection(force_liveness=True)
        check("force_liveness probes SELECT 1", "sql:SELECT 1" in events, str(events))
        db.return_raw_connection(c3)
        db._conn_last_used.clear()

    # Probe with autocommit support must run SELECT 1 in autocommit=True and restore
    # autocommit=False so no transaction or _hh_thread is opened on the checkout thread.
    ac_events: list[str] = []

    class AutocommitFakeConn:
        closed = 0
        autocommit = False

        def __init__(self):
            self.info = FakeInfo(psycopg2.extensions.TRANSACTION_STATUS_IDLE)

        def cursor(self):
            outer = self

            class _Cur:
                def execute(self, sql):
                    ac_events.append(f"sql:{sql}:ac={outer.autocommit}")
                    if not outer.autocommit:
                        outer.info.transaction_status = psycopg2.extensions.TRANSACTION_STATUS_INTRANS

                def close(self):
                    ac_events.append("cur.close")

            return _Cur()

        def rollback(self):
            ac_events.append("rollback")
            self.info.transaction_status = psycopg2.extensions.TRANSACTION_STATUS_IDLE

    ac_conn = AutocommitFakeConn()
    db._probe_connection(ac_conn)
    check(
        "probe runs SELECT 1 with autocommit=True and leaves conn IDLE",
        ac_events == ["sql:SELECT 1:ac=True", "cur.close"]
        and ac_conn.autocommit is False
        and ac_conn.info.transaction_status == psycopg2.extensions.TRANSACTION_STATUS_IDLE,
        f"events={ac_events} ac={ac_conn.autocommit} status={ac_conn.info.transaction_status}",
    )


# ── 3. Middleware: rolling_session_refresh ordering + pure ASGI guards ───────

def test_rolling_session_refresh_skips_fresh_cookie_and_assets():
    from fastapi.testclient import TestClient
    from backend import main
    from backend.auth.config import auth_config
    from backend.auth.token_manager import token_manager
    from jose import jwt

    fresh_tok = token_manager.create_session_token("fresh@example.com", "Fresh", "")
    revoked_calls = []
    allowed_calls = []

    def spy_revoked(jti):
        revoked_calls.append(jti)
        return False

    def spy_allowed(email):
        allowed_calls.append(email)
        return True

    with patch.object(token_manager, "session_is_revoked", side_effect=spy_revoked), \
         patch.object(auth_config, "is_email_allowed", side_effect=spy_allowed):
        c = TestClient(main.app)
        r = c.get("/health", cookies={auth_config.cookie_name: fresh_tok})
        check("/health succeeds with fresh cookie", r.status_code == 200)
        check("fresh cookie skips session_is_revoked in rolling refresh", len(revoked_calls) == 0, str(revoked_calls))
        check("fresh cookie skips is_email_allowed in rolling refresh", len(allowed_calls) == 0, str(allowed_calls))

        # An older cookie (>halfway) DOES check revocation & allowlist
        old_iat = datetime.now(timezone.utc) - timedelta(days=20)
        old_exp = old_iat + timedelta(days=28)
        old_tok = jwt.encode(
            {
                "sub": "old@example.com",
                "email": "old@example.com",
                "name": "Old",
                "picture": "",
                "token_type": "session",
                "iat": old_iat,
                "exp": old_exp,
                "jti": "old-jti",
            },
            token_manager.secret_key,
            algorithm=token_manager.algorithm,
        )
        # On /assets/*, even an old cookie skips rolling refresh
        c.get("/assets/nonexistent.js", cookies={auth_config.cookie_name: old_tok})
        check("/assets/* skips rolling refresh even for old cookie", len(revoked_calls) == 0, str(revoked_calls))

        # On /health, old cookie runs revocation check (and renews when person resolves)
        from backend.auth.dependencies import User
        with patch("backend.auth.dependencies.resolve_person",
                   return_value=User(email="old@example.com", name="Old", picture="", user_id=7)):
            r2 = c.get("/health", cookies={auth_config.cookie_name: old_tok})
            check("old cookie runs session_is_revoked", revoked_calls == ["old-jti"], str(revoked_calls))
            check("old cookie is renewed via Set-Cookie",
                  auth_config.cookie_name in r2.headers.get("set-cookie", ""),
                  str(r2.headers.get("set-cookie")))


# ── 4. PhenoAge read-only fast path & no duplicate CRP query ─────────────────

def test_phenoage_skips_write_when_unchanged():
    from backend.routers import phenoage as P

    panel = [
        {"name": "Albumin", "value": 42.0, "unit": "g/L", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "Albumin", "value_comparator": None},
        {"name": "Creatinine", "value": 75.0, "unit": "umol/L", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "Creatinine", "value_comparator": None},
        {"name": "Glucose", "value": 5.0, "unit": "mmol/L", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": "fasting", "original_name": "Glucose", "value_comparator": None},
        {"name": "hs-CRP", "value": 1.0, "unit": "mg/L", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "hs-CRP", "value_comparator": None},
        {"name": "hs-CRP", "value": 5.0, "unit": "mg/L", "report_id": 2, "date": date(2002, 1, 1),
         "sample_condition": None, "original_name": "hs-CRP", "value_comparator": "<"},
        {"name": "MCV", "value": 90.0, "unit": "fL", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "MCV", "value_comparator": None},
        {"name": "RDW", "value": 13.0, "unit": "%", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "RDW", "value_comparator": None},
        {"name": "Alkaline Phosphatase", "value": 70.0, "unit": "U/L", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "Alkaline Phosphatase", "value_comparator": None},
        {"name": "WBC", "value": 6.0, "unit": "x10^9/L", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "WBC", "value_comparator": None},
        {"name": "Lymphocyte %", "value": 30.0, "unit": "%", "report_id": 1, "date": date(2002, 8, 1),
         "sample_condition": None, "original_name": "Lymphocyte %", "value_comparator": None},
    ]
    check("_crp_history_from_rows excludes censored '<' values",
          P._crp_history_from_rows(panel) == [1.0],
          str(P._crp_history_from_rows(panel)))

    writes = []
    commits = []
    stored_row = {}

    class FakeConn:
        def execute(self, sql, params=None):
            if "INSERT INTO phenoage_results" in sql:
                writes.append(params)
                stored_row.update({
                    "as_of_date": params[1],
                    "phenoage": params[2],
                    "chronological_age": params[3],
                    "delta": params[4],
                    "mortality_risk_10yr": params[5],
                    "crp_used": params[6],
                    "phenoage_median_crp": params[7],
                    "used_markers": params[8],
                    "max_marker_age_days": params[9],
                    "confidence": params[10],
                    "flags": params[11],
                })
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

        def commit(self):
            commits.append(1)

    conn = FakeConn()
    by_date: dict = {}
    st1 = P._compute_persist(conn, 1, panel, date(1952, 8, 1), [1.0], date(2002, 8, 1),
                             existing_by_date=by_date, force_write=False)
    check("first GET writes when row absent", st1 is not None and len(writes) == 1 and len(commits) == 1)

    by_date_loaded = {"2002-08-01": dict(stored_row)}
    st2 = P._compute_persist(conn, 1, panel, date(1952, 8, 1), [1.0], date(2002, 8, 1),
                             existing_by_date=by_date_loaded, force_write=False)
    check("second GET with identical stored row skips INSERT & commit",
          st2 is not None and len(writes) == 1 and len(commits) == 1,
          f"writes={len(writes)} commits={len(commits)}")
    check("returned phenoage matches", st2["phenoage"] == st1["phenoage"])


# ── 5. Oura /summary & /widget consolidated query counts ─────────────────────

def test_oura_summary_and_widget_query_counts():
    from backend.routers import oura as O

    queries: list[str] = []

    class FakeCur:
        def __init__(self, row=None, rows=None):
            self._row = row
            self._rows = rows or []
        def fetchone(self):
            return self._row
        def fetchall(self):
            return self._rows

    class FakeConn:
        def execute(self, sql, params=None):
            queries.append(sql)
            if "FROM oura_daily_sleep" in sql and "total_days" in sql:
                return FakeCur(row={"total_days": 5, "first_date": "2026-12-01",
                                    "last_date": "2026-12-05", "avg_sleep": 84.2})
            if "CROSS JOIN" in sql:
                return FakeCur(row={
                    "avg_activity": 88.0, "avg_steps": 9500.0, "avg_active_calories": 520.0,
                    "avg_readiness": 81.5, "hr_count": 1200, "avg_stress": 45.0,
                    "avg_recovery": 120.0, "avg_spo2": 97.4, "avg_bdi": 2.1,
                })
            if "WITH recent_days" in sql:
                return FakeCur(rows=[
                    {"day": "2026-12-05", "sleep_score": 85, "readiness_score": 82,
                     "lowest_heart_rate": 48, "average_hrv": 62.4},
                    {"day": "2026-12-04", "sleep_score": 80, "readiness_score": 78,
                     "lowest_heart_rate": 50, "average_hrv": 58.1},
                ])
            return FakeCur()

    @contextmanager
    def fake_ctx():
        yield FakeConn()

    u = SimpleNamespace(user_id=1)
    with patch.object(O, "get_db_context", fake_ctx):
        queries.clear()
        s = O.get_oura_summary(days=None, user=u)
        check("GET /api/oura/summary uses 2 queries (down from 12)", len(queries) == 2, str(len(queries)))
        check("GET /api/oura/summary shape preserved",
              s["total_days"] == 5 and s["avg_steps"] == 9500 and s["avg_spo2"] == 97.4, str(s))

        queries.clear()
        w = O.get_oura_widget(user=u)
        check("GET /api/oura/widget uses 1 query (down from 7)", len(queries) == 1, str(len(queries)))
        check("GET /api/oura/widget shape preserved",
              w["day"] == "2026-12-05" and w["hrv"] == 62 and w["prev"]["day"] == "2026-12-04", str(w))


# ── 6. Apple Health & Location batched execute_values + key dedup ────────────

def test_apple_health_and_location_batched_dedup():
    from backend.routers import apple_health as AH, location as LOC

    batches: list[tuple[str, list]] = []

    class FakeConn:
        def execute_values(self, sql, rows, template=None, page_size=500, fetch=False):
            batches.append((sql, list(rows)))
            if fetch:
                return [{"id": i + 1} for i in range(len(rows))]
            return None

        def execute(self, sql, params=None):
            return SimpleNamespace(rowcount=0, fetchone=lambda: None, fetchall=lambda: [])

        def commit(self):
            pass

    @contextmanager
    def fake_ctx():
        yield FakeConn()

    u = SimpleNamespace(user_id=7)
    samples = [
        AH.Sample(uuid="u1", metric="resting_heart_rate", start=1733000000.0, end=1733000060.0, value=52.0),
        AH.Sample(uuid="u1", metric="resting_heart_rate", start=1733000000.0, end=1733000060.0, value=55.0),
        AH.Sample(uuid="u2", metric="resting_heart_rate", start=1733003600.0, end=1733003660.0, value=50.0),
    ]
    with patch.object(AH, "get_db_context", fake_ctx), patch.object(AH.ah, "note_sync"):
        batches.clear()
        out = AH.upload_samples(AH.SamplesBody(timezone="UTC", samples=samples), user=u)
        check("upload_samples fires 1 execute_values batch", len(batches) == 1, str(len(batches)))
        check("upload_samples dedupes duplicate uuid (last-write-wins)",
              len(batches[0][1]) == 2 and batches[0][1][0][7] == 55.0,
              str(batches[0][1]))
        check("upload_samples stored count preserved", out["stored"] == 3, str(out))

    # Location fixes & visits batching + visit arrival dedup
    bg = SimpleNamespace(add_task=lambda *a, **kw: None)
    fix_batch = LOC.FixBatch(
        fixes=[
            LOC.Fix(ts_utc="2026-12-06T10:00:00Z", lat=51.5, lon=-0.1, accuracy_m=10.0),
            LOC.Fix(ts_utc="2026-12-06T10:05:00Z", lat=51.51, lon=-0.11, accuracy_m=10.0),
        ],
        visits=[
            LOC.VisitIn(arrival_utc="2026-12-06T09:00:00Z", departure_utc=None, lat=51.5, lon=-0.1),
            LOC.VisitIn(arrival_utc="2026-12-06T09:00:00Z", departure_utc="2026-12-06T11:00:00Z", lat=51.52, lon=-0.12),
        ],
    )
    with patch.object(LOC, "get_db_context", fake_ctx), \
         patch.object(LOC.loc, "rollup_day", return_value={"day": "2026-12-06"}):
        batches.clear()
        res = LOC.ingest(fix_batch, bg, user=u)
        check("location ingest uses 2 execute_values batches (fixes + visits)", len(batches) == 2, str(len(batches)))
        visit_rows = batches[1][1]
        check("duplicate visit arrival merged keeping first coords & non-null departure",
              len(visit_rows) == 1 and visit_rows[0][3] == 51.5 and visit_rows[0][2] is not None,
              str(visit_rows))
        check("location stored counts accurate",
              res["stored"]["fixes"] == 2 and res["stored"]["visits"] == 1, str(res))


# ── 7. Analytics single-flight lock & parallel /api/me/features ──────────────

def test_analytics_single_flight_and_parallel_features():
    from backend.services import analytics as A
    from backend.routers import features as F

    os.environ["POSTHOG_ENABLED"] = "1"
    A._ids[99] = "99999999-9999-4999-8999-999999999999"
    A._flag_cache.clear()
    calls = {"n": 0}
    lock = threading.Lock()

    def slow_remote(aid, key, is_op):
        with lock:
            calls["n"] += 1
        time.sleep(0.05)
        return True

    try:
        with patch.object(A, "_remote_flag", side_effect=slow_remote):
            barrier = threading.Barrier(8)
            outs = []

            def worker():
                barrier.wait()
                outs.append(A.feature_enabled(99, "order-genome", is_operator=True))

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            check("8 concurrent flag misses coalesce to 1 PostHog call", calls["n"] == 1, str(calls))
            check("all 8 callers got True", outs == [True] * 8, str(outs))

        # Parallel execution in /api/me/features
        A._flag_cache.clear()
        in_flight = {"cur": 0, "max": 0}

        def concurrent_remote(aid, key, is_op):
            with lock:
                in_flight["cur"] += 1
                in_flight["max"] = max(in_flight["max"], in_flight["cur"])
            time.sleep(0.05)
            with lock:
                in_flight["cur"] -= 1
            return True

        with patch.object(A, "_remote_flag", side_effect=concurrent_remote), \
             patch.object(F.auth_config, "is_operator", return_value=True):
            os.environ.pop("ORDER_GENOME_ENABLED", None)
            u = SimpleNamespace(user_id=99, email="op@example.com")
            res = asyncio.run(F.my_features(user=u))
            check("/api/me/features ran both flags concurrently", in_flight["max"] == 2, str(in_flight))
            check("/api/me/features returned both flags", res == {"mike_only": True, "order_genome": True}, str(res))
    finally:
        A._flag_cache.clear()
        A._ids.pop(99, None)
        os.environ.pop("POSTHOG_ENABLED", None)


# ── 8. Sync-in-async offloading runs off the event loop thread ───────────────

def test_async_routes_offload_blocking_work():
    from backend.routers import auth as RA, imports as IMP

    main_tid = threading.get_ident()
    observed_tids: dict[str, int] = {}

    def spy_tokens(uid):
        observed_tids["list_mcp_tokens"] = threading.get_ident()
        return []

    u = SimpleNamespace(user_id=1, email="a@example.com", name="A", picture="")
    with patch.object(RA.token_manager, "get_user_mcp_tokens", side_effect=spy_tokens):
        asyncio.run(RA.list_mcp_tokens(user=u))
    check("auth.list_mcp_tokens runs off event-loop thread",
          observed_tids.get("list_mcp_tokens") not in (None, main_tid), str(observed_tids))

    # imports.chunked_start runs disk setup off event-loop thread
    with tempfile.TemporaryDirectory() as tmp:
        def spy_upload_dir(_user):
            observed_tids["chunked_start"] = threading.get_ident()
            return __import__("pathlib").Path(tmp)

        with patch.object(IMP, "_user_upload_dir", side_effect=spy_upload_dir), \
             patch.object(IMP, "_session_paths",
                          side_effect=lambda _u, sid: (__import__("pathlib").Path(tmp) / f"{sid}.part",
                                                       __import__("pathlib").Path(tmp) / f"{sid}.meta.json")), \
             patch.object(IMP, "hit_user", return_value=(True, 0)):
            out = asyncio.run(
                IMP.chunked_start(IMP.ChunkedStartRequest(domain="lab", filename="labs.pdf", size=1024), user=u)
            )
            check("imports.chunked_start runs off event-loop thread",
                  observed_tids.get("chunked_start") not in (None, main_tid) and "session_id" in out,
                  str(observed_tids))


# ── 9. PooledConnectionWrapper retry guard (no retry on statement_timeout) ──

def test_pooled_reconnect_ignores_query_canceled_and_lock_timeout():
    import psycopg2
    import backend.database as DB

    class FakeErr(psycopg2.OperationalError):
        def __init__(self, code):
            super().__init__(f"pg error {code}")
            self._pgcode = code

        @property
        def pgcode(self):
            return self._pgcode

    open_conn = SimpleNamespace(closed=0)
    closed_conn = SimpleNamespace(closed=1)
    check("57014 QueryCanceled on open conn is NOT a connection drop",
          not DB._is_connection_drop(open_conn, FakeErr("57014")))
    check("55P03 LockNotAvailable on open conn is NOT a connection drop",
          not DB._is_connection_drop(open_conn, FakeErr("55P03")))
    check("08006 connection failure IS a connection drop",
          DB._is_connection_drop(open_conn, FakeErr("08006")))
    check("57P01 admin shutdown IS a connection drop",
          DB._is_connection_drop(open_conn, FakeErr("57P01")))
    check("None pgcode (EOF/TCP drop) IS a connection drop",
          DB._is_connection_drop(open_conn, FakeErr(None)))
    check("closed conn IS a connection drop",
          DB._is_connection_drop(closed_conn, FakeErr("57014")))

    # Verify execute & execute_values do not reconnect on QueryCanceled (57014)
    class RaisingCursor:
        def __init__(self, exc_to_raise):
            self.exc_to_raise = exc_to_raise
            self.calls = 0

        def execute(self, sql, params=None):
            self.calls += 1
            raise self.exc_to_raise

        def close(self):
            pass

    class DummyConn:
        def __init__(self, cur):
            self.closed = 0
            self._cur = cur

        def cursor(self, cursor_factory=None):
            return self._cur

    cur = RaisingCursor(FakeErr("57014"))
    wrapper = DB.PooledConnectionWrapper(DummyConn(cur))
    reconnects = []
    wrapper._reconnect = lambda: reconnects.append(1)

    try:
        wrapper.execute("SELECT 1")
        check("execute re-raises 57014", False)
    except psycopg2.OperationalError as e:
        check("execute re-raises 57014 without reconnect", e.pgcode == "57014" and len(reconnects) == 0)

    with patch.object(DB.psycopg2.extras, "execute_values", side_effect=FakeErr("57014")):
        try:
            wrapper.execute_values("INSERT INTO t VALUES %s", [(1,)])
            check("execute_values re-raises 57014", False)
        except psycopg2.OperationalError as e:
            check("execute_values re-raises 57014 without reconnect",
                  e.pgcode == "57014" and len(reconnects) == 0)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
    if failures:
        print(f"\n{len(failures)} failed: {failures}")
        sys.exit(1)
    print(f"\n{len(tests)}/{len(tests)} passed")


if __name__ == "__main__":
    _run()
