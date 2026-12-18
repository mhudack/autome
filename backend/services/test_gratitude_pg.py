#!/usr/bin/env python3
"""The gratitude journal on a real Postgres (HUD-320).

The service and the routes through the app's own database wrapper, the
account export and the account deletion, against a throwaway database
bootstrapped from the code (every migration, m228 included). The reader
policy and the table's CHECKs are in test_sql_reader_rls.py.

`GRATITUDE_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database, `hh_gratitude_test`. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("GRATITUDE_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs GRATITUDE_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: GRATITUDE_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_gratitude_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: GRATITUDE_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="gratitude_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "gratitude-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"

A_ID, B_ID = 3101, 3102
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


def test_service_through_the_wrapper():
    from backend.services import gratitude as G
    d1, d2, d3 = date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)
    with conn_ctx() as c:
        check("off by default", G.enabled(c, A_ID) is False)
        G.upsert(c, A_ID, d1, ["first", "", ""])
        out = G.upsert(c, A_ID, d1, ["second", "two", ""])
        c.commit()
        check("upsert returns the row", out == {"date": "2026-09-01", "items": ["second", "two", ""]}, out)
        G.upsert(c, A_ID, d2, ["b", "", ""])
        G.upsert(c, A_ID, d3, ["c", "", ""])
        G.upsert(c, B_ID, d1, ["theirs", "", ""])
        c.commit()
        check("two writes for one day are one row with the second value",
              sql("SELECT count(*) FROM gratitude_entries WHERE user_id = %s AND entry_date = %s", (A_ID, d1))[0][0] == 1
              and sql("SELECT items FROM gratitude_entries WHERE user_id = %s AND entry_date = %s",
                      (A_ID, d1))[0][0] == ["second", "two", ""])
        check("updated_at moves on edit",
              sql("SELECT updated_at >= created_at FROM gratitude_entries WHERE user_id = %s AND entry_date = %s",
                  (A_ID, d1))[0][0])
        e = G.entry_for(c, A_ID, d1)
        check("entry_for: a real date string and a list", e == {"date": "2026-09-01", "items": ["second", "two", ""]}, e)
        check("entry_for: an empty day is None", G.entry_for(c, A_ID, date(2026, 8, 1)) is None)
        h = G.history(c, A_ID, 60)
        check("history: newest first, mine only", [x["date"] for x in h] == ["2026-09-03", "2026-09-02", "2026-09-01"]
              and all(isinstance(x["items"], list) for x in h), h)
        check("history(before) is exclusive", [x["date"] for x in G.history(c, A_ID, 60, d3)] == ["2026-09-02", "2026-09-01"])
        check("history limit", len(G.history(c, A_ID, 1)) == 1)
        r = G.in_range(c, A_ID, d1, d2)
        check("in_range: real dates, lists, newest first", [x["date"] for x in r] == ["2026-09-02", "2026-09-01"], r)
        check("ownership: B sees only B", [x["items"][0] for x in G.history(c, B_ID, 60)] == ["theirs"]
              and G.entry_for(c, B_ID, d2) is None and G.in_range(c, B_ID, d1, d3)[0]["items"][0] == "theirs")
        sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.enabled', 'true'::jsonb)", (A_ID,))
        sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.time', '\"07:30\"'::jsonb)", (A_ID,))
        check("enabled reads the real JSON true; B stays off", G.enabled(c, A_ID) is True and G.enabled(c, B_ID) is False)
        check("reminder_time reads the preference", G.reminder_time(c, A_ID) == "07:30" and G.reminder_time(c, B_ID) == "21:00")


def test_routes_on_real_postgres():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.routers.gratitude as R
    from backend.auth.dependencies import User, require_auth
    who = [User(email="a@g.test", name="A", picture="", user_id=A_ID)]
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: who[0]
    client = TestClient(app, raise_server_exceptions=False)
    today = client.get("/api/gratitude/today")
    check("today answers on a real database", today.status_code == 200 and today.json()["time"] == "07:30", today.text)
    day = today.json()["date"]
    r = client.put(f"/api/gratitude/{day}", json={"items": ["  x ", "y", ""]})
    multiline = "Morning walk\nCoffee with family\n" + ("z" * 1950)
    r2 = client.put(f"/api/gratitude/{day}", json={"items": [multiline]})
    check("PUT twice (legacy 3-item then single ~1980-char multiline entry): second value, one row",
          r.status_code == 200 and r2.status_code == 200 and r2.json()["items"] == [multiline]
          and sql("SELECT count(*) FROM gratitude_entries WHERE user_id = %s AND entry_date = %s", (A_ID, day))[0][0] == 1)
    check("GET /today has it", client.get("/api/gratitude/today").json()["entry"]["items"] == [multiline])
    h = client.get("/api/gratitude/history?before=2026-09-03").json()["entries"]
    check("history before= over HTTP", [e["date"] for e in h] == ["2026-09-02", "2026-09-01"], h)
    check("NUL in an item is a 400, not a 500",
          client.put(f"/api/gratitude/{day}", content='{"items": ["a\\u0000b", "", ""]}',
                     headers={"content-type": "application/json"}).status_code == 400)
    check("a lone surrogate is a 400, not a 500",
          client.put(f"/api/gratitude/{day}", content='{"items": ["a\\ud800b", "", ""]}',
                     headers={"content-type": "application/json"}).status_code == 400)
    who[0] = User(email="b@g.test", name="B", picture="", user_id=B_ID)
    check("B is off: 404", client.get("/api/gratitude/today").status_code == 404)
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.enabled', 'true'::jsonb)", (B_ID,))
    check("B on: sees none of A's days", client.get(f"/api/gratitude/{day}").json() is None
          and [e["items"][0] for e in client.get("/api/gratitude/history").json()["entries"]] == ["theirs"])
    # The diary field.
    import backend.routers.diary as DI
    with conn_ctx() as c:
        check("diary helper through the wrapper", DI._gratitude(c, A_ID, [date(2026, 9, 1)]) == {
            "2026-09-01": ["second", "two", ""]})


def test_export_and_account_deletion():
    from backend.services import account_data as AD
    check("gratitude_entries is in the delete list and described",
          "gratitude_entries" in AD.BY_USER_ID and "gratitude_entries" in AD.DICTIONARY)
    with conn_ctx() as c:
        cat = AD.read_catalog(c)
        dest = TMP / "export.zip"
        AD.write_export(c, A_ID, str(dest), cat)
    z = zipfile.ZipFile(dest)
    check("export has the table, A's text and none of B's",
          "tables/gratitude_entries.csv" in z.namelist()
          and "second" in z.read("tables/gratitude_entries.csv").decode()
          and "theirs" not in z.read("tables/gratitude_entries.csv").decode(), z.namelist()[:5])
    with conn_ctx() as c:
        did = AD.request_deletion(c, B_ID)
    fx = AD.Effects(revoke_provider=lambda *a: "skipped", disconnect_tenant=lambda u: "ok",
                    drop_reader_role=lambda u: "ok", delete_analytics_person=lambda d: "ok",
                    refresh_views=lambda: {}, alert=lambda m: None, notify=False)
    AD.run_deletion(conn_ctx, did, fx)
    check("account deletion emptied B's journal", sql("SELECT count(*) FROM gratitude_entries WHERE user_id = %s", (B_ID,))[0][0] == 0)
    check("…and left A's", sql("SELECT count(*) FROM gratitude_entries WHERE user_id = %s", (A_ID,))[0][0] >= 3)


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
        bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
        check("schema and every migration bootstrap, m228 included", not bad, bad)
        check("m228 and m269 are recorded",
              sql("SELECT count(*) FROM schema_migrations WHERE version IN (228, 269)")[0][0] == 2)
        from backend.migrations import m269_gratitude_single_entry as m269
        policies_before = sql("SELECT polname FROM pg_policy WHERE polrelid = 'public.gratitude_entries'::regclass ORDER BY polname")
        with conn_ctx() as c:
            m269.migrate(c)
        policies_after = sql("SELECT polname FROM pg_policy WHERE polrelid = 'public.gratitude_entries'::regclass ORDER BY polname")
        entry_date_checks = sql("SELECT count(*) FROM pg_constraint WHERE conrelid = 'public.gratitude_entries'::regclass AND contype = 'c' AND strpos(pg_get_constraintdef(oid), 'entry_date') > 0")[0][0]
        unique_cnt = sql("SELECT count(*) FROM pg_constraint WHERE conrelid = 'public.gratitude_entries'::regclass AND contype = 'u'")[0][0]
        items_checks = sql("SELECT count(*) FROM pg_constraint WHERE conrelid = 'public.gratitude_entries'::regclass AND contype = 'c' AND strpos(pg_get_constraintdef(oid), 'items') > 0")[0][0]
        check("m269 re-run is idempotent and preserves entry_date CHECK, UNIQUE, 4 items CHECKs, and RLS policies",
              entry_date_checks == 1 and unique_cnt == 1 and items_checks == 4 and policies_after == policies_before,
              (entry_date_checks, unique_cnt, items_checks, policies_before, policies_after))
        for uid, email in ((A_ID, "a@g.test"), (B_ID, "b@g.test")):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email))
            sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)",
                (uid, email))
        for name, fn in list(globals().items()):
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
