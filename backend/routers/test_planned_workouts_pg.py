#!/usr/bin/env python3
"""Planned workouts on a real Postgres (HUD-355).

mcp_server/test_planned_workouts.py pins the service on SQLite. This runs the
real routes, MCP tools and SQL against a throwaway database bootstrapped from
the code (so m231 is exercised), as a non-superuser app role:

  * Claude's bench day is created over MCP, plan_json comes back as JSON, and
    the plan shows as today's plan on /home (and not a past or future one)
  * the plan is in the workouts list, dated, status planned, no start time;
    past and future plans are on no home card
  * a plan contributes NOTHING to any summary, total, history, chart, diary
    payload, freshness probe or training load: every number is the same
    before and after
  * REST: Start, a check auto-starting, the checkbox copying targets, edits
    surviving, uncheck, then Finish pruning unchecked sets and empty exercises
    with plan_json intact, a real duration and recomputed calories
  * Finish prunes only workouts that came from a plan
  * another person's id gets a 404 on every route and tool

`PLANNED_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service; locally scripts/pg-suite.sh).
Unset under ./scripts/test.sh it reports and exits 0; unset anywhere else it
fails, like test_sql_reader_rls.py.

    docker run -d --rm --name pl-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55442:5432 postgres:16
    PLANNED_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55442/postgres \\
        .venv/bin/python backend/routers/test_planned_workouts_pg.py
    docker stop pl-pg
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import types
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "mcp_server"))

URL = os.environ.get("PLANNED_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs PLANNED_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: PLANNED_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_planned_test"
APP_ROLE = "hh_planned_app"
APP_PASSWORD = "hh-planned-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: PLANNED_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = (f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "planned-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B = 1301, 1302
LDN = ZoneInfo("Europe/London")
NY = ZoneInfo("America/New_York")
TODAY = datetime.now(LDN).date()
YDAY = TODAY - timedelta(days=1)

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
    # Prod's shape: the app is not a superuser.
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


# ─── Helpers ──────────────────────────────────────────────────────────────

CUR = [A]
W = None
D = None
BENCH, ROW, BIKE, CURL = "Bench Press (Barbell)", "Bent Over One Arm Row (Dumbbell)", "Assault Bike", "Cable Curl"
IDS: dict = {}


def user(uid):
    from backend.auth.dependencies import User
    return User(email=f"p{uid}@planned.test", name="", picture="", user_id=uid)


def _setup_module():
    global W, D
    import backend.routers.workouts as _W
    import dna_server as _D
    W, D = _W, _D
    W.today_for = lambda conn, uid: TODAY
    W.zone_now = lambda conn, uid: LDN
    D.DATABASE_URL = APP_URL
    D._pg_conn = None
    D.current_user_id = lambda: CUR[0]
    D._local_today = lambda: TODAY
    D._zone_now = lambda: "Europe/London"
    D._local_tz_name = lambda day=None: "Europe/London"


def as_user(uid):
    CUR[0] = uid
    return user(uid)


def mcp(fn, *a, **kw):
    out = fn(*a, **kw)
    try:
        return json.loads(out)
    except ValueError:
        return out


def fixture():
    def n(name, sets, **kw):
        return {"exercise_name": name, "new_exercise": True, "sets": sets, **kw}
    return {
        "name": "Sample session", "notes": "Sample plan note.",
        "exercises": [
            n(BENCH, [{"set_type": "warmup", "target_weight_kg": w, "target_reps": r}
                      for w, r in ((10, 10), (20, 5), (25, 3), (35, 1))]
              + [{"target_weight_kg": 40, "target_reps": 3, "target_rpe": 8}]
              + [{"target_weight_kg": 30, "target_reps": 6}] * 3, notes="Sample exercise note."),
            n(ROW, [{"target_weight_kg": 12, "target_reps": 10}] * 3),
            n(CURL, [{"target_reps": 12}] * 3),
            n(BIKE, [{"target_duration_seconds": 20}] * 10),
        ],
    }


def create(day=None, uid=None):
    if uid is not None:
        as_user(uid)
    spec = fixture()
    return mcp(D.create_planned_workout, spec["name"], spec["exercises"], day, spec["notes"])


def seed_history(uid):
    """A finished session two days ago with real numbers, so every total has something to move."""
    start = _at(TODAY - timedelta(days=2), "07:00")
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, end_time, duration_seconds, timezone, "
              "status, calories) VALUES (%s, 'Real session', %s, %s, 3600, 'Europe/London', 'completed', 300) "
              "RETURNING id", (uid, start, start + timedelta(hours=1)))[0][0]
    for i, (ex, w, r) in enumerate(((BENCH, 90, 5), (BENCH, 90, 5), (ROW, 30, 10)), start=1):
        sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps, "
            "completed_at) VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)", (wid, uid, ex, i, w, r, start),
            fetch=False)
    return wid


def _at(day, hhmm, tz=LDN):
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=tz)


def numbers(uid):
    """Everything that sums, counts or charts workouts, as JSON, for one person."""
    from backend.database import get_db_context
    from backend.routers import diary
    from backend.services import life_insights
    u = as_user(uid)
    out = {}
    out["summary"] = W.get_workout_summary(user=u)
    out["exercises"] = W.get_exercises(search=None, limit=100, user=u)
    out["history"] = W.get_exercise_history(BENCH, limit=50, user=u)
    out["progress"] = W.get_exercise_progress(BENCH, user=u)
    out["recent"] = W.get_recent_workouts(days=30, user=u)
    out["weekly"] = W.get_weekly_stats(weeks=12, user=u)
    out["monthly"] = W.get_monthly_stats(months=12, user=u)
    out["count"] = W.get_workout_count(start_date=None, end_date=None, source="all", user=u)
    out["previous"] = W.get_previous_sets(0, BENCH, user=u)
    h = W.get_workouts_home(user=u)
    h.pop("planned_today", None)
    out["home"] = h
    m = mcp(D.get_workouts, days=30)
    out["mcp_workouts_summary"] = {k: v for k, v in m["summary"].items() if k != "planned_workouts"}
    out["mcp_workouts_counted"] = [w for w in m["workouts"] if w["status"] != "planned"]
    out["mcp_summary"] = mcp(D.get_workout_summary)
    out["mcp_history"] = mcp(D.get_exercise_history, BENCH)
    out["mcp_exercises"] = mcp(D.list_exercises)
    with get_db_context() as conn:
        out["diary"] = diary._load_day_metrics(conn, uid, TODAY - timedelta(days=2))
        out["diary_today"] = diary._load_day_metrics(conn, uid, TODAY)
        out["fresh"] = life_insights._stream_freshness(conn, uid)
        out["training"] = life_insights._gather_training(conn, uid)
    return json.loads(json.dumps(out, default=str))


def diff(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(set(a) | set(b)) for d in diff(a.get(k), b.get(k), f"{path}.{k}")]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in diff(x, y, f"{path}[{i}]")]
    return [] if a == b else [f"{path}: {str(a)[:60]} != {str(b)[:60]}"]


def sets_of(wid):
    return sql("SELECT id, exercise_name, set_type, weight_kg, reps, rpe, duration_seconds, completed_at, "
               "target_weight_kg, target_reps FROM manual_sets WHERE workout_id = %s ORDER BY set_order, id", (wid,))


def row(wid):
    return sql("SELECT status, start_time, end_time, duration_seconds, calories, plan_json, plan_date "
               "FROM manual_workouts WHERE id = %s", (wid,))[0]


def code(fn, *a, **kw):
    from fastapi import HTTPException
    try:
        fn(*a, **kw)
        return 200
    except HTTPException as e:
        return e.status_code


# ─── Tests ────────────────────────────────────────────────────────────────

def test_migration():
    cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns "
                              "WHERE table_name IN ('manual_workouts', 'manual_sets')")}
    for c in ("plan_json", "plan_date", "target_weight_kg", "target_reps", "target_rpe",
              "target_duration_seconds", "target_distance_meters", "completed_at"):
        check(f"column {c} exists", c in cols)
    typ = sql("SELECT data_type FROM information_schema.columns WHERE table_name = 'manual_workouts' "
              "AND column_name = 'plan_json'")
    check("plan_json is jsonb", typ == [("jsonb",)], typ)
    check("start_time is still NOT NULL", sql(
        "SELECT is_nullable FROM information_schema.columns WHERE table_name = 'manual_workouts' "
        "AND column_name = 'start_time'") == [("NO",)])
    check("m231 is recorded", sql("SELECT 1 FROM schema_migrations WHERE version = 231") == [(1,)])


def test_migration_is_rerun_safe_with_rows():
    from backend.database import get_db_context
    from backend.migrations import m231_planned_workouts as m231
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status, plan_json, plan_date) "
              "VALUES (%s, 'Pre-existing plan', now(), 'Europe/London', 'planned', %s, %s) RETURNING id",
              (A, json.dumps({"name": "keep me"}), TODAY))[0][0]
    sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, target_weight_kg, "
        "target_reps) VALUES (%s, %s, 'Squat', 1, 'working', 100, 5)", (wid, A), fetch=False)
    snap = lambda: (sql("SELECT * FROM manual_workouts WHERE id = %s", (wid,)),  # noqa: E731
                    sql("SELECT * FROM manual_sets WHERE workout_id = %s", (wid,)),
                    sql("SELECT indexname FROM pg_indexes WHERE tablename = 'manual_workouts' ORDER BY 1"))
    before = snap()
    for _ in range(2):
        with get_db_context() as conn:
            m231.migrate(conn)
            conn.commit()
    check("m231 run twice over existing rows changes nothing", snap() == before)
    sql("DELETE FROM manual_workouts WHERE id = %s", (wid,), fetch=False)


def test_plans_move_no_number():
    seed_history(A)
    seed_history(B)
    before = numbers(A)
    before_b = numbers(B)
    check("the history is real (the numbers are not empty)",
          before["summary"]["total_sets"] == 3 and before["summary"]["total_volume"] == 1200
          and before["mcp_summary"]["manual"]["total_sets"] == 3, before["summary"])
    out = create(uid=A)
    check("MCP create on Postgres", out.get("saved") is True and out["workout"]["status"] == "planned", out)
    IDS["plan"] = wid = out["workout"]["id"]
    check("B's numbers did not move when A planned", not diff(before_b, numbers(B)))
    nb = create(uid=B)
    check("B can plan too", nb.get("saved") is True, nb)
    IDS["b_plan"] = nb["workout"]["id"]
    as_user(A)
    w = out["workout"]
    check("plan_json comes back as JSON, not a Python repr", isinstance(w["plan_json"], dict)
          and w["plan_json"]["exercises"][0]["sets"][4]["target_rpe"] == 8, w["plan_json"])
    check("plan_date is a string, start_time null", w["plan_date"] == TODAY.isoformat() and w["start_time"] is None, w)
    check("24 set rows (8 + 3 + 3 + 10), none completed",
          len(sets_of(wid)) == 24 and not any(r[7] for r in sets_of(wid)), len(sets_of(wid)))
    # another planned workout, for a future day, and a stale one dated yesterday
    IDS["future"] = create((TODAY + timedelta(days=3)).isoformat())["workout"]["id"]
    sql("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status, plan_json, plan_date) "
        "VALUES (%s, 'Old plan', %s, 'Europe/London', 'planned', '{}', %s) RETURNING id",
        (A, _at(YDAY, "00:00"), YDAY))
    after = numbers(A)
    d = diff(before, after)
    check("every total, history, chart, diary payload and probe is unchanged by three plans", not d, d[:6])
    d = diff(before_b, numbers(B))
    check("the other person's numbers never moved: not by B's own plan, not by A's three", not d, d[:6])
    sql("DELETE FROM manual_workouts WHERE id = %s", (IDS.pop("b_plan"),), fetch=False)   # B has no plan for the tenancy tests below
    as_user(A)


def test_home_shows_only_todays_plan():
    u = as_user(A)
    h = W.get_workouts_home(user=u)
    pt = h["planned_today"][0]
    check("today's plan is the one made today", pt["id"] == IDS["plan"] and pt["name"] == "Sample session", pt)
    check("exercise_count 4, set_count counts working sets only: 4 + 3 + 3 + 10 = 20",
          (pt["exercise_count"], pt["set_count"]) == (4, 20), pt)
    check("the future and the past-dated plans are not on the card", len(h["planned_today"]) == 1)
    check("a plan is not a session, not 'active', not recent",
          IDS["plan"] not in [int(r["id"]) for r in h["recent"]] and h["active"] is None
          and not h["today"]["sessions"], h)
    check("someone else has no plan", W.get_workouts_home(user=as_user(B))["planned_today"] == [])
    only = 1399
    sql("INSERT INTO users (id, email) VALUES (%s, %s)", (only, "p1399@planned.test"), fetch=False)
    create(uid=only)
    h = W.get_workouts_home(user=as_user(only))
    check("a person with only a plan has_any == False (nothing trained)", h["has_any"] is False
          and len(h["planned_today"]) == 1, h)
    as_user(A)


def test_the_list_has_planned_dated_and_untimed():
    u = as_user(A)
    rows = W.get_workouts(limit=50, offset=0, start_date=None, end_date=None, source="all",
                          activity_type=None, q=None, user=u)
    planned = [r for r in rows if r["status"] == "planned"]
    check("three planned rows, with status", len(planned) == 3, [r["status"] for r in rows])
    fut = next(r for r in planned if r["id"] == str(IDS["future"]))
    check("the future plan carries its date, no start time, counts", fut["date"] == (TODAY + timedelta(days=3)).isoformat()
          and fut["start_time"] is None and fut["set_count"] == 20 and fut["exercise_count"] == 4
          and fut["total_volume"] is None and fut["calories"] is None, fut)
    check("the real session is still listed once", sum(1 for r in rows if r["name"] == "Real session") == 1)
    check("the response model accepts them", all(W.UnifiedWorkout(**r) for r in rows))
    rows = W.get_workouts(limit=50, offset=0, start_date=None, end_date=None, source="all",
                          activity_type=None, q="bench", user=u)
    check("search finds a plan by name or exercise (the empty 'Old plan' is not a match)",
          len([r for r in rows if r["status"] == "planned"]) == 2)
    rows = W.get_workouts(limit=50, offset=0, start_date=None, end_date=None, source="strong",
                          activity_type=None, q=None, user=u)
    check("a source filter that excludes manual excludes plans", not [r for r in rows if r["status"] == "planned"])
    b = W.get_workouts(limit=50, offset=0, start_date=None, end_date=None, source="all", activity_type=None,
                       q=None, user=as_user(B))
    check("B sees none of A's plans", not [r for r in b if r["status"] == "planned"] and "Sample session" not in json.dumps(b))
    as_user(A)
    m = mcp(D.get_workouts, days=30)
    check("MCP get_workouts lists them with status planned and counts none",
          sum(1 for w in m["workouts"] if w["status"] == "planned") == 3
          and m["summary"]["planned_workouts"] == 3 and m["summary"]["total_workouts"] == 1
          and m["summary"]["total_volume_kg"] == 1200, (m["summary"], [(w["id"], w["status"], w["date"]) for w in m["workouts"]]))
    detail = W.get_manual_workout_detail(IDS["plan"], user=as_user(A))
    check("detail/manual: no start time, plan fields, targets on the sets",
          detail["workout"]["start_time"] is None and detail["workout"]["has_plan"] is True
          and detail["workout"]["date"] == TODAY.isoformat()
          and detail["sets"][0]["target_reps"] == 10 and detail["exercises"][0]["notes"] == "Sample exercise note.", detail["workout"])
    as_user(A)


def test_rest_lifecycle():
    wid = IDS["plan"]
    u = as_user(A)
    w = W.get_manual_workout(wid, user=u)
    check("GET /log/{id} on a plan", w.status == "planned" and w.start_time is None and w.has_plan
          and w.plan_date == TODAY.isoformat() and w.plan_json["name"] == "Sample session"
          and w.sets[0].target_weight_kg is not None and w.exercise_notes == {BENCH: "Sample exercise note."}, w.status)
    check("a plan is not the active workout", W.get_active_workout(user=u) is None)
    check("times can't be edited on a plan", code(W.update_workout, wid, W.ManualWorkoutUpdate(start_time="2026-01-01T10:00"), user=u) == 409)
    check("B can't start A's plan", code(W.start_planned_workout, wid, user=as_user(B)) == 404)
    check("B can't check A's set", code(W.update_set, wid, w.sets[0].id, W.ManualSetUpdate(completed=True), user=as_user(B)) == 404)
    check("B can't add to it", code(W.add_set, wid, W.ManualSetCreate(exercise_name=BENCH, reps=1), user=as_user(B)) == 404)
    check("B can't delete its set", code(W.delete_set, wid, w.sets[0].id, user=as_user(B)) == 404)
    check("B can't delete it", code(W.delete_workout, wid, user=as_user(B)) == 404)
    check("B can't finish it", code(W.finish_workout, wid, user=as_user(B)) == 404)
    check("nothing moved", row(wid)[0] == "planned" and not any(s[7] for s in sets_of(wid)))
    u = as_user(A)

    sets = {(s.exercise_name, s.set_order): s for s in w.sets}
    bench = [s for s in w.sets if s.exercise_name == BENCH]
    # The first check auto-starts it and copies the targets.
    r = W.update_set(wid, bench[0].id, W.ManualSetUpdate(completed=True), user=u)
    check("a check copies the targets and stamps completed_at",
          (r.weight_kg, r.reps) == (10, 10) and r.completed_at is not None and r.target_weight_kg == 10, r)
    st = row(wid)
    check("and auto-starts: in_progress, start_time now", st[0] == "in_progress"
          and abs((datetime.now(timezone.utc) - st[1]).total_seconds()) < 60, st[:2])
    check("it is now the active workout", W.get_active_workout(user=u).id == wid)
    check("Start on a started workout is a 409", code(W.start_planned_workout, wid, user=u) == 409)
    for s in bench[1:5]:
        W.update_set(wid, s.id, W.ManualSetUpdate(completed=True), user=u)
    edited = bench[5]
    r = W.update_set(wid, edited.id, W.ManualSetUpdate(weight_kg=32.5, reps=5), user=u)
    check("typing an actual marks it completed", r.completed_at is not None and (r.weight_kg, r.reps) == (32.5, 5), r)
    r = W.update_set(wid, edited.id, W.ManualSetUpdate(completed=True), user=u)
    check("checking after editing keeps the edit", (r.weight_kg, r.reps) == (32.5, 5), r)
    r = W.update_set(wid, edited.id, W.ManualSetUpdate(completed=False), user=u)
    check("unchecking clears completed_at and keeps the actuals",
          r.completed_at is None and (r.weight_kg, r.reps) == (32.5, 5), r)
    r = W.update_set(wid, edited.id, W.ManualSetUpdate(completed=True), user=u)
    check("and checking again re-stamps", r.completed_at is not None)
    for s in [s for s in w.sets if s.exercise_name == ROW][:3]:
        W.update_set(wid, s.id, W.ManualSetUpdate(completed=True), user=u)
    # MCP add_sets during the session fills the next planned row (the first untouched back-off).
    out = mcp(D.add_sets, wid, BENCH, [{"weight_kg": 30, "reps": 6}])
    nxt = [s for s in sets_of(wid) if s[1] == BENCH][6]
    check("MCP add_sets fills the next planned row and marks it completed",
          out.get("updated") is True and (nxt[3], nxt[4]) == (30, 6) and nxt[7] is not None
          and len([s for s in sets_of(wid) if s[1] == BENCH]) == 8, nxt)
    got = W.get_manual_workout(wid, user=u)
    check("and the app sees it on its next fetch", sum(1 for s in got.sets if s.completed_at and s.exercise_name == BENCH) == 8 - 1)
    # Add a set and an exercise mid-session.
    added = W.add_set(wid, W.ManualSetCreate(exercise_name=ROW, weight_kg=27.5, reps=8), user=u)
    check("adding a set mid-session is completed, as before", added.completed_at is not None)
    unchecked_add = W.add_set(wid, W.ManualSetCreate(exercise_name=ROW, completed=False), user=u)
    check("add_set completed false leaves it unchecked", unchecked_add.completed_at is None)

    plan_before = row(wid)[5]
    sql("UPDATE manual_workouts SET start_time = now() - interval '50 minutes' WHERE id = %s", (wid,))
    done = W.finish_workout(wid, user=u)
    check("finished", done.status == "completed", done.status)
    names = {s.exercise_name for s in done.sets}
    check("only checked sets remain; curl and bike (never checked) are gone", names == {BENCH, ROW}, names)
    check("bench: five checked + the edited + the MCP set = 7", len([s for s in done.sets if s.exercise_name == BENCH]) == 7,
          len([s for s in done.sets if s.exercise_name == BENCH]))
    check("every remaining set was checked", all(s.completed_at for s in done.sets))
    got = {(s.set_type, s.target_weight_kg): (s.weight_kg, s.reps) for s in done.sets if s.exercise_name == BENCH}
    check("unedited sets equal their targets", got[("warmup", 35)] == (35, 1) and got[("working", 40)] == (40, 3), got)
    check("the edited one equals the edit", (32.5, 5) in [(s.weight_kg, s.reps) for s in done.sets], got)
    check("duration is start to now (~50 min)", 2900 <= done.duration_seconds <= 3200, done.duration_seconds)
    check("calories recomputed", (done.calories or 0) > 0, done.calories)
    check("the volume is computed from the actuals only", done.total_volume > 0)
    check("curl's exercise had no note; bench's note survives", done.exercise_notes == {BENCH: "Sample exercise note."})
    check("plan_json intact (the whole original plan)", row(wid)[5] == plan_before and len(row(wid)[5]["exercises"]) == 4
          and done.plan_json == row(wid)[5])
    check("a started plan can't be replaced or deleted over MCP",
          "completed" in mcp(D.update_planned_workout, wid, "x", fixture()["exercises"])["error"]
          and "completed" in mcp(D.delete_planned_workout, wid)["error"])
    rows = W.get_workouts(limit=50, offset=0, start_date=None, end_date=None, source="all",
                          activity_type=None, q=None, user=u)
    me = next(r for r in rows if r["id"] == str(wid))
    check("the finished plan is an ordinary completed session in the list", me["status"] == "completed"
          and me["start_time"] is not None
          # Its own start's day, not today: a session ending just after midnight began yesterday (HUD-470).
          and me["date"] == datetime.fromisoformat(me["start_time"].replace("Z", "+00:00")).astimezone(LDN).date().isoformat(), me)
    after = numbers(A)
    check("and now it counts", after["summary"]["total_sets"] > 3, after["summary"])
    summ = dict(sql("SELECT exercise_name, total_sets FROM user_exercise_summary WHERE user_id = %s", (A,)))
    real = dict(sql("SELECT ms.exercise_name, COUNT(*) FROM manual_sets ms JOIN manual_workouts mw "
                    "ON mw.id = ms.workout_id WHERE ms.user_id = %s AND mw.status <> 'planned' "
                    "GROUP BY ms.exercise_name", (A,)))
    check("exercise summary cache rebuilt from the kept sets: pruned exercises are absent",
          CURL not in summ and BIKE not in summ and BENCH in summ and ROW in summ, summ)
    check("... and its set counts are those of the kept sets (history included)",
          all(summ[k] == real[k] for k in (BENCH, ROW)) and summ[BENCH] == 2 + 7, (summ, real))


def test_the_list_dates_a_session_by_its_own_start():
    """At a fixed instant, so a UTC date or an end-time date fails at any hour
    (HUD-470): 23:30 New York is already tomorrow in UTC, and it ends after midnight."""
    start = _at(YDAY, "23:30", NY)
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, end_time, timezone, status) "
              "VALUES (%s, 'Late lift', %s, %s, 'America/New_York', 'completed') RETURNING id",
              (B, start, start + timedelta(minutes=45)))[0][0]
    rows = W.get_workouts(limit=50, offset=0, start_date=None, end_date=None, source="all",
                          activity_type=None, q=None, user=as_user(B))
    me = next(r for r in rows if r["id"] == str(wid))
    check("the list dates a session by its start, in its own timezone", me["date"] == YDAY.isoformat(), me)


def test_finish_leaves_ordinary_sessions_alone():
    u = as_user(A)
    w = W.start_workout(W.ManualWorkoutCreate(name="Plain"), user=u)
    sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
        "SELECT %s, %s, 'Template Squat', g, 'working', 100, 5 FROM generate_series(1, 3) g", (w.id, A), fetch=False)
    sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type) "
        "VALUES (%s, %s, 'Empty Placeholder', 9, 'working')", (w.id, A), fetch=False)
    check("none of the template or placeholder sets has completed_at",
          all(s[7] is None for s in sets_of(w.id)))
    r = W.update_set(w.id, sets_of(w.id)[0][0], W.ManualSetUpdate(completed=False, reps=6), user=u)
    check("completed is ignored on a session that is not from a plan", r.reps == 6 and r.completed_at is None, r)
    done = W.finish_workout(w.id, user=u)
    check("Finish keeps every set of an ordinary session", len(done.sets) == 4 and done.status == "completed"
          and {s.exercise_name for s in done.sets} == {"Template Squat", "Empty Placeholder"}, len(done.sets))
    check("and it has no plan", done.has_plan is False and done.plan_json is None)


def test_start_button():
    wid = create((TODAY + timedelta(days=1)).isoformat(), uid=A)["workout"]["id"]
    u = as_user(A)
    r = W.start_planned_workout(wid, user=u)
    check("POST /log/{id}/start: in_progress with a start time", r.status == "in_progress" and r.start_time is not None
          and len(r.sets) == 24, r.status)
    check("plan kept", r.has_plan and r.plan_json["name"] == "Sample session")
    check("starting an unknown id is a 404", code(W.start_planned_workout, 999999, user=u) == 404)
    check("finishing a started plan with nothing checked is a 409, not an empty completed session",
          code(W.finish_workout, wid, user=u) == 409)
    kept = W.get_manual_workout(wid, user=u)
    check("... and the workout is still in progress with its plan and every set",
          kept.status == "in_progress" and len(kept.sets) == 24 and kept.plan_json is not None, kept.status)
    W.update_set(wid, kept.sets[0].id, W.ManualSetUpdate(completed=True), user=u)
    check("with one set checked, Finish works", W.finish_workout(wid, user=u).status == "completed")


def test_stale_started_plan_goes_back_to_planned():
    from backend.database import get_db_context
    from backend.services.workout_prune import prune_stale_workouts
    wid = create(TODAY.isoformat(), uid=A)["workout"]["id"]
    W.start_planned_workout(wid, user=as_user(A))
    sql("UPDATE manual_workouts SET start_time = now() - interval '8 hours', updated_at = now() - interval '8 hours' "
        "WHERE id = %s", (wid,))
    with get_db_context() as conn:
        closed, deleted = prune_stale_workouts(conn, A)
        conn.commit()
    r = row(wid)
    check("an idle started plan with nothing checked returns to planned, not deleted",
          r[0] == "planned" and (closed, deleted) == (0, 0) and len(sets_of(wid)) == 24, (r[0], closed, deleted))
    check("it is today's plan again", any(p["id"] == wid for p in W.get_workouts_home(user=as_user(A))["planned_today"]))


def test_a_planned_row_is_no_session_to_wiki_or_zone2():
    from fastapi import HTTPException
    from backend.routers import wiki
    wid = create(uid=A)["workout"]["id"]
    try:
        wiki._resolve_workout(f"manual:{wid}", A)
        got = "resolved"
    except HTTPException as e:
        got = e.status_code
    check("a [[workout:manual:id]] chip does not resolve a plan", got == 404, got)
    src = (ROOT / "backend" / "services" / "zone2.py").read_text()
    check("zone 2's imported-workout cover query skips planned rows", "w.status <> 'planned'" in src)
    mcp(D.delete_planned_workout, wid)


def test_the_open_plan_cap():
    from backend.services import planned_workouts as PW
    as_user(B)
    sql("DELETE FROM manual_workouts WHERE user_id = %s AND status = 'planned'", (B,), fetch=False)
    for i in range(PW.MAX_OPEN_PLANNED):
        sql("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status, plan_json, plan_date) "
            "VALUES (%s, %s, now(), 'Europe/London', 'planned', '{}', %s)", (B, f"p{i}", TODAY), fetch=False)
    out = create(uid=B)
    check("the 51st open plan is refused with a clear error",
          out.get("saved") is False and out.get("code") == "too_many_planned" and "50" in out["error"], out)
    check("A is not affected by B's cap", create(uid=A).get("saved") is True)
    sql("DELETE FROM manual_workouts WHERE user_id = %s AND status = 'planned'", (B,), fetch=False)
    as_user(A)


def test_synthetic_plan_end_to_end():
    """A synthetic workout, planned over MCP, worked in the app, finished."""
    u = as_user(A)
    TRI = "Triceps Pushdown (Cable)"
    INC = "Incline Bench Press (Dumbbell)"

    def n(name, sets, **kw):
        return {"exercise_name": name, "new_exercise": True, "sets": sets, **kw}
    exercises = [
        n(BENCH, [{"set_type": "warmup", "target_weight_kg": w, "target_reps": r}
                  for w, r in ((10, 10), (20, 5), (25, 3), (35, 1))]
          + [{"target_weight_kg": 40, "target_reps": 3, "target_rpe": 8}]
          + [{"target_weight_kg": 30, "target_reps": 6}] * 3),
        n(INC, [{"target_reps": 10}] * 3),
        n(ROW, [{"target_weight_kg": 12, "target_reps": 10}] * 3),
        n(TRI, [{"target_reps": 12}] * 3),
        n(BIKE, [{"target_duration_seconds": 20}] * 10),
    ]
    out = mcp(D.create_planned_workout, "Sample session", exercises, TODAY.isoformat(), "Sample plan note.")
    check("planned", out.get("saved") is True and out["workout"]["status"] == "planned", out)
    wid = out["workout"]["id"]
    original = row(wid)[5]
    check("the triceps exercise got its three rows", len([s for s in sets_of(wid) if s[1] == TRI]) == 3)
    def known():
        return {e["exercise_name"] for e in W.get_exercises(search=None, limit=500, user=u)}
    check("not an exercise in the history yet (a plan counts for nothing)", TRI not in known(), known())

    W.start_planned_workout(wid, user=u)
    sql("UPDATE manual_workouts SET start_time = now() - interval '45 minutes' WHERE id = %s", (wid,))
    by = {}
    for s in W.get_manual_workout(wid, user=u).sets:
        by.setdefault(s.exercise_name, []).append(s)
    for s in by[BENCH][:6]:                                   # warmups, the top set, one back-off
        W.update_set(wid, s.id, W.ManualSetUpdate(completed=True), user=u)
    W.update_set(wid, by[BENCH][6].id, W.ManualSetUpdate(weight_kg=32.5, reps=5), user=u)   # edited
    # by[BENCH][7] stays unchecked
    for name in (INC, ROW):
        for s in by[name]:
            W.update_set(wid, s.id, W.ManualSetUpdate(completed=True), user=u)
    for s in by[TRI][:2]:
        W.update_set(wid, s.id, W.ManualSetUpdate(completed=True), user=u)
    # the third triceps set stays unchecked; the bike is never touched
    done = W.finish_workout(wid, user=u)
    check("completed", done.status == "completed", done.status)
    cnt = {k: len([s for s in done.sets if s.exercise_name == k]) for k in {s.exercise_name for s in done.sets}}
    check("only the checked sets remain: bench 7, incline 3, row 3, triceps 2; no bike",
          cnt == {BENCH: 7, INC: 3, ROW: 3, TRI: 2}, cnt)
    check("every kept set is checked", all(s.completed_at for s in done.sets))
    bench = [s for s in done.sets if s.exercise_name == BENCH]
    check("actuals equal targets where unedited",
          [(s.weight_kg, s.reps) for s in bench[:5]] == [(10, 10), (20, 5), (25, 3), (35, 1), (40, 3)]
          and bench[4].rpe == 8 and (bench[5].weight_kg, bench[5].reps) == (30, 6), [(s.weight_kg, s.reps) for s in bench])
    check("the edit is the edit", (bench[6].weight_kg, bench[6].reps) == (32.5, 5)
          and bench[6].target_weight_kg == 30, bench[6])
    check("incline has reps and no weight; row 12 x 10; triceps 12 reps",
          all(s.weight_kg is None and s.reps == 10 for s in done.sets if s.exercise_name == INC)
          and all((s.weight_kg, s.reps) == (12, 10) for s in done.sets if s.exercise_name == ROW)
          and all(s.reps == 12 for s in done.sets if s.exercise_name == TRI))
    check("duration is about 45 minutes", 2650 <= done.duration_seconds <= 2800, done.duration_seconds)
    check("the session note survives", done.notes == "Sample plan note.", done.notes)
    check("plan_json is the original, all five exercises and ten bike sets",
          row(wid)[5] == original and len(original["exercises"]) == 5
          and len(original["exercises"][4]["sets"]) == 10)
    check("the new triceps exercise exists in the history now", TRI in known(), known())
    again = mcp(D.add_sets, wid, TRI, [{"reps": 10}])
    check("and its name resolves without new_exercise", again.get("updated") is True, again)


def test_delete_and_tenancy_over_mcp():
    wid = create(uid=A)["workout"]["id"]
    as_user(B)
    check("B can't read it", "error" in mcp(D.get_workout_detail, "manual", wid))
    check("B can't replace it", mcp(D.update_planned_workout, wid, "x", fixture()["exercises"])["saved"] is False)
    check("B can't delete it", mcp(D.delete_planned_workout, wid)["saved"] is False)
    check("still there", sql("SELECT COUNT(*) FROM manual_workouts WHERE id = %s", (wid,)) == [(1,)])
    as_user(A)
    out = mcp(D.delete_planned_workout, wid)
    check("A can hard-delete it", out == {"saved": True, "deleted": True}
          and sql("SELECT COUNT(*) FROM manual_workouts WHERE id = %s", (wid,)) == [(0,)]
          and sql("SELECT COUNT(*) FROM manual_sets WHERE workout_id = %s", (wid,)) == [(0,)]
          and sql("SELECT COUNT(*) FROM manual_exercise_notes WHERE workout_id = %s", (wid,)) == [(0,)], out)
    out = create((TODAY + timedelta(days=20)).isoformat())
    check("the date window holds on Postgres", out["saved"] is False and "14 days" in out["error"], out)


def _run():
    _reset()
    try:
        _bootstrap()
        for uid in (A, B):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@planned.test"), fetch=False)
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
            import dna_server as _D
            if _D._pg_conn is not None:
                _D._pg_conn.close()
        except Exception:
            pass
        _drop()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
