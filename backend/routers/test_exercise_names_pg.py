#!/usr/bin/env python3
"""Exercise names on a real Postgres (HUD-283).

test_exercise_names.py and test_m217_canonical_exercise_names.py pin the rules
on SQLite. This runs m217 and the real routes against a throwaway database
bootstrapped from the code, as a non-superuser app role:

  m217      supported aliases rewrite a Strong user's manual sets, a load
            moves out of a name, the library is seeded and its duplicates go,
            another person's rows and a Strong user lacking the canonical
            names are untouched, a second run changes nothing, and `undo`
            restores every row
  routes    add_set stores the canonical name and refuses a weight in a name;
            add_custom_exercise returns the existing entry, answers a
            near-miss 409 with the closer name and succeeds when confirmed;
            another person's custom entry is not shown or overwritten;
            /save stores the canonical name, refuses an unknown near-miss
            (422, nothing written) and accepts it as new
  history   get_exercise_history('Bicep Curl (Dumbbell)') and ('Oblique Lift')
            join today's sets to the Strong-era record

`EXERCISE_NAMES_TEST_DATABASE_URL` names a superuser login on a local
throwaway cluster; it creates and drops one database and one role. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere
else it fails.

  docker run -d --rm --name en-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55443:5432 postgres:16
  EXERCISE_NAMES_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55443/postgres \\
      .venv/bin/python backend/routers/test_exercise_names_pg.py
  docker stop en-pg
"""

from __future__ import annotations

import io
import os
import sys
import types
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("EXERCISE_NAMES_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs EXERCISE_NAMES_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: EXERCISE_NAMES_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_exnames_test"
APP_ROLE = "hh_exnames_app"
APP_PASSWORD = "hh-exnames-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: EXERCISE_NAMES_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "exnames-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B, C = 1301, 1302, 1303      # A: Strong user. B: no Strong. C: Strong, none of the canonical names.
LDN = ZoneInfo("Europe/London")
TODAY = date(2004, 6, 4)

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


def workout(uid, day, hhmm, sets, source="manual", status="completed", tz=LDN):
    h, m = map(int, hhmm.split(":"))
    start = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status, source) "
              "VALUES (%s, 'W', %s, %s, %s, %s) RETURNING id", (uid, start, tz.key, status, source))[0][0]
    for i, (ex, w) in enumerate(sets, start=1):
        sql("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
            "VALUES (%s, %s, %s, %s, 'working', %s, 5)", (wid, uid, ex, i, w), fetch=False)
    return wid


def names(uid):
    return sorted((r[0], r[1]) for r in sql(
        "SELECT exercise_name, weight_kg FROM manual_sets WHERE user_id = %s", (uid,)))


def user(uid):
    from backend.auth.dependencies import User
    return User(email=f"p{uid}@exnames.test", name="", picture="", user_id=uid)


def _seed():
    for uid in (A, B, C):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@exnames.test"), fetch=False)
    workout(A, date(2004, 1, 10), "10:00", [
        ("Bicep Curl (Dumbbell)", 12), ("Oblique Lift", 20), ("Lat Pulldown (Cable)", 50),
        ("Sumo Deadlift (Barbell)", 120), ("Squat (Barbell)", 100), ("Romanian Deadlift (Barbell)", 60)],
        source="strong")
    workout(A, date(2004, 6, 2), "09:00", [("Romanian Deadlift", 20), ("Romanian Deadlift", 45),
                                             ("Sumo Deadlift", 120), ("Lat Pulldown", 55)])
    workout(A, date(2004, 6, 3), "07:00", [("Squat", 100), ("Big three warmup circuit (15 lb dumbbells)", None),
                                             ("Single Leg RDL (slow tempo, light kettlebells)", 15)])
    workout(A, date(2004, 5, 1), "07:00", [("Barbell Hip Thrust", 120), ("Hip Thrust", 85)])
    workout(A, date(2004, 6, 4), "07:00", [("Dumbbell Curl", 14), ("oblique lift", 22), ("Cossack Squat", 10)])
    workout(B, date(2004, 6, 4), "07:00", [("Dumbbell Curl", 14), ("Sumo Deadlift", 80)])
    workout(C, date(2004, 1, 10), "10:00", [("Shoulder Press (Barbell)", 40)], source="strong")
    workout(C, date(2004, 6, 4), "07:00", [("Shoulder Press", 40), ("Bicep Curl", 12), ("Hip Thrust", 100)])
    sql("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES "
        "('Oblique lift', 'Core', TRUE, %s), ('Sumo Deadlift', 'Back', TRUE, %s), ('Cossack Squat', 'Legs', TRUE, %s)",
        (A, A, A), fetch=False)
    sql("INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin) VALUES "
        "(%s, 'Romanian Deadlift', 'Romanian Deadlift (Dumbbell)', 'auto'), "
        "(%s, 'Sumo Deadlift', 'Sumo Deadlift (Barbell)', 'auto')", (A, A), fetch=False)


def _migrate(version=217):
    from backend.database import get_db_context
    from backend.migrations import m217_canonical_exercise_names as M
    from backend.migrations import m218_exercise_names_anchor_gate as M218
    buf = io.StringIO()
    with get_db_context() as conn, redirect_stdout(buf):
        (M218 if version == 218 else M).migrate(conn)
    return M


def _snapshot():
    return [sql(f"SELECT * FROM {t} ORDER BY id") for t in ("manual_sets", "exercise_aliases", "exercise_library")]


def test_migration():
    M = _migrate()
    got = names(A)
    check("the Strong user's manual-era sets take the canonical names",
          {("Bicep Curl (Dumbbell)", 14.0), ("Oblique Lift", 22.0), ("Sumo Deadlift (Barbell)", 120.0),
           ("Lat Pulldown (Cable)", 55.0), ("Squat", 100.0)} <= set(got), got)
    check("ambiguous equipment stays unspecified",
          ("Romanian Deadlift", 45.0) in got and ("Romanian Deadlift", 20.0) in got
          and ("Hip Thrust", 85.0) in got, got)
    check("Big Three carries 6.8 kg", ("Big Three", 6.8) in got, got)
    check("single-leg RDL: renamed, setup in the notes",
          sql("SELECT exercise_name, notes FROM manual_sets WHERE user_id = %s AND exercise_name = %s",
              (A, "Single Leg Romanian Deadlift")) == [("Single Leg Romanian Deadlift",
                                                         "Setup: slow tempo, light kettlebells")])
    check("an unconfirmed name is left alone", ("Cossack Squat", 10.0) in got)
    check("another person is untouched", names(B) == [("Dumbbell Curl", 14.0), ("Sumo Deadlift", 80.0)], names(B))
    check("a Strong user lacking the canonical names keeps their names",
          names(C) == [("Bicep Curl", 12.0), ("Hip Thrust", 100.0), ("Shoulder Press", 40.0),
                       ("Shoulder Press (Barbell)", 40.0)], names(C))
    lib = {r[0]: r[1] for r in sql("SELECT name, user_id FROM exercise_library")}
    check("the library holds the Strong names and loses its duplicates",
          lib.get("Oblique Lift") == A and lib.get("Bicep Curl (Dumbbell)") == A
          and "Oblique lift" not in lib and "Sumo Deadlift" not in lib, lib)
    check("a new custom entry and the built-ins stay", "Cossack Squat" in lib and "Dumbbell Curl" in lib
          and lib.get("Squat") is None and "Squat" in lib, lib)
    al = {r[0]: (r[1], r[2]) for r in sql("SELECT alias, canonical_name, origin FROM exercise_aliases WHERE user_id = %s", (A,))}
    check("aliases: the RDL one is gone, the Sumo one is a decision, Dumbbell Curl is mapped",
          "Romanian Deadlift" not in al and al.get("Sumo Deadlift") == ("Sumo Deadlift (Barbell)", "manual")
          and al.get("dumbbell curl", ("",))[0] == "Bicep Curl (Dumbbell)", al)
    mid = _snapshot()
    _migrate(217)
    _migrate(218)
    check("a second run changes nothing", _snapshot() == mid)
    from backend.database import get_db_context
    with get_db_context() as conn:
        users = M.undo(conn)
        conn.commit()
    check("undo restores the Strong user's names", ("Dumbbell Curl", 14.0) in names(A)
          and ("Romanian Deadlift", 45.0) in names(A) and ("Big three warmup circuit (15 lb dumbbells)", None) in names(A),
          names(A))
    check("undo restores the library and the RDL alias", "Oblique lift" in {r[0] for r in sql("SELECT name FROM exercise_library")}
          and sql("SELECT canonical_name FROM exercise_aliases WHERE alias = 'Romanian Deadlift' AND user_id = %s", (A,))
          == [("Romanian Deadlift (Dumbbell)",)])
    check("undo names the person whose sets moved", users == [A], users)
    _migrate()


W = None


def _routes_setup():
    global W
    import backend.routers.workouts as _W
    W = _W
    W.today_for = lambda conn, uid: TODAY
    W.zone_now = lambda conn, uid: LDN


def _http(fn, *a, **kw):
    from fastapi import HTTPException
    try:
        return 200, fn(*a, **kw)
    except HTTPException as e:
        return e.status_code, e


def test_add_set():
    wid = sql("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status) "
              "VALUES (%s, 'Live', now(), 'Europe/London', 'in_progress') RETURNING id", (A,))[0][0]
    status, out = _http(W.add_set, wid, W.ManualSetCreate(exercise_name="dumbbell curl", weight_kg=14, reps=8), user=user(A))
    check("add_set stores the canonical name", status == 200 and out.exercise_name == "Bicep Curl (Dumbbell)", out)
    status, out = _http(W.add_set, wid, W.ManualSetCreate(exercise_name="Curl (15 lb dumbbells)", reps=8), user=user(A))
    check("add_set refuses a weight in the name", status == 422, (status, out))
    status, out = _http(W.add_set, wid, W.ManualSetCreate(exercise_name="Sumo Deadlift", weight_kg=100, reps=3), user=user(A))
    check("add_set maps Sumo Deadlift to the barbell lift", status == 200 and out.exercise_name == "Sumo Deadlift (Barbell)", out)
    # HUD-286: a bare name takes its one canonical name; an ambiguous base is refused.
    # m011 seeds a shared bare "Arnold Press" that the picker offers; m223 removes it.
    sql("DELETE FROM exercise_library WHERE name = 'Arnold Press'", fetch=False)
    sql("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES "
        "('Arnold Press (Dumbbell)', 'Shoulders', TRUE, %s), ('Pushdown (Cable)', 'Arms', TRUE, %s), "
        "('Pushdown (Rope)', 'Arms', TRUE, %s)", (A, A, A), fetch=False)
    for typed in ("Arnold Press", "arnold press"):
        status, out = _http(W.add_set, wid, W.ManualSetCreate(exercise_name=typed, weight_kg=12, reps=8), user=user(A))
        check(f"add_set stores {typed!r} as Arnold Press (Dumbbell)",
              status == 200 and out.exercise_name == "Arnold Press (Dumbbell)", (status, out))
    before = sql("SELECT COUNT(*) FROM manual_sets WHERE workout_id = %s", (wid,))[0][0]
    status, out = _http(W.add_set, wid, W.ManualSetCreate(exercise_name="Pushdown", reps=8), user=user(A))
    after = sql("SELECT COUNT(*) FROM manual_sets WHERE workout_id = %s", (wid,))[0][0]
    check("add_set refuses an ambiguous base, offering both, and writes nothing",
          status == 422 and out.detail == "Did you mean Pushdown (Cable) or Pushdown (Rope)?" and before == after,
          (status, getattr(out, "detail", out)))
    sql("DELETE FROM exercise_library WHERE name IN ('Arnold Press (Dumbbell)', 'Pushdown (Cable)', 'Pushdown (Rope)')", fetch=False)


def test_custom_exercise():
    def create(uid, **kw):
        return _http(W.add_custom_exercise, W.ExerciseCreate(category="Arms", **kw), user=user(uid))

    status, out = create(A, name="oblique LIFT")
    check("an existing entry comes back instead of a duplicate", status == 200 and out.name == "Oblique Lift", (status, out))
    status, out = create(A, name="Oblique Lift Machine")
    check("a near-miss is a 409 naming the closer exercise",
          status == 409 and out.detail == {"code": "similar_exercise", "suggestion": "Oblique Lift"}, (status, getattr(out, "detail", out)))
    status, out = create(A, name="Oblique Lift Machine", confirm_new=True)
    check("confirmed, it is created", status == 200 and out.name == "Oblique Lift Machine", (status, out))
    status, out = create(A, name="Deficit Deadlift (15kg plate)", confirm_new=True)
    check("a weight in the name is refused even when confirmed", status == 422, (status, out))
    status, out = create(B, name="Dumbbell Curl")
    check("B, with no alias, gets the built-in entry", status == 200 and out.name == "Dumbbell Curl" and not out.is_custom, (status, out))
    status, out = create(A, name="Dumbbell Curl")
    check("A's alias maps it to the canonical entry",
          status == 200 and out.name == "Bicep Curl (Dumbbell)", (status, out))
    # A name known only from the log whose library slot is another person's custom entry.
    sql("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Zercher Squat', 'Legs', TRUE, %s)", (B,), fetch=False)
    workout(A, date(2004, 6, 1), "07:00", [("Zercher Squat", 60)])
    status, out = create(A, name="Zercher Squat")
    check("a taken name is a 409, not a 500", status == 409 and out.detail["code"] == "name_taken", (status, getattr(out, "detail", out)))


def _save(uid, exercises, **kw):
    return _http(W.save_workout, W.WorkoutSaveBody(key="k" * 16 + str(abs(hash(str(exercises)))), name="Arms",
                                                   exercises=exercises, **kw), user=user(uid))


def test_save():
    ex = lambda n: [{"exercise_name": n, "sets": [{"weight_kg": 14, "reps": 8}]}]
    before = sql("SELECT count(*) FROM manual_sets WHERE user_id = %s", (A,))[0][0]
    status, out = _save(A, ex("Dumbbell Curl"))
    check("/save stores the canonical name", status == 200 and sql(
        "SELECT exercise_name FROM manual_sets WHERE workout_id = %s", (out["id"],)) == [("Bicep Curl (Dumbbell)",)], (status, out))
    status, out = _save(A, ex("Oblique Lift Alternating"))
    after = sql("SELECT count(*) FROM manual_sets WHERE user_id = %s", (A,))[0][0]
    check("a near-miss is a 422 and writes nothing",
          status == 422 and out.code == "unknown_exercise" and after == before + 1, (status, getattr(out, "detail", out)))
    status, out = _save(A, ex("Oblique Lift Alternating"), new_exercise=True)
    check("marked new, it is saved", status == 200, (status, out))
    status, out = _save(A, ex("Pallof Press"))
    check("a genuinely new name is saved by the app", status == 200, (status, out))
    status, out = _save(A, ex("Curl (15 lb dumbbells)"), new_exercise=True)
    check("a weight in the name is refused", status == 422 and out.code == "load_in_name", (status, getattr(out, "detail", out)))


def test_history():
    for name, today_name in (("Bicep Curl (Dumbbell)", 14.0), ("Oblique Lift", 22.0)):
        h = W.get_exercise_history(name, limit=50, user=user(A))
        dates = [w["date"] for w in h["history"]]
        check(f"{name}: today's sets join the Strong-era record",
              "2004-06-04" in dates and "2004-01-10" in dates, dates)


def _run():
    _reset()
    try:
        _bootstrap()
        _seed()
        test_migration()
        _routes_setup()
        test_add_set()
        test_custom_exercise()
        test_save()
        test_history()
    finally:
        _drop()
    if failures:
        print(f"\n{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
