#!/usr/bin/env python3
"""Regression & query-count tests for HUD-526 DB, pipeline & MCP performance wins.

    .venv/bin/python backend/services/test_hud526_db_pipeline_perf.py
"""
from __future__ import annotations

import inspect
import json
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_m258_structure():
    from backend.migrations import m258_composite_user_id_indexes as m258

    check("m258 version is 258", m258.MIGRATION_VERSION == 258)
    names = {name for _, name, _, _ in m258.INDEXES}
    for req in (
        "idx_variants_user_chrom_pos",
        "idx_variants_user_rsid",
        "idx_ucv_user_variant_uniq",
        "idx_food_log_user_date",
        "idx_oura_heart_rate_user_day",
        "idx_oura_heart_rate_user_source_day",
        "idx_oura_sleep_sessions_user_day",
        "idx_withings_meas_user_date",
        "idx_manual_workouts_user_start",
        "idx_user_gene_variants_lookup",
        "idx_wiki_pages_user_updated",
        "idx_wiki_links_user_target_lower",
    ):
        check(f"m258 includes {req}", req in names)
    check("m258 builds >= 40 composite/partial user_id indexes", len(m258.INDEXES) >= 40, len(m258.INDEXES))


def test_zone2_pushes_date_bounds():
    from backend.services import zone2 as Z

    seen = []

    class _Cur:
        def fetchall(self):
            return []

    class _Conn:
        def execute(self, sql, params):
            seen.append((sql, params))
            return _Cur()

    Z.minutes_by_day(_Conn(), 7, date(2026, 10, 10), date(2026, 10, 17), "UTC", {"min_bpm": 106})
    check("zone2 runs 1 query", len(seen) == 1)
    sql, params = seen[0]
    check("zone2 bounds workout_hr_samples by ts_utc", "s.ts_utc >=" in sql and "s.ts_utc <" in sql)
    check("zone2 bounds manual_workouts by start_time", "w.start_time >=" in sql and "w.start_time <" in sql)
    check("zone2 uses NOT EXISTS instead of NOT IN", "NOT EXISTS" in sql and "NOT IN" not in sql)
    check("zone2 pads ±1d around start/end", params[1] == "2026-10-09" and params[2] == "2026-10-18", params[:4])


def test_stats_core_counts_stay_subqueries():
    # HUD-542: the single-pass CTE form made the quality-gated query ~10x
    # slower than the ungated one (test_bundle_depth_pg.py), so it was undone.
    from backend.routers import stats as ST

    sql = ST._core_counts_sql()
    check("stats _core_counts_sql is per-count subqueries (10 params)", sql.count("?") == 10, sql.count("?"))
    check("stats _core_counts_sql has no v_counts/uam_counts/ucv_counts CTEs",
          not any(c in sql for c in ("v_counts AS", "uam_counts AS", "ucv_counts AS")))


def test_variants_clinical_uses_matview():
    from backend.routers import variants as V
    from backend.auth.dependencies import User

    seen = []

    class _Cur:
        def __init__(self, sql):
            self._sql = sql

        def fetchone(self):
            if "user_preferences" in self._sql:
                return None
            return {"count": 0}

        def fetchall(self):
            return []

    class _Conn:
        def execute(self, sql, params=()):
            seen.append(sql)
            return _Cur(sql)

    user = User(email="a@example.com", name="A", picture=None, user_id=42)
    V.get_clinical_variants(page=1, page_size=50, significance="Pathogenic", total_hint=None, user=user, conn=_Conn())
    clinical_sqls = [s for s in seen if "user_clinvar_variants" in s]
    check("variants/clinical reads user_clinvar_variants for count + page", len(clinical_sqls) == 2, len(clinical_sqls))
    check("variants/clinical does not live-join clinvar_annotations",
          not any("clinvar_annotations" in s for s in seen))


def test_prs_genome_version_prefers_genome_sources():
    from backend.services import prs_scoring as P

    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE genome_bundles (user_id INTEGER, imported_at TEXT)")
    c.execute("CREATE TABLE genome_sources (id INTEGER PRIMARY KEY, user_id INTEGER, is_primary INTEGER, imported_at TEXT)")
    c.execute("INSERT INTO genome_sources VALUES (9, 7, 1, '2026-12-01T00:00:00Z')")
    class _PgStyle:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=()):
            return self._inner.execute(sql.replace("%s", "?"), params)

    # Deliberately NO variants table: if _genome_version tried to scan variants, it would raise OperationalError.
    ver = P._genome_version(_PgStyle(c), 7)
    check("prs _genome_version reads genome_sources without scanning variants",
          ver == "source:9:2026-12-01T00:00:00Z", ver)


def test_oura_withings_batch_helpers():
    from pipeline import oura_client as OC, withings_client as WC

    rows = [("a", 1), ("b", 2), ("a", 3)]
    deduped = OC._dedupe_rows(rows, lambda r: r[0])
    check("oura _dedupe_rows keeps last per key", deduped == [("a", 3), ("b", 2)], deduped)
    src = inspect.getsource(OC._batch_upsert_collection)
    for tbl in ("oura_daily_sleep", "oura_daily_activity", "oura_daily_readiness",
                "oura_sleep_sessions", "oura_daily_stress", "oura_tags", "oura_workouts"):
        check(f"oura batch keeps tenancy guard on {tbl}",
              f"WHERE {tbl}.user_id = EXCLUDED.user_id" in src)
    w_deduped = WC._dedupe_rows([(1, 10, "x"), (1, 10, "y")], lambda r: (r[0], r[1]))
    check("withings _dedupe_rows keeps last per key", w_deduped == [(1, 10, "y")], w_deduped)


def test_mcp_n_plus_one_eliminated():
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server as D

    class CountingConn:
        def __init__(self, inner):
            self._inner = inner
            self.queries = 0

        def execute(self, sql, params=()):
            self.queries += 1
            return self._inner.execute(sql, params)

        def close(self):
            pass

    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT);
        CREATE TABLE blood_test_results (
            id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, unit TEXT, canonical_id TEXT,
            original_name TEXT, unresolved TEXT
        );
        CREATE TABLE supplement_definitions (
            id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, category TEXT,
            info_url TEXT, image_url TEXT, notes TEXT, position INTEGER,
            created_at TEXT, archived_at TEXT
        );
        CREATE TABLE supplement_periods (
            id INTEGER PRIMARY KEY, definition_id INTEGER, start_date TEXT, end_date TEXT
        );
        CREATE TABLE habits (
            id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, description TEXT,
            color TEXT, icon TEXT, frequency_type TEXT, frequency_value INTEGER,
            frequency_days TEXT, target_count INTEGER, position INTEGER,
            created_at TEXT, archived_at TEXT
        );
        CREATE TABLE habit_completions (
            id INTEGER PRIMARY KEY, habit_id INTEGER, completion_date TEXT, completed_count INTEGER
        );
        CREATE TABLE wiki_pages (
            id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, is_daily INTEGER,
            updated_at TEXT, content TEXT
        );
        CREATE TABLE wiki_links (
            id INTEGER PRIMARY KEY, user_id INTEGER, source_page_id INTEGER,
            target_title TEXT, author TEXT
        );
        CREATE TABLE wiki_blocks (
            id INTEGER PRIMARY KEY, user_id INTEGER, page_id INTEGER,
            position INTEGER, content TEXT
        );
    """)
    c.execute("INSERT INTO blood_test_reports VALUES (1, 1, '2026-10-01')")
    for i in range(1, 26):
        c.execute("INSERT INTO blood_test_results VALUES (?, 1, ?, 'Lipids', 'mg/dL', ?, ?, NULL)",
                  (i, f"Marker{i}", f"m_{i}", f"LabMarker{i}"))
        c.execute("INSERT INTO supplement_definitions VALUES (?, 1, ?, 'Vitamins', NULL, NULL, NULL, ?, '2026-01-01', NULL)",
                  (i, f"Supp{i}", i))
        c.execute("INSERT INTO supplement_periods VALUES (?, ?, '2026-01-01', NULL)", (i, i))
        c.execute("INSERT INTO habits VALUES (?, 1, ?, '', '#000', '*', 'daily', 1, NULL, 1, ?, '2026-01-01', NULL)",
                  (i, f"Habit{i}", i))
        c.execute("INSERT INTO habit_completions VALUES (?, ?, '2026-12-06', 1)", (i, i))
        c.execute("INSERT INTO wiki_pages VALUES (?, 1, ?, 0, '2026-12-06', ?)",
                  (i, f"Page{i}", f"Fallback content {i}"))
        c.execute("INSERT INTO wiki_links VALUES (?, 1, ?, 'Target', 'human')", (i, i))
        c.execute("INSERT INTO wiki_blocks VALUES (?, 1, ?, 0, ?)", (i, i, f"See [[Target]] on page {i}"))

    saved_get_db = D.get_db
    saved_on_sqlite = D._on_sqlite
    saved_dv = dict(D._dv_cache)
    tok = D.set_caller_email("a@example.com", user_id=1)
    try:
        D._on_sqlite = lambda: True
        D._dv_cache.update(at=1e18, value={"data_version": "test", "annotated_at": None, "annotation_run_id": {}})

        for label, fn, max_q in (
            ("list_biomarkers (25 markers)", lambda: D.list_biomarkers(), 2),
            ("get_supplements (25 supps)", lambda: D.get_supplements("all"), 2),
            ("get_habits (25 habits)", lambda: D.get_habits(), 2),
            ("get_habits_summary (25 habits)", lambda: D.get_habits_summary(), 3),
            ("get_wiki_backlinks (25 backlinks)", lambda: D.get_wiki_backlinks("Target"), 2),
        ):
            cc = CountingConn(c)
            D.get_db = lambda _cc=cc: _cc
            raw = fn()
            parsed = json.loads(raw)
            check(f"{label}: <= {max_q} queries (got {cc.queries})", cc.queries <= max_q, cc.queries)
            check(f"{label}: returned non-empty JSON", bool(parsed))
    finally:
        D.reset_caller_email(tok)
        D.get_db = saved_get_db
        D._on_sqlite = saved_on_sqlite
        D._dv_cache.clear()
        D._dv_cache.update(saved_dv)
        c.close()


def test_mcp_retry_skips_query_canceled_and_lock_timeout():
    import psycopg2
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server as D

    class _FakeErr(psycopg2.OperationalError):
        def __init__(self, code):
            super().__init__(f"err {code}")
            self._code = code

        @property
        def pgcode(self):
            return self._code

    class _OpenConn:
        closed = 0

    class _ClosedConn:
        closed = 1

    check("QueryCanceled (57014) is NOT treated as connection drop",
          not D._is_connection_drop(_OpenConn(), _FakeErr("57014")))
    check("LockNotAvailable (55P03) is NOT treated as connection drop",
          not D._is_connection_drop(_OpenConn(), _FakeErr("55P03")))
    check("pgcode=None OperationalError IS treated as connection drop",
          D._is_connection_drop(_OpenConn(), _FakeErr(None)))
    check("08006 connection_failure IS treated as connection drop",
          D._is_connection_drop(_OpenConn(), _FakeErr("08006")))
    check("57P01 admin_shutdown IS treated as connection drop",
          D._is_connection_drop(_OpenConn(), _FakeErr("57P01")))
    check("closed conn IS treated as connection drop",
          D._is_connection_drop(_ClosedConn(), _FakeErr("57014")))

    # End-to-end execute() check: 57014 raises without reconnecting or retrying.
    calls = {"exec": 0, "connect": 0}

    class _Cur:
        def execute(self, q, p=None):
            calls["exec"] += 1
            raise _FakeErr("57014")

        def close(self):
            pass

    class _Conn:
        autocommit = True
        closed = 0

        def cursor(self, **kw):
            return _Cur()

        def close(self):
            self.closed = 1

    saved = (D._pg_conn, D._connect_app)
    try:
        fake = _Conn()
        D._pg_conn = fake

        def _should_not_connect():
            calls["connect"] += 1
            raise AssertionError("must not reconnect on 57014")

        D._connect_app = _should_not_connect
        raised = False
        try:
            D.PostgresConnectionWrapper(fake).execute("SELECT 1")
        except psycopg2.OperationalError as exc:
            raised = getattr(exc, "pgcode", None) == "57014"
        check("execute() propagates 57014 without reconnect or retry",
              raised and calls["exec"] == 1 and calls["connect"] == 0, calls)
    finally:
        D._pg_conn, D._connect_app = saved


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"== {name} ==")
            fn()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
