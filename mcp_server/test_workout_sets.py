#!/usr/bin/env python3
"""Adding, editing and deleting sets inside an existing workout (HUD-287).

Exercise edits during a session must preserve the following invariants.

  * the first empty placeholder row of the exercise is filled before anything
    is appended, and appending continues the exercise's own order
  * a new exercise goes after the last one; names run through the resolver
  * update_set changes what it is given, null clears, the rest is untouched
  * delete_set removes one row and renumbers nothing
  * Strong, Apple Health and other imported sessions are refused by name
  * in progress or completed, the status never changes, and a finished
    session's calories follow the sets
  * everything is scoped to the caller, and get_workout_detail carries set_id

    .venv/bin/python mcp_server/test_workout_sets.py
"""

import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"

import dna_server as D  # noqa: E402
from backend.services import workout_sets as WS  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:400]}")
        failures.append(name)


class _KeepOpen:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


ME, ME_ID = "alice@example.com", 1
SCHEMA = """
CREATE TABLE manual_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, start_time TIMESTAMP,
    end_time TIMESTAMP, duration_seconds INTEGER, notes TEXT, timezone TEXT, status TEXT,
    calories INTEGER, activity_type TEXT, source TEXT, client_key TEXT, updated_at TIMESTAMP,
    plan_json TEXT, plan_date DATE);
CREATE TABLE manual_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER, user_id INTEGER, exercise_name TEXT,
    set_order INTEGER, set_type TEXT DEFAULT 'working', weight_kg REAL, reps INTEGER, rpe REAL,
    distance_meters REAL, duration_seconds REAL, notes TEXT, completed_at TIMESTAMP,
    is_warmup_exercise INTEGER DEFAULT 0, target_weight_kg REAL, target_reps INTEGER, target_rpe REAL,
    target_duration_seconds REAL, target_distance_meters REAL);
CREATE TABLE manual_exercise_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER,
    user_id INTEGER, exercise_name TEXT, notes TEXT NOT NULL DEFAULT '');
CREATE TABLE exercise_library (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL, is_custom BOOLEAN DEFAULT 0, user_id INTEGER);
CREATE TABLE exercise_aliases (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
    alias TEXT, canonical_name TEXT, origin TEXT);
"""

REFRESHED: list = []


def seed():
    """Workout 1: open, with three empty Arnold press rows and a filled curl.
    2: completed manual. 3: Strong. 4: Apple Health. 5: someone else's."""
    D.set_caller_email(ME, ME_ID)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for n in ("Arnold Press (Dumbbell)", "Bicep Curl (Dumbbell)", "Lateral Raise (Dumbbell)"):
        conn.execute("INSERT INTO exercise_library (name, category, is_custom, user_id) "
                     "VALUES (?, 'Other', 1, ?)", (n, ME_ID))
    conn.execute("INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin) "
                 "VALUES (?, 'Arnold Press', 'Arnold Press (Dumbbell)', 'manual')", (ME_ID,))
    for wid, uid, status, source in ((1, ME_ID, "in_progress", None), (2, ME_ID, "completed", "manual"),
                                     (3, ME_ID, "completed", "strong"),
                                     (4, ME_ID, "completed", "healthkit"), (5, 99, "in_progress", None)):
        conn.execute("INSERT INTO manual_workouts (id, user_id, name, start_time, duration_seconds, "
                     "timezone, status, source) VALUES (?, ?, 'W', '2026-10-18 10:00:00', 3600, "
                     "'Europe/London', ?, ?)", (wid, uid, status, source))

    def ins(wid, uid, ex, order, st="working", w=None, r=None):
        conn.execute("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, "
                     "set_type, weight_kg, reps) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (wid, uid, ex, order, st, w, r))
    ins(1, ME_ID, "Bicep Curl (Dumbbell)", 1, w=12, r=10)
    for o in (2, 3, 4):
        ins(1, ME_ID, "Arnold Press (Dumbbell)", o)
    ins(1, ME_ID, "Lateral Raise (Dumbbell)", 5, w=6, r=15)
    ins(2, ME_ID, "Bicep Curl (Dumbbell)", 1, w=10, r=10)
    ins(3, ME_ID, "Bicep Curl (Dumbbell)", 1, w=10, r=10)
    ins(4, ME_ID, "Bicep Curl (Dumbbell)", 1, w=10, r=10)
    ins(5, 99, "Bicep Curl (Dumbbell)", 1, w=10, r=10)
    conn.commit()
    D.get_db = lambda: _KeepOpen(conn)  # noqa: E731
    REFRESHED.clear()
    WS._refresh_summary = lambda uid: REFRESHED.append(uid)  # noqa: E731
    return conn


def call(fn, *a, **kw):
    return json.loads(fn(*a, **kw))


def sets_of(conn, wid, ex=None):
    q = "SELECT * FROM manual_sets WHERE workout_id = ?"
    args = [wid]
    if ex:
        q += " AND exercise_name = ?"
        args.append(ex)
    return [dict(r) for r in conn.execute(q + " ORDER BY set_order, id", args).fetchall()]


def status(conn, wid):
    return conn.execute("SELECT status FROM manual_workouts WHERE id = ?", (wid,)).fetchone()[0]


ARN = "Arnold Press (Dumbbell)"


def test_fills_the_first_empty_row_and_exposes_set_ids():
    conn = seed()
    out = call(D.add_sets, 1, "Arnold Press", [{"weight_kg": 15, "reps": 12}])
    check("updated", out.get("updated") is True, out)
    rows = sets_of(conn, 1, ARN)
    check("still three rows, none appended", len(rows) == 3, rows)
    check("the lowest set_order took it", (rows[0]["weight_kg"], rows[0]["reps"]) == (15, 12)
          and rows[1]["weight_kg"] is None and rows[2]["weight_kg"] is None, rows)
    check("status untouched", status(conn, 1) == "in_progress")
    arnold = next(e for e in out["exercises"] if e["name"] == ARN)
    check("every set carries set_id", all(isinstance(s.get("set_id"), int) for e in out["exercises"]
                                          for s in e["sets"]), out)
    check("the filled set reads back", arnold["sets"][0]["weight_kg"] == 15 and arnold["sets"][0]["reps"] == 12)
    check("workout volume is returned", out["workout"]["total_volume_kg"] == 12 * 10 + 15 * 12 + 6 * 15, out["workout"])
    check("the summary cache was refreshed", REFRESHED == [ME_ID], REFRESHED)
    detail = call(D.get_workout_detail, "manual", 1)
    check("get_workout_detail has set_id", all("set_id" in s for e in detail["exercises"] for s in e["sets"]))


def test_fills_in_order_then_appends():
    conn = seed()
    call(D.add_sets, 1, ARN, [{"weight_kg": 15, "reps": 12}, {"weight_kg": 15, "reps": 11},
                              {"weight_kg": 15, "reps": 10}, {"weight_kg": 17.5, "reps": 8}])
    rows = sets_of(conn, 1, ARN)
    check("three placeholders filled in order, then one appended",
          [(r["weight_kg"], r["reps"]) for r in rows] == [(15, 12), (15, 11), (15, 10), (17.5, 8)], rows)
    orders = [r["set_order"] for r in sets_of(conn, 1)]
    check("the appended set takes a fresh order: no set_order is shared", len(orders) == len(set(orders)), orders)
    check("and it comes last, as the app numbers a new set", rows[-1]["set_order"] == max(orders), orders)
    check("the other exercises are untouched",
          [(r["weight_kg"], r["reps"]) for r in sets_of(conn, 1, "Bicep Curl (Dumbbell)")] == [(12, 10)])


def test_appending_keeps_the_warmup_exercise_flag_and_rpe():
    conn = seed()
    conn.execute("UPDATE manual_sets SET is_warmup_exercise = 1 WHERE exercise_name = ?", ("Lateral Raise (Dumbbell)",))
    conn.execute("UPDATE manual_sets SET rpe = 7 WHERE exercise_name = ? AND set_order = 2", (ARN,))
    conn.commit()
    call(D.add_sets, 1, "Lateral Raise (Dumbbell)", [{"weight_kg": 6, "reps": 12}])
    check("a set appended to a warmup exercise is still part of it",
          all(r["is_warmup_exercise"] == 1 for r in sets_of(conn, 1, "Lateral Raise (Dumbbell)")))
    call(D.add_sets, 1, ARN, [{"weight_kg": 15, "reps": 12}])
    check("filling a placeholder keeps an rpe already on it", sets_of(conn, 1, ARN)[0]["rpe"] == 7)


def test_ids_are_checked_before_the_database():
    seed()
    for bad in (True, "abc", 1.5, 2**40, 0, -1, None, float("inf")):
        outs = [call(D.add_sets, bad, ARN, [{"reps": 5}]), call(D.update_set, bad, reps=1),
                call(D.delete_set, bad)]
        check(f"id {bad!r} refused", all(o.get("updated") is False for o in outs), outs)


def test_the_remote_wrapper_sends_clears_and_only_what_was_passed():
    import remote_server as R
    sent = []
    orig = R.call_remote_tool
    R.call_remote_tool = lambda name, **kw: sent.append((name, kw)) or "ok"  # noqa: E731
    try:
        fn = R.update_workout_sets.fn if hasattr(R.update_workout_sets, "fn") else R.update_workout_sets
        fn("update", set_id=5, reps=8)
        check("only the passed field is forwarded",
              sent == [("update_workout_sets", {"action": "update", "set_id": 5, "reps": 8})], sent)
        sent.clear()
        fn("update", set_id=5, rpe=None, notes=None)
        check("explicit nulls are forwarded as null",
              sent == [("update_workout_sets", {"action": "update", "set_id": 5, "rpe": None, "notes": None})], sent)
    finally:
        R.call_remote_tool = orig


def test_a_warmup_does_not_fill_a_working_placeholder():
    conn = seed()
    call(D.add_sets, 1, ARN, [{"set_type": "warmup", "weight_kg": 5, "reps": 15}])
    rows = sets_of(conn, 1, ARN)
    check("the warmup was placed before the working placeholders, which remain empty",
          len(rows) == 4 and sum(1 for r in rows if r["weight_kg"] is None) == 3
          and rows[0]["set_type"] == "warmup", rows)


def test_a_new_exercise_goes_after_the_last():
    conn = seed()
    out = call(D.add_sets, 1, "Face Pull", [{"weight_kg": 20, "reps": 15}])
    check("unknown name refused", out.get("updated") is False and out.get("code") == "unknown_exercise", out)
    check("nothing written", len(sets_of(conn, 1)) == 5)
    out = call(D.add_sets, 1, "Face Pull", [{"weight_kg": 20, "reps": 15}], new_exercise=True)
    check("created with the flag", out.get("updated") is True, out)
    rows = sets_of(conn, 1, "Face Pull")
    check("after the last exercise", len(rows) == 1 and rows[0]["set_order"] == 6, rows)


def test_names_are_resolved_and_near_misses_refused():
    conn = seed()
    call(D.add_sets, 1, "lateral  raise (dumbbell)", [{"weight_kg": 8, "reps": 12}])
    rows = sets_of(conn, 1, "Lateral Raise (Dumbbell)")
    check("case and spacing forgiven, stored canonical", len(rows) == 2, rows)
    out = call(D.add_sets, 1, "Latral Raises Dumbell", [{"reps": 5}])
    check("a typo is refused", out.get("updated") is False, out)
    out = call(D.add_sets, 1, "Bicep Curl 20kg", [{"reps": 5}])
    check("a weight in the name is refused", out.get("code") == "load_in_name", out)


def test_validation():
    conn = seed()
    for bad in ([{"weight_kg": 501}], [{"reps": 201}], [{"rpe": 11}], [{"set_type": "failure"}],
                [{"reps": 1.5}], [{"bogus": 1}], [{"weight_kg": 10}] * 21, [], "x"):
        out = call(D.add_sets, 1, ARN, bad)
        check(f"refused: {str(bad)[:40]}", out.get("updated") is False, out)
    check("nothing was written", all(r["weight_kg"] is None for r in sets_of(conn, 1, ARN)))


def test_update_set_partial_and_null_clear():
    conn = seed()
    sid = conn.execute("SELECT id FROM manual_sets WHERE workout_id = 1 AND exercise_name = ? "
                       "AND set_order = 1", ("Bicep Curl (Dumbbell)",)).fetchone()[0]
    conn.execute("UPDATE manual_sets SET rpe = 8, notes = 'slow' WHERE id = ?", (sid,))
    conn.commit()
    out = call(D.update_set, sid, reps=8)
    row = sets_of(conn, 1, "Bicep Curl (Dumbbell)")[0]
    check("only reps changed", (row["weight_kg"], row["reps"], row["rpe"], row["notes"]) == (12, 8, 8, "slow"), row)
    check("answers with the workout", out.get("updated") is True and "exercises" in out)
    call(D.update_set, sid, rpe=None, notes=None)
    row = sets_of(conn, 1, "Bicep Curl (Dumbbell)")[0]
    check("null clears", row["rpe"] is None and row["notes"] is None and row["reps"] == 8, row)
    out = call(D.update_set, sid)
    check("an empty edit is refused", out.get("updated") is False, out)
    out = call(D.update_set, sid, weight_kg=900)
    check("bounds apply", out.get("updated") is False)
    out = call(D.update_set, sid, set_type=None)
    check("set_type can't be cleared", out.get("updated") is False)
    out = call(D.update_set, sid, exercise_name="lateral raise (dumbbell)")
    check("a rename goes through the resolver",
          sets_of(conn, 1, "Lateral Raise (Dumbbell)")[0]["id"] == sid or
          sid in [r["id"] for r in sets_of(conn, 1, "Lateral Raise (Dumbbell)")], out)
    out = call(D.update_set, sid, exercise_name="Nonsense Move")
    check("an unknown rename is refused", out.get("code") == "unknown_exercise", out)
    out = call(D.update_set, sid, exercise_name=None)
    check("exercise_name can't be cleared", out.get("updated") is False)


def test_delete_set_renumbers_nothing():
    conn = seed()
    ids = [r["id"] for r in sets_of(conn, 1, ARN)]
    before = {r["id"]: r["set_order"] for r in sets_of(conn, 1)}
    out = call(D.delete_set, ids[1])
    check("deleted", out.get("updated") is True and ids[1] not in
          [s["set_id"] for e in out["exercises"] for s in e["sets"]], out)
    after = {r["id"]: r["set_order"] for r in sets_of(conn, 1)}
    check("the others keep their set_order",
          after == {k: v for k, v in before.items() if k != ids[1]}, after)
    check("status untouched", status(conn, 1) == "in_progress")
    check("not found is an error", call(D.delete_set, 9999).get("updated") is False)


def test_imported_sessions_are_refused_by_name():
    conn = seed()
    for wid, label in ((3, "Strong"), (4, "Apple Health")):
        sid = sets_of(conn, wid)[0]["id"]
        before = sets_of(conn, wid)
        outs = [call(D.add_sets, wid, "Bicep Curl (Dumbbell)", [{"reps": 5}]),
                call(D.update_set, sid, reps=1), call(D.delete_set, sid)]
        check(f"{label}: all three refused", all(o.get("updated") is False for o in outs), outs)
        check(f"{label}: the refusal names the source", all(label in o["error"] for o in outs), outs)
        check(f"{label}: nothing changed", sets_of(conn, wid) == before)
    out = call(D.add_sets, 12345, "Bicep Curl (Dumbbell)", [{"reps": 5}])
    check("an unknown id (an Oura session, say) is refused", out.get("updated") is False, out)


def test_completed_workouts_work_and_calories_follow():
    conn = seed()
    conn.execute("UPDATE manual_workouts SET calories = 1 WHERE id = 2")
    conn.commit()
    call(D.add_sets, 2, "Bicep Curl (Dumbbell)", [{"weight_kg": 20, "reps": 10}])
    cal = conn.execute("SELECT calories FROM manual_workouts WHERE id = 2").fetchone()[0]
    check("calories recomputed", cal and cal > 1, cal)
    check("still completed", status(conn, 2) == "completed")
    sid = sets_of(conn, 2)[-1]["id"]
    call(D.delete_set, sid)
    cal2 = conn.execute("SELECT calories FROM manual_workouts WHERE id = 2").fetchone()[0]
    check("and again after a delete", cal2 is not None and cal2 < cal, (cal, cal2))
    check("volume shows in the detail", call(D.get_workout_detail, "manual", 2)["workout"]["total_volume_kg"] == 100)
    conn.execute("UPDATE manual_workouts SET calories = NULL WHERE id = 1")
    conn.commit()
    call(D.add_sets, 1, ARN, [{"weight_kg": 15, "reps": 12}])
    check("an open session's calories are left for Finish",
          conn.execute("SELECT calories FROM manual_workouts WHERE id = 1").fetchone()[0] is None)


def test_scoped_to_the_caller():
    conn = seed()
    other = sets_of(conn, 5)[0]
    before = sets_of(conn, 5)
    for out in (call(D.add_sets, 5, "Bicep Curl (Dumbbell)", [{"reps": 5}]),
                call(D.update_set, other["id"], reps=1), call(D.delete_set, other["id"])):
        check("another person's workout is not found", out.get("updated") is False, out)
    check("and is unchanged", sets_of(conn, 5) == before)


def test_registered_everywhere():
    from backend.routers import mcp as M
    from backend.services import activation
    import remote_server as R
    tool = "update_workout_sets"
    check(f"{tool}: router map", tool in M.TOOLS and callable(M.TOOLS[tool]))
    check(f"{tool}: schema", tool in M.TOOL_DESCRIPTIONS)
    check(f"{tool}: remote", hasattr(R, tool))
    check(f"{tool}: counted as a write", activation.NOT_COUNTED.get(tool) == "write")
    desc = M.TOOL_DESCRIPTIONS[tool]["description"]
    check(f"{tool}: says it writes and not to invent",
          "WRITES to the health record" in desc and "never invent" in desc, desc)
    check(f"{tool}: says kg / convert pounds", "convert pounds" in desc, desc)


def test_the_app_writes_one_set_at_a_time_and_follows_the_server():
    src = open(os.path.join(ROOT, "frontend", "src", "components", "WorkoutLogger.tsx")).read()
    check("a set row sends only the boxes that were edited", "dirty.current" in src
          and "if (d.weight && weight)" in src)
    # HUD-425: the weight box carries the unit it was typed in, and
    # lib/units.ts followLiftBox keeps a dirty box and redraws a clean one
    # (run under node by frontend/test_units.py).
    units = open(os.path.join(ROOT, "frontend", "src", "lib", "units.ts")).read()
    check("a box without unsaved typing follows the server",
          "followLiftBox(b, dirty.current.weight, set.weight_kg, lu)" in src
          and "return dirty ? box : liftBox(kg, unit)" in units)
    check("the open workout is fetched again on focus",
          "visibilitychange" in src and "appStateChange" in src
          and "queryKey: ['workouts', 'active']" in src)


def test_hud480_warmups_order_and_volume():
    """HUD-480: (1) log_workout accepts warmup set_type + notes and mentions
    warm-ups in its tool description; (2) add_sets inserts warmup sets before
    that exercise's first working set and renumbers set_order for the workout
    while appending working sets; (3) volume totals exclude warmup sets across
    get_workout_detail, get_workouts, get_exercise_history, and list_exercises
    while max_weight stays across all sets."""
    from datetime import date
    from backend.mcp_tools import TOOL_DESCRIPTIONS, TOOLS

    desc = TOOL_DESCRIPTIONS["log_workout"]["description"]
    check("log_workout description mentions warmup sets", "warmup" in desc.lower(), desc)

    conn = seed()
    # Add tables queried by get_workouts/get_exercise_history/list_exercises
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS strong_sets (id INTEGER PRIMARY KEY, user_id INTEGER, workout_id INTEGER,
            exercise_name TEXT, weight_kg REAL, reps INTEGER);
        CREATE TABLE IF NOT EXISTS strong_workouts (id INTEGER PRIMARY KEY, user_id INTEGER, date TEXT, name TEXT);
        CREATE TABLE IF NOT EXISTS oura_workouts (id TEXT PRIMARY KEY, user_id INTEGER, day TEXT, activity TEXT,
            start_datetime TEXT, duration INTEGER, distance REAL, calories REAL, average_heart_rate REAL,
            max_heart_rate REAL, intensity TEXT, label TEXT, source TEXT);
    """)
    saved_get_db = D.get_db
    saved_today = D._local_today
    saved_zone = D._zone_now
    saved_tz = D._local_tz_name
    saved_refresh = WS._refresh_summary
    D.get_db = lambda: _KeepOpen(conn)
    D._local_today = lambda: date(2026, 11, 15)
    D._zone_now = lambda: "Europe/London"
    D._local_tz_name = lambda day=None: "Europe/London"
    WS._refresh_summary = lambda uid: None
    try:
        # (1) log_workout with warmup sets and notes directly
        w_direct = json.loads(TOOLS["log_workout"](
            name="Warmup direct",
            date="2026-11-14",
            start_time="08:00",
            duration_minutes=45,
            new_exercise=True,
            exercises=[
                {"exercise_name": "Squat (Barbell)", "sets": [
                    {"set_type": "warmup", "weight_kg": 60, "reps": 5, "notes": "paused"},
                    {"set_type": "working", "weight_kg": 100, "reps": 5},
                ]},
            ],
        ))
        check("log_workout with warmup set succeeds", w_direct.get("logged") is True and w_direct["sets"] == 2, w_direct)
        direct_detail = json.loads(D.get_workout_detail("manual", str(w_direct["id"])))
        sq = direct_detail["exercises"][0]
        check("log_workout stores warmup set_type and notes, excludes warmup from volume",
              sq["sets"][0]["set_type"] == "warmup"
              and sq["sets"][0]["notes"] == "paused"
              and sq["total_volume"] == 500.0
              and direct_detail["workout"]["total_volume_kg"] == 500.0,
              direct_detail)

        # (2) Workout 1251 scenario: log Bench working sets (2,300 kg) + Row + Curl (orders 1..10),
        # then add 4 Bench warm-ups (830 kg total) via add_sets.
        w_1251 = json.loads(TOOLS["log_workout"](
            name="Upper 1251",
            date="2026-11-15",
            start_time="09:00",
            duration_minutes=60,
            new_exercise=True,
            exercises=[
                {"exercise_name": "Bench Press (Barbell)", "sets": [
                    {"weight_kg": 100, "reps": 6},
                    {"weight_kg": 100, "reps": 6},
                    {"weight_kg": 100, "reps": 6},
                    {"weight_kg": 100, "reps": 5},
                ]},  # 2,300 kg working
                {"exercise_name": "Barbell Row", "sets": [
                    {"weight_kg": 60, "reps": 10},
                    {"weight_kg": 60, "reps": 10},
                    {"weight_kg": 60, "reps": 10},
                ]},  # 1,800 kg working
                {"exercise_name": "Bicep Curl (Dumbbell)", "sets": [
                    {"weight_kg": 15, "reps": 10},
                    {"weight_kg": 15, "reps": 10},
                    {"weight_kg": 15, "reps": 10},
                ]},  # 450 kg working
            ],
        ))
        wid = w_1251["id"]
        check("1251 baseline logged (3 exercises, 10 sets)",
              w_1251.get("logged") is True and w_1251["exercises"] == 3 and w_1251["sets"] == 10, w_1251)

        # Add 4 Bench warm-ups totaling 830 kg (20x10 + 40x8 + 60x3 + 65x2 = 830 kg)
        added = json.loads(D.add_sets(wid, "Bench Press (Barbell)", [
            {"set_type": "warmup", "weight_kg": 20, "reps": 10},
            {"set_type": "warmup", "weight_kg": 40, "reps": 8},
            {"set_type": "warmup", "weight_kg": 60, "reps": 3},
            {"set_type": "warmup", "weight_kg": 65, "reps": 2},
        ]))
        check("add_sets warmups updated", added.get("updated") is True, added)
        rows = conn.execute(
            "SELECT exercise_name, set_order, set_type, weight_kg FROM manual_sets "
            "WHERE workout_id = ? ORDER BY set_order, id", (wid,),
        ).fetchall()
        got_seq = [(r["exercise_name"], r["set_order"], r["set_type"]) for r in rows]
        check("warm-ups placed before Bench working sets (1-4) and workout renumbered (1-14)",
              got_seq == [
                  ("Bench Press (Barbell)", 1, "warmup"),
                  ("Bench Press (Barbell)", 2, "warmup"),
                  ("Bench Press (Barbell)", 3, "warmup"),
                  ("Bench Press (Barbell)", 4, "warmup"),
                  ("Bench Press (Barbell)", 5, "working"),
                  ("Bench Press (Barbell)", 6, "working"),
                  ("Bench Press (Barbell)", 7, "working"),
                  ("Bench Press (Barbell)", 8, "working"),
                  ("Barbell Row", 9, "working"),
                  ("Barbell Row", 10, "working"),
                  ("Barbell Row", 11, "working"),
                  ("Bicep Curl (Dumbbell)", 12, "working"),
                  ("Bicep Curl (Dumbbell)", 13, "working"),
                  ("Bicep Curl (Dumbbell)", 14, "working"),
              ], got_seq)

        # Also add a warm-up to the middle exercise (Barbell Row) with a heavier test weight (120 kg)
        # to verify middle-exercise insertion AND max_weight keeping all sets!
        json.loads(D.add_sets(wid, "Barbell Row", [{"set_type": "warmup", "weight_kg": 120, "reps": 1}]))
        rows_mid = conn.execute(
            "SELECT exercise_name, set_order, set_type FROM manual_sets "
            "WHERE workout_id = ? ORDER BY set_order, id", (wid,),
        ).fetchall()
        check("middle-exercise warmup lands right before Row's first working set (order 9)",
              [(r["exercise_name"], r["set_order"], r["set_type"]) for r in rows_mid[7:12]] == [
                  ("Bench Press (Barbell)", 8, "working"),
                  ("Barbell Row", 9, "warmup"),
                  ("Barbell Row", 10, "working"),
                  ("Barbell Row", 11, "working"),
                  ("Barbell Row", 12, "working"),
              ], [(r["exercise_name"], r["set_order"], r["set_type"]) for r in rows_mid])

        # Adding a working set later still appends at the end
        json.loads(D.add_sets(wid, "Bench Press (Barbell)", [{"set_type": "working", "weight_kg": 80, "reps": 0}]))
        last_row = conn.execute(
            "SELECT exercise_name, set_order, set_type FROM manual_sets "
            "WHERE workout_id = ? ORDER BY set_order DESC LIMIT 1", (wid,),
        ).fetchone()
        check("working set added later appends at end (order 16)",
              (last_row["exercise_name"], last_row["set_order"], last_row["set_type"])
              == ("Bench Press (Barbell)", 16, "working"), dict(last_row))

        # (3) Volume excludes warm-ups across all 4 tools; max_weight includes all sets
        det = json.loads(D.get_workout_detail("manual", str(wid)))
        by_ex = {e["name"]: e for e in det["exercises"]}
        check("get_workout_detail: Bench total_volume is 2,300 kg (not 3,130 kg)",
              by_ex["Bench Press (Barbell)"]["total_volume"] == 2300.0, by_ex["Bench Press (Barbell)"])
        check("get_workout_detail: Row total_volume excludes warmup (1,800) while max_weight includes warmup (120)",
              by_ex["Barbell Row"]["total_volume"] == 1800.0 and by_ex["Barbell Row"]["max_weight"] == 120.0,
              by_ex["Barbell Row"])
        check("get_workout_detail: workout total_volume_kg excludes all warmups (4,550 kg)",
              det["workout"]["total_volume_kg"] == 4550.0, det["workout"])

        wk_list = json.loads(D.get_workouts(days=30, source="manual"))
        w1251_row = next(w for w in wk_list["workouts"] if str(w["id"]) == str(wid))
        check("get_workouts: total_volume_kg excludes warmups (4,550 kg)",
              w1251_row["total_volume_kg"] == 4550.0, w1251_row)

        hist_bench = json.loads(D.get_exercise_history("Bench Press (Barbell)"))
        check("get_exercise_history: Bench session & all-time volume are 2,300 kg",
              hist_bench["history"][0]["volume_kg"] == 2300.0
              and hist_bench["statistics"]["manual"]["total_volume_kg"] == 2300.0, hist_bench)
        hist_row = json.loads(D.get_exercise_history("Barbell Row"))
        check("get_exercise_history: Row excludes warmup volume (1,800) but keeps max_weight (120)",
              hist_row["history"][0]["volume_kg"] == 1800.0
              and hist_row["statistics"]["manual"]["total_volume_kg"] == 1800.0
              and hist_row["statistics"]["manual"]["all_time_max_weight_kg"] == 120.0, hist_row)

        listed = json.loads(D.list_exercises(search="Bench Press"))
        bench_item = next(e for e in listed["exercises"] if e["name"] == "Bench Press (Barbell)")
        check("list_exercises: Bench volume is 2,300 kg (excludes warmups)",
              bench_item["manual"]["total_volume_kg"] == 2300.0, bench_item)
        listed_row = json.loads(D.list_exercises(search="Barbell Row"))
        row_item = next(e for e in listed_row["exercises"] if e["name"] == "Barbell Row")
        check("list_exercises: Row volume excludes warmup (1,800) and max_weight keeps all sets (120)",
              row_item["manual"]["total_volume_kg"] == 1800.0
              and row_item["manual"]["max_weight_kg"] == 120.0, row_item)
    finally:
        D.get_db = saved_get_db
        D._local_today = saved_today
        D._zone_now = saved_zone
        D._local_tz_name = saved_tz
        WS._refresh_summary = saved_refresh


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # a crash is a failure, not a skip
                import traceback
                traceback.print_exc()
                failures.append(f"{name}: {e}")
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
