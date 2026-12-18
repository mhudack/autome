#!/usr/bin/env python3
"""Oura's VO2 max on a real Postgres (HUD-489).

m248 on the real schema, and the SQL the fakes can't check: the upsert through
the app's connection wrapper (a re-sync replaces, two people can hold the same
document id), the loader's "latest estimate of the day", the summary quoting
Oura's figure above Apple Health's, and the table reaching the policies, the
Oura disconnect and the account deletion. The reader and app policies
themselves are proved for every owned table in test_sql_reader_rls.py,
test_rls_catalog_pg.py and test_two_user_isolation_pg.py.

`OURA_VO2_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database, `hh_oura_vo2_test`. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails. All values are synthetic.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("OURA_VO2_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs OURA_VO2_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: OURA_VO2_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_oura_vo2_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: OURA_VO2_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="oura_vo2_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "oura-vo2-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"

A_ID, B_ID = 4891, 4892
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


def _item(doc, day, value, ts=None):
    return {"id": doc, "day": day, "timestamp": ts or f"{day}T08:00:00+00:00", "vo2_max": value}


def _rows(uid):
    return sql("SELECT id, day, vo2_max, timestamp FROM oura_vo2_max WHERE user_id = %s ORDER BY day, id", (uid,))


def test_1_table():
    cols = dict(sql("SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'oura_vo2_max'"))
    check("m248's columns, and no raw payload",
          set(cols) == {"user_id", "id", "day", "vo2_max", "timestamp"}, cols)
    pk = sql("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
             "WHERE conrelid = 'public.oura_vo2_max'::regclass AND contype = 'p'")
    check("keyed on (user_id, id)", pk and pk[0][0] == "PRIMARY KEY (user_id, id)", pk)
    idx = [r[0] for r in sql("SELECT indexdef FROM pg_indexes WHERE tablename = 'oura_vo2_max'")]
    check("an index led by user_id for the day range", any("(user_id, day)" in i for i in idx), idx)
    fk = sql("SELECT confdeltype FROM pg_constraint "
             "WHERE conrelid = 'public.oura_vo2_max'::regclass AND contype = 'f'")
    check("rows go with their user", fk == [("c",)], fk)


def test_2_upsert():
    from pipeline import oura_client as oc
    with conn_ctx() as c:
        check("a new estimate is stored", oc._upsert_vo2_max(c, _item("doc-1", "2026-11-01", 46), A_ID) is True)
        oc._upsert_vo2_max(c, _item("doc-2", "2026-11-03", 47), A_ID)
        c.commit()
        check("for its person", _rows(A_ID) == [("doc-1", "2026-11-01", 46.0, "2026-11-01T08:00:00+00:00"),
                                                ("doc-2", "2026-11-03", 47.0, "2026-11-03T08:00:00+00:00")], _rows(A_ID))
        # A re-sync brings the same document back, sometimes re-estimated.
        oc._upsert_vo2_max(c, _item("doc-2", "2026-11-03", 48, "2026-11-03T09:00:00+00:00"), A_ID)
        c.commit()
        check("a re-sync replaces the row instead of adding one",
              _rows(A_ID)[1] == ("doc-2", "2026-11-03", 48.0, "2026-11-03T09:00:00+00:00") and len(_rows(A_ID)) == 2,
              _rows(A_ID))
        # The older Oura tables key on the document id alone; this one must not.
        oc._upsert_vo2_max(c, _item("doc-2", "2026-11-03", 39), B_ID)
        c.commit()
        check("the same document id for someone else is their own row",
              _rows(B_ID) == [("doc-2", "2026-11-03", 39.0, "2026-11-03T08:00:00+00:00")]
              and _rows(A_ID)[1][2] == 48.0, (_rows(A_ID), _rows(B_ID)))
        check("an implausible value is not stored",
              oc._upsert_vo2_max(c, _item("doc-9", "2026-11-04", 400), A_ID) is False and len(_rows(A_ID)) == 2)


def test_3_loader_and_summary():
    from backend.services import apple_health as ah
    from pipeline import oura_client as oc
    with conn_ctx() as c:
        # Two estimates on one day: the later one is the day's.
        oc._upsert_vo2_max(c, _item("doc-3", "2026-11-05", 45, "2026-11-05T07:00:00+00:00"), A_ID)
        oc._upsert_vo2_max(c, _item("doc-4", "2026-11-05", 49, "2026-11-05T19:00:00+00:00"), A_ID)
        c.commit()
        got = ah.oura_vo2_daily(c, A_ID, date(2026, 11, 1), date(2026, 11, 5))
        check("one figure per day, the latest estimate, for this person only",
              got == {"2026-11-01": {"vo2_max": {"value": 46.0, "method": "Oura estimate"}},
                      "2026-11-03": {"vo2_max": {"value": 48.0, "method": "Oura estimate"}},
                      "2026-11-05": {"vo2_max": {"value": 49.0, "method": "Oura estimate"}}}, got)
        check("the window's edges are respected",
              set(ah.oura_vo2_daily(c, A_ID, date(2026, 11, 2), date(2026, 11, 4))) == {"2026-11-03"})
        check("someone with none gets none", ah.oura_vo2_daily(c, 999999, date(2026, 11, 1), date(2026, 11, 5)) == {})

    # Apple Health measured Nov 3 (Oura did too) and Nov 4 (Oura didn't).
    for uuid, day, value in (("hk-1", "2026-11-03", 44.1), ("hk-2", "2026-11-04", 44.3)):
        sql("INSERT INTO apple_health_samples (user_id, hk_uuid, metric, start_at, end_at, day, value, unit, "
            "source_bundle_id, source_name, test_type) VALUES (%s, %s, 'vo2_max', %s, %s, %s, %s, 'mL/kg/min', "
            "'com.apple.health.x', 'Watch', 'predicted_submax')",
            (A_ID, uuid, f"{day}T12:00:00+00:00", f"{day}T12:00:00+00:00", day, value))
    with conn_ctx() as c:
        rows = {r["day"]: r["vo2_max"] for r in ah.load_summary(c, A_ID, date(2026, 11, 1), date(2026, 11, 5))
                if r["vo2_max"]}
    both = rows.get("2026-11-03") or {}
    check("a day both measured quotes Oura, with Apple Health under by_source",
          both.get("source") == "oura" and both.get("value") == 48.0
          and both.get("by_source") == {"oura": 48.0, "apple_health": 44.1}
          and both.get("detail", {}).get("method") == "Oura estimate", both)
    check("a day only the Watch measured is left out of a window Oura has estimates in: one model per series",
          "2026-11-04" not in rows and {v["source"] for v in rows.values()} == {"oura"}, rows)
    check("a day only Oura measured shows Oura's",
          (rows.get("2026-11-01") or {}).get("source") == "oura", rows.get("2026-11-01"))
    with conn_ctx() as c:
        only_watch = ah.load_summary(c, A_ID, date(2026, 11, 4), date(2026, 11, 4))
    v = only_watch[0]["vo2_max"] if only_watch else {}
    check("a window Oura has nothing in shows Apple Health's, named",
          v.get("source") == "apple_health" and v.get("value") == 44.3
          and v.get("detail", {}).get("method") == "Apple Watch estimate", only_watch)

    # A row with no timestamp never beats a timestamped one for the day.
    sql("INSERT INTO oura_vo2_max (user_id, id, day, vo2_max, timestamp) VALUES (%s, 'doc-null', '2026-11-05', 30, NULL)",
        (A_ID,))
    with conn_ctx() as c:
        a = ah.oura_vo2_daily(c, A_ID, date(2026, 11, 5), date(2026, 11, 5))
        b = ah.oura_vo2_daily(c, A_ID, date(2026, 11, 5), date(2026, 11, 5))
    check("an estimate with no timestamp doesn't win the day, and the pick is stable",
          a == b == {"2026-11-05": {"vo2_max": {"value": 49.0, "method": "Oura estimate"}}}, (a, b))

    # The Workouts page's all-time series (fitness_brief): Oura's, not the Watch's.
    from backend.services import fitness_brief as fb
    with conn_ctx() as c:
        oura_rows = [dict(r) for r in c.execute(
            "SELECT day, vo2_max, timestamp FROM oura_vo2_max WHERE user_id = ? "
            "ORDER BY day DESC, timestamp DESC NULLS LAST", (A_ID,)).fetchall()]
        ah_rows = [dict(r) for r in c.execute(
            "SELECT day, value, start_at, source_bundle_id, test_type FROM apple_health_samples "
            "WHERE user_id = ? AND metric = 'vo2_max' ORDER BY day DESC, start_at DESC", (A_ID,)).fetchall()]
    merged = fb.merge_vo2_readings(ah_rows, [], oura_rows=oura_rows)
    check("the all-time series is Oura's estimates only, one per day, oldest first",
          [(m["date"], m["value"], m["source"]) for m in merged]
          == [("2026-11-01", 46.0, "oura"), ("2026-11-03", 48.0, "oura"), ("2026-11-05", 49.0, "oura")], merged)


def test_3b_reconnect_reloads_scope_gated_history():
    from pipeline import oura_client as oc
    for key in ("daily_sleep", "cardiovascular_age", "vo2_max"):
        sql("INSERT INTO oura_sync_state (data_type, user_id, last_sync_date, last_sync_time, total_records, "
            "history_complete) VALUES (%s, %s, '2026-11-05', '2026-11-05T00:00:00', 0, TRUE)", (key, A_ID))
    sql("INSERT INTO oura_sync_state (data_type, user_id, last_sync_date, last_sync_time, total_records, "
        "history_complete) VALUES ('vo2_max', %s, '2026-11-05', '2026-11-05T00:00:00', 0, TRUE)", (B_ID,))
    with conn_ctx() as c:
        oc.reset_scope_gated_history(c, A_ID)
        c.commit()
    got = dict(sql("SELECT data_type, history_complete FROM oura_sync_state WHERE user_id = %s", (A_ID,)))
    check("a new grant makes the scope-gated histories pending again, and only those",
          got == {"daily_sleep": True, "cardiovascular_age": False, "vo2_max": False}, got)
    check("for that person only",
          sql("SELECT history_complete FROM oura_sync_state WHERE user_id = %s", (B_ID,)) == [(True,)])


def test_4_policies_cover_it():
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server as D
    from backend.services import account_data as AD
    check("the SQL tool treats it as the person's own rows", "oura_vo2_max" in D._SQL_OWNED_TABLES)
    check("account deletion and export cover it", "oura_vo2_max" in AD.BY_USER_ID)
    check("the export describes it", AD.describe("oura_vo2_max") != AD.UNDESCRIBED, AD.describe("oura_vo2_max"))


def test_5_disconnect_and_user_delete():
    from types import SimpleNamespace
    import backend.routers.oura as RT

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
    check("an Oura disconnect removes that person's VO2 max", _rows(A_ID) == [], _rows(A_ID))
    check("and nobody else's", len(_rows(B_ID)) == 1, _rows(B_ID))
    sql("DELETE FROM users WHERE id = %s", (B_ID,))
    check("deleting the user removes theirs", _rows(B_ID) == [], _rows(B_ID))


def test_5_vo2_max_endpoint_freshness_and_out_of_window_delta():
    """GET /api/oura/vo2-max returns freshness metadata and suppresses delta when
    no readings fall inside the requested window or the latest reading is stale (HUD-503)."""
    from types import SimpleNamespace
    from backend.routers import oura as RT
    from pipeline.oura_client import _upsert_vo2_max

    with conn_ctx() as c:
        _upsert_vo2_max(c, _item("old-1", "2025-02-01", 40), A_ID)
        _upsert_vo2_max(c, _item("old-2", "2025-05-01", 42), A_ID)
        c.commit()

    @contextmanager
    def ctx():
        with conn_ctx() as c:
            yield c

    saved_ctx, saved_today = RT.get_db_context, RT.today_for
    RT.get_db_context = ctx
    RT.today_for = lambda _conn, _uid: date(2026, 11, 30)
    try:
        stale_resp = RT.get_vo2_max(days=365, user=SimpleNamespace(user_id=A_ID))
    finally:
        RT.get_db_context, RT.today_for = saved_ctx, saved_today

    check("stale readings outside 365d produce empty window data and delta None",
          stale_resp["data"] == [] and stale_resp["delta"] is None
          and stale_resp["latest"] and stale_resp["latest"]["day"] == "2025-05-01",
          stale_resp)
    check("stale readings carry freshness.out_of_date = True",
          stale_resp["freshness"] and stale_resp["freshness"]["out_of_date"] is True
          and stale_resp["freshness"]["out_of_date_after_days"] == 90,
          stale_resp.get("freshness"))

    # Stale readings inside a 365d window (~150d old) must still suppress delta
    with conn_ctx() as c:
        _upsert_vo2_max(c, _item("mid-1", "2026-04-01", 41), A_ID)
        _upsert_vo2_max(c, _item("mid-2", "2026-07-01", 44), A_ID)
        c.commit()

    RT.get_db_context = ctx
    RT.today_for = lambda _conn, _uid: date(2026, 11, 30)
    try:
        stale_in_year = RT.get_vo2_max(days=365, user=SimpleNamespace(user_id=A_ID))
    finally:
        RT.get_db_context, RT.today_for = saved_ctx, saved_today

    check("stale reading inside 365d window keeps out_of_date True and suppresses delta",
          len(stale_in_year["data"]) == 2 and stale_in_year["delta"] is None
          and stale_in_year["freshness"]["out_of_date"] is True,
          stale_in_year)

    # Fresh reading (45d old) outside a 30d window: out_of_date False, window data empty, delta None
    with conn_ctx() as c:
        _upsert_vo2_max(c, _item("new-1", "2026-10-15", 45), A_ID)
        c.commit()

    RT.get_db_context = ctx
    RT.today_for = lambda _conn, _uid: date(2026, 11, 30)
    try:
        fresh_outside_30d = RT.get_vo2_max(days=30, user=SimpleNamespace(user_id=A_ID))
    finally:
        RT.get_db_context, RT.today_for = saved_ctx, saved_today

    check("fresh reading outside 30d window has out_of_date False, empty data, and delta None",
          fresh_outside_30d["data"] == [] and fresh_outside_30d["delta"] is None
          and fresh_outside_30d["freshness"]["out_of_date"] is False,
          fresh_outside_30d)

    # Fresh reading inside 30d window computes 365d same-method delta
    with conn_ctx() as c:
        _upsert_vo2_max(c, _item("new-2", "2026-11-20", 47), A_ID)
        c.commit()

    RT.get_db_context = ctx
    RT.today_for = lambda _conn, _uid: date(2026, 11, 30)
    try:
        fresh_resp = RT.get_vo2_max(days=30, user=SimpleNamespace(user_id=A_ID))
    finally:
        RT.get_db_context, RT.today_for = saved_ctx, saved_today

    check("fresh 30d window keeps in-window reading and computes 365d same-method delta",
          len(fresh_resp["data"]) == 1 and fresh_resp["delta"] == 6.0
          and fresh_resp["freshness"]["out_of_date"] is False,
          fresh_resp)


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
        check("schema and every migration bootstrap, m248 included", not bad, bad)
        check("m248 is recorded", sql("SELECT count(*) FROM schema_migrations WHERE version = 248")[0][0] == 1)
        for uid, email in ((A_ID, "a@vo2.test"), (B_ID, "b@vo2.test")):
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
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
