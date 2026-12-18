#!/usr/bin/env python3
"""The supplement stack on a real Postgres (HUD-142).

test_supplement_stack.py pins the rules on SQLite. This runs the routes and
the MCP tools against a throwaway database bootstrapped from the code, as a
non-superuser app role (prod's `fulldna` is not a superuser):

  m199      the structured dose columns exist and the version is recorded;
            the (user_id, name) unique index add() names in ON CONFLICT exists
  routes    /api/supplements create, edit, periods and archive write through
            services/supplement_stack and answer as before, with the new
            fields added; a hand-typed dose clears the structured one; bad
            input is 422 and someone else's id 404
  MCP       add_supplement, update_supplement_dose (history kept), pause,
            resume, stop and delete on Postgres, and get_supplements' current
            following them
  scoping   person B's writes can't reach A's supplements and B's reads hold
            none of A's
  idempotent  eight concurrent identical adds write one definition and one
            period

`SUPPLEMENTS_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service). It creates and drops one
database and one role, `hh_supplements_test` / `hh_supplements_app`. Unset
under ./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails, like test_sql_reader_rls.py.

Locally:

  docker run -d --rm --name supp-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55442:5432 postgres:16
  SUPPLEMENTS_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55442/postgres \\
      .venv/bin/python backend/routers/test_supplements_pg.py
  docker stop supp-pg
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import types
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "mcp_server"))

URL = os.environ.get("SUPPLEMENTS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs SUPPLEMENTS_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: SUPPLEMENTS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_supplements_test"
APP_ROLE = "hh_supplements_app"
APP_PASSWORD = "hh-supplements-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: SUPPLEMENTS_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = (f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "supplements-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B = 1401, 1402
TODAY = date(2026, 10, 14)

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _drop():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.execute(f"DROP ROLE IF EXISTS {APP_ROLE}")
    c.close()


def _reset():
    _drop()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with redirect_stdout(log):
        database._get_pool()
    bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and migrations bootstrap as a non-superuser", not bad, bad)


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(APP_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


R = None


def _setup_module():
    global R
    import backend.routers.supplements as _R
    import backend.utils.day as day
    R = _R
    day.today_for = lambda conn, uid: TODAY
    for uid in (A, B):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@supplements.test"), fetch=False)


def user(uid):
    from backend.auth.dependencies import User
    return User(email=f"p{uid}@supplements.test", name="", picture="", user_id=uid)


def status_of(fn, *args, **kwargs):
    from fastapi import HTTPException
    try:
        fn(*args, **kwargs)
        return 200, None
    except HTTPException as e:
        return e.status_code, getattr(e, "code", None)


def create(uid, **body):
    from fastapi import BackgroundTasks
    return R.create_supplement(R.SupplementCreate(**body), BackgroundTasks(), user=user(uid))


IDS: dict = {}


# ─── Tests ────────────────────────────────────────────────────────────────

def test_migration():
    cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns "
                              "WHERE table_name = 'supplement_periods'")}
    want = {"morning_amount", "evening_amount", "dose_unit", "form", "frequency", "end_reason"}
    check("m199's columns exist", want <= cols, want - cols)
    check("m199 is recorded", sql("SELECT 1 FROM schema_migrations WHERE version = 199") == [(1,)])
    def_cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns "
                                  "WHERE table_name = 'supplement_definitions'")}
    want_def = {"kind", "active_ingredients", "target_biomarkers"}
    check("m247's columns exist", want_def <= def_cols, want_def - def_cols)
    check("m247 is recorded", sql("SELECT 1 FROM schema_migrations WHERE version = 247") == [(1,)])
    idx = sql("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_supdef_user_lower_name_unique'")
    check("a unique (user_id, lower(name)) index, whole on a fresh database",
          idx and "UNIQUE" in idx[0][0] and "lower(name)" in idx[0][0] and "WHERE" not in idx[0][0], idx)
    su = sql("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
    check("the app role is not a superuser", su == [(False,)], su)


def test_routes():
    s = create(A, name="Vitamin D3", brand="Thorne", morning_dose="5000 IU", start_date="2026-01-01")
    IDS["d3"] = s.id
    check("create answers as before", s.name == "Vitamin D3" and s.morning_dose == "5000 IU"
          and s.end_date is None and s.period_count == 1, s)
    check("with the new fields added, null for a typed dose", s.dose_unit is None and s.morning_amount is None, s)
    again = create(A, name="vitamin d3", brand="Thorne", morning_dose="5000 IU", start_date="2026-01-01")
    check("a repeated create returns the same period", again.id == s.id and again.period_count == 1, again)
    more = create(A, name="Vitamin D3", morning_dose="2000 IU", start_date="2026-06-01")
    check("the app's create still adds a period to a current supplement (legacy)",
          more.id == s.id and more.period_count == 2, more)

    upd = R.update_supplement(s.id, R.SupplementUpdate(name="Vitamin D3 (Thorne)", morning_dose="4000 IU"),
                              __import__("fastapi").BackgroundTasks(), user=user(A))
    check("PUT renames and edits the latest period in place",
          upd.name == "Vitamin D3 (Thorne)" and upd.morning_dose == "4000 IU" and upd.period_count == 2, upd)

    pid = R.add_period(s.id, R.PeriodCreate(morning_dose="1000 IU", start_date="2025-01-01",
                                            end_date="2025-02-01"), user=user(A))
    check("add_period", pid.morning_dose == "1000 IU" and pid.end_date == "2025-02-01"
          and pid.created_at is not None and pid.end_reason is None, pid)
    ed = R.update_period(s.id, pid.id, R.PeriodCreate(evening_dose="500 IU"), user=user(A))
    check("update_period edits only what was sent", ed.morning_dose == "1000 IU" and ed.evening_dose == "500 IU", ed)
    listed = R.list_periods(s.id, user=user(A))
    check("list_periods carries the new fields", len(listed) == 3 and hasattr(listed[0], "dose_unit"), listed)
    R.delete_period(s.id, pid.id, user=user(A))
    check("delete_period", len(R.list_periods(s.id, user=user(A))) == 2)

    for label, fn, args in (
            ("a 121-character name", create, (A,)),
            ("notes over 500", create, (A,)),
            ("a 1999 start", create, (A,))):
        kw = {"a 121-character name": {"name": "x" * 121},
              "notes over 500": {"name": "Zinc", "notes": "n" * 501},
              "a 1999 start": {"name": "Zinc", "start_date": "1999-12-31"}}[label]
        check(f"422 for {label}", status_of(fn, *args, **kw) == (422, "invalid"))
    check("422 for an end before the start",
          status_of(R.update_period, s.id, R.list_periods(s.id, user=user(A))[0].id,
                    R.PeriodCreate(end_date="2001-01-01"), user=user(A)) == (422, "invalid"))
    check("nothing called Zinc was written", sql("SELECT COUNT(*) FROM supplement_definitions WHERE name = 'Zinc'")
          == [(0,)])

    gone = create(A, name="Mistake")
    check("delete archives", R.delete_supplement(gone.id, user=user(A)) == {"status": "archived"}
          and sql("SELECT archived_at IS NOT NULL FROM supplement_definitions WHERE id = %s", (gone.id,)) == [(True,)])
    check("and it leaves the list", gone.id not in [x.id for x in R.list_supplements("all", user=user(A))])

    # New endpoints: kind, stop, resume, context, impact, merge
    rx = create(
        A, name="Rosuvastatin", kind="prescription", evening_dose="5 mg",
        form="tablet", frequency="daily", start_date="2026-01-01",
        active_ingredients=[R.ActiveIngredient(name="Rosuvastatin", amount=5, unit="mg")],
        target_biomarkers=["Apolipoprotein B"],
    )
    check("create preserves kind, form, active_ingredients, target_biomarkers",
          rx.kind == "prescription" and rx.form == "tablet"
          and len(rx.active_ingredients) == 1 and rx.target_biomarkers == ["Apolipoprotein B"], rx)
    stopped = R.stop_supplement_route(
        rx.id, R.StopSupplementRequest(end_date="2026-10-01", reason="paused", notes="travel"), user=user(A)
    )
    check("stop route closes period with end_reason", stopped.end_date == "2026-10-01" and stopped.end_reason == "paused", stopped)
    resumed = R.resume_supplement_route(
        rx.id, R.ResumeSupplementRequest(start_date="2026-10-10", evening_dose="10 mg"), user=user(A)
    )
    check("resume route opens a new period with hand-typed dose",
          resumed.end_date is None and resumed.period_count == 2 and resumed.evening_dose == "10 mg", resumed)
    check("resume on an already-active supplement with dose is refused (409)",
          status_of(R.resume_supplement_route, rx.id, R.ResumeSupplementRequest(evening_dose="20 mg"), user=user(A))[0] == 409)
    changed = R.change_dose_route(
        rx.id,
        R.ChangeDoseRequest(end_current="2026-10-13", start_next="2026-10-14", evening_dose="15 mg", notes="titrate"),
        user=user(A),
    )
    check("change-dose route atomically closes old period and opens new one",
          changed.period_count == 3 and changed.evening_dose == "15 mg", changed)

    ctx = R.get_supplements_context(user=user(A))
    check("context returns expected keys",
          {"dna_matches", "intake_tips", "overlaps", "blood_draw_dates"} <= set(ctx), ctx)
    imp = R.get_supplement_impact(rx.id, user=user(A))
    check("impact returns expected keys",
          {"biomarkers", "available_biomarkers", "dna_matches", "intake_tip", "side_effects"} <= set(imp), imp)

    dup = create(A, name="Rosuvastatin Dup", evening_dose="10 mg", start_date="2025-01-01", end_date="2025-12-01")
    merged = R.merge_supplement_route(rx.id, R.MergeSupplementRequest(source_id=dup.id), user=user(A))
    check("merge combines periods onto target and archives duplicate",
          merged.period_count == 4
          and sql("SELECT archived_at IS NOT NULL FROM supplement_definitions WHERE id = %s", (dup.id,)) == [(True,)], merged)
    check("B's impact on A's supplement is 404", status_of(R.get_supplement_impact, rx.id, user=user(B))[0] == 404)
    check("B's stop on A's supplement is 404",
          status_of(R.stop_supplement_route, rx.id, R.StopSupplementRequest(reason="stopped"), user=user(B))[0] == 404)
    b_supp = create(B, name="B Vitamin", morning_dose="100 mg", start_date="2026-01-01")
    check("B cannot merge A's supplement into B's",
          status_of(R.merge_supplement_route, b_supp.id, R.MergeSupplementRequest(source_id=rx.id), user=user(B))[0] == 404)


def test_route_scoping():
    sid = IDS["d3"]
    p = R.list_periods(sid, user=user(A))[0].id
    from fastapi import BackgroundTasks
    for label, fn, args in (
            ("PUT", R.update_supplement, (sid, R.SupplementUpdate(name="B's now"), BackgroundTasks())),
            ("DELETE", R.delete_supplement, (sid,)),
            ("add_period", R.add_period, (sid, R.PeriodCreate(morning_dose="x"))),
            ("update_period", R.update_period, (sid, p, R.PeriodCreate(morning_dose="x"))),
            ("delete_period", R.delete_period, (sid, p)),
            ("GET", R.get_supplement, (sid,))):
        check(f"B's {label} on A's supplement is 404", status_of(fn, *args, user=user(B))[0] == 404)
    R.reorder_supplements([sid], user=user(B))
    a = R.get_supplement(sid, user=user(A))
    check("A's supplement is untouched", a.name == "Vitamin D3 (Thorne)" and a.archived_at is None
          and a.period_count == 2, a)


def _mcp(uid):
    import dna_server as D
    D.DATABASE_URL = APP_URL
    if D._pg_conn is None:
        D._pg_conn = None
    D.current_user_id = lambda: uid
    D._local_today = lambda: TODAY
    return D


def test_mcp_tools_on_postgres():
    D = _mcp(A)
    out = json.loads(D.add_supplement("Magnesium glycinate", dose_amount=200, dose_unit="mg", timing="evening",
                                      start_date="2026-09-01", form="capsule"))
    mid = out["id"]
    check("add_supplement", out["created"] and out["current_period"]["evening_dose"] == "200 mg"
          and isinstance(out["current_period"]["evening_amount"], float), out)
    check("a repeat: created false", json.loads(D.add_supplement(
        "magnesium glycinate", dose_amount=200, dose_unit="mg", timing="evening", start_date="2026-09-01",
        form="capsule"))["created"] is False)
    out = json.loads(D.update_supplement_dose(mid, dose_amount=400))
    old = [p for p in out["periods"] if p["end_date"]]
    check("update_supplement_dose keeps history on Postgres",
          out["period_count"] == 2 and old and old[0]["evening_dose"] == "200 mg"
          and old[0]["end_date"] == "2026-10-13" and old[0]["end_reason"] == "dose_change"
          and out["current_period"]["evening_dose"] == "400 mg"
          and out["current_period"]["start_date"] == "2026-10-14", out)
    cur = {s["name"] for s in json.loads(D.get_supplements("current"))["supplements"]}
    check("get_supplements: current", "Magnesium glycinate" in cur, cur)
    out = json.loads(D.pause_supplement(mid))
    check("pause_supplement", not out["is_current"], out)
    cur = {s["name"] for s in json.loads(D.get_supplements("current"))["supplements"]}
    check("get_supplements: not current once paused", "Magnesium glycinate" not in cur, cur)
    D._local_today = lambda: TODAY + timedelta(days=2)
    out = json.loads(D.resume_supplement(mid))
    check("resume_supplement at the last dose", out["is_current"]
          and out["current_period"]["evening_dose"] == "400 mg", out)
    out = json.loads(D.stop_supplement(mid, notes="SECRET-why"))
    check("stop_supplement", not out["is_current"] and out["latest_period"]["end_reason"] == "stopped", out)
    cur = {s["name"] for s in json.loads(D.get_supplements("current"))["supplements"]}
    check("get_supplements('current') excludes it once stopped (QA 6)", "Magnesium glycinate" not in cur, cur)
    out = json.loads(D.update_supplement_details(mid, notes="evening only"))
    check("update_supplement_details", out["notes"] == "evening only", out)
    out = json.loads(D.delete_supplement(mid))
    check("delete_supplement archives", out["archived"]
          and sql("SELECT archived_at IS NOT NULL FROM supplement_definitions WHERE id = %s", (mid,)) == [(True,)])
    D._local_today = lambda: TODAY

    view = json.loads(D.get_supplements("all"))
    check("get_supplements periods carry the structured dose",
          any("dose_unit" in p for s in view["supplements"] for p in s["periods"]), view)

    D = _mcp(B)
    for label, res in (("update_supplement_dose", D.update_supplement_dose(IDS["d3"], dose_amount=1, dose_unit="mg")),
                       ("stop_supplement", D.stop_supplement(IDS["d3"])),
                       ("delete_supplement", D.delete_supplement(IDS["d3"])),
                       ("update_supplement_details", D.update_supplement_details(IDS["d3"], name="mine"))):
        check(f"B's {label} on A's id is not found", res.startswith("Error: supplement not found"), res)
    blob = D.get_supplements("all")
    check("B's reads hold none of A's", "Vitamin D3" not in blob and "Magnesium" not in blob, blob[:200])
    D._pg_conn.close()
    D._pg_conn = None


def test_concurrent_adds():
    from backend import database
    from backend.services import supplement_stack as S
    results, errors = [], []
    barrier = threading.Barrier(8)

    def tap():
        try:
            barrier.wait()
            with database.get_db_context() as conn:
                period = S.structured_dose({"dose_amount": 3, "dose_unit": "g"})
                period.update(start_date=TODAY, end_date=None)
                results.append(S.add(conn, A, name="Creatine", period=period, today=TODAY))
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
    threads = [threading.Thread(target=tap) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    check("concurrent adds: no errors", not errors, errors)
    check("one definition", sql("SELECT COUNT(*) FROM supplement_definitions WHERE user_id = %s AND name = 'Creatine'",
                                (A,)) == [(1,)])
    check("one period", sql("SELECT COUNT(*) FROM supplement_periods p JOIN supplement_definitions d "
                            "ON d.id = p.definition_id WHERE d.user_id = %s AND d.name = 'Creatine'", (A,)) == [(1,)])
    check("one created, the rest returned it", sum(r["created"] for r in results) == 1
          and len({r["id"] for r in results}) == 1, results)


def test_concurrent_adds_differing_by_case():
    from backend import database
    from backend.services import supplement_stack as S
    names = ["Glycine", "glycine", "GLYCINE", "Glycine "] * 2
    results, errors = [], []
    barrier = threading.Barrier(len(names))

    def tap(name):
        try:
            barrier.wait()
            with database.get_db_context() as conn:
                period = S.structured_dose({"dose_amount": 3, "dose_unit": "g"})
                period.update(start_date=TODAY, end_date=None)
                results.append(S.add(conn, A, name=name, period=period, today=TODAY))
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
    threads = [threading.Thread(target=tap, args=(n,)) for n in names]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    check("adds differing only by case: no errors (security 2)", not errors, errors)
    check("one entry", sql("SELECT COUNT(*) FROM supplement_definitions WHERE user_id = %s "
                           "AND lower(name) = 'glycine'", (A,)) == [(1,)])
    check("one period", sql("SELECT COUNT(*) FROM supplement_periods p JOIN supplement_definitions d "
                            "ON d.id = p.definition_id WHERE d.user_id = %s AND lower(d.name) = 'glycine'",
                            (A,)) == [(1,)])
    check("another person may have the same name", create(B, name="GLYCINE").name == "GLYCINE")


def test_m199_with_names_that_already_collide():
    """A database where one person already has 'Taurine' and 'taurine' (the
    exact-name index allowed it): m199 must still build, leave both rows as
    they are, and hold new writes to the rule."""
    import importlib
    m199 = importlib.import_module("backend.migrations.m199_supplement_period_dose")
    sql("DROP INDEX idx_supdef_user_lower_name_unique", fetch=False)
    first = sql("INSERT INTO supplement_definitions (user_id, name) VALUES (%s, 'Taurine') RETURNING id", (A,))[0][0]
    second = sql("INSERT INTO supplement_definitions (user_id, name) VALUES (%s, 'taurine') RETURNING id", (A,))[0][0]
    from backend import database
    out = io.StringIO()
    with database.get_db_context() as conn, redirect_stdout(out):
        m199.migrate(conn)
    printed = out.getvalue()
    idx = sql("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_supdef_user_lower_name_unique'")
    import re
    where = idx[0][0].split(" WHERE ", 1)[1] if idx and " WHERE " in idx[0][0] else ""
    left_out = {int(x) for x in re.findall(r"\d+", where)}
    check("the index builds, leaving only the later duplicate out, by id",
          "lower(name)" in idx[0][0] and left_out == {second}, idx)
    check("it prints counts, never a name", "1 case-insensitive name group(s), 1 later row(s)" in printed
          and "aurine" not in printed, printed)
    check("both old rows are untouched", sql("SELECT name FROM supplement_definitions WHERE id IN (%s, %s) "
                                             "ORDER BY id", (first, second)) == [("Taurine",), ("taurine",)])
    from psycopg2 import errors as pgerr
    try:
        sql("INSERT INTO supplement_definitions (user_id, name) VALUES (%s, 'TAURINE')", (A,), fetch=False)
        refused = False
    except pgerr.UniqueViolation:
        refused = True
    check("a third casing is refused by the index", refused)
    again = create(A, name="TAURINE", morning_dose="1g")
    check("and the app's add lands on the oldest", again.id == first, again)


def test_more_routes():
    from fastapi import BackgroundTasks
    R.fetch_og_image = lambda url: "https://cdn.example.com/og/l-theanine.png?v=2&w=1200"
    gone = create(A, name="L-Theanine", morning_dose="200mg", category="calm")
    R.delete_supplement(gone.id, user=user(A))
    back = create(A, name="l-theanine", morning_dose="200mg", category="sleep",
                  info_url="https://example.com/l-theanine")
    check("REST create of an archived name revives it (QA 7)",
          back.id == gone.id and back.archived_at is None and back.category == "sleep"
          and back.info_url == "https://example.com/l-theanine"
          and back.image_url == "https://cdn.example.com/og/l-theanine.png?v=2&w=1200", back)
    R.fetch_og_image = lambda url: None

    bare = sql("INSERT INTO supplement_definitions (user_id, name) VALUES (%s, 'Bare') RETURNING id", (A,))[0][0]
    out = R.update_supplement(bare, R.SupplementUpdate(morning_dose="2 capsules", start_date="2026-10-01"),
                              BackgroundTasks(), user=user(A))
    check("a PUT on a supplement with no periods creates the first one",
          out.period_count == 1 and out.morning_dose == "2 capsules" and out.end_date is None, out)
    check("it is current", bare in [x.id for x in R.list_supplements("current", user=user(A))])
    out = R.update_supplement(bare, R.SupplementUpdate(end_date="2026-10-10"), BackgroundTasks(), user=user(A))
    check("a PUT setting end_date takes it out of current",
          out.end_date == "2026-10-10" and bare not in [x.id for x in R.list_supplements("current", user=user(A))]
          and bare in [x.id for x in R.list_supplements("past", user=user(A))], out)

    name_before = R.get_supplement(bare, user=user(A)).name
    check("a PUT whose period part is refused is 422 (QA 4)",
          status_of(R.update_supplement, bare, R.SupplementUpdate(name="Renamed", end_date="2001-01-01"),
                    BackgroundTasks(), user=user(A)) == (422, "invalid"))
    check("and the rename was not saved", R.get_supplement(bare, user=user(A)).name == name_before)

    pid = R.list_periods(bare, user=user(A))[0].id
    from fastapi import HTTPException
    try:
        R.update_period(bare, pid, R.PeriodCreate(), user=user(A))
        got = None
    except HTTPException as e:
        got = (e.status_code, e.detail)
    check("an empty update_period is 400 'no fields to update' (QA 5)", got == (400, "no fields to update"), got)
    check("someone else's is still 404 first",
          status_of(R.update_period, bare, pid, R.PeriodCreate(), user=user(B))[0] == 404)

    mine = [x.id for x in R.list_supplements("all", user=user(A))]
    R.reorder_supplements(list(reversed(mine)), user=user(A))
    check("a person's own reorder works", [x.id for x in R.list_supplements("all", user=user(A))]
          == list(reversed(mine)))


# og:image URLs of the shapes the app has stored (CDN paths, query strings,
# percent-encoding, long signed URLs, unicode paths): none may be dropped.
STORED_IMAGE_URLS = [
    "https://www.thorne.com/media/catalog/product/v/i/vitamin-d-5000.png",
    "https://cdn.shopify.com/s/files/1/0123/4567/products/Mag_Glycinate.jpg?v=1699999999",
    "https://images-na.ssl-images-amazon.com/images/I/71abcDEF%2BgL._AC_SL1500_.jpg",
    "https://m.media-amazon.com/images/I/61xyz.jpg",
    "//cdn.example.com/og.png",
    "/static/og/creatine.png",
    "https://example.com/" + "a" * 1900 + ".png?sig=" + "b" * 100,
    "https://example.com/produits/magnésium.png",
    "http://example.com/og.webp#frag",
]


def test_image_urls_already_stored_are_kept():
    from backend.services import supplement_stack as S
    for u in STORED_IMAGE_URLS:
        check(f"kept: {u[:60]}", S.image_url_or_none(u) == u, S.image_url_or_none(u))
    # And the ones actually in this database, whatever they are.
    for (u,) in sql("SELECT DISTINCT image_url FROM supplement_definitions WHERE image_url IS NOT NULL"):
        check(f"kept (stored): {u[:60]}", S.image_url_or_none(u) == u)
    check("dropped, not an error: whitespace inside, or over 2048",
          S.image_url_or_none("https://x.com/a b.png") is None
          and S.image_url_or_none("https://x.com/" + "a" * 2100) is None)


def test_make_room_never_deletes_on_postgres():
    D = _mcp(A)
    out = json.loads(D.add_supplement("Inositol", dose_amount=2, dose_unit="g"))
    pid = out["current_period"]["id"]
    json.loads(D.delete_supplement(out["id"]))
    back = json.loads(D.add_supplement("inositol", dose_amount=4, dose_unit="g"))
    held = sql("SELECT d.name, d.archived_at IS NOT NULL, d.user_id, p.morning_dose FROM supplement_periods p "
               "JOIN supplement_definitions d ON d.id = p.definition_id WHERE p.id = %s", (pid,))
    check("re-adding a deleted name sets the old period aside, it still exists (security 1)",
          back["revived"] and back["period_count"] == 1 and held
          and held[0][0].startswith("Inositol (set aside") and held[0][1] is True and held[0][2] == A
          and held[0][3] == "2 g", held)
    D._pg_conn.close()
    D._pg_conn = None


def _run():
    _reset()
    try:
        _bootstrap()
        _setup_module()
        for name, fn in list(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(name)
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
        except Exception:
            pass
        try:
            import dna_server as D
            if D._pg_conn is not None:
                D._pg_conn.close()
        except Exception:
            pass
        _drop()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
