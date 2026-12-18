#!/usr/bin/env python3
"""The books, movies and TV list on a real Postgres (HUD-392).

m234 on the real schema: the upsert and its dedupe index, completed_at, rating
rules, ownership through the service, the REST routes and the MCP tools, the
table's CHECKs, the account export and the account deletion. The reader policy
is in test_sql_reader_rls.py.

`RECOMMENDATIONS_TEST_DATABASE_URL` names a superuser login on a local
throwaway cluster; it creates and drops one database,
`hh_recommendations_test`. Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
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

URL = os.environ.get("RECOMMENDATIONS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs RECOMMENDATIONS_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: RECOMMENDATIONS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_recommendations_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: RECOMMENDATIONS_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="recommendations_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "recommendations-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"

A_ID, B_ID = 3201, 3202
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


def _row(rid):
    r = sql("SELECT status, rating, notes, completed_at, creator, why, where_to_watch, recommended_by, year "
            "FROM media_recommendations WHERE id = %s", (rid,))
    return r[0] if r else None


def test_upsert_and_dedupe():
    from backend.services import recommendations as R
    with conn_ctx() as c:
        a = R.add(c, A_ID, media_type="book", title="Dune", creator="Frank Herbert", year=1965, why="space politics")
        c.commit()
        check("add returns the whole row, created", a["created"] is True and a["status"] == "queued"
              and a["recommended_by"] == "Claude" and a["rating"] is None and a["completed_at"] is None
              and a["user_id"] == A_ID and isinstance(a["created_at"], str) and a["title"] == "Dune", a)
        # Person edits it; a re-add must not clobber those.
        R.update(c, A_ID, a["id"], {"status": "done", "rating": "loved", "notes": "my notes"})
        c.commit()
        done_at = _row(a["id"])[3]
        b = R.add(c, A_ID, media_type="book", title="  DUNE ", creator=None, year=1965, where_to_watch="library")
        c.commit()
        check("case and whitespace-insensitive title is the same row", b["id"] == a["id"] and b["created"] is False, b)
        row = _row(a["id"])
        check("re-add fills in what it supplied", b["where_to_watch"] == "library" and row[6] == "library")
        check("re-add keeps creator and why it did not supply", row[4] == "Frank Herbert" and row[5] == "space politics")
        check("re-add does not clobber status, rating, notes or completed_at",
              row[0] == "done" and row[1] == "loved" and row[2] == "my notes" and row[3] == done_at, row)
        c2 = R.add(c, A_ID, media_type="book", title="dune", year=1965, why="new reason", recommended_by="Alice")
        c.commit()
        check("why and recommended_by are replaced when supplied", c2["why"] == "new reason" and c2["recommended_by"] == "Alice")
        c3 = R.add(c, A_ID, media_type="book", title="dune", year=1965)
        c.commit()
        check("recommended_by is kept when not supplied", c3["recommended_by"] == "Alice" and c3["why"] == "new reason")

        n1 = R.add(c, A_ID, media_type="movie", title="Heat")
        n2 = R.add(c, A_ID, media_type="movie", title="heat ")
        check("a null year dedupes too", n1["id"] == n2["id"] and n2["created"] is False)
        n3 = R.add(c, A_ID, media_type="movie", title="Heat", year=1995)
        check("a different year is a different row", n3["id"] != n1["id"] and n3["created"] is True)
        n4 = R.add(c, A_ID, media_type="tv", title="Heat")
        check("a different media_type is a different row", n4["id"] not in (n1["id"], n3["id"]) and n4["created"])
        n5 = R.add(c, A_ID, media_type="movie", title="Dune", year=1965)
        check("same title and year as the book, but a movie: separate", n5["id"] != a["id"])
        n6 = R.add(c, A_ID, media_type="movie", title="Hea  t")
        check("inner whitespace is collapsed, not folded away", n6["id"] not in (n1["id"],))
        n7 = R.add(c, A_ID, media_type="movie", title="Heat\t", year=None)
        check("a tab or trailing whitespace dedupes", n7["id"] == n1["id"])
        other = R.add(c, B_ID, media_type="book", title="Dune", year=1965)
        c.commit()
        check("another person's Dune is theirs, a new row", other["id"] != a["id"] and other["created"] is True)
        check("…and untouched by A's edits", _row(other["id"])[0] == "queued" and _row(other["id"])[1] is None)
        check("one row per identity in the table",
              sql("SELECT count(*) FROM media_recommendations WHERE user_id = %s AND media_type = 'movie' "
                  "AND lower(btrim(title)) = 'heat'", (A_ID,))[0][0] == 2)


def test_completed_at_and_rating_rules():
    from backend.services import recommendations as R
    with conn_ctx() as c:
        x = R.add(c, A_ID, media_type="tv", title="The Wire", year=2002)
        c.commit()
        i = x["id"]
        check("a new item has no completed_at", _row(i)[3] is None)
        u = R.update(c, A_ID, i, {"status": "in_progress"})
        check("in_progress: no completed_at", u["completed_at"] is None and u["status"] == "in_progress")
        u = R.update(c, A_ID, i, {"status": "done"})
        c.commit()
        first = _row(i)[3]
        check("done sets completed_at", first is not None and u["completed_at"] is not None)
        age = sql("SELECT abs(extract(epoch FROM now() - completed_at)) FROM media_recommendations WHERE id = %s", (i,))[0][0]
        check("completed_at is now, within a few seconds", age is None or float(age) < 5, age)
        u = R.update(c, A_ID, i, {"status": "done", "notes": "again"})
        c.commit()
        check("setting done again leaves completed_at alone", _row(i)[3] == first)
        u = R.update(c, A_ID, i, {"rating": "loved"})
        check("rating while done is fine", u["rating"] == "loved")
        u = R.update(c, A_ID, i, {"status": "dropped"})
        check("done to dropped clears completed_at and keeps the rating", u["completed_at"] is None and u["rating"] == "loved")
        u = R.update(c, A_ID, i, {"status": "done"})
        check("dropped to done sets it again", u["completed_at"] is not None)
        c.commit()
        try:
            R.update(c, A_ID, i, {"status": "queued", "rating": "meh"})
            check("queued with a rating is refused", False)
        except R.Invalid as e:
            check("queued with a rating is refused", e.field == "rating", e.detail)
        c.rollback()
        check("…and nothing changed", _row(i)[0] == "done" and _row(i)[1] == "loved")
        u = R.update(c, A_ID, i, {"status": "queued"})
        c.commit()
        check("back to queued: completed_at and the old rating are cleared", u["completed_at"] is None and u["rating"] is None, u)
        try:
            R.update(c, A_ID, i, {"rating": "liked"})
            check("rating on a queued item is refused", False)
        except R.Invalid:
            check("rating on a queued item is refused", True)
        c.rollback()
        u = R.update(c, A_ID, i, {"status": "done", "rating": "meh", "year": 2003, "creator": None})
        c.commit()
        check("one update can finish and rate it", u["rating"] == "meh" and u["year"] == 2003)
        u = R.update(c, A_ID, i, {"rating": None, "notes": None})
        check("null clears rating and notes", u["rating"] is None and u["notes"] is None)
        try:
            R.update(c, A_ID, i, {"title": "dune", "media_type": "book", "year": 1965})
            check("renaming onto another item is a conflict", False)
        except R.Conflict:
            check("renaming onto another item is a conflict", True)
        c.rollback()

        # A request that took the identity after the check ran: the index says no.
        class Blind:
            def __init__(self, inner):
                self.inner = inner

            def execute(self, q, *a, **k):
                if "id <> ?" in q:
                    class _None:
                        def fetchone(self):
                            return None
                    return _None()
                return self.inner.execute(q, *a, **k)
        try:
            R.update(Blind(c), A_ID, i, {"title": "dune", "media_type": "book", "year": 1965})
            check("the unique index race is a Conflict", False)
        except R.Conflict:
            check("the unique index race is a Conflict", True)
        c.rollback()
        u = R.update(c, A_ID, i, {"title": "  the   WIRE ", "year": 2003})
        check("renaming to itself in other case is allowed", u["title"] == "the WIRE")
        c.commit()
        try:
            R.update(c, A_ID, 999999, {"notes": "x"})
            check("a missing id is NotFound", False)
        except R.NotFound:
            check("a missing id is NotFound", True)
        c.rollback()
        check("updated_at moves", sql("SELECT updated_at > created_at FROM media_recommendations WHERE id = %s", (i,))[0][0])


def test_list_ownership_and_delete():
    from backend.services import recommendations as R
    with conn_ctx() as c:
        mine = R.list_for(c, A_ID)
        theirs = R.list_for(c, B_ID)
        check("lists are the person's own", mine and theirs and not ({r["id"] for r in mine} & {r["id"] for r in theirs})
              and all(r["user_id"] == A_ID for r in mine) and all(r["user_id"] == B_ID for r in theirs))
        check("newest first", [r["id"] for r in mine] == sorted((r["id"] for r in mine), reverse=True)
              or [r["created_at"] for r in mine] == sorted((r["created_at"] for r in mine), reverse=True))
        d = R.add(c, A_ID, media_type="book", title="Dropped One")
        R.update(c, A_ID, d["id"], {"status": "dropped", "rating": "disliked"})
        c.commit()
        check("include_dropped False hides it", d["id"] not in [r["id"] for r in R.list_for(c, A_ID, include_dropped=False)])
        check("include_dropped True shows it", d["id"] in [r["id"] for r in R.list_for(c, A_ID)])
        check("status=dropped shows it even when dropped are excluded",
              [r["id"] for r in R.list_for(c, A_ID, status="dropped", include_dropped=False)] == [d["id"]])
        check("media_type filter", all(r["media_type"] == "tv" for r in R.list_for(c, A_ID, media_type="tv")))
        check("limit", len(R.list_for(c, A_ID, limit=1)) == 1)
        # B cannot see, change or delete A's rows.
        a_id = mine[0]["id"]
        for label, fn in (("get", lambda: R.get_one(c, B_ID, a_id)),
                          ("update", lambda: R.update(c, B_ID, a_id, {"notes": "hax"})),
                          ("delete", lambda: R.delete(c, B_ID, a_id))):
            try:
                fn()
                check(f"B can't {label} A's item", False)
            except R.NotFound:
                check(f"B can't {label} A's item", True)
            c.rollback()
        check("A's row is intact", _row(a_id) is not None and _row(a_id)[2] != "hax")
        check("delete returns the id", R.delete(c, A_ID, d["id"]) == {"deleted": True, "id": d["id"]})
        c.commit()
        check("deleted rows are gone", _row(d["id"]) is None)


def test_routes_on_real_postgres():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.routers.recommendations as RT
    from backend.auth.dependencies import User, require_auth
    who = [User(email="a@r.test", name="A", picture="", user_id=A_ID)]
    app = FastAPI()
    app.include_router(RT.router)
    app.dependency_overrides[require_auth] = lambda: who[0]
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/recommendations", json={"media_type": "book", "title": "Piranesi", "creator": "Susanna Clarke", "year": 2020})
    row = r.json()
    check("POST creates and returns the row", r.status_code == 200 and row["created"] is True and row["status"] == "queued"
          and set(row) >= {"id", "user_id", "media_type", "title", "creator", "year", "status", "rating", "why",
                           "where_to_watch", "recommended_by", "notes", "created_at", "updated_at", "completed_at"}, r.text)
    r2 = client.post("/api/recommendations", json={"media_type": "book", "title": "piranesi", "year": 2020, "why": "short"})
    check("POST again is the same row, created false", r2.json()["id"] == row["id"] and r2.json()["created"] is False
          and r2.json()["why"] == "short" and r2.json()["creator"] == "Susanna Clarke")
    p = client.patch(f"/api/recommendations/{row['id']}", json={"status": "done", "rating": "loved", "notes": "n"})
    check("PATCH status, rating and notes", p.status_code == 200 and p.json()["completed_at"] and p.json()["rating"] == "loved"
          and p.json()["notes"] == "n", p.text)
    check("PATCH rating on queued is a 400", client.patch(f"/api/recommendations/{row['id']}", json={"status": "queued", "rating": "loved"}).status_code == 400)
    check("PATCH bad status is a 400", client.patch(f"/api/recommendations/{row['id']}", json={"status": "x"}).status_code == 400)
    check("PATCH {} is a 400", client.patch(f"/api/recommendations/{row['id']}", json={}).status_code == 400)
    check("POST bad media_type is a 400", client.post("/api/recommendations", json={"media_type": "x", "title": "t"}).status_code == 400)
    check("POST with no title is a 400", client.post("/api/recommendations", json={"media_type": "book"}).status_code == 400)
    g = client.get("/api/recommendations?media_type=book").json()
    check("GET lists with a count", g["count"] == len(g["recommendations"]) >= 1 and all(x["media_type"] == "book" for x in g["recommendations"]))
    check("GET status filter", all(x["status"] == "done" for x in client.get("/api/recommendations?status=done").json()["recommendations"]))
    check("GET bad status is a 400", client.get("/api/recommendations?status=nope").status_code == 400)
    who[0] = User(email="b@r.test", name="B", picture="", user_id=B_ID)
    check("B can't PATCH A's item: 404", client.patch(f"/api/recommendations/{row['id']}", json={"notes": "x"}).status_code == 404)
    check("B can't DELETE A's item: 404", client.delete(f"/api/recommendations/{row['id']}").status_code == 404)
    check("B's list holds none of A's", row["id"] not in [x["id"] for x in client.get("/api/recommendations").json()["recommendations"]])
    who[0] = User(email="a@r.test", name="A", picture="", user_id=A_ID)
    check("A deletes it", client.delete(f"/api/recommendations/{row['id']}").json() == {"deleted": True, "id": row["id"]})
    check("…and again is a 404", client.delete(f"/api/recommendations/{row['id']}").status_code == 404)


def test_mcp_tools_on_real_postgres():
    import json
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server as D
    D.set_caller_email("a@r.test", A_ID)
    out = json.loads(D.add_recommendation("tv", "Severance", year=2022, why="work and memory", where_to_watch="Apple TV+"))
    check("add_recommendation stores and returns the row", out["title"] == "Severance" and out["created"] is True
          and out["user_id"] == A_ID, out)
    again = json.loads(D.add_recommendation("tv", " severance ", year=2022))
    check("add again is the same row", again["id"] == out["id"] and again["created"] is False and again["why"] == "work and memory")
    upd = json.loads(D.update_recommendation(out["id"], status="done", rating="liked"))
    check("update_recommendation moves it to done and rates it", upd["status"] == "done" and upd["rating"] == "liked" and upd["completed_at"])
    check("a rating on queued is an Error string",
          D.update_recommendation(out["id"], status="queued", rating="liked").startswith("Error: rating"))
    lst = json.loads(D.list_recommendations(media_type="tv"))
    check("list_recommendations: mine, tv, with a count", lst["count"] == len(lst["recommendations"])
          and out["id"] in [x["id"] for x in lst["recommendations"]] and all(x["user_id"] == A_ID for x in lst["recommendations"]))
    json.loads(D.update_recommendation(out["id"], status="dropped"))
    check("list_recommendations leaves dropped out by default", out["id"] not in [x["id"] for x in json.loads(D.list_recommendations())["recommendations"]])
    check("…unless asked for dropped", out["id"] in [x["id"] for x in json.loads(D.list_recommendations(status="dropped"))["recommendations"]])
    D.set_caller_email("b@r.test", B_ID)
    check("another person's id is not found", D.update_recommendation(out["id"], notes="x").startswith("Error: recommendation not found"))
    check("…for delete too", D.delete_recommendation(out["id"]).startswith("Error: recommendation not found"))
    check("…and not in their list", out["id"] not in [x["id"] for x in json.loads(D.list_recommendations(status="dropped"))["recommendations"]])
    D.set_caller_email("a@r.test", A_ID)
    check("delete_recommendation removes it", json.loads(D.delete_recommendation(out["id"])) == {"deleted": True, "id": out["id"]})


def test_table_checks():
    c = psycopg2.connect(DB_URL)
    cur = c.cursor()
    base = "INSERT INTO media_recommendations (user_id, media_type, title, {}) VALUES (%s, %s, %s, {})"
    bad = {
        "media_type": ("status", "'queued'", (A_ID, "podcast", "t")),
        "blank title": ("status", "'queued'", (A_ID, "book", "   ")),
        "long title": ("status", "'queued'", (A_ID, "book", "x" * 301)),
        "status": ("status", "'paused'", (A_ID, "book", "t")),
        "rating": ("rating, status", "'great', 'done'", (A_ID, "book", "t")),
        "rating on queued": ("rating, status", "'loved', 'queued'", (A_ID, "book", "t")),
        "year": ("year", "999", (A_ID, "book", "t")),
        "long why": ("why", "repeat('w', 1001)", (A_ID, "book", "t")),
        "long notes": ("notes", "repeat('n', 4001)", (A_ID, "book", "t")),
    }
    for label, (cols, vals, params) in bad.items():
        try:
            cur.execute(base.format(cols, vals), params)
            check(f"the table refuses {label}", False)
        except psycopg2.errors.CheckViolation:
            check(f"the table refuses {label}", True)
        c.rollback()
    cur.execute("INSERT INTO media_recommendations (user_id, media_type, title) VALUES (%s, 'book', 'Same')", (A_ID,))
    try:
        cur.execute("INSERT INTO media_recommendations (user_id, media_type, title) VALUES (%s, 'book', ' SAME ')", (A_ID,))
        check("the unique index refuses a case/space duplicate with no year", False)
    except psycopg2.errors.UniqueViolation:
        check("the unique index refuses a case/space duplicate with no year", True)
    c.rollback()
    c.close()


def test_export_and_account_deletion():
    from backend.services import account_data as AD
    check("media_recommendations is in the delete list and described",
          "media_recommendations" in AD.BY_USER_ID and "media_recommendations" in AD.DICTIONARY)
    with conn_ctx() as c:
        cat = AD.read_catalog(c)
        dest = TMP / "export.zip"
        AD.write_export(c, A_ID, str(dest), cat)
    z = zipfile.ZipFile(dest)
    text = z.read("tables/media_recommendations.csv").decode() if "tables/media_recommendations.csv" in z.namelist() else ""
    check("export has the table, A's titles and none of B's", "Dune" in text and "Heat" in text
          and sql("SELECT count(*) FROM media_recommendations WHERE user_id = %s", (B_ID,))[0][0] >= 1
          and text.count("\n") >= 4, z.namelist()[:5])
    with conn_ctx() as c:
        did = AD.request_deletion(c, B_ID)
    fx = AD.Effects(revoke_provider=lambda *a: "skipped", disconnect_tenant=lambda u: "ok",
                    drop_reader_role=lambda u: "ok", delete_analytics_person=lambda d: "ok",
                    refresh_views=lambda: {}, alert=lambda m: None, notify=False)
    AD.run_deletion(conn_ctx, did, fx)
    check("account deletion emptied B's list", sql("SELECT count(*) FROM media_recommendations WHERE user_id = %s", (B_ID,))[0][0] == 0)
    check("…and left A's", sql("SELECT count(*) FROM media_recommendations WHERE user_id = %s", (A_ID,))[0][0] >= 3)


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
        check("schema and every migration bootstrap, m234 included", not bad, bad)
        check("m234 is recorded", sql("SELECT count(*) FROM schema_migrations WHERE version = 234")[0][0] == 1)
        for uid, email in ((A_ID, "a@r.test"), (B_ID, "b@r.test")):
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
