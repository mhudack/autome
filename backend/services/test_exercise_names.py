#!/usr/bin/env python3
"""One name per exercise, resolved when a set is written (HUD-283).

Pins, on the MCP path (strict) and the app path (refuses only near-misses):

  * "Dumbbell Curl", "oblique lift", "Sumo Deadlift" and "Lat Pulldown" are
    stored under the canonical name (alias rows, or the log's own spelling)
  * a name matching nothing is refused over MCP with the closest name, and
    created with new_exercise
  * a name that resembles a known one is refused in the app too
  * a weight in a name is refused on every path
  * case, punctuation, word order and plurals are one name
  * a stored variant does not come back as its own canonical name
  * the app's add_set, add_custom_exercise and /save all go through the resolver

    .venv/bin/python backend/services/test_exercise_names.py
"""

import ast
import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import exercise_names as N  # noqa: E402
from backend.services import workout_log as L  # noqa: E402
from backend.migrations import m217_canonical_exercise_names as M217  # noqa: E402

failures: list[str] = []
TODAY = date(2026, 10, 17)
NOW = datetime(2026, 10, 17, 9, 0, tzinfo=timezone.utc)


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


SCHEMA = """
CREATE TABLE manual_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, start_time TIMESTAMP,
    end_time TIMESTAMP, duration_seconds INTEGER, notes TEXT, timezone TEXT, status TEXT,
    calories INTEGER, activity_type TEXT, source TEXT, client_key TEXT);
CREATE TABLE manual_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER, user_id INTEGER, exercise_name TEXT,
    set_order INTEGER, set_type TEXT, weight_kg REAL, reps INTEGER, rpe REAL,
    distance_meters REAL, duration_seconds REAL, is_warmup_exercise INTEGER DEFAULT 0);
CREATE TABLE exercise_library (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL, is_custom BOOLEAN DEFAULT 0, user_id INTEGER);
CREATE TABLE exercise_aliases (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
    alias TEXT, canonical_name TEXT, origin TEXT);
"""

DB = os.path.join(tempfile.mkdtemp(prefix="exercise_names_test_"), "t.db")


def connect():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def q(sql, params=()):
    c = connect()
    try:
        rows = [dict(r) for r in c.execute(sql, params).fetchall()] if sql.lstrip().upper().startswith("SELECT") else []
        if not sql.lstrip().upper().startswith("SELECT"):
            c.execute(sql, params)
            c.commit()
        return rows
    finally:
        c.close()


def setup_db():
    c = connect()
    c.executescript(SCHEMA)
    # Person 5's log after m217: Strong names in the library, the merges as aliases.
    for name in ("Bicep Curl (Dumbbell)", "Oblique Lift", "Sumo Deadlift (Barbell)", "Lat Pulldown (Cable)",
                 "McGill Curl-Up", "Squat (Barbell)"):
        c.execute("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES (?, 'Other', 1, 5)", (name,))
    for variant, target in M217.MERGES.items():
        c.execute("INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin) "
                  "VALUES (5, ?, ?, 'manual')", (variant, target))
    c.execute("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status) "
              "VALUES (5, 'Old', '2026-03-01 10:00:00', 'Europe/London', 'completed')")
    for ex in ("Bicep Curl (Dumbbell)", "Oblique Lift"):
        c.execute("INSERT INTO manual_sets (workout_id, user_id, exercise_name) VALUES (1, 5, ?)", (ex,))
    c.commit()
    c.close()


def save(names, user=5, **kw):
    spec = L.validate({"name": "S", "exercises": [{"exercise_name": n, "sets": [{"weight_kg": 10, "reps": 5}]}
                                                  for n in names]}, TODAY)
    c = connect()
    try:
        L.save(c, user, spec, tz_name="Europe/London", now_utc=NOW, **kw)
    finally:
        c.close()
    return sorted({r["exercise_name"] for r in q("SELECT exercise_name FROM manual_sets WHERE user_id = ?", (user,))})


def refused(names, user=5, **kw):
    try:
        save(names, user, **kw)
    except N.ExerciseNameError as e:
        return e
    return None


def test_keys():
    k = N.name_key
    check("case and punctuation", k("McGill curl-up") == k("McGill Curlup") == k("mcgill CURL UP"))
    check("word order", k("Curl Bicep (Dumbbell)") == k("Bicep Curl (Dumbbell)"))
    check("a plural", k("Hip Thrusts (Barbell)") == k("Hip Thrust (Barbell)"))
    check("different equipment is a different key", k("Back Extension") != k("GHR Back Extension"))
    check("a load is detected", N.has_load("Deficit Sumo Deadlift (15kg plate)")
          and N.has_load("Big three warmup circuit (15 lb dumbbells)") and not N.has_load("Bicep Curl (Dumbbell)")
          and not N.has_load("Leg Press 45"))


def test_canonical_on_write():
    for typed, want in (("Dumbbell Curl", "Bicep Curl (Dumbbell)"), ("oblique lift", "Oblique Lift"),
                        ("Sumo Deadlift", "Sumo Deadlift (Barbell)"), ("Lat Pulldown", "Lat Pulldown (Cable)"),
                        ("McGill Crunch", "McGill Curl-Up"), ("mcgill curlup", "McGill Curl-Up"),
                        ("Barbell Hip Thrust", "Hip Thrust (Barbell)")):
        for strict in (True, False):
            q("DELETE FROM manual_sets WHERE id > 2")
            names = save([typed], strict_names=strict)
            check(f"{typed!r} is stored as {want!r} ({'MCP' if strict else 'app'})", want in names and typed not in names
                  or typed == want, names)
    q("DELETE FROM manual_sets WHERE id > 2")


def test_sumo_is_not_a_conventional_deadlift():
    # Before HUD-283 the built-in group folded Sumo into Deadlift (Barbell).
    r = N.resolve_one(N.Names(connect(), 99), "Sumo Deadlift (Barbell)")
    check("Sumo Deadlift stays its own exercise", r.name == "Sumo Deadlift (Barbell)", r)
    r = N.resolve_one(N.Names(connect(), 99), "Romanian Deadlift")
    check("a bare Romanian Deadlift names no equipment", r.status == "new" and r.name == "Romanian Deadlift", r)
    r = N.resolve_one(N.Names(connect(), 99), "RDL")
    check("RDL names no equipment", r.status == "new", r)


def test_unknown_names():
    e = refused(["Cossack Squat"], strict_names=True)
    check("MCP refuses a name matching nothing", e is not None and e.code == "unknown_exercise" and e.suggestion is None, e)
    check("and wrote nothing", q("SELECT count(*) AS n FROM manual_sets WHERE id > 2")[0]["n"] == 0)
    check("MCP creates it with new_exercise", "Cossack Squat" in save(["Cossack Squat"], strict_names=True, new_exercise=True))
    q("DELETE FROM manual_sets WHERE id > 2")
    check("the app accepts a genuinely new name", "Cossack Squat" in save(["Cossack Squat"]))
    q("DELETE FROM manual_sets WHERE id > 2")

    e = refused(["Oblique Lifts Machine"], strict_names=True)
    check("a near-miss names the closest exercise", e is not None and e.suggestion == "Oblique Lift", e and e.suggestion)
    e = refused(["Dumbbell Bicep Curl Alternating"], strict_names=False)
    check("the app refuses a near-miss too", e is not None and e.suggestion == "Bicep Curl (Dumbbell)", e and e.suggestion)
    check("unless it is marked new", "Dumbbell Bicep Curl Alternating" in save(["Dumbbell Bicep Curl Alternating"], new_exercise=True))
    q("DELETE FROM manual_sets WHERE id > 2")
    e = refused(["Squat Jump"], strict_names=True)
    check("a name that only shares a word is not a suggestion", e is not None and e.suggestion is None, e and e.suggestion)


def test_suggestions_do_not_cross_a_modifier():
    c = connect()
    c.execute("INSERT INTO exercise_library (name, category, is_custom, user_id) "
              "VALUES ('Incline Bench Press (Barbell)', 'Chest', 1, 5), ('Bench Press (Barbell)', 'Chest', 1, 5)")
    c.commit()
    n = N.Names(c, 5)
    check("Decline is not Incline", N.resolve_one(n, "Decline Bench Press (Barbell)").suggestion is None)
    check("Dumbbell is not Barbell", N.resolve_one(n, "Bench Press (Dumbbell)").suggestion is None)
    check("Split Squat is not Squat (Barbell)", N.resolve_one(n, "Split Squat").suggestion is None)
    try:
        N.resolve_one(n, "x" * 121)
        too_long = False
    except N.ExerciseNameError:
        too_long = True
    check("the app routes' name is capped too", too_long)
    c.execute("DELETE FROM exercise_library WHERE name LIKE '%Bench Press%'")
    c.commit()
    c.close()


def test_automatic_aliases_are_not_applied():
    c = connect()
    c.execute("INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin) "
              "VALUES (5, 'Rope Pushdown', 'Triceps Pushdown (Rope)', 'auto')")
    c.commit()
    r = N.resolve_one(N.Names(c, 5), "Rope Pushdown")
    check("an unreviewed alias is not applied", r.status == "new" and r.name == "Rope Pushdown", r)
    c.execute("DELETE FROM exercise_aliases WHERE alias = 'Rope Pushdown'")
    c.commit()
    c.close()
    n = N.Names(connect(), 5)
    check("a built-in alias needs its target in the person's names",
          N.resolve_one(n, "Front Squat").status == "new", N.resolve_one(n, "Front Squat"))


def test_load_in_name():
    for strict in (True, False):
        e = refused(["Deficit Sumo Deadlift (15kg plate)"], strict_names=strict, new_exercise=True)
        check(f"a weight in the name is refused even as new ({'MCP' if strict else 'app'})",
              e is not None and e.code == "load_in_name", e)
    check("nothing was written", q("SELECT count(*) AS n FROM manual_sets WHERE id > 2")[0]["n"] == 0)


def test_other_people_are_separate():
    # Person 6 has no log: nothing of person 5's names or aliases leaks.
    names = save(["Dumbbell Curl"], user=6)
    check("another person's aliases do not apply", names == ["Dumbbell Curl"], names)
    q("DELETE FROM manual_sets WHERE user_id = 6")


def test_mcp_tool():
    import dna_server as D
    D.get_db = connect
    D.current_user_id = lambda: 5
    D._local_today = lambda: date.today()
    D._zone_now = lambda: "Europe/London"
    D._local_tz_name = lambda day=None: "Europe/London"
    ex = [{"exercise_name": "Dumbbell Curl", "sets": [{"weight_kg": 14, "reps": 8}]}]
    out = json.loads(D.log_workout("Arms", exercises=ex))
    check("log_workout stores the canonical name", out["logged"] is True and
          q("SELECT exercise_name FROM manual_sets WHERE workout_id = ?", (out["id"],)) == [{"exercise_name": "Bicep Curl (Dumbbell)"}], out)
    out = json.loads(D.log_workout("Odd", exercises=[{"exercise_name": "Cossack Squat"}]))
    check("log_workout refuses an unknown name, nothing logged",
          out["logged"] is False and out["code"] == "unknown_exercise" and "new_exercise" in out["error"], out)
    out = json.loads(D.log_workout("Odd", exercises=[{"exercise_name": "Cossack Squat"}], new_exercise=True))
    check("log_workout creates it with new_exercise", out["logged"] is True, out)
    out = json.loads(D.log_workout("Odd", exercises=[{"exercise_name": "Oblique Lifts Machine"}]))
    check("log_workout offers the closest name", out["did_you_mean"] == "Oblique Lift", out)
    res = D.log_workout("Odd", exercises=[{"exercise_name": "Curl (15 lb dumbbells)"}], new_exercise=True)
    check("log_workout refuses a load in the name", json.loads(res)["code"] == "load_in_name", res)
    q("DELETE FROM manual_sets WHERE id > 2")


def test_base_name_resolves(tmp=None):
    """HUD-286: a bare name is the one canonical name that has it as its base."""
    q("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Arnold Press (Dumbbell)', 'Other', 1, 5)")
    q("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Pushdown (Cable)', 'Other', 1, 5)")
    q("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Pushdown (Rope)', 'Other', 1, 5)")
    c = connect()
    try:
        names = N.Names(c, 5)
        for typed in ("Arnold Press", "arnold press", "Arnold press"):
            r = N.resolve_one(names, typed)
            check(f"app path: {typed!r} is Arnold Press (Dumbbell)",
                  (r.status, r.name) == ("alias", "Arnold Press (Dumbbell)"), r)
        r = N.resolve_one(names, "Pushdown")
        check("app path: an ambiguous base is not picked, both offered",
              r.status == "ambiguous" and r.matches == ["Pushdown (Cable)", "Pushdown (Rope)"], r)
    finally:
        c.close()
    check("save: Arnold Press stores the canonical name",
          "Arnold Press (Dumbbell)" in save(["Arnold Press"]) and "Arnold Press" not in save(["arnold press"]))
    e = refused(["Pushdown"], strict_names=True)
    check("save: an ambiguous base is refused with every match",
          e is not None and e.code == "ambiguous_exercise" and e.matches == ["Pushdown (Cable)", "Pushdown (Rope)"], e)
    check("save: new_exercise creates the ambiguous name", "Pushdown" in save(["Pushdown"], new_exercise=True))
    q("DELETE FROM manual_sets WHERE exercise_name = 'Pushdown'")
    import dna_server as D
    D.get_db = connect
    D.current_user_id = lambda: 5
    D._local_today = lambda: date.today()
    D._zone_now = lambda: "Europe/London"
    D._local_tz_name = lambda day=None: "Europe/London"
    out = json.loads(D.log_workout("Press", exercises=[{"exercise_name": "Arnold Press", "sets": [{"weight_kg": 12, "reps": 8}]}]))
    check("MCP log_workout: Arnold Press is Arnold Press (Dumbbell)", out["logged"] is True and
          q("SELECT DISTINCT exercise_name FROM manual_sets WHERE workout_id = ?", (out["id"],))
          == [{"exercise_name": "Arnold Press (Dumbbell)"}], out)
    out = json.loads(D.log_workout("Curls", exercises=[{"exercise_name": "Pushdown"}]))
    check("MCP log_workout: an ambiguous base is refused with matches", out["logged"] is False and
          out["code"] == "ambiguous_exercise" and len(out["matches"]) == 2, out)
    # Precedence: a bare name already in the log is not refused when ambiguous;
    # a built-in bare name stands; a pull-up is not an assisted pull-up.
    q("INSERT INTO manual_workouts (user_id, name, start_time, timezone, status) "
      "VALUES (5, 'P', '2026-03-02 10:00:00', 'Europe/London', 'completed')")
    wid = q("SELECT MAX(id) AS i FROM manual_workouts")[0]["i"]
    q("INSERT INTO manual_sets (workout_id, user_id, exercise_name) VALUES (?, 5, 'Pushdown')", (wid,))
    q("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Plank', 'Core', 0, NULL)")
    q("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Plank (Weighted)', 'Core', 1, 5)")
    q("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES ('Pull Up (Assisted)', 'Back', 1, 5)")
    c = connect()
    try:
        names = N.Names(c, 5)
        r = N.resolve_one(names, "Pushdown")
        check("a bare name already logged stays exact when its base is ambiguous", r.status == "exact", r)
        r = N.resolve_one(names, "Plank")
        check("a built-in bare name stands", (r.status, r.name) == ("exact", "Plank"), r)
        r = N.resolve_one(names, "Pull Up")
        check("a bare pull-up is not an assisted one", r.name == "Pull Up" and r.status == "new", r)
    finally:
        c.close()
    q("DELETE FROM manual_sets WHERE exercise_name = 'Pushdown'")
    q("DELETE FROM exercise_library WHERE name IN ('Plank', 'Plank (Weighted)', 'Pull Up (Assisted)')")
    out = json.loads(D.log_workout("Odd", exercises=[{"exercise_name": "Cossack Squat"}]))
    check("a refusal that is not ambiguous carries no matches", out.get("matches") is None, out)
    add_set = _fn_source(os.path.join(ROOT, "backend", "routers", "workouts_logging.py"), "add_set")
    check("add_set refuses an ambiguous base", 'res.status == "ambiguous"' in add_set)
    q("DELETE FROM manual_sets WHERE id > 2")
    q("DELETE FROM exercise_library WHERE name IN ('Arnold Press (Dumbbell)', 'Pushdown (Cable)', 'Pushdown (Rope)')")


def _fn_source(path, name):
    src = open(path).read()
    fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(src, fn)


def test_app_routes_resolve():
    router = os.path.join(ROOT, "backend", "routers", "workouts_logging.py")
    add_set = _fn_source(router, "add_set")
    check("add_set resolves the name before the insert",
          "resolve_one(" in add_set and add_set.index("resolve_one(") < add_set.index("INSERT INTO manual_sets"))
    custom = _fn_source(router, "add_custom_exercise")
    check("add_custom_exercise resolves first, and 409s a near-miss unless confirmed",
          "resolve_one(" in custom and "confirm_new" in custom and "409" in custom
          and custom.index("resolve_one(") < custom.index("INSERT INTO exercise_library"))
    save_fn = _fn_source(router, "save_workout")
    check("/save passes new_exercise and answers a refused name with 422",
          "new_exercise=" in save_fn and "ExerciseNameError" in save_fn and "422" in save_fn)
    check("the built-in groups live in one place",
          "_EXERCISE_ALIAS_GROUPS = [" not in open(router).read())


def _run():
    setup_db()
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
