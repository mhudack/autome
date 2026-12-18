#!/usr/bin/env python3
"""m217 (HUD-283): one name per exercise, in the log and in the library.

On SQLite: the confirmed merges rewrite manual_sets (and only for a person
with a Strong import). Ambiguous lifts stay unchanged. A
weight in a name moves into weight_kg or the notes; a spelling variant of a
Strong name takes the Strong spelling; unconfirmed names are left alone and
reported; aliases are added and the Romanian Deadlift one removed; the library
is seeded with Strong names and loses its duplicates; a second run does
nothing; `undo` restores every row.

    .venv/bin/python backend/migrations/test_m217_canonical_exercise_names.py
"""

from __future__ import annotations

import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

from backend.migrations import m217_canonical_exercise_names as M  # noqa: E402

_fails: list[str] = []


def check(name, ok, detail=None):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT);
        CREATE TABLE manual_workouts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT,
            start_time TEXT, timezone TEXT, source TEXT);
        CREATE TABLE manual_sets (id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER, user_id INTEGER,
            exercise_name TEXT, weight_kg REAL, reps INTEGER, notes TEXT);
        CREATE TABLE exercise_aliases (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            alias TEXT, canonical_name TEXT, origin TEXT);
        CREATE TABLE exercise_library (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL, muscle_group TEXT, equipment TEXT, is_compound BOOLEAN DEFAULT 0,
            is_custom BOOLEAN DEFAULT 0, user_id INTEGER, is_time_based BOOLEAN DEFAULT 0);
        CREATE TABLE exercise_rename_log_m217 (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            kind TEXT, ref_id INTEGER, old_name TEXT, new_name TEXT, old_weight REAL, old_notes TEXT,
            row_json TEXT, created_at TEXT);
    """)
    conn.execute("INSERT INTO users VALUES (1, 'a@example.test'), (2, 'b@example.test'), (3, 'c@example.test')")
    return conn


def _workout(conn, user, day, sets, source="manual", tz="Europe/London"):
    wid = conn.execute("INSERT INTO manual_workouts (user_id, name, start_time, timezone, source) "
                       "VALUES (?, 'W', ?, ?, ?)", (user, f"{day} 10:00:00", tz, source)).lastrowid
    for ex, w in sets:
        conn.execute("INSERT INTO manual_sets (workout_id, user_id, exercise_name, weight_kg, reps) "
                     "VALUES (?, ?, ?, ?, 5)", (wid, user, ex, w))


def _names(conn, user=1):
    return sorted((r["exercise_name"], r["weight_kg"], r["notes"]) for r in conn.execute(
        "SELECT * FROM manual_sets WHERE user_id = ?", (user,)))


def _snapshot(conn):
    return [[tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY id")]
            for t in ("manual_sets", "exercise_aliases", "exercise_library")]


def test_plan():
    canon = {M._key("Oblique Lift"): "Oblique Lift", M._key("Bicep Curl (Dumbbell)"): "Bicep Curl (Dumbbell)"}
    def p(n, w=None, notes=None, src="manual"):
        return M.plan_set(n, w, notes, src, canon, M.MERGES)
    check("Dumbbell Curl -> Bicep Curl (Dumbbell)", p("Dumbbell Curl")[0] == "Bicep Curl (Dumbbell)")
    check("case/spelling takes the Strong spelling", p("oblique lift")[0] == "Oblique Lift")
    check("word order and a plural", p("Curl Bicep Dumbbell")[0] == "Bicep Curl (Dumbbell)")
    check("Strong rows are not respelled", p("curl bicep dumbbell", src="strong")[0] == "curl bicep dumbbell")
    check("Big Three circuit in lb: name and kg", p("Big three warmup circuit (15 lb dumbbells)")[:2] == ("Big Three", 6.8))
    check("Big Three in kg", p("Big three warmup circuit (7 kg dumbbells)")[:2] == ("Big Three", 7.0))
    check("an existing weight is kept", p("Big three warmup circuit (15 lb dumbbells)", 9.0)[1] == 9.0)
    check("bare circuit has no weight to move", p("Big three warmup circuit")[:2] == ("Big Three", None))
    n = p("Single Leg RDL (slow tempo, light kettlebells)", 15.0)
    check("single-leg RDL: name, weight kept, setup in notes",
          n == ("Single Leg Romanian Deadlift", 15.0, "Setup: slow tempo, light kettlebells"), n)
    n = p("Deficit Sumo Deadlift (15kg plate)", 100.0, "felt heavy")
    check("another load suffix: base name, setup appended to notes",
          n == ("Deficit Sumo Deadlift", 100.0, "felt heavy (Setup: 15kg plate)"), n)
    check("a load suffix on a Strong row is left alone",
          p("Deficit Sumo Deadlift (15kg plate)", 100.0, src="strong")[0] == "Deficit Sumo Deadlift (15kg plate)")
    check("a bare load suffix is the weight", p("Goblet Squat (24 kg)")[:3] == ("Goblet Squat", 24.0, None))
    check("bare lifts keep their names", p("Squat")[0] == "Squat" and
          p("Romanian Deadlift")[0] == "Romanian Deadlift")
    for keep in ("Back Extension", "GHR Back Extension", "Glute Bridge", "Banded Glute Bridge",
                 "Single Leg Glute Bridge", "Lying Leg Curl (Machine)",
                 "Big Three – External Rotation", "Some New Thing"):
        check(f"{keep} left alone", p(keep)[0] == keep)
    check("Hamstring Curl -> Leg Curl", p("Hamstring Curl")[0] == "Leg Curl")
    check("Shoulder Taps -> Plank Shoulder Taps", p("Shoulder Taps")[0] == "Plank Shoulder Taps")
    check("Shoulder rotations (dumbbell) -> Shoulder Rotation Prone",
          p("Shoulder rotations (dumbbell)")[0] == "Shoulder Rotation Prone")


def test_run_and_undo():
    conn = _db()
    # Person 1 imported Strong; person 2 did not.
    _workout(conn, 1, "2004-01-10", [("Bicep Curl (Dumbbell)", 12), ("Oblique Lift", 20), ("Lat Pulldown (Cable)", 50),
                                     ("Leg Curl", 30), ("Back Extension", 0), ("Sumo Deadlift (Barbell)", 120),
                                     ("Squat (Barbell)", 100), ("Romanian Deadlift (Barbell)", 60)], "strong")
    _workout(conn, 1, "2004-06-02", [("Romanian Deadlift", 20), ("Romanian Deadlift", 45), ("Sumo Deadlift", 120),
                                     ("Lat Pulldown", 55)])
    # Hip thrusts: Strong has no "Hip Thrust (Barbell)".
    _workout(conn, 1, "2004-05-01", [("Barbell Hip Thrust", 120), ("Hip Thrust", 85)])
    # Person 3 has a Strong log with none of these canonical names.
    _workout(conn, 3, "2004-01-10", [("Shoulder Press (Barbell)", 40), ("Cable Fly", 10)], "strong")
    _workout(conn, 3, "2004-06-02", [("Shoulder Press", 40), ("Bicep Curl", 12), ("Romanian Deadlift", 45)])
    _workout(conn, 1, "2004-06-03", [("Squat", 100), ("oblique lift", 22)])
    _workout(conn, 1, "2004-06-04", [("Dumbbell Curl", 14), ("Big three warmup circuit (15 lb dumbbells)", None),
                                     ("Glute Bridge", 0), ("Cossack Squat", 10)])
    _workout(conn, 2, "2004-06-04", [("Dumbbell Curl", 14), ("Sumo Deadlift", 80)])
    conn.executemany("INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin) VALUES (?,?,?,?)",
                     [(1, "Romanian Deadlift", "Romanian Deadlift (Dumbbell)", "auto"),
                      (1, "Sumo Deadlift", "Sumo Deadlift (Barbell)", "auto"),
                      (3, "Romanian Deadlift", "Romanian Deadlift (Barbell)", "auto")])
    conn.executemany("INSERT INTO exercise_library (name, category, is_custom, user_id) VALUES (?,?,?,?)",
                     [("Squat (Barbell)", "Legs", 0, None), ("Oblique lift", "Core", 1, 1), ("Sumo Deadlift", "Back", 1, 1),
                      ("Cossack Squat", "Legs", 1, 1), ("Dumbbell Curl", "Arms", 1, 2)])
    conn.commit()
    before = _snapshot(conn)

    out = M.run(conn, "?")
    conn.commit()
    got = {(r[0], r[1]) for r in _names(conn)}
    check("manual-era sets take the canonical names",
          {("Bicep Curl (Dumbbell)", 14.0), ("Sumo Deadlift (Barbell)", 120.0), ("Lat Pulldown (Cable)", 55.0),
           ("Romanian Deadlift", 45.0), ("Squat (Barbell)", 100.0), ("Oblique Lift", 22.0)} <= got, got)
    check("an unsupported equipment assignment is skipped",
          ("Hip Thrust", 85.0) in got and ("Romanian Deadlift", 20.0) in got, got)
    check("Big Three carries the dumbbell weight", ("Big Three", 6.8) in got, got)
    check("an unconfirmed name is left alone", ("Cossack Squat", 10.0) in got and ("Glute Bridge", 0.0) in got)
    check("Strong rows are untouched", ("Back Extension", 0.0) in got and ("Leg Curl", 30.0) in got)
    check("a Strong user whose log lacks the canonical names keeps their names",
          _names(conn, 3) == [("Bicep Curl", 12.0, None), ("Romanian Deadlift", 45.0, None),
                              ("Shoulder Press", 40.0, None), ("Shoulder Press (Barbell)", 40.0, None),
                              ("Cable Fly", 10.0, None)] or
          sorted(x[0] for x in _names(conn, 3)) == sorted(["Bicep Curl", "Romanian Deadlift", "Shoulder Press",
                                                          "Shoulder Press (Barbell)", "Cable Fly"]), _names(conn, 3))
    check("a person without a Strong import is untouched",
          _names(conn, 2) == [("Dumbbell Curl", 14.0, None), ("Sumo Deadlift", 80.0, None)], _names(conn, 2))
    check("the unmerged names are reported with counts",
          out["unmerged"][1] == {"Cossack Squat": 1, "Glute Bridge": 1, "Romanian Deadlift": 2,
                                 "Squat": 1, "Hip Thrust": 1, "Barbell Hip Thrust": 1}, out["unmerged"])
    aliases = {r["alias"]: r["canonical_name"] for r in conn.execute("SELECT * FROM exercise_aliases WHERE user_id = 1")}
    check("the Romanian Deadlift alias is gone", "Romanian Deadlift" not in aliases, aliases)
    check("another person's alias with a different target stays",
          conn.execute("SELECT count(*) FROM exercise_aliases WHERE user_id = 3 AND alias = 'Romanian Deadlift'").fetchone()[0] == 1)
    check("no alias was written for a person whose log lacks the target",
          conn.execute("SELECT count(*) FROM exercise_aliases WHERE user_id = 3 AND lower(alias) IN "
          "('shoulder press', 'bicep curl', 'lat pulldown', 'face pull') AND origin = 'manual'").fetchone()[0] == 0)
    check("an automatic alias that matches a decision becomes manual",
          conn.execute("SELECT origin FROM exercise_aliases WHERE user_id = 1 AND alias = 'Sumo Deadlift'").fetchone()[0] == "manual")
    check("merges became aliases", aliases.get("dumbbell curl") == "Bicep Curl (Dumbbell)"
          and aliases.get("Sumo Deadlift") == "Sumo Deadlift (Barbell)", aliases)
    check("no alias for the ambiguous names", "squat" not in aliases)
    lib = {r["name"]: r["user_id"] for r in conn.execute("SELECT * FROM exercise_library")}
    check("Strong names are seeded for the person", lib.get("Bicep Curl (Dumbbell)") == 1 and lib.get("Oblique Lift") == 1
          and lib.get("McGill Curl-Up") == 1, lib)
    check("a built-in is not duplicated", "Squat (Barbell)" in lib and lib["Squat (Barbell)"] is None)
    check("duplicate custom entries are gone", "Oblique lift" not in lib and "Sumo Deadlift" not in lib, lib)
    check("a genuinely new custom entry stays; others' entries stay", "Cossack Squat" in lib and "Dumbbell Curl" in lib, lib)
    check("equipment parsed from the name",
          conn.execute("SELECT equipment FROM exercise_library WHERE name = 'Bicep Curl (Dumbbell)'").fetchone()[0] == "Dumbbell")

    mid = _snapshot(conn)
    again = M.run(conn, "?")
    check("a second run changes nothing", again["sets"] == 0 and again["aliases_added"] == 0
          and again["library_added"] == 0 and again["library_removed"] == 0 and _snapshot(conn) == mid, again)

    # A set edited after the migration is not put back over the edit.
    conn.execute("UPDATE manual_sets SET exercise_name = 'Curl, my own name' WHERE exercise_name = 'Bicep Curl (Dumbbell)' "
                 "AND user_id = 1 AND weight_kg = 14")
    users = M.undo(conn, "?")
    conn.commit()
    check("undo leaves a set renamed since", conn.execute(
        "SELECT count(*) FROM manual_sets WHERE exercise_name = 'Curl, my own name'").fetchone()[0] == 1)
    check("undo names the people whose sets moved", users == [1], users)
    conn.execute("UPDATE manual_sets SET exercise_name = 'Dumbbell Curl' WHERE exercise_name = 'Curl, my own name'")
    after = _snapshot(conn)
    # Seeded and added rows get new ids on reinsert only for removed ones; compare content.
    strip = lambda snap: [sorted(tuple(x for x in r[1:]) for r in t) for t in snap]
    check("undo restores sets, aliases and library", strip(after) == strip(before),
          [a for a, b in zip(strip(after), strip(before)) if a != b])
    check("undo empties the log", conn.execute("SELECT count(*) FROM exercise_rename_log_m217").fetchone()[0] == 0)


def test_per_user_equipment():
    conn = _db()
    for uid, equipment in [(1, "Hip Thrust (Barbell)"), (2, "Leg Curl")]:
        _workout(conn, uid, "2001-01-01", [(equipment, 10)], "strong")
        _workout(conn, uid, "2001-01-02", [("Hip Thrust", 25)])
    M.run(conn, "?")
    check("only the user with matching equipment gets the merge",
          ("Hip Thrust (Barbell)", 25.0, None) in _names(conn, 1)
          and ("Hip Thrust", 25.0, None) in _names(conn, 2))
    M.undo(conn, "?")
    check("undo restores the bare lift", ("Hip Thrust", 25.0, None) in _names(conn, 1))


def _run():
    test_plan()
    test_per_user_equipment()
    test_run_and_undo()
    if _fails:
        print(f"\n{len(_fails)} FAILED: {_fails}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
