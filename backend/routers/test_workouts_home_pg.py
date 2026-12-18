#!/usr/bin/env python3
"""The dashboard Workouts card on a real Postgres (HUD-135).

test_workout_home.py pins the rules on plain rows. This runs the real routes
and SQL against a throwaway database bootstrapped from the code, as a
non-superuser app role (prod's `fulldna` is not a superuser):

  m195      the save key column and its partial unique index exist
  17 / S2   person A's /home holds none of person B's rows, and B's none of
            A's; B's oura_connected is its own
  3,4,5,6   a manual strength session and Oura's copy count once (manual
            listed); walks change nothing; Oura cycling 9 min is out and
            10 min in; 3 warm-up + 14 working sets + a warm-up exercise is
            14 hard sets, in the SQL
  7         23:30 New York is on the New York date
  9         an in-progress workout is `active`
  10, 14    a save shows on the next /home; Quick add Run 30 yesterday is a
            completed workout dated yesterday in the person's zone
  13 / S8   a double save, sequential and concurrent, writes one workout
  S5        the save refuses out-of-range input and writes nothing
            Postgres sequences lagging the table are resynced and the save
            goes through
            MCP log_workout writes through the same service on Postgres
  HUD-141   `weeks` in the real SQL: hard_sets per week as week.hard_sets
            counts them, timed-only sets in hard_sets but not tonnage;
            tonnage over working, failure and drop
            sets, warm-up sets and warm-up exercises out, a pounds-entered
            weight counted as its stored kg, an Oura-only strength week and
            a warm-ups-only week null, no strength null; zone 2 minutes equal
            /api/oura/zone2's weekly minutes for the same weeks, and neither
            figure moves with another person's sets or heart-rate samples

`WORKOUTS_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service). It creates and drops one
database and one role, `hh_workouts_test` / `hh_workouts_app`. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails, like test_sql_reader_rls.py.

Locally:

  docker run -d --rm --name wk-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55441:5432 postgres:16
  WORKOUTS_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55441/postgres \\
      .venv/bin/python backend/routers/test_workouts_home_pg.py
  docker stop wk-pg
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

URL = os.environ.get("WORKOUTS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs WORKOUTS_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: WORKOUTS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_workouts_test"
APP_ROLE = "hh_workouts_app"
APP_PASSWORD = "hh-workouts-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: WORKOUTS_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = (f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "workouts-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B = 1201, 1202
LDN = ZoneInfo("Europe/London")
NY = ZoneInfo("America/New_York")
TODAY = date(2026, 10, 14)        # Wednesday; week starts Mon Oct 12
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


# ─── Fixtures (synthetic) ─────────────────────────────────────────────────

def _at(day, hhmm, tz=LDN):
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=tz)


def manual(uid, day, hhmm, minutes, name, *, tz=LDN, activity=None, status="completed", sets=()):
    start = _at(day, hhmm, tz)
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, end_time, duration_seconds, timezone, "
              "status, activity_type) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
              (uid, name, start, start + timedelta(minutes=minutes), minutes * 60, tz.key, status, activity))[0][0]
    for i, (set_type, warmup_ex) in enumerate(sets, start=1):
        sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps, "
            "is_warmup_exercise) VALUES (%s, %s, %s, %s, %s, 100, 5, %s)",
            (wid, uid, "Mobility" if warmup_ex else "Squat", i, set_type, warmup_ex), fetch=False)
    return wid


_oid = iter(range(1, 100_000))


def oura(uid, day, hhmm, minutes, activity, label=None):
    start = _at(day, hhmm)
    oid = f"oura-{uid}-{next(_oid)}"
    sql("INSERT INTO oura_workouts (id, user_id, day, activity, label, start_datetime, end_datetime, duration) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (oid, uid, day.isoformat(), activity, label, start.isoformat(),
         (start + timedelta(minutes=minutes)).isoformat(), minutes * 60), fetch=False)
    return oid


IDS: dict = {}


def _seed():
    for uid in (A, B):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@workouts.test"), fetch=False)
    # A: the real shape. A 07:00 67-min strength session logged over MCP, and
    # Oura's own 67-min strengthTraining at 08:39; eight walks; pilates and
    # yoga; cycling of 9 and 10 minutes.
    hard = [("warmup", False)] * 3 + [("working", False)] * 14 + [("working", True)] * 2
    IDS["a_strength"] = manual(A, TODAY, "07:00", 67, "Full body with Justas", sets=hard)
    IDS["a_oura_strength"] = oura(A, TODAY, "08:39", 67, "strengthTraining")
    for i in range(8):
        oura(A, TODAY, f"{9 + i}:10", 12 + i, "walking")
    IDS["a_cycle_9"] = oura(A, TODAY, "18:00", 9, "cycling")
    IDS["a_cycle_10"] = oura(A, YDAY, "18:00", 10, "cycling")
    IDS["a_pilates"] = oura(A, TODAY - timedelta(days=2), "09:00", 50, "pilates")
    # 23:30 in New York on the 13th: 04:30 on the 14th in London.
    IDS["a_ny"] = manual(A, YDAY, "23:30", 45, "Hotel gym", tz=NY, activity="strength_training",
                         sets=[("working", False)] * 6)
    # One in each of two prior weeks.
    manual(A, date(2026, 10, 6), "07:00", 60, "Prior 1", sets=[("working", False)] * 10)
    manual(A, date(2026, 9, 22), "07:00", 60, "Prior 3", sets=[("working", False)] * 8)
    IDS["a_active"] = manual(A, TODAY, "19:00", 0, "Workout", status="in_progress")
    sql("INSERT INTO oauth_tokens (user_id, service, access_token) VALUES (%s, 'oura', 'tok')",
        (A,), fetch=False)

    # B: sessions that would show on A's card if any query lost its owner.
    for i in range(3):
        IDS[f"b_{i}"] = manual(B, TODAY, f"0{6 + i}:00", 50, "B-SECRET session", sets=[("working", False)] * 9)
    IDS["b_oura"] = oura(B, TODAY, "12:00", 40, "running", label="B-SECRET run")
    IDS["b_active"] = manual(B, TODAY, "20:00", 0, "B-SECRET live", status="in_progress")


# ─── The routes, as a person ──────────────────────────────────────────────

W = None


def _setup_module():
    global W
    import backend.routers.workouts as _W
    W = _W
    W.today_for = lambda conn, uid: TODAY
    W.zone_now = lambda conn, uid: LDN


def user(uid):
    from backend.auth.dependencies import User
    return User(email=f"p{uid}@workouts.test", name="", picture="", user_id=uid)


def home(uid):
    return W.get_workouts_home(user=user(uid))


def save(uid, **body):
    return W.save_workout(W.WorkoutSaveBody(**body), user=user(uid))


def save_status(uid, **body):
    from fastapi import HTTPException
    try:
        save(uid, **body)
        return 200, None
    except HTTPException as e:
        return e.status_code, getattr(e, "code", None)


# ─── Tests ────────────────────────────────────────────────────────────────

def test_migration():
    cols = sql("SELECT column_name FROM information_schema.columns "
               "WHERE table_name = 'manual_workouts' AND column_name = 'client_key'")
    check("manual_workouts.client_key exists", cols == [("client_key",)], cols)
    idx = sql("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_manual_workouts_client_key'")
    check("a unique (user_id, client_key) index, partial",
          idx and "UNIQUE" in idx[0][0] and "(user_id, client_key)" in idx[0][0]
          and "client_key IS NOT NULL" in idx[0][0], idx)
    check("m195 is recorded", sql("SELECT 1 FROM schema_migrations WHERE version = 195") == [(1,)])
    su = sql("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
    check("the app role is not a superuser", su == [(False,)], su)


def test_home_for_a():
    h = home(A)
    t = h["today"]
    ids = [s["id"] for s in t["sessions"]]
    check("criterion 3: the strength session counts once, the manual copy",
          ids.count(str(IDS["a_strength"])) == 1 and IDS["a_oura_strength"] not in ids, t)
    check("criteria 4/5: walks and the 9-min ride are not sessions", ids == [str(IDS["a_strength"])], ids)
    check("criterion 6: 14 hard sets, in SQL", t["hard_sets"] == 14 and t["sessions"][0]["hard_sets"] == 14, t)
    check("67 minutes today", t["minutes"] == 67, t)
    check("criterion 7: the New York session is on the 13th",
          any(r["id"] == str(IDS["a_ny"]) and r["date"] == "2026-10-13" for r in h["recent"]), h["recent"])
    w = h["week"]
    # This week: today's strength, the NY session (13th), the 10-min ride (13th),
    # pilates (12th). Hard sets: 14 + 6.
    check("this week: four sessions", w["sessions"] == 4, w)
    check("this week's hard sets", w["hard_sets"] == 20, w)
    check("criterion 8: the 8-week average over all eight weeks",
          w["avg_sessions_8w"] == round(2 / 8, 1) and w["avg_hard_sets_8w"] == round(18 / 8, 1)
          and w["week_start"] == "2026-10-12", w)
    check("last strength is today's", h["last_strength"]["id"] == str(IDS["a_strength"])
          and h["last_strength"]["days_ago"] == 0, h["last_strength"])
    check("recent: two, newest first", [r["id"] for r in h["recent"]] == [str(IDS["a_strength"]), str(IDS["a_ny"])],
          h["recent"])
    check("criterion 9: the in-progress workout is active",
          h["active"] and h["active"]["id"] == IDS["a_active"], h["active"])
    check("has_any and oura_connected", h["has_any"] is True and h["oura_connected"] is True)
    check("recent rows carry the list's set_count (working sets)", h["recent"][0]["set_count"] == 16, h["recent"][0])
    wk = h["weeks"][-1]
    check("HUD-141: this week's tonnage is the 14 + 6 counted sets at 100 x 5",
          wk["strength_sessions"] == 2 and wk["tonnage_kg"] == 10000, wk)


def test_scoping():
    a, b = home(A), home(B)
    blob_a = json.dumps(a)
    check("criterion 17: none of B's rows on A's card",
          "B-SECRET" not in blob_a and not any(str(IDS[k]) in [s["id"] for s in a["today"]["sessions"]]
                                               for k in ("b_0", "b_1", "b_2"))
          and IDS["b_oura"] not in blob_a, blob_a[:300])
    check("A's active is A's", a["active"]["id"] != IDS["b_active"])
    check("B sees its own three sessions and its run",
          len(b["today"]["sessions"]) == 4 and all("B-SECRET" in s["name"] for s in b["today"]["sessions"]),
          b["today"])
    b_ids = ({s["id"] for s in b["today"]["sessions"]} | {r["id"] for r in b["recent"]}
             | {b["last_strength"]["id"]} | {str(b["active"]["id"])})
    a_ids = {str(IDS[k]) for k in ("a_strength", "a_ny", "a_active")} | {IDS["a_oura_strength"], IDS["a_pilates"]}
    check("and none of A's", not (b_ids & a_ids) and "Justas" not in json.dumps(b), b_ids & a_ids)
    check("B's Oura connection is B's", b["oura_connected"] is False)
    check("B's active is B's", b["active"]["id"] == IDS["b_active"])
    check("someone with nothing has an empty card", home(1299)["has_any"] is False)


def test_daily_tonnage_route():
    """HUD-560: /api/workouts/tonnage/daily on the real SQL. Dense, ending
    today; tonnage as /home counts it, on the session's local day; only the
    caller's sets."""
    from backend.routers import workouts_logging as WL
    WL.today_for = lambda conn, uid: TODAY
    r = WL.get_daily_tonnage(days=365, user=user(A))
    d = r["daily"]
    check("365 days gives 365 rows ending today",
          len(d) == 365 and d[-1]["date"] == TODAY.isoformat()
          and d[0]["date"] == (TODAY - timedelta(days=364)).isoformat()
          and r["start_date"] == d[0]["date"] and r["end_date"] == TODAY.isoformat(), (len(d), d[0], d[-1]))
    by = {x["date"]: x["tonnage_kg"] for x in d}
    # 14 working sets of 100 x 5; warm-up sets and the warm-up exercise out.
    check("today: hard sets only", by[TODAY.isoformat()] == 7000, by[TODAY.isoformat()])
    check("23:30 New York lands on the New York date", by[YDAY.isoformat()] == 3000, by[YDAY.isoformat()])
    check("prior sessions on their days",
          by["2026-10-06"] == 5000 and by["2026-09-22"] == 4000, (by["2026-10-06"], by["2026-09-22"]))
    check("a day with only Oura cycling or pilates is 0, not absent",
          by[(TODAY - timedelta(days=2)).isoformat()] == 0, by[(TODAY - timedelta(days=2)).isoformat()])
    check("days=1 is today alone",
          WL.get_daily_tonnage(days=1, user=user(A))["daily"] == [{"date": TODAY.isoformat(), "tonnage_kg": 7000}])
    b = {x["date"]: x["tonnage_kg"] for x in WL.get_daily_tonnage(days=30, user=user(B))["daily"]}
    check("B's tonnage is B's alone (27 sets x 500)", b[TODAY.isoformat()] == 13500 and b[YDAY.isoformat()] == 0, b[TODAY.isoformat()])
    # UTC+13: 06:30 on the 14th in Auckland is the 13th in UTC.
    F = 1206
    sql("INSERT INTO users (id, email) VALUES (%s, %s)", (F, f"p{F}@workouts.test"), fetch=False)
    manual(F, TODAY, "06:30", 40, "Auckland", tz=ZoneInfo("Pacific/Auckland"), sets=[("working", False)] * 2)
    f = {x["date"]: x["tonnage_kg"] for x in WL.get_daily_tonnage(days=7, user=user(F))["daily"]}
    check("06:30 in Auckland lands on the Auckland date", f[TODAY.isoformat()] == 1000 and f[YDAY.isoformat()] == 0, f)
    import inspect
    q = inspect.signature(WL.get_daily_tonnage).parameters["days"].default
    meta = repr(getattr(q, "metadata", q))
    check("days is bounded 1..400", "ge=1" in meta and "le=400" in meta, meta)


def test_review_fixes_in_sql():
    C = 1203
    sql("INSERT INTO users (id, email) VALUES (%s, %s)", (C, "p1203@workouts.test"), fetch=False)
    # An MCP-logged session with no duration, and Oura's copy of it.
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status) "
              "VALUES (%s, 'Full body with Justas', %s, 'Europe/London', 'completed') RETURNING id",
              (C, _at(TODAY, "07:00")))[0][0]
    oid = oura(C, TODAY, "08:39", 67, "strengthTraining")
    # Placeholders: "pull-ups, hack squat, arms" saved as empty sets, plus two real sets.
    for i, (name, reps) in enumerate((("Pull Up", None), ("Hack Squat", None), ("Arms", None),
                                      ("Squat", 5), ("Squat", 5)), start=1):
        sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, reps) "
            "VALUES (%s, %s, %s, %s, 'working', %s)", (wid, C, name, i, reps), fetch=False)
    # A set carrying someone else's user id on C's workout must not count.
    sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, reps, weight_kg) "
        "VALUES (%s, %s, 'Stray', 9, 'working', 5, 100)", (wid, B), fetch=False)
    h = home(C)
    ids = [x["id"] for x in h["today"]["sessions"]]
    check("trainer 1: a no-duration manual session absorbs the one Oura copy",
          ids == [str(wid)] and oid not in ids, h["today"])
    check("trainer 2: placeholder sets are not hard sets", h["today"]["hard_sets"] == 2, h["today"])
    check("security 6: another person's set on the workout isn't counted",
          h["recent"][0]["exercise_count"] == 4 and h["recent"][0]["set_count"] == 5, h["recent"][0])


D, E = 1204, 1205


def _hr(uid, start_utc, n, bpm, step_s=60, offset_s=0):
    for i in range(n):
        ts = start_utc + timedelta(seconds=offset_s + i * step_s)
        sql("INSERT INTO oura_heart_rate (user_id, timestamp, day, bpm, source) "
            "VALUES (%s, %s, %s, %s, 'workout')",
            (uid, ts.isoformat(), ts.date().isoformat(), bpm), fetch=False)


def _seed_weeks():
    """D: a week of each tonnage case and zone 2 in three weeks. E: the same
    days, more sets and out-of-zone heart rate between D's samples, so a lost
    owner filter would move D's numbers."""
    import backend.routers.oura as O
    O.today_for = lambda conn, uid: TODAY
    O.zone_now = lambda conn, uid: LDN
    for uid in (D, E):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@workouts.test"), fetch=False)
    sql("INSERT INTO user_profile (user_id, zone2_weekly_goal_minutes) VALUES (%s, 60)", (D,), fetch=False)
    ws = TODAY - timedelta(days=TODAY.weekday())
    from backend.services.workout_log import to_kg
    # This week, through the save route: 200 lb is stored as 90.7 kg.
    # 90.7 x 6 + 80 x 3 (failure) + 50 x 8 (drop) = 1184.2; the warm-up set
    # (60 x 5) adds nothing.
    save(D, key="d" * 32, name="Bench day", activity_type="strength_training", duration_minutes=50,
         start_time="07:00", date=TODAY.isoformat(),
         exercises=[{"exercise_name": "Bench Press", "sets": [
             {"set_type": "warmup", "weight_kg": 60, "reps": 5},
             {"weight_kg": to_kg(200, "lb"), "reps": 6},
             {"set_type": "failure", "weight_kg": 80, "reps": 3},
             {"set_type": "drop", "weight_kg": 50, "reps": 8}]}])
    # Week -1: Oura records a strength session and no sets.
    oura(D, ws - timedelta(days=5), "09:00", 45, "strengthTraining")
    # Week -2: 2 warm-ups, 3 working, 2 working sets of a warm-up exercise,
    # all 100 x 5: 1500.
    manual(D, ws - timedelta(days=12), "07:00", 60, "Squat day",
           sets=[("warmup", False)] * 2 + [("working", False)] * 3 + [("working", True)] * 2)
    # Week -3: warm-up sets only.
    manual(D, ws - timedelta(days=19), "07:00", 30, "Warm-ups only", sets=[("warmup", False)] * 4)
    # Week -4: manual with 4 working sets and Oura's copy: one session, 2000.
    manual(D, ws - timedelta(days=26), "07:00", 60, "Deadlift day", sets=[("working", False)] * 4)
    oura(D, ws - timedelta(days=26), "07:05", 58, "strengthTraining")
    # Week -6: planks and a timed carry, no weight or reps: 3 hard sets, no
    # tonnage. Plus a timed warm-up set and an empty placeholder: neither counts.
    plank = manual(D, ws - timedelta(days=40), "07:00", 20, "Core", activity="strength_training")
    for i, (st, dur) in enumerate((("working", 60), ("working", 60), ("failure", 90),
                                   ("warmup", 30), ("working", None)), start=1):
        sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, duration_seconds) "
            "VALUES (%s, %s, 'Plank', %s, %s, %s)", (plank, D, i, st, dur), fetch=False)
    # Week -5: a run only.
    manual(D, ws - timedelta(days=33), "07:00", 30, "Run", activity="running", sets=[("working", False)] * 2)
    # E lifts in every week D does and in the ones D doesn't.
    for k in range(12):
        manual(E, ws - timedelta(days=7 * k), "08:00", 60, "E-SECRET lift", sets=[("working", False)] * 7)

    # Zone 2+ (default floor 106, D's goal 60). A HealthKit ride Oura didn't
    # see on Sep 28 (week -2): 21 samples a minute apart at 110, then a
    # capped 60 s to the next sample: 21 min. Oura workout samples at 115,
    # 31 a minute apart on each of Oct 5 (week -1), Oct 12 and Oct 13 (this
    # week): 31, 31, and 30 on the 13th, whose last sample has no next one.
    hk = sql("INSERT INTO manual_workouts (user_id, name, source, start_time, end_time, timezone, status, "
             "activity_type) VALUES (%s, 'Ride', 'healthkit', %s, %s, 'Europe/London', 'completed', 'cycling') "
             "RETURNING id", (D, datetime(2026, 9, 28, 6, 0), datetime(2026, 9, 28, 6, 20)))[0][0]
    # Zone 2+ (HUD-361): the ride spans zones 2 to 5 (bpm 106, 130, 150, 170),
    # so every one of the 21 minutes counts; zone 1 and 105 bpm would not.
    for i in range(21):
        sql("INSERT INTO workout_hr_samples (user_id, workout_id, ts_utc, bpm) VALUES (%s, %s, %s, %s)",
            (D, hk, datetime(2026, 9, 28, 6, 0) + timedelta(minutes=i), (106, 130, 150, 170)[i % 4]), fetch=False)
    for day in (date(2026, 10, 5), date(2026, 10, 12), date(2026, 10, 13)):
        n = 31
        start = datetime(day.year, day.month, day.day, 7, 0, tzinfo=timezone.utc)
        _hr(D, start, n, 115)
        # E's samples 30 s after each of D's, in zone 1 (below the zone 2+ floor): shared, they would
        # halve every one of D's spans.
        _hr(E, start, n, 90, offset_s=30)
    # E also rides in zone on Sep 21, when D has nothing.
    _hr(E, datetime(2026, 9, 21, 7, 0, tzinfo=timezone.utc), 40, 115)
    return O


def test_weeks():
    O = _seed_weeks()
    h = home(D)
    weeks = h["weeks"]
    starts = [date.fromisoformat(w["week_start"]) for w in weeks]
    check("HUD-141: 12 weeks, Mondays, oldest first, ending this week",
          len(weeks) == 12 and all(d.weekday() == 0 for d in starts)
          and starts == sorted(starts) and starts[-1] == date(2026, 10, 12)
          and starts[0] == date(2026, 7, 27), starts)
    by = {w["week_start"]: w for w in weeks}
    ws = date(2026, 10, 12)
    wk = [by[(ws - timedelta(weeks=i)).isoformat()] for i in range(12)]
    check("this week: the lb weight as stored kg, failure and drop in, warm-up out: 1184",
          wk[0]["strength_sessions"] == 1 and wk[0]["tonnage_kg"] == 1184, wk[0])
    check("an Oura-only strength week: 1 session, null", wk[1]["strength_sessions"] == 1
          and wk[1]["tonnage_kg"] is None, wk[1])
    check("warm-up sets and a warm-up exercise add nothing: 1500", wk[2]["tonnage_kg"] == 1500, wk[2])
    check("warm-ups only: 1 session, null", wk[3]["strength_sessions"] == 1 and wk[3]["tonnage_kg"] is None, wk[3])
    check("manual + Oura copy: one session, its sets once", wk[4]["strength_sessions"] == 1
          and wk[4]["tonnage_kg"] == 2000, wk[4])
    check("a run is no strength: 0 and null", wk[5]["strength_sessions"] == 0 and wk[5]["tonnage_kg"] is None, wk[5])
    check("timed-only sets: 3 hard sets, null tonnage (warm-up and placeholder out)",
          wk[6]["strength_sessions"] == 1 and wk[6]["hard_sets"] == 3 and wk[6]["tonnage_kg"] is None, wk[6])
    check("weeks with nothing: 0 and null, none of E's lifts",
          all(w["strength_sessions"] == 0 and w["tonnage_kg"] is None and w["hard_sets"] == 0
              for w in wk[7:]), wk[7:])
    check("hard_sets per week: 3 (save: working, failure, drop), 0 Oura-only, 3 + 2 warm-up exercise out = 3, "
          "0 warm-ups only, 4, 0 for a run",
          [w["hard_sets"] for w in wk[:6]] == [3, 0, 3, 0, 4, 0], [w["hard_sets"] for w in wk[:6]])
    check("this week's hard_sets in weeks equals week.hard_sets (all strength)",
          wk[0]["hard_sets"] == h["week"]["hard_sets"], (wk[0], h["week"]))

    z = [w["zone2_minutes"] for w in wk]
    check("zone 2: 61 this week, 31 last, 21 the week before, 0 elsewhere (E's samples change nothing)",
          z == [61, 31, 21] + [0] * 9, z)
    check("goal met at 61 of 60, not at 31", wk[0]["zone2_goal_met"] is True and wk[1]["zone2_goal_met"] is False,
          (wk[0], wk[1]))
    check("goal and band at the top level", h["zone2_goal_minutes"] == 60
          and h["zone2_range"] == {"min_bpm": 106, "max_bpm": 124}, (h["zone2_goal_minutes"], h["zone2_range"]))

    # Parity: /api/oura/zone2 over the same 12 weeks (the frontend's
    # 77 + weekday + 1 days) gives the same minutes per week.
    zr = O.get_zone2(days=77 + TODAY.weekday() + 1, user=user(D))
    check("/api/oura/zone2 has the same 12 weeks",
          [w["week_start"] for w in zr["weekly"]] == [w["week_start"] for w in weeks], zr["weekly"])
    check("and the same minutes", [w["minutes"] for w in zr["weekly"]] == [w["zone2_minutes"] for w in weeks],
          ([w["minutes"] for w in zr["weekly"]], [w["zone2_minutes"] for w in weeks]))
    check("and the same goal", zr["weekly_goal_minutes"] == h["zone2_goal_minutes"])
    # And over its default 56 days, the weeks both cover agree.
    zr56 = {w["week_start"]: w["minutes"] for w in O.get_zone2(days=56, user=user(D))["weekly"]}
    full = [k for k in zr56 if k > min(zr56)]   # the oldest is partial
    check("the 56-day call agrees on its full weeks", all(zr56[k] == by[k]["zone2_minutes"] for k in full),
          {k: (zr56[k], by[k]["zone2_minutes"]) for k in full})

    e = home(E)
    blob = json.dumps(h)
    check("cross-user: none of E's names on D's card", "E-SECRET" not in blob)
    check("E sees its own 12 weeks of lifting, 3500 kg and 7 hard sets each, and none of D's",
          [w["strength_sessions"] for w in e["weeks"]] == [1] * 12
          and [w["tonnage_kg"] for w in e["weeks"]] == [3500] * 12
          and [w["hard_sets"] for w in e["weeks"]] == [7] * 12, e["weeks"])
    ez = {w["week_start"]: w["zone2_minutes"] for w in e["weeks"]}
    check("E's zone 2 is E's alone (40 min on Sep 21, nothing of D's)",
          ez["2026-09-21"] == 40 and sum(ez.values()) == 40, ez)
    check("E has the default goal", e["zone2_goal_minutes"] == 180)


def test_zone2_failure_keeps_the_card():
    from backend.services import zone2 as Z
    real = Z.minutes_by_day

    def broken(conn, *a, **k):
        conn.execute("SELECT * FROM no_such_table_hud141")
    Z.minutes_by_day = broken
    try:
        h = home(D)
    finally:
        Z.minutes_by_day = real
    check("a failed zone 2 read leaves zone 2 null, never 0",
          all(w["zone2_minutes"] is None and w["zone2_goal_met"] is None for w in h["weeks"]), h["weeks"][-1])
    check("and the rest of the card stands", h["weeks"][-1]["tonnage_kg"] == 1184
          and h["has_any"] is True and h["zone2_goal_minutes"] == 60, h["weeks"][-1])


def test_saves():
    before = home(A)["today"]["minutes"]
    key = "k" * 32
    first = save(A, key=key, name="Quick lift", activity_type="strength_training", duration_minutes=30,
                 start_time="12:00",
                 exercises=[{"exercise_name": "Bench Press", "sets": [{"weight_kg": 90.7, "reps": 5}]}])
    check("criterion 10: saved and created", first["created"] is True and first["sets"] == 1, first)
    check("the card shows it on the next /home", home(A)["today"]["minutes"] == before + 30)
    again = save(A, key=key, name="Quick lift", activity_type="strength_training", duration_minutes=30,
                 start_time="12:00")
    check("criterion 13: a second save returns the first", again["id"] == first["id"] and again["created"] is False)
    check("one row for the key", sql("SELECT COUNT(*) FROM manual_workouts WHERE client_key = %s", (key,)) == [(1,)])
    other = save(B, key=key, name="B lift", duration_minutes=20, start_time="12:00")
    check("the same key for B is B's own workout", other["created"] is True and other["id"] != first["id"])

    # Concurrent double tap: eight threads, one key.
    ckey = "c" * 32
    results, errors = [], []
    barrier = threading.Barrier(8)

    def tap():
        try:
            barrier.wait()
            results.append(save(A, key=ckey, name="Double tap", duration_minutes=45, start_time="13:00"))
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
    threads = [threading.Thread(target=tap) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    check("concurrent saves: no errors", not errors, errors)
    check("concurrent saves: one workout", sql("SELECT COUNT(*) FROM manual_workouts WHERE client_key = %s",
                                               (ckey,)) == [(1,)])
    check("concurrent saves: one created, the rest returned it",
          sum(r["created"] for r in results) == 1 and len({r["id"] for r in results}) == 1, results)

    q = save(A, key="q" * 32, name="Run", activity_type="running", duration_minutes=30, date=YDAY.isoformat())
    row = sql("SELECT status, activity_type, timezone, "
              "(start_time AT TIME ZONE timezone)::date, (start_time AT TIME ZONE timezone)::time "
              "FROM manual_workouts WHERE id = %s", (q["id"],))[0]
    check("criterion 14: Quick add Run 30 yesterday",
          row[0] == "completed" and row[1] == "running" and row[2] == "Europe/London"
          and row[3] == YDAY and str(row[4]) == "12:00:00" and q["date"] == YDAY.isoformat(), row)

    ny = save(A, key="n" * 32, name="Late lift", date=YDAY.isoformat(), start_time="23:30",
              duration_minutes=40, timezone="America/New_York")
    row = sql("SELECT (start_time AT TIME ZONE 'Europe/London')::date FROM manual_workouts WHERE id = %s",
              (ny["id"],))[0][0]
    check("a New York 23:30 save reads back on the New York date, though London's is the next day",
          ny["date"] == YDAY.isoformat() and ny["start_time"] == "23:30" and row == TODAY, (ny, row))

    n = sql("SELECT COUNT(*) FROM manual_workouts")[0][0]
    for label, body in (
        ("no key", {"name": "x"}),
        ("a short key", {"key": "short", "name": "x"}),
        ("weight 600 kg", {"key": "w" * 32, "name": "x",
                           "exercises": [{"exercise_name": "Squat", "sets": [{"weight_kg": 600}]}]}),
        ("31 exercises", {"key": "w" * 32, "name": "x", "exercises": [{"exercise_name": "Squat"}] * 31}),
        ("tomorrow", {"key": "w" * 32, "name": "x", "date": (TODAY + timedelta(days=1)).isoformat()}),
        ("a bad zone", {"key": "w" * 32, "name": "x", "timezone": "Mars/Olympus"}),
        ("601 minutes", {"key": "w" * 32, "name": "x", "duration_minutes": 601}),
    ):
        status, code = save_status(A, **body)
        check(f"S5: {label} is 422 invalid", (status, code) == (422, "invalid"), (status, code))
    check("and nothing was written", sql("SELECT COUNT(*) FROM manual_workouts")[0][0] == n)


def test_sequence_lag():
    sql("SELECT setval(pg_get_serial_sequence('manual_workouts', 'id'), 1)", fetch=False)
    sql("SELECT setval(pg_get_serial_sequence('manual_sets', 'id'), 1)", fetch=False)
    out = save(A, key="s" * 32, name="After restore", duration_minutes=20, start_time="06:00",
               exercises=[{"exercise_name": "Row", "sets": [{"reps": 10}]}])
    check("a lagging sequence is resynced and the save goes through", out["created"] is True, out)
    nxt = sql("SELECT last_value FROM manual_workouts_id_seq")[0][0]
    check("the sequence is past the table", nxt >= sql("SELECT MAX(id) FROM manual_workouts")[0][0])


def test_mcp_log_workout_on_postgres():
    import dna_server as D
    D.DATABASE_URL = APP_URL
    D._pg_conn = None
    D.current_user_id = lambda: A
    D._local_today = lambda: TODAY
    D._zone_now = lambda: "Europe/London"
    D._local_tz_name = lambda day=None: "Europe/London"
    out = json.loads(D.log_workout("MCP push", exercises=[{"exercise_name": "Bench Press",
                                                           "sets": [{"weight_kg": 90, "reps": 6}]}],
                                   start_time="16:00", duration_minutes=50))
    row = sql("SELECT user_id, status, client_key FROM manual_workouts WHERE id = %s", (out["id"],))
    check("MCP writes through the service on Postgres", row == [(A, "completed", None)], row)
    check("and the card sees it", any(s["id"] == str(out["id"]) for s in home(A)["today"]["sessions"]))
    check("MCP refuses out of bounds", D.log_workout("x", duration_minutes=900).startswith("Error:"))


def test_healthkit_hr_fill():
    """HUD-316: the phone sends only the HR attached to a workout; the series
    endpoint fills average and max from the samples when they are absent."""
    from fastapi import HTTPException

    def hk(uid, **extra):
        return W.HealthKitWorkout(uid=uid, activity="Cycling", start_time="2026-08-01T10:00:00Z",
                                  end_time="2026-08-01T11:00:00Z", duration_seconds=3600,
                                  source_name="Peloton", source_bundle_id="com.onepeloton.x", **extra)

    def imp(person, *ws):
        return W.import_healthkit_workouts(W.HealthKitWorkoutsBody(workouts=list(ws)), user=user(person))

    def series(person, uid, samples):
        return W.import_workout_heart_rate(
            W.HeartRateSeriesBody(uid=uid, samples=[{"t": t, "bpm": b} for t, b in samples]),
            user=user(person))

    def hr(uid):
        return sql("SELECT average_heart_rate, max_heart_rate FROM manual_workouts "
                   "WHERE source = 'healthkit' AND external_uid = %s", (uid,))[0]

    t0 = int(datetime(2026, 8, 1, 10, 0, tzinfo=timezone.utc).timestamp())
    # 100 and 101 inside the ride; 200 three hours later, outside it.
    samples = [(t0 + 600, 100), (t0 + 1200, 101), (t0 + 3 * 3600, 200)]

    imp(A, hk("hud316-null"), hk("hud316-set", average_heart_rate=140, max_heart_rate=170))
    check("imported without HR", hr("hud316-null") == (None, None), hr("hud316-null"))

    series(A, "hud316-null", samples)
    check("null HR filled from the series: 100.5 rounds to 101, max 101 (outside sample ignored)",
          hr("hud316-null") == (101, 101), hr("hud316-null"))

    series(A, "hud316-set", samples)
    check("HR the writing app attached is kept", hr("hud316-set") == (140, 170), hr("hud316-set"))

    try:
        series(B, "hud316-null", [(t0 + 900, 250)])
        status = 200
    except HTTPException as e:
        status = e.status_code
    check("person B posting A's uid gets a 404", status == 404, status)
    check("and A's workout is unchanged", hr("hud316-null") == (101, 101), hr("hud316-null"))

    series(A, "hud316-null", samples)
    n = sql("SELECT COUNT(*) FROM workout_hr_samples s JOIN manual_workouts w ON w.id = s.workout_id "
            "WHERE w.external_uid = 'hud316-null'")[0][0]
    check("the same series twice gives the same summary and no extra samples",
          hr("hud316-null") == (101, 101) and n == 3, (hr("hud316-null"), n))

    imp(A, hk("hud316-null"))
    check("a later re-import without HR keeps the filled values", hr("hud316-null") == (101, 101),
          hr("hud316-null"))


def test_sparse_hr_refresh_from_oura():
    """HUD-318: a sparse Health series keeps being requested for two days and
    Oura's workout series replaces the summary when it covers the ride."""
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)

    def hk(uid, ago_days, **extra):
        st = now - timedelta(days=ago_days, minutes=30)
        return W.HealthKitWorkout(uid=uid, activity="Cycling", start_time=st.isoformat(),
                                  end_time=(st + timedelta(minutes=30)).isoformat(),
                                  duration_seconds=1800, source_name="Peloton",
                                  source_bundle_id="com.onepeloton.x", **extra)

    def imp(person, *ws):
        return W.import_healthkit_workouts(W.HealthKitWorkoutsBody(workouts=list(ws)),
                                           user=user(person))

    def series(person, uid, st, n, bpm, step=60):
        return W.import_workout_heart_rate(
            W.HeartRateSeriesBody(uid=uid, samples=[
                {"t": int((st + timedelta(seconds=i * step)).timestamp()), "bpm": bpm}
                for i in range(n)]), user=user(person))

    def hr(uid):
        return sql("SELECT average_heart_rate, max_heart_rate FROM manual_workouts "
                   "WHERE source = 'healthkit' AND external_uid = %s", (uid,))[0]

    st1 = now - timedelta(days=1, minutes=30)
    st3 = now - timedelta(days=3, minutes=30)
    out = imp(A, hk("h318-new", 1), hk("h318-old", 3), hk("h318-dense", 1), hk("h318-empty", 1))
    check("empty ride is listed", "h318-empty" in out["need_heart_rate"], out)
    series(A, "h318-new", st1, 6, 86)
    series(A, "h318-old", st3, 6, 86)
    series(A, "h318-dense", st1, 30, 100)
    out = imp(A, hk("h318-new", 1), hk("h318-old", 3), hk("h318-dense", 1))
    check("sparse recent ride is still requested", "h318-new" in out["need_heart_rate"], out)
    check("sparse ride older than two days is not", "h318-old" not in out["need_heart_rate"], out)
    check("dense ride is not", "h318-dense" not in out["need_heart_rate"], out)

    # Oura: every 6 s over both rides for A; B has different readings in the same minutes.
    _hr(A, st1, 300, 120, step_s=6)
    _hr(B, st1, 300, 190, step_s=6, offset_s=3)
    _hr(A, st3, 300, 120, step_s=6)
    imp(A, hk("h318-new", 1), hk("h318-old", 3), hk("h318-dense", 1))
    check("import refreshes the recent sparse ride from A's Oura only", hr("h318-new") == (120, 120), hr("h318-new"))
    check("an old ride is left alone on import", hr("h318-old") == (86, 86), hr("h318-old"))
    check("a dense ride is left alone", hr("h318-dense") == (100, 100), hr("h318-dense"))
    series(A, "h318-old", st3, 6, 86)
    check("the series upload refreshes it", hr("h318-old") == (120, 120), hr("h318-old"))


def test_empty_hr_series_is_recorded_and_since_filters():
    """HUD-408: an empty series leaves need_heart_rate and comes back once
    after 24 hours; /list?since returns only rows updated after it."""
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)

    def hk(uid):
        st = now - timedelta(days=1, minutes=30)
        return W.HealthKitWorkout(uid=uid, activity="Cycling", start_time=st.isoformat(),
                                  end_time=(st + timedelta(minutes=30)).isoformat(),
                                  duration_seconds=1800, source_name="Peloton",
                                  source_bundle_id="com.onepeloton.x")

    def imp(*ws):
        return W.import_healthkit_workouts(W.HealthKitWorkoutsBody(workouts=list(ws)), user=user(A))

    def empty(uid):
        return W.import_workout_heart_rate(W.HeartRateSeriesBody(uid=uid, samples=[]), user=user(A))

    check("never-answered workout is listed", "h408" in imp(hk("h408"))["need_heart_rate"])
    empty("h408")
    empty("h408")
    check("two immediate empty answers count once",
          sql("SELECT hr_empty_checks FROM manual_workouts WHERE external_uid = 'h408'")[0][0] == 1)
    check("empty answer clears it", "h408" not in imp(hk("h408"))["need_heart_rate"])
    sql("UPDATE manual_workouts SET hr_checked_at = CURRENT_TIMESTAMP - INTERVAL '25 hours' "
        "WHERE external_uid = 'h408'", fetch=False)
    check("it comes back after 24 hours", "h408" in imp(hk("h408"))["need_heart_rate"])
    empty("h408")
    sql("UPDATE manual_workouts SET hr_checked_at = CURRENT_TIMESTAMP - INTERVAL '25 hours' "
        "WHERE external_uid = 'h408'", fetch=False)
    check("a second empty answer ends the asking", "h408" not in imp(hk("h408"))["need_heart_rate"])

    def lst(since):
        return W.get_workouts(limit=500, offset=0, start_date=None, end_date=None, source="healthkit",
                              activity_type=None, q=None, since=since, user=user(A))

    def ids(since):
        return {r["id"] for r in lst(since)}

    mine = str(sql("SELECT id FROM manual_workouts WHERE external_uid = 'h408'")[0][0])
    sql("UPDATE manual_workouts SET updated_at = CURRENT_TIMESTAMP - INTERVAL '2 days' "
        "WHERE external_uid = 'h408'", fetch=False)
    check("a row updated before since is excluded", mine not in ids(now - timedelta(days=1)))
    check("and present without since", mine in ids(None))
    sql("UPDATE manual_workouts SET updated_at = CURRENT_TIMESTAMP WHERE external_uid = 'h408'", fetch=False)
    check("a row updated after since is included", mine in ids(now - timedelta(days=1)))
    check("a naive since is read as UTC", mine in ids((now - timedelta(days=1)).replace(tzinfo=None)))


def _run():
    _reset()
    try:
        _bootstrap()
        _seed()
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
