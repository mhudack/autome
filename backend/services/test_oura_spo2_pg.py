#!/usr/bin/env python3
"""Oura's daily blood oxygen (SpO2) and breathing disturbances on a real Postgres.

m249 on the real schema: table shape, (user_id, id) upsert and isolation,
API endpoints (/api/oura/spo2, /trends/{metric}, /daily/{day}, /summary),
MCP tool (get_oura_spo2), scope-gated history reset on reconnect, RLS/export
policy lists, and Oura disconnect cleanup.

`OURA_SPO2_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database, `hh_oura_spo2_test`. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails. All values are synthetic.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("OURA_SPO2_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs OURA_SPO2_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: OURA_SPO2_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_oura_spo2_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: OURA_SPO2_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="oura_spo2_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "oura-spo2-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"

A_ID, B_ID = 4991, 4992
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def sql(q, params=None):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if cur.description else None
    c.close()
    return out


@contextmanager
def conn_ctx():
    from backend.database import ConnectionWrapper
    raw = psycopg2.connect(DB_URL)

    class W(ConnectionWrapper):
        def close(self):
            raw.close()
    w = W(raw)
    try:
        yield w
    finally:
        w.close()


def _item(doc, day, spo2=97.4, bdi=1.2):
    return {
        "id": doc,
        "day": day,
        "spo2_percentage": {"average": spo2} if spo2 is not None else None,
        "breathing_disturbance_index": bdi,
    }


def _rows(uid):
    return sql(
        "SELECT id, day, spo2_average, breathing_disturbance_index "
        "FROM oura_daily_spo2 WHERE user_id = %s ORDER BY day, id",
        (uid,),
    )


def test_1_table():
    cols = dict(sql("SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'oura_daily_spo2'"))
    check("m249 columns, and no raw payload",
          set(cols) == {"user_id", "id", "day", "spo2_average", "breathing_disturbance_index"}, cols)
    pk = sql("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
             "WHERE conrelid = 'public.oura_daily_spo2'::regclass AND contype = 'p'")
    check("keyed on (user_id, id)", pk and pk[0][0] == "PRIMARY KEY (user_id, id)", pk)
    idx = [r[0] for r in sql("SELECT indexdef FROM pg_indexes WHERE tablename = 'oura_daily_spo2'")]
    check("index led by user_id for day range", any("(user_id, day)" in i for i in idx), idx)
    fk = sql("SELECT confdeltype FROM pg_constraint "
             "WHERE conrelid = 'public.oura_daily_spo2'::regclass AND contype = 'f'")
    check("rows cascade on user delete", fk == [("c",)], fk)


def test_2_upsert_and_isolation():
    from pipeline import oura_client as oc
    with conn_ctx() as c:
        check("stores both SpO2 and zero BDI",
              oc._upsert_daily_spo2(c, _item("sp-1", "2026-11-25", 97.6, 0), A_ID) is True)
        check("stores higher BDI night",
              oc._upsert_daily_spo2(c, _item("sp-2", "2026-11-26", 95.8, 6), A_ID) is True)
        check("stores SpO2-only night",
              oc._upsert_daily_spo2(c, _item("sp-3", "2026-11-27", 98.1, None), A_ID) is True)
        # Second document id on the same day tests per-day deduplication across all endpoints.
        check("stores duplicate-day second doc id",
              oc._upsert_daily_spo2(c, _item("sp-2b", "2026-11-26", 96.2, 6), A_ID) is True)
        c.commit()
        check("re-sync updates existing document id without duplicating",
              oc._upsert_daily_spo2(c, _item("sp-2", "2026-11-26", 95.8, 6), A_ID) is True)
        c.commit()
        rows_a = _rows(A_ID)
        check("user A has 4 stored rows across 3 days",
              len(rows_a) == 4 and rows_a[0] == ("sp-1", "2026-11-25", 97.6, 0.0), rows_a)
        # Same document id for user B stays isolated.
        oc._upsert_daily_spo2(c, _item("sp-2", "2026-11-26", 94.2, 12), B_ID)
        c.commit()
        check("same document id for user B is isolated",
              _rows(B_ID) == [("sp-2", "2026-11-26", 94.2, 12.0)]
              and _rows(A_ID)[1] == ("sp-2", "2026-11-26", 95.8, 6.0),
              (_rows(A_ID), _rows(B_ID)))
        check("implausible payload is skipped",
              oc._upsert_daily_spo2(c, _item("sp-bad", "2026-11-28", 140.0, -5), A_ID) is False
              and len(_rows(A_ID)) == 4)


def test_3_router_and_mcp():
    import backend.routers.oura as RT
    from fastapi import HTTPException
    from backend.mcp_tools.tools.biometrics import BiometricsArgs, get_biometrics
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server as D

    # Seed one daily sleep row so /summary returns non-zero total_days.
    sql("INSERT INTO oura_daily_sleep (id, user_id, day, score) VALUES ('sl-1', %s, '2026-11-27', 84)", (A_ID,))

    @contextmanager
    def ctx():
        with conn_ctx() as c:
            yield c

    saved_rt = RT.get_db_context
    RT.get_db_context = ctx
    try:
        res = RT.get_spo2_data(
            start_date="2026-11-25", end_date="2026-11-27", days=30,
            user=SimpleNamespace(user_id=A_ID),
        )
        # 2026-11-26 averages sp-2 (95.8) and sp-2b (96.2) -> 96.0, BDI 6.0.
        # 2026-11-25 preserves zero BDI (0.0, not None).
        # avg_spo2 = (97.6 + 96.0 + 98.1) / 3 = 97.233 -> 97.2; avg_bdi = (0 + 6) / 2 = 3.0.
        check("GET /api/oura/spo2 deduplicates per day, preserves 0.0 BDI, returns 3 nights",
              res["total"] == 3
              and [p["day"] for p in res["data"]] == ["2026-11-25", "2026-11-26", "2026-11-27"]
              and res["data"][0]["breathing_disturbance_index"] == 0.0
              and res["data"][1]["spo2_average"] == 96.0
              and res["latest"]["spo2_average"] == 98.1
              and res["avg_spo2"] == 97.2
              and res["min_spo2"] == 96.0
              and res["avg_bdi"] == 3.0
              and res["max_bdi"] == 6.0
              and "elevated_bdi_nights" not in res,
              res)
        res_b = RT.get_spo2_data(
            start_date="2026-11-25", end_date="2026-11-27", days=30,
            user=SimpleNamespace(user_id=B_ID),
        )
        check("GET /api/oura/spo2 isolates user B",
              res_b["total"] == 1 and res_b["latest"]["spo2_average"] == 94.2, res_b)

        empty_res = RT.get_spo2_data(
            start_date="2020-01-01", end_date="2020-01-10", days=30,
            user=SimpleNamespace(user_id=A_ID),
        )
        check("GET /api/oura/spo2 returns clean empty shape",
              empty_res == {"data": [], "total": 0, "latest": None,
                            "avg_spo2": None, "min_spo2": None, "avg_bdi": None, "max_bdi": None},
              empty_res)

        for label, kw in (("bad end_date", {"end_date": "not-a-date"}),
                          ("bad start_date", {"start_date": "2026-99-99"})):
            try:
                RT.get_spo2_data(days=30, user=SimpleNamespace(user_id=A_ID), **kw)
                check(f"GET /api/oura/spo2 rejects {label} with 400", False)
            except HTTPException as e:
                check(f"GET /api/oura/spo2 rejects {label} with 400", e.status_code == 400, e.status_code)

        daily = RT.get_daily_data("2026-11-26", user=SimpleNamespace(user_id=A_ID))
        check("GET /api/oura/daily/{day} includes deduplicated spo2",
              daily["spo2"] == {"day": "2026-11-26", "spo2_average": 96.0, "breathing_disturbance_index": 6.0},
              daily["spo2"])
        daily_zero = RT.get_daily_data("2026-11-25", user=SimpleNamespace(user_id=A_ID))
        check("GET /api/oura/daily/{day} preserves 0.0 BDI",
              daily_zero["spo2"]["breathing_disturbance_index"] == 0.0, daily_zero["spo2"])

        summary = RT.get_oura_summary(days=None, user=SimpleNamespace(user_id=A_ID))
        check("GET /api/oura/summary averages per-day (no double-weighting duplicate day)",
              summary["avg_spo2"] == 97.2 and summary["avg_bdi"] == 3.0, summary)

        # Trends endpoints group by day (no duplicate 2026-11-26 entries).
        saved_today = RT.today_for
        from datetime import date as _date
        RT.today_for = lambda conn, uid: _date(2026, 11, 28)
        try:
            t_spo2 = RT.get_metric_trend("spo2_average", days=30, user=SimpleNamespace(user_id=A_ID))
            t_bdi = RT.get_metric_trend("breathing_disturbance_index", days=30, user=SimpleNamespace(user_id=A_ID))
        finally:
            RT.today_for = saved_today
        check("GET /api/oura/trends/spo2_average returns 3 deduplicated days",
              t_spo2["total"] == 3
              and [p["day"] for p in t_spo2["data"]] == ["2026-11-25", "2026-11-26", "2026-11-27"]
              and round(t_spo2["data"][1]["value"], 1) == 96.0, t_spo2)
        check("GET /api/oura/trends/breathing_disturbance_index preserves 0.0 and deduplicates",
              t_bdi["total"] == 2
              and t_bdi["data"][0] == {"day": "2026-11-25", "value": 0.0}
              and t_bdi["data"][1]["day"] == "2026-11-26", t_bdi)
    finally:
        RT.get_db_context = saved_rt

    # MCP tool get_oura_spo2, get_oura_trends, and unified get_biometrics(metric="spo2")
    saved_mcp = (D.get_db, D.current_user_id, D._local_today)
    try:
        D.current_user_id = lambda: A_ID
        from datetime import date as _date
        D._local_today = lambda: _date(2026, 11, 28)

        def _mcp_db():
            from backend.database import ConnectionWrapper
            raw = psycopg2.connect(DB_URL)

            class W(ConnectionWrapper):
                def close(self):
                    raw.close()
            return W(raw)

        D.get_db = _mcp_db
        one = json.loads(D.get_oura_spo2(day="2026-11-26"))
        check("MCP get_oura_spo2(day=...) returns single deduplicated night",
              one["spo2"]["spo2_average"] == 96.0 and one["spo2"]["breathing_disturbance_index"] == 6.0, one)
        multi = json.loads(D.get_oura_spo2(days=30))
        check("MCP get_oura_spo2(days=30) returns stats with 0.0 BDI preserved",
              multi["statistics"]["days_with_data"] == 3
              and multi["statistics"]["avg_spo2"] == 97.2
              and multi["statistics"]["avg_bdi"] == 3.0
              and "elevated_bdi_nights" not in multi["statistics"], multi)
        clamped = json.loads(D.get_oura_spo2(days=10**9))
        check("MCP get_oura_spo2 clamps huge days without OverflowError",
              clamped["statistics"]["days_with_data"] == 3, clamped)
        via_biometrics = json.loads(get_biometrics(BiometricsArgs(metric="spo2", days=30)))
        check("unified get_biometrics(metric='spo2') routes to get_oura_spo2",
              via_biometrics["statistics"]["days_with_data"] == 3, via_biometrics)
        mcp_trend = json.loads(D.get_oura_trends("spo2_average", days=30))
        check("MCP get_oura_trends('spo2_average') groups by day",
              len(mcp_trend["data"]) == 3 and mcp_trend["statistics"]["avg"] == 97.2, mcp_trend)
    finally:
        D.get_db, D.current_user_id, D._local_today = saved_mcp


def test_4_policies_reset_and_disconnect():
    from pipeline import oura_client as oc
    from backend.services import account_data as AD, oura_webhooks as W
    import backend.routers.oura as RT
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server as D

    check("SQL tool owns oura_daily_spo2", "oura_daily_spo2" in D._SQL_OWNED_TABLES)
    check("account export & delete cover oura_daily_spo2", "oura_daily_spo2" in AD.BY_USER_ID)
    check("export describes oura_daily_spo2 specifically",
          "blood oxygen" in AD.describe("oura_daily_spo2").lower(), AD.describe("oura_daily_spo2"))
    check("webhooks subscribe to daily_spo2", "daily_spo2" in W.DATA_TYPES)

    sql("INSERT INTO oura_sync_state (data_type, user_id, last_sync_date, last_sync_time, total_records, "
        "history_complete) VALUES ('daily_spo2', %s, '2026-11-27', '2026-11-27T00:00:00', 3, TRUE)", (A_ID,))
    sql("INSERT INTO oura_sync_state (data_type, user_id, last_sync_date, last_sync_time, total_records, "
        "history_complete) VALUES ('daily_spo2', %s, '2026-11-27', '2026-11-27T00:00:00', 1, TRUE)", (B_ID,))
    with conn_ctx() as c:
        oc.reset_scope_gated_history(c, A_ID)
        c.commit()
    check("reconnect resets daily_spo2 history_complete for user A only",
          sql("SELECT history_complete FROM oura_sync_state WHERE data_type = 'daily_spo2' AND user_id = %s", (A_ID,)) == [(False,)]
          and sql("SELECT history_complete FROM oura_sync_state WHERE data_type = 'daily_spo2' AND user_id = %s", (B_ID,)) == [(True,)])

    @contextmanager
    def ctx():
        with conn_ctx() as c:
            yield c

    saved = RT.get_db_context
    RT.get_db_context = ctx
    try:
        RT.disconnect_oura(user=SimpleNamespace(user_id=A_ID))
    finally:
        RT.get_db_context = saved
    check("Oura disconnect deletes user A's daily_spo2 rows", _rows(A_ID) == [], _rows(A_ID))
    check("and leaves user B's rows untouched", len(_rows(B_ID)) == 1, _rows(B_ID))
    sql("DELETE FROM users WHERE id = %s", (B_ID,))
    check("deleting user B cascades their daily_spo2 rows", _rows(B_ID) == [], _rows(B_ID))


def _run():
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()
    try:
        from backend import database
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            database._get_pool()
        bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
        check("schema and every migration bootstrap, m249 included", not bad, bad)
        check("m249 is recorded", sql("SELECT count(*) FROM schema_migrations WHERE version = 249")[0][0] == 1)
        for uid, email in ((A_ID, "a@spo2-test.local"), (B_ID, "b@spo2-test.local")):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email))
            sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)",
                (uid, email))
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(f"\n{name}")
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:  # noqa: BLE001
            pass
        try:
            c = _admin()
            c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
            c.close()
        except Exception as e:  # noqa: BLE001
            print(f"  (cleanup: {e})")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
