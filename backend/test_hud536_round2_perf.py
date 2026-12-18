#!/usr/bin/env python3
"""Regression & benchmark tests for HUD-536 Round 2 backend/DB/infra/MCP perf.

Pure Python (no live Postgres required); run with:
    .venv/bin/python backend/test_hud536_round2_perf.py
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import inspect
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "hud536-test-secret")

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" ({detail})"))
    if not cond:
        failures.append(name)


# ── 1. correlations.py: savepoints, sargable casts, single-scan, single-flight ─

def test_correlations_sargable_and_no_savepoints_on_sqlite():
    src = (ROOT / "backend" / "services" / "correlations.py").read_text()
    for bad in ("day::date >=", "date::date >=", "start_time::date >=", "recorded_at::date >="):
        check(f"correlations.py has no non-sargable `{bad}`", bad not in src)

    from backend.services import correlations as C
    from backend.services.test_correlations import PgStyleSQLiteConn, _make_schema

    conn = PgStyleSQLiteConn()
    _make_schema(conn)
    sql_log: list[str] = []
    orig_exec = conn.execute

    def spy_exec(sql, params=()):
        sql_log.append(sql)
        return orig_exec(sql, params)

    conn.execute = spy_exec

    # Seed 4 blood draws + daily data so `_compute_labs_longitudinal` pre-draw path runs
    today = date.today()
    for idx in range(4):
        d = (today - timedelta(days=30 * (idx + 1))).isoformat()
        conn.execute("INSERT INTO phenoage_results (user_id, as_of_date, phenoage, delta) VALUES (1, ?, 32.0, -2.0)", [d])
    for i in range(60):
        d = (today - timedelta(days=i)).isoformat()
        conn.execute("INSERT INTO withings_measurements (user_id, date, weight, fat_mass) VALUES (1, ?, 80.0, 14.0)", [d])
        conn.execute("INSERT INTO food_log (user_id, log_date, calories, alcohol_drinks, servings) VALUES (1, ?, 2000, 1, 1)", [d])
        conn.execute("INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, average_hrv) VALUES (?, 1, ?, 'long_sleep', 28000, 55)", [f"s{i}", d])
        conn.execute("INSERT INTO oura_daily_activity (user_id, day, steps, total_calories) VALUES (1, ?, 9000, 2600)", [d])
        conn.execute("INSERT INTO manual_workouts (user_id, start_time, timezone, activity_type, status) VALUES (1, ?, 'UTC', 'strength_training', 'completed')", [f"{d} 10:00:00"])
    conn.commit()
    sql_log.clear()
    C.invalidate_cache(1)

    C.compute_correlations(conn, 1, window_days=180, refresh=True)

    sp_count = sum(1 for s in sql_log if "SAVEPOINT" in s.upper())
    check("zero SAVEPOINT round-trips on SQLite", sp_count == 0, f"got {sp_count}")

    for tbl in ("withings_measurements", "food_log", "oura_sleep_sessions", "oura_daily_activity", "manual_workouts"):
        hits = sum(1 for s in sql_log if f"FROM {tbl}" in s)
        check(f"{tbl} scanned at most once (no duplicate longitudinal scan)", hits <= 1, f"hits={hits}")


def test_correlations_pg_schema_probe_skips_savepoints():
    from backend.services import correlations as C
    import psycopg2.extensions

    class FakePG(psycopg2.extensions.connection):
        """Non-instantiable marker; use a lightweight subclass trick via __mro__."""

    # Simulate a psycopg2-module class cleanly
    FakePGType = type("FakePGConn", (), {"__module__": "psycopg2.extensions"})
    pg_inst = FakePGType()
    pg_inst.dsn = "host=db.local port=5432 dbname=hud536_test"
    pg_inst.autocommit = False

    executed: list[str] = []

    class FakeWrapper:
        def __init__(self, inner):
            self._conn = inner

        def execute(self, sql, params=()):
            executed.append(sql)
            if "information_schema.columns" in sql:
                rows = [{"table_name": t, "column_name": c} for t, c in C._PG_REQUIRED_COLUMNS]
                return type("Cur", (), {"fetchall": lambda _s: rows})()
            return type("Cur", (), {"fetchall": lambda _s: [{"v": 1}]})()

    C._PG_SCHEMA_CACHE.clear()
    w = FakeWrapper(pg_inst)
    rows1, ok1 = C._safe_query_status(w, "SELECT 1", [], "q1")
    check("first Postgres call probes schema once", ok1 and any("information_schema.columns" in s for s in executed))
    executed.clear()

    for i in range(10):
        rows_i, ok_i = C._safe_query_status(w, f"SELECT {i}", [], f"q{i}")
        assert ok_i and rows_i == [{"v": 1}]
    sp_after = [s for s in executed if "SAVEPOINT" in s.upper()]
    check("subsequent 10 Postgres calls issue 0 SAVEPOINTs (saved 20 RTTs)", len(sp_after) == 0, str(sp_after))
    C._PG_SCHEMA_CACHE.clear()


def test_correlations_single_flight():
    from backend.services import correlations as C
    from backend.services.test_correlations import PgStyleSQLiteConn, _make_schema

    C.invalidate_cache(99)
    calls = {"n": 0}
    orig_loader = C._load_daily_streams

    def slow_loader(*args, **kwargs):
        calls["n"] += 1
        time.sleep(0.15)
        return orig_loader(*args, **kwargs)

    results: list[dict] = []
    barrier = threading.Barrier(4)

    def worker():
        c = PgStyleSQLiteConn()
        _make_schema(c)
        barrier.wait()
        try:
            res = C.compute_correlations(c, 99, window_days=180, refresh=False, apoe_hidden_override=True)
            results.append(res)
        finally:
            c.close()

    with patch.object(C, "_load_daily_streams", side_effect=slow_loader):
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    check("4 concurrent cold callers run _load_daily_streams exactly once", calls["n"] == 1, f"calls={calls['n']}")
    check("all 4 callers received valid correlation payloads", len(results) == 4 and all("findings" in r for r in results))
    C.invalidate_cache(99)


# ── 2. Private HTTP caching & ETag / 304 ──────────────────────────────────────

def test_http_cache_helper_and_apoe_etag_isolation():
    from starlette.requests import Request
    from backend.utils.http_cache import PRIVATE_IMMUTABLE_HEADERS, private_etag_response

    cc_imm = PRIVATE_IMMUTABLE_HEADERS["Cache-Control"]
    check("immutable media header is strictly private (never public)",
          cc_imm.startswith("private,") and "public" not in cc_imm and "immutable" in cc_imm, cc_imm)

    def _req(if_none_match: str | None = None) -> Request:
        headers = []
        if if_none_match:
            headers.append((b"if-none-match", if_none_match.encode("latin-1")))
        return Request({"type": "http", "method": "GET", "path": "/api/test", "headers": headers})

    # Direct Python call (request=None) returns raw payload
    raw = {"hello": "world", "cached": False}
    check("request=None returns raw payload unchanged", private_etag_response(None, raw) is raw)

    r1 = private_etag_response(_req(), {"v": 1, "cached": False}, scope=("corr", 7, True), ignore_keys=("cached",))
    check("first HTTP response is 200 with private, no-cache and weak ETag",
          r1.status_code == 200
          and r1.headers["cache-control"] == "private, no-cache"
          and "public" not in r1.headers["cache-control"]
          and r1.headers["etag"].startswith('W/"'),
          dict(r1.headers))

    # Matching If-None-Match returns 304 even when ignored key (`cached`) flips
    r2 = private_etag_response(
        _req(r1.headers["etag"]),
        {"v": 1, "cached": True},
        scope=("corr", 7, True),
        ignore_keys=("cached",),
    )
    check("matching If-None-Match returns 304 with empty body",
          r2.status_code == 304 and r2.body == b"" and r2.headers["cache-control"] == "private, no-cache",
          f"status={r2.status_code}")

    # Flipping APOE state MUST produce a different ETag (no 304!)
    r3 = private_etag_response(
        _req(r1.headers["etag"]),
        {"v": 1, "cached": True},
        scope=("corr", 7, False),
        ignore_keys=("cached",),
    )
    check("APOE toggle invalidates ETag (returns 200 with new ETag)",
          r3.status_code == 200 and r3.headers["etag"] != r1.headers["etag"],
          f"status={r3.status_code}")

    # Different user_id MUST produce a different ETag
    r4 = private_etag_response(
        _req(r1.headers["etag"]),
        {"v": 1, "cached": True},
        scope=("corr", 8, True),
        ignore_keys=("cached",),
    )
    check("different user_id invalidates ETag", r4.status_code == 200 and r4.headers["etag"] != r1.headers["etag"])


def test_private_media_and_etag_routes_wired():
    from backend.main import app
    from fastapi.testclient import TestClient
    from backend.auth.dependencies import require_auth, User
    import backend.main as main_mod
    import backend.database as db_mod
    import tempfile

    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
        "890000000d4944415478da63fccfc0500f000485018084a98c21000000004945"
        "4e44ae426082"
    )
    fname = "d" * 64 + ".png"
    with tempfile.TemporaryDirectory() as tmp:
        img_dir = Path(tmp)
        (img_dir / fname).write_bytes(png)

        class _GrantConn:
            def execute(self, sql, params=()):
                return type("R", (), {"fetchone": lambda _s: (1,) if params[1] == 42 else None})()

        @contextmanager
        def _fake_ctx():
            yield _GrantConn()

        saved_override = app.dependency_overrides.get(require_auth)
        saved_dir = main_mod.WIKI_IMAGES_DIR
        saved_ctx = db_mod.get_db_context
        try:
            app.dependency_overrides[require_auth] = lambda: User(email="u@ex.com", name="U", picture="", user_id=42)
            main_mod.WIKI_IMAGES_DIR = img_dir
            db_mod.get_db_context = _fake_ctx
            client = TestClient(app)
            r = client.get(f"/wiki-images/{fname}")
            check("/wiki-images/{hash} returns 200 with private immutable Cache-Control",
                  r.status_code == 200
                  and r.headers.get("cache-control") == "private, max-age=31536000, immutable"
                  and "public" not in r.headers.get("cache-control", ""),
                  f"{r.status_code} {r.headers.get('cache-control')}")

            # Non-owner still gets 404
            app.dependency_overrides[require_auth] = lambda: User(email="other@ex.com", name="O", picture="", user_id=99)
            r_other = client.get(f"/wiki-images/{fname}")
            check("/wiki-images/{hash} still 404s for non-owner", r_other.status_code == 404)
        finally:
            if saved_override is None:
                app.dependency_overrides.pop(require_auth, None)
            else:
                app.dependency_overrides[require_auth] = saved_override
            main_mod.WIKI_IMAGES_DIR = saved_dir
            db_mod.get_db_context = saved_ctx

    # Verify all 5 JSON routes wire private_etag_response and food/progress photos wire PRIVATE_IMMUTABLE_HEADERS
    for rel, needle in (
        ("backend/routers/genome.py", '"genome_density"'),
        ("backend/routers/genome.py", '"genome_highlights"'),
        ("backend/routers/insights.py", '"dna_insights"'),
        ("backend/routers/blood_tests.py", '"blood_trends"'),
        ("backend/routers/correlations.py", '"correlations"'),
        ("backend/routers/food.py", "PRIVATE_IMMUTABLE_HEADERS"),
        ("backend/routers/progress_photos.py", "PRIVATE_IMMUTABLE_HEADERS"),
    ):
        txt = (ROOT / rel).read_text()
        check(f"{rel} wires {needle}", needle in txt)


# ── 3. Workouts, Food summary, MCP, sql_reader, m262 ──────────────────────────

def test_workout_home_and_prune_and_food_summary():
    wh_src = (ROOT / "backend" / "services" / "workout_home.py").read_text()
    check("workout_home.py adds sargable mw.start_time range bound",
          "mw.start_time >= %s::timestamp AND mw.start_time < %s::timestamp" in wh_src)

    # workout_prune._has_plan_columns caches True per Postgres DB key
    from backend.services import workout_prune as WP
    WP._PLAN_COL_SEEN.clear()
    FakePGType = type("FakePGConn", (), {"__module__": "psycopg2.extensions"})
    pg_inner = FakePGType()
    pg_inner.dsn = "host=db.local port=5432 dbname=prune_test"
    hits = {"n": 0}

    class FakeWrap:
        _conn = pg_inner

        def execute(self, sql, params=()):
            hits["n"] += 1
            return type("C", (), {"fetchone": lambda _s: (1,)})()

    check("first _has_plan_columns queries catalog", WP._has_plan_columns(FakeWrap()) is True and hits["n"] == 1)
    check("second _has_plan_columns hits process cache (0 queries)", WP._has_plan_columns(FakeWrap()) is True and hits["n"] == 1)
    WP._PLAN_COL_SEEN.clear()

    # food_reports.get_daily_summary scans food_log only ONCE
    from backend.routers import food as food_mod
    from backend.routers import food_reports as FR
    from backend.auth.dependencies import User

    food_log_queries = {"n": 0}

    class FakeFoodConn:
        def execute(self, sql, params=()):
            if "FROM food_log" in sql:
                food_log_queries["n"] += 1
                rows = [
                    {
                        "meal": "breakfast", "granularity": "entry",
                        "total_calories": 500, "total_protein": 30, "total_carbs": 40, "total_fat": 20,
                        "total_fiber": 5, "total_sugar": 8, "total_sodium": 300,
                        "total_caffeine": 120, "total_alcohol_drinks": 0,
                        "n_rows": 2, "caffeine_rows": 1, "alcohol_rows": 2, "sources": ["fulldna"],
                    },
                    {
                        "meal": None, "granularity": "day",
                        "total_calories": 300, "total_protein": 20, "total_carbs": 30, "total_fat": 10,
                        "total_fiber": 3, "total_sugar": 4, "total_sodium": 100,
                        "total_caffeine": 0, "total_alcohol_drinks": 1.5,
                        "n_rows": 1, "caffeine_rows": 0, "alcohol_rows": 1, "sources": ["cronometer"],
                    },
                ]
                return type("C", (), {"fetchall": lambda _s: rows})()
            if "FROM food_goals" in sql:
                return type("C", (), {"fetchone": lambda _s: {"calorie_goal": 2200, "activity_adjustment": False, "goal_mode": "fixed", "calorie_deficit": 0}})()
            return type("C", (), {"fetchall": lambda _s: [], "fetchone": lambda _s: None})()

    @contextmanager
    def fake_food_ctx():
        yield FakeFoodConn()

    with patch.object(food_mod, "get_db_context", fake_food_ctx), \
         patch.object(FR, "_import_recorded", return_value={"2026-12-06": {"caffeine": False, "alcohol": False}}), \
         patch.object(FR.NI, "imported_by_day", return_value={}), \
         patch.object(FR, "_day_goal", return_value={"adjusted_calorie_goal": 2200, "active_calories": 0, "total_calories": 2200}):
        summary = FR.get_daily_summary(log_date="2026-12-06", user=User(email="a@b.c", name="A", picture="", user_id=5))

    check("food /summary executes exactly 1 food_log query", food_log_queries["n"] == 1, f"n={food_log_queries['n']}")
    check("food /summary sums entry + day granularity totals", summary.total_calories == 800 and summary.total_protein == 50)
    check("food /summary excludes day-granularity rows from meals breakdown",
          list(summary.meals.keys()) == ["breakfast"] and summary.meals["breakfast"]["calories"] == 500,
          str(summary.meals))


def test_mcp_tools_list_single_query_and_sql_worker_isolation():
    from backend.routers import mcp as M
    import dna_server as D

    # 1. tools/list reads glp1/gratitude/habits in 1 DB query
    pref_queries = {"n": 0}

    class FakePrefConn:
        def execute(self, sql, params=()):
            pref_queries["n"] += 1
            rows = [
                {"key": "glp1.enabled", "value": True},
                {"key": "gratitude.enabled", "value": False},
                {"key": "habits.enabled", "value": False},
            ]
            return type("C", (), {"fetchall": lambda _s: rows})()

    @contextmanager
    def fake_pref_ctx():
        yield FakePrefConn()

    async def run_list():
        with patch("backend.database.get_db_context", fake_pref_ctx), \
             patch.object(M, "_mike_only_on", return_value=False):
            return await M.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "u@ex.com", 7)

    resp = asyncio.run(run_list())
    names = {t["name"] for t in resp["result"]["tools"]}
    check("tools/list runs 1 single DB query for glp1/gratitude/habits", pref_queries["n"] == 1, f"n={pref_queries['n']}")
    check("tools/list honors glp1=True, gratitude=False, habits_off=True",
          any(t in names for t in M.GLP1_TOOLS)
          and not any(t in names for t in M.GRATITUDE_TOOLS)
          and not any(t in names for t in M.HABITS_TOOLS))

    # 2. run_sql_query runs on _SQL_WORKER in parallel with _TOOL_WORKER, preserving caller context
    sql_seen = {}
    tool_seen = {}
    sql_started = threading.Event()
    tool_done = threading.Event()

    def slow_sql(sql=""):
        sql_seen["thread"] = threading.current_thread().name
        sql_seen["who"] = (D.current_user_email(), D.current_user_id())
        sql_started.set()
        tool_done.wait(timeout=2.0)
        return json.dumps({"ok": True})

    def fast_tool():
        sql_started.wait(timeout=2.0)
        tool_seen["thread"] = threading.current_thread().name
        tool_seen["who"] = (D.current_user_email(), D.current_user_id())
        tool_done.set()
        return {"ok": True}

    from backend.services import activation
    saved_sql = M.TOOLS.get("run_sql_query")
    saved_brief = M.TOOLS.get("get_health_briefing")
    saved_rec = activation.record_call
    try:
        M.TOOLS["run_sql_query"] = slow_sql
        M.TOOLS["get_health_briefing"] = fast_tool
        activation.record_call = lambda *a, **k: None

        async def run_both():
            t0 = time.monotonic()
            r_sql, r_brief = await asyncio.gather(
                M.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "run_sql_query", "arguments": {"sql": "SELECT 1"}}},
                                 "sql@ex.com", 11),
                M.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "get_health_briefing", "arguments": {}}},
                                 "tool@ex.com", 12),
            )
            return time.monotonic() - t0, r_sql, r_brief

        elapsed, r_sql, r_brief = asyncio.run(run_both())
    finally:
        M.TOOLS["run_sql_query"] = saved_sql
        M.TOOLS["get_health_briefing"] = saved_brief
        activation.record_call = saved_rec

    check("run_sql_query ran on mcp-sql worker", str(sql_seen.get("thread", "")).startswith("mcp-sql"), str(sql_seen))
    check("regular tool ran on mcp-tool worker concurrently with slow SQL",
          str(tool_seen.get("thread", "")).startswith("mcp-tool") and elapsed < 1.5,
          f"elapsed={elapsed:.2f}s tool={tool_seen}")
    check("both callers isolated in their respective contexts",
          sql_seen.get("who") == ("sql@ex.com", 11) and tool_seen.get("who") == ("tool@ex.com", 12),
          f"sql={sql_seen} tool={tool_seen}")


def test_m262_migration_structure_and_sqlite_fallback():
    from backend.migrations import m262_round2_perf_indexes as m262
    check("m262 version == 262", m262.MIGRATION_VERSION == 262)
    src = inspect.getsource(m262)
    check("m262 runs CONCURRENTLY in autocommit", "autocommit = True" in src and "CREATE INDEX CONCURRENTLY IF NOT EXISTS" in src)
    names = {name for _, name, _ in m262.INDEXES}
    expected = {
        "idx_manual_sets_user_workout",
        "idx_manual_workouts_user_in_progress",
        "idx_btr_reports_user_date",
        "idx_btr_results_report_canonical",
        "idx_uam_user_source_mag",
        "idx_habit_completions_habit_date",
    }
    check("m262 contains all 6 planned indexes", expected <= names, str(names))

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE manual_sets (user_id INTEGER, workout_id INTEGER)")
    db.execute("CREATE TABLE manual_workouts (user_id INTEGER, start_time TEXT, status TEXT)")
    db.execute("CREATE TABLE blood_test_reports (user_id INTEGER, test_date TEXT)")
    db.execute("CREATE TABLE blood_test_results (report_id INTEGER, canonical_id TEXT)")
    db.execute("CREATE TABLE user_allele_matches (user_id INTEGER, source TEXT, magnitude REAL)")
    db.execute("CREATE TABLE habit_completions (habit_id INTEGER, completion_date TEXT)")
    m262.migrate(db)
    created = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    check("m262 SQLite fallback creates all 6 indexes", expected <= created, str(created))


# ── 4. Pure ASGI rolling_session_refresh, Caddyfile, sync-in-async ────────────

def test_zero_base_http_middleware_and_caddy_and_async_offload():
    main_src = (ROOT / "backend" / "main.py").read_text()
    check("zero @app.middleware('http') decorators left in backend/main.py",
          not any(ln.lstrip().startswith("@app.middleware(") for ln in main_src.splitlines()))
    check("_RollingSessionRefreshMiddleware registered as pure ASGI",
          "app.add_middleware(_RollingSessionRefreshMiddleware)" in main_src)

    caddy = (ROOT / "Caddyfile").read_text()
    idx_direct = caddy.index('respond @direct "Forbidden" 403')
    idx_assets = caddy.index("handle /assets/*")
    idx_proxy = caddy.index("reverse_proxy 127.0.0.1:8001")
    check("Caddyfile serves /assets/* strictly after @direct and before uvicorn reverse_proxy",
          idx_direct < idx_assets < idx_proxy)
    check("Caddyfile /assets/* uses /data/frontend-dist/current + immutable + file_server",
          "root * /data/frontend-dist/current" in caddy[idx_assets:idx_proxy]
          and "public, max-age=31536000, immutable" in caddy[idx_assets:idx_proxy]
          and "file_server" in caddy[idx_assets:idx_proxy])

    from backend.routers import cron_jobs as CJ
    check("cron_jobs routes are plain def (run in threadpool)",
          not inspect.iscoroutinefunction(CJ.list_cron_jobs)
          and not inspect.iscoroutinefunction(CJ.update_cron_job)
          and not inspect.iscoroutinefunction(CJ.run_cron_job))

    pp_src = (ROOT / "backend" / "routers" / "progress_photos.py").read_text()
    check("progress_photos offloads resize, R2 PUT, and DB writes via asyncio.to_thread",
          pp_src.count("await asyncio.to_thread(") >= 3)

    gc_src = (ROOT / "backend" / "routers" / "genome_connect.py").read_text()
    check("genome_connect webhook offloads sync DB + GC refresh via asyncio.to_thread",
          "await asyncio.to_thread(_process_webhook)" in gc_src)

    ud_src = (ROOT / "backend" / "routers" / "upload_dna.py").read_text()
    check("upload_dna chunked endpoints offload blocking disk I/O via run_in_threadpool",
          "await run_in_threadpool(_open_session)" in ud_src
          and "await run_in_threadpool(_open_positioned)" in ud_src
          and "await run_in_threadpool(_finalize_part)" in ud_src)


def _run():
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
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
