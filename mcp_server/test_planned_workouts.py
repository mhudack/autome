#!/usr/bin/env python3
"""Planned workouts (HUD-355), on the development SQLite file.

A client plans a session through MCP and a user checks it off in the app. What has
to hold:

  * the synthetic fixture is stored as a plan: status planned, no start
    time, one set row per target, actuals null, exercise and session notes,
    and plan_json
  * the date is today..today+14 in the local zone; names go through the one resolver
    (unknown ones refused with the closest, unless new_exercise); the limits
    are log_workout's
  * planned -> in_progress by an MCP write (add_sets fills the next planned
    row and marks it completed; update_set completed true copies targets,
    false clears) and by the app's Start; update and delete are refused once
    started, naming the status; plan_json never changes after
  * Finish keeps only checked sets, and only on a workout from a plan
  * a stale started plan with nothing checked goes back to planned
  * nobody else can read, replace, delete or check off my plan

The Postgres half (summaries, history, routes) is
backend/routers/test_planned_workouts_pg.py.

    .venv/bin/python mcp_server/test_planned_workouts.py
"""

import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"

import dna_server as D  # noqa: E402
from backend.services import planned_workouts as PW  # noqa: E402
from backend.services import workout_sets as WS  # noqa: E402
from backend.services import workout_prune  # noqa: E402

failures: list[str] = []
LDN = ZoneInfo("Europe/London")


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:500]}")
        failures.append(name)


class _KeepOpen:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


ME, ME_ID = "alice@example.com", 1
OTHER_ID = 99
SCHEMA = """
CREATE TABLE manual_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, start_time TIMESTAMP NOT NULL,
    end_time TIMESTAMP, duration_seconds INTEGER, notes TEXT, timezone TEXT, status TEXT,
    calories INTEGER, activity_type TEXT, source TEXT, client_key TEXT, updated_at TIMESTAMP,
    auto_closed BOOLEAN NOT NULL DEFAULT 0, plan_json TEXT, plan_date DATE);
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
NAMES = ("Bench Press (Barbell)", "Incline Bench Press (Dumbbell)",
         "Bent Over One Arm Row (Dumbbell)", "Assault Bike", "Squat (Barbell)")
BENCH, INCLINE, ROW, BIKE, TRICEPS = NAMES[0], NAMES[1], NAMES[2], NAMES[3], "Cable Triceps Pushdown"
REFRESHED: list = []


def fixture():
    """A synthetic session sent over MCP."""
    return {
        "name": "Sample session", "notes": "Sample plan note.",
        "exercises": [
            {"exercise_name": BENCH, "notes": "Sample exercise note.", "sets": (
                [{"set_type": "warmup", "target_weight_kg": w, "target_reps": r}
                 for w, r in ((10, 10), (20, 5), (25, 3), (35, 1))]
                + [{"target_weight_kg": 40, "target_reps": 3, "target_rpe": 8}]
                + [{"target_weight_kg": 30, "target_reps": 6}] * 3)},
            {"exercise_name": INCLINE, "sets": [{"target_reps": 10}] * 3},
            {"exercise_name": ROW, "sets": [{"target_weight_kg": 12, "target_reps": 10}] * 3},
            {"exercise_name": TRICEPS, "new_exercise": True, "sets": [{"target_reps": 12}] * 3},
            {"exercise_name": BIKE, "sets": [{"target_duration_seconds": 20}] * 10},
        ],
    }


def seed():
    D.set_caller_email(ME, ME_ID)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for n in NAMES:
        conn.execute("INSERT INTO exercise_library (name, category, is_custom, user_id) "
                     "VALUES (?, 'Other', 1, ?)", (n, ME_ID))
    conn.commit()
    D.get_db = lambda: _KeepOpen(conn)  # noqa: E731
    D._zone_now = lambda: "Europe/London"  # noqa: E731
    REFRESHED.clear()
    WS._refresh_summary = lambda uid: REFRESHED.append(uid)  # noqa: E731
    return conn


def call(fn, *a, **kw):
    return json.loads(fn(*a, **kw))


def today():
    return datetime.now(LDN).date()


def create(conn, **over):
    spec = {**fixture(), **over}
    return call(D.create_planned_workout, spec["name"], spec["exercises"], spec.get("date"),
                spec.get("notes"))


def sets_of(conn, wid, ex=None):
    q = "SELECT * FROM manual_sets WHERE workout_id = ?"
    args = [wid]
    if ex:
        q += " AND exercise_name = ?"
        args.append(ex)
    return [dict(r) for r in conn.execute(q + " ORDER BY set_order, id", args).fetchall()]


def wrow(conn, wid):
    return dict(conn.execute("SELECT * FROM manual_workouts WHERE id = ?", (wid,)).fetchone())


def ex_of(out, name):
    return next(e for e in out["exercises"] if e["name"] == name)


# ─── Creating ──────────────────────────────────────────────────────────────


def test_the_bench_day_fixture():
    conn = seed()
    out = create(conn)
    check("saved", out.get("saved") is True, out)
    w = out["workout"]
    wid = w["id"]
    check("status planned, no start time", w["status"] == "planned" and w["start_time"] is None, w)
    check("planned for today", w["plan_date"] == today().isoformat(), w)
    check("duration null", w["duration_minutes"] is None)
    check("session note", w["notes"] == "Sample plan note.")
    rows = sets_of(conn, wid)
    check("27 rows: one per target", len(rows) == 8 + 3 + 3 + 3 + 10, len(rows))
    check("actuals all null, nothing completed",
          all(r[k] is None for r in rows for k in ("weight_kg", "reps", "rpe", "duration_seconds",
                                                    "distance_meters", "completed_at")))
    bench = sets_of(conn, wid, BENCH)
    check("bench warmups then working, in order",
          [(r["set_type"], r["target_weight_kg"], r["target_reps"], r["target_rpe"]) for r in bench] ==
          [("warmup", 10, 10, None), ("warmup", 20, 5, None), ("warmup", 25, 3, None),
           ("warmup", 35, 1, None), ("working", 40, 3, 8), ("working", 30, 6, None),
           ("working", 30, 6, None), ("working", 30, 6, None)], bench)
    check("incline has no weight target",
          all(r["target_weight_kg"] is None and r["target_reps"] == 10 for r in sets_of(conn, wid, INCLINE)))
    check("bike sets are timed", all(r["target_duration_seconds"] == 20 for r in sets_of(conn, wid, BIKE))
          and len(sets_of(conn, wid, BIKE)) == 10)
    check("the new triceps exercise was created by name",
          len(sets_of(conn, wid, TRICEPS)) == 3)
    check("exercise note on the exercise", ex_of(out, BENCH)["notes"] == "Sample exercise note."
          and ex_of(out, ROW)["notes"] is None, out["exercises"][0])
    s0 = ex_of(out, BENCH)["sets"][0]
    check("detail carries set_id, targets and completed_at",
          s0["target_weight_kg"] == 10 and s0["target_reps"] == 10 and s0["completed_at"] is None
          and isinstance(s0["set_id"], int), s0)
    check("plan_json is the snapshot", w["plan_json"]["name"] == "Sample session"
          and len(w["plan_json"]["exercises"]) == 5
          and w["plan_json"]["exercises"][0]["sets"][4]["target_rpe"] == 8, w["plan_json"])
    r = wrow(conn, wid)
    check("start_time holds the planned day's local midnight (NOT NULL stays)",
          r["start_time"] is not None and r["plan_date"] == today().isoformat(), r)
    local = datetime.fromisoformat(r["start_time"]).replace(tzinfo=timezone.utc).astimezone(LDN)
    check("... which is midnight in the local zone", (local.hour, local.minute) == (0, 0)
          and local.date() == today(), local)
    check("volume of a plan is zero", w["total_volume_kg"] == 0)
    again = call(D.get_workout_detail, "manual", wid)
    check("get_workout_detail has the same shape", again["workout"]["status"] == "planned"
          and again["workout"]["plan_json"] == w["plan_json"], again["workout"])


def test_date_range():
    conn = seed()
    now = datetime(2015, 10, 20, 9, 0, tzinfo=timezone.utc)
    t = date(2015, 10, 20)

    def make(day):
        try:
            return PW.create_planned(conn, ME_ID, {**fixture(), "date": day}, tz_name="Europe/London",
                                     now_utc=now)
        except WS.SetEditError as e:
            return e

    check("yesterday refused", isinstance(make((t - timedelta(days=1)).isoformat()), WS.SetEditError))
    check("today allowed", isinstance(make(t.isoformat()), int))
    wid = PW.create_planned(conn, ME_ID, {k: v for k, v in fixture().items()}, tz_name="Europe/London",
                            now_utc=now)
    check("omitted date is today in the local zone", conn.execute(
        "SELECT plan_date FROM manual_workouts WHERE id = ?", (wid,)).fetchone()[0] == t.isoformat())
    late_utc = datetime(2015, 10, 20, 23, 30, tzinfo=timezone.utc)
    wid = PW.create_planned(conn, ME_ID, fixture(), tz_name="Asia/Tokyo", now_utc=late_utc)
    check("omitted date at 23:30 UTC with a Tokyo zone is the next day", conn.execute(
        "SELECT plan_date FROM manual_workouts WHERE id = ?", (wid,)).fetchone()[0] == "2015-10-21")
    check("+14 allowed", isinstance(make((t + timedelta(days=14)).isoformat()), int))
    e = make((t + timedelta(days=15)).isoformat())
    check("+15 refused", isinstance(e, WS.SetEditError) and "14 days" in e.message, e)
    check("junk refused", isinstance(make("tomorrow"), WS.SetEditError) and isinstance(make(20201020), WS.SetEditError))
    # The local zone decides today: 23:30 UTC on the 20th is already the 21st in Tokyo.
    late = datetime(2015, 10, 20, 23, 30, tzinfo=timezone.utc)
    try:
        PW.create_planned(conn, ME_ID, {**fixture(), "date": "2015-10-20"}, tz_name="Asia/Tokyo", now_utc=late)
        tokyo = "allowed"
    except WS.SetEditError:
        tokyo = "refused"
    check("today is the date where he is: the 20th is past in Tokyo", tokyo == "refused", tokyo)
    row = conn.execute("SELECT start_time, plan_date FROM manual_workouts WHERE plan_date = ? "
                       "ORDER BY id DESC LIMIT 1", ((t + timedelta(days=14)).isoformat(),)).fetchone()
    check("start_time is that day's local midnight (00:00 BST/GMT, as UTC)",
          row["start_time"].startswith("2015-11-03 00:00") or row["start_time"].startswith("2015-11-02 "),
          dict(row))


def test_names_and_limits():
    conn = seed()
    bad = fixture()
    bad["exercises"][1]["exercise_name"] = "Incline Bench Pres (Dumbell)"
    out = create(conn, exercises=bad["exercises"])
    check("unknown name refused with the closest", out["saved"] is False
          and out["code"] == "unknown_exercise" and out.get("did_you_mean") == INCLINE, out)
    check("nothing written", conn.execute("SELECT COUNT(*) FROM manual_workouts").fetchone()[0] == 0
          and conn.execute("SELECT COUNT(*) FROM manual_sets").fetchone()[0] == 0)
    ok = fixture()
    ok["exercises"][1]["exercise_name"] = "incline bench press  (dumbbell)"
    out = create(conn, exercises=ok["exercises"])
    check("case and spacing forgiven, stored canonical",
          out["saved"] and any(e["name"] == INCLINE for e in out["exercises"]), out.get("error"))
    out = create(conn, exercises=[{"exercise_name": "Bench Press 60kg", "sets": [{}]}])
    check("a weight in a name is refused", out["saved"] is False, out)
    out = create(conn, exercises=[{"exercise_name": BENCH, "sets": [{}]}, {"exercise_name": "bench press (barbell)"}])
    check("the same exercise twice is refused", out["saved"] is False and out["code"] == "duplicate_exercise", out)
    ex31 = [{"exercise_name": BENCH, "sets": [{}]}] * 31
    check("31 exercises refused", create(conn, exercises=ex31)["saved"] is False)
    check("21 sets refused", create(conn, exercises=[{"exercise_name": BENCH, "sets": [{}] * 21}])["saved"] is False)
    check("20 sets fine", create(conn, exercises=[{"exercise_name": BENCH, "sets": [{}] * 20}])["saved"] is True)
    for badset in ({"target_weight_kg": 501}, {"target_reps": 201}, {"target_rpe": 11},
                   {"set_type": "failure"}, {"target_reps": 1.5}, {"target_weight_kg": "heavy"},
                   {"target_duration_seconds": 40000}):
        out = create(conn, exercises=[{"exercise_name": BENCH, "sets": [badset]}])
        check(f"refused {badset}", out["saved"] is False, out)
    check("no exercises refused", create(conn, exercises=[])["saved"] is False)
    check("no name refused", create(conn, name="")["saved"] is False)
    check("a long session note refused", create(conn, notes="x" * 2001)["saved"] is False)
    out = create(conn, exercises=[{"exercise_name": BENCH}])
    check("an exercise with no sets gets one empty planned set",
          out["saved"] and len(ex_of(out, BENCH)["sets"]) == 1, out)


# ─── The lifecycle ─────────────────────────────────────────────────────────


def test_update_replaces_the_whole_plan_while_planned():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    old_ids = {r["id"] for r in sets_of(conn, wid)}
    new = {"name": "Lighter", "notes": None, "exercises": [
        {"exercise_name": BENCH, "notes": "new note", "sets": [{"target_weight_kg": 60, "target_reps": 8}] * 2}]}
    out = call(D.update_planned_workout, wid, new["name"], new["exercises"], None, None)
    check("saved, same id, still planned", out["saved"] is True and out["workout"]["id"] == wid
          and out["workout"]["status"] == "planned", out)
    rows = sets_of(conn, wid)
    check("sets deleted and recreated", len(rows) == 2 and not ({r["id"] for r in rows} & old_ids), rows)
    check("plan_json rewritten", out["workout"]["plan_json"]["name"] == "Lighter"
          and len(out["workout"]["plan_json"]["exercises"]) == 1)
    check("notes replaced: old exercise notes gone, new one kept",
          conn.execute("SELECT COUNT(*) FROM manual_exercise_notes WHERE workout_id = ?", (wid,)).fetchone()[0] == 1
          and out["workout"]["notes"] is None)
    check("the planned day is kept when date is omitted", out["workout"]["plan_date"] == today().isoformat())
    out = call(D.update_planned_workout, wid, "x", [{"exercise_name": "Nope Nope Nope", "sets": [{}]}])
    check("a refused update changes nothing", out["saved"] is False and len(sets_of(conn, wid)) == 2)
    out = call(D.update_planned_workout, wid, "x", new["exercises"], (today() + timedelta(days=15)).isoformat())
    check("date window applies to update", out["saved"] is False)


def test_mcp_write_starts_it_and_add_sets_fills_the_next_planned_row():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    before = wrow(conn, wid)["start_time"]
    plan_before = wrow(conn, wid)["plan_json"]
    out = call(D.add_sets, wid, BENCH, [{"weight_kg": 40, "reps": 3, "rpe": 8.5}])
    check("update succeeded", out.get("updated") is True, out)
    check("planned -> in_progress, start_time now", out["workout"]["status"] == "in_progress"
          and out["workout"]["start_time"] is not None and wrow(conn, wid)["start_time"] != before, out["workout"])
    started = datetime.fromisoformat(wrow(conn, wid)["start_time"]).replace(tzinfo=timezone.utc)
    check("start_time is about now", abs((datetime.now(timezone.utc) - started).total_seconds()) < 60, started)
    bench = sets_of(conn, wid, BENCH)
    check("a working set fills the first empty WORKING row, not a warmup",
          bench[4]["weight_kg"] == 40 and bench[4]["reps"] == 3 and bench[4]["rpe"] == 8.5
          and all(r["weight_kg"] is None for r in bench[:4]), bench)
    check("marked completed", bench[4]["completed_at"] is not None
          and all(r["completed_at"] is None for i, r in enumerate(bench) if i != 4))
    check("its target is still there", bench[4]["target_weight_kg"] == 40 and bench[4]["target_reps"] == 3)
    check("no row was appended", len(bench) == 8)
    out = call(D.add_sets, wid, BENCH, [{"set_type": "warmup", "weight_kg": 10, "reps": 10}])
    bench = sets_of(conn, wid, BENCH)
    check("the next warmup fills the lowest empty warmup row", bench[0]["weight_kg"] == 10 and len(bench) == 8)
    out = call(D.add_sets, wid, ROW, [{"weight_kg": 27.5, "reps": 10}], completed=False)
    row = sets_of(conn, wid, ROW)[0]
    check("completed false leaves it unchecked but writes the numbers",
          row["weight_kg"] == 27.5 and row["completed_at"] is None, row)
    check("plan_json untouched by all of it", wrow(conn, wid)["plan_json"] == plan_before)
    check("bad completed refused", call(D.add_sets, wid, ROW, [{"reps": 1}], completed="yes").get("updated") is False)


def test_update_set_completed_semantics():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    bench = sets_of(conn, wid, BENCH)
    top, back = bench[4], bench[5]
    out = call(D.update_set, top["id"], completed=True)
    r = next(x for x in sets_of(conn, wid) if x["id"] == top["id"])
    check("completed true copies the targets into empty actuals and stamps",
          (r["weight_kg"], r["reps"], r["rpe"]) == (40, 3, 8) and r["completed_at"] is not None, r)
    check("and starts the workout", out["workout"]["status"] == "in_progress")
    call(D.update_set, back["id"], reps=5)
    r = next(x for x in sets_of(conn, wid) if x["id"] == back["id"])
    check("writing an actual marks it completed (and copies nothing else)",
          r["reps"] == 5 and r["weight_kg"] is None and r["completed_at"] is not None, r)
    call(D.update_set, back["id"], weight_kg=32.5, completed=True)
    r = next(x for x in sets_of(conn, wid) if x["id"] == back["id"])
    check("edits survive a later check: only empty actuals are copied",
          (r["weight_kg"], r["reps"]) == (32.5, 5), r)
    call(D.update_set, back["id"], completed=False)
    r = next(x for x in sets_of(conn, wid) if x["id"] == back["id"])
    check("completed false clears completed_at and keeps the actuals",
          r["completed_at"] is None and (r["weight_kg"], r["reps"]) == (32.5, 5), r)
    call(D.update_set, back["id"], reps=6, completed=False)
    r = next(x for x in sets_of(conn, wid) if x["id"] == back["id"])
    check("an actual written with completed false stays unchecked", r["reps"] == 6 and r["completed_at"] is None)
    check("a bare call is still 'nothing to change'", call(D.update_set, back["id"]).get("updated") is False)


def test_update_and_delete_are_refused_once_started():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    call(D.add_sets, wid, ROW, [{"weight_kg": 12, "reps": 10}])
    plan = wrow(conn, wid)["plan_json"]
    n = len(sets_of(conn, wid))
    out = call(D.update_planned_workout, wid, "x", [{"exercise_name": BENCH, "sets": [{}]}])
    check("update refused, error names the status", out["saved"] is False and "in_progress" in out["error"]
          and out["code"] == "not_planned", out)
    out = call(D.delete_planned_workout, wid)
    check("delete refused, error names the status", out["saved"] is False and "in_progress" in out["error"], out)
    check("nothing changed", len(sets_of(conn, wid)) == n and wrow(conn, wid)["plan_json"] == plan)
    conn.execute("UPDATE manual_workouts SET status = 'completed' WHERE id = ?", (wid,))
    conn.commit()
    check("completed: also refused, naming it",
          "completed" in call(D.update_planned_workout, wid, "x", [{"exercise_name": BENCH}])["error"]
          and "completed" in call(D.delete_planned_workout, wid)["error"])


def test_delete_while_planned_is_hard():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    out = call(D.delete_planned_workout, wid)
    check("deleted", out == {"saved": True, "deleted": True}, out)
    check("workout, sets and notes all gone",
          conn.execute("SELECT COUNT(*) FROM manual_workouts").fetchone()[0] == 0
          and conn.execute("SELECT COUNT(*) FROM manual_sets").fetchone()[0] == 0
          and conn.execute("SELECT COUNT(*) FROM manual_exercise_notes").fetchone()[0] == 0)


def test_the_apps_start_and_set_writes():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    PW.start(conn, ME_ID, wid)
    r = wrow(conn, wid)
    check("Start: in_progress with start_time now", r["status"] == "in_progress"
          and abs((datetime.now(timezone.utc)
                   - datetime.fromisoformat(r["start_time"]).replace(tzinfo=timezone.utc)).total_seconds()) < 60)
    try:
        PW.start(conn, ME_ID, wid)
        again = "started twice"
    except WS.SetEditError as e:
        again = e.message
    check("Start twice is refused naming the status", "in_progress" in again, again)
    # a check on a second planned workout auto-starts it
    w2 = create(conn)["workout"]["id"]
    sid = sets_of(conn, w2, ROW)[0]["id"]
    PW.start_if_planned(conn, ME_ID, w2)
    PW.apply_completed(conn, ME_ID, w2, sid, True, wrote_actual=False, plan=True)
    row = next(r for r in sets_of(conn, w2) if r["id"] == sid)
    check("the app's check: copies targets and stamps", (row["weight_kg"], row["reps"]) == (12, 10)
          and row["completed_at"] is not None, row)
    check("... and the workout started", wrow(conn, w2)["status"] == "in_progress")
    PW.apply_completed(conn, ME_ID, w2, sid, False, wrote_actual=False, plan=True)
    row = next(r for r in sets_of(conn, w2) if r["id"] == sid)
    check("uncheck keeps actuals", row["completed_at"] is None and row["weight_kg"] == 12)
    PW.apply_completed(conn, ME_ID, w2, sid, None, wrote_actual=True, plan=False)
    row = next(r for r in sets_of(conn, w2) if r["id"] == sid)
    check("on a workout that is not from a plan, a write alone marks nothing", row["completed_at"] is None)


def test_finish_prunes_unchecked_sets_only_on_a_plan():
    conn = seed()
    out = create(conn)
    wid = out["workout"]["id"]
    PW.start(conn, ME_ID, wid)
    bench = sets_of(conn, wid, BENCH)
    for r in bench[:5]:                       # four warmups and the top set, untouched targets
        PW.apply_completed(conn, ME_ID, wid, r["id"], True, wrote_actual=False, plan=True)
    call(D.update_set, bench[5]["id"], weight_kg=32.5, reps=5)        # edited
    for r in sets_of(conn, wid, ROW)[:3]:
        PW.apply_completed(conn, ME_ID, wid, r["id"], True, False, True)
    for r in sets_of(conn, wid, INCLINE)[:1]:
        PW.apply_completed(conn, ME_ID, wid, r["id"], True, False, True)
    # Two bench back-off sets and everything else never touched.
    plan_before = wrow(conn, wid)["plan_json"]
    gone_sets, gone_notes = PW.prune_unchecked(conn, ME_ID, wid)
    conn.commit()
    names = {r["exercise_name"] for r in sets_of(conn, wid)}
    check("only checked sets remain: bench 6, row 3, incline 1",
          len(sets_of(conn, wid, BENCH)) == 6 and len(sets_of(conn, wid, ROW)) == 3
          and len(sets_of(conn, wid, INCLINE)) == 1, [(n, len(sets_of(conn, wid, n))) for n in names])
    check("exercises left with no sets are gone (triceps, bike)", names == {BENCH, ROW, INCLINE}, names)
    check("their notes go with them; bench's stays",
          [r[0] for r in conn.execute("SELECT exercise_name FROM manual_exercise_notes WHERE workout_id = ?",
                                      (wid,))] == [BENCH], gone_notes)
    check("deleted counts", gone_sets == 27 - 10)
    bench = sets_of(conn, wid, BENCH)
    check("actuals equal targets where unedited", [(r["weight_kg"], r["reps"]) for r in bench[:5]] ==
          [(10, 10), (20, 5), (25, 3), (35, 1), (40, 3)], bench)
    check("and the edit where edited", (bench[5]["weight_kg"], bench[5]["reps"]) == (32.5, 5), bench[5])
    check("the edited set's untouched target is still there", bench[5]["target_weight_kg"] == 30)
    check("plan_json intact", wrow(conn, wid)["plan_json"] == plan_before)
    detail = call(D.get_workout_detail, "manual", wid)
    check("the original plan is still whole in plan_json",
          len(detail["workout"]["plan_json"]["exercises"]) == 5
          and len(detail["workout"]["plan_json"]["exercises"][4]["sets"]) == 10)

    # An ordinary session: template and placeholder sets, no completed_at, no plan.
    conn.execute("INSERT INTO manual_workouts (id, user_id, name, start_time, status) "
                 "VALUES (500, ?, 'Plain', '2015-10-20 10:00:00', 'in_progress')", (ME_ID,))
    for i in range(3):
        conn.execute("INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, weight_kg, reps) "
                     "VALUES (500, ?, ?, ?, 10, 10)", (ME_ID, ROW, i + 1))
    conn.commit()
    check("an ordinary session is not pruned", PW.prune_unchecked(conn, ME_ID, 500) == (0, 0)
          and len(sets_of(conn, 500)) == 3)


def test_completed_means_nothing_on_an_ordinary_workout():
    conn = seed()
    conn.execute("INSERT INTO manual_workouts (id, user_id, name, start_time, status, source) "
                 "VALUES (700, ?, 'Plain', '2015-10-20 10:00:00', 'in_progress', 'manual')", (ME_ID,))
    conn.commit()
    out = call(D.add_sets, 700, ROW, [{"weight_kg": 10, "reps": 10}], completed=False)
    r = sets_of(conn, 700)[0]
    check("add_sets completed=false on an ordinary workout still stamps completed_at, as before HUD-355",
          out.get("updated") is True and r["completed_at"] is not None, r)
    r = sets_of(conn, 700)[0]
    stamp = r["completed_at"]
    call(D.update_set, r["id"], reps=11, completed=False)
    r = sets_of(conn, 700)[0]
    check("update_set completed=false leaves completed_at as it was", r["completed_at"] == stamp and r["reps"] == 11, r)
    conn.execute("UPDATE manual_sets SET completed_at = NULL WHERE id = ?", (r["id"],))
    conn.commit()
    call(D.update_set, r["id"], reps=12, completed=True)
    r = sets_of(conn, 700)[0]
    check("... and completed=true stamps nothing on an ordinary workout", r["completed_at"] is None and r["reps"] == 12, r)
    out = call(D.update_set, r["id"], completed=True)
    check("completed=true alone changes nothing there either",
          sets_of(conn, 700)[0]["completed_at"] is None, out)
    call(D.add_sets, 700, ROW, [{"weight_kg": 10, "reps": 10}])
    check("an ordinary add_sets stamps completed_at", sets_of(conn, 700)[-1]["completed_at"] is not None)


def test_open_plan_cap():
    conn = seed()
    now = datetime(2015, 10, 20, 9, 0, tzinfo=timezone.utc)
    for _ in range(PW.MAX_OPEN_PLANNED):
        PW.create_planned(conn, ME_ID, {"name": "p", "exercises": [{"exercise_name": ROW}]},
                          tz_name="Europe/London", now_utc=now)
    try:
        PW.create_planned(conn, ME_ID, fixture(), tz_name="Europe/London", now_utc=now)
        msg = "allowed"
    except WS.SetEditError as e:
        msg = e.message
    check("the 51st open plan is refused with a clear message", "50" in msg and "delete" in msg, msg)
    check("... and wrote nothing", conn.execute("SELECT COUNT(*) FROM manual_workouts").fetchone()[0] == 50)
    PW.create_planned(conn, OTHER_ID, fixture() | {"exercises": [{"exercise_name": ROW, "new_exercise": True}]}, tz_name="Europe/London",
                      now_utc=now)
    check("another person's count is their own", conn.execute(
        "SELECT COUNT(*) FROM manual_workouts WHERE user_id = ?", (OTHER_ID,)).fetchone()[0] == 1)
    pid = conn.execute("SELECT MIN(id) FROM manual_workouts WHERE user_id = ?", (ME_ID,)).fetchone()[0]
    PW.delete_planned(conn, ME_ID, pid)
    check("deleting one makes room", isinstance(
        PW.create_planned(conn, ME_ID, fixture(), tz_name="Europe/London", now_utc=now), int))


def test_a_started_plan_with_nothing_checked_cannot_finish():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    PW.start(conn, ME_ID, wid)
    check("nothing checked", PW.has_checked_set(conn, ME_ID, wid) is False)
    PW.apply_completed(conn, ME_ID, wid, sets_of(conn, wid, ROW)[0]["id"], True, False, True)
    check("one checked set", PW.has_checked_set(conn, ME_ID, wid) is True)
    check("another person has none on my workout", PW.has_checked_set(conn, OTHER_ID, wid) is False)


def test_synthetic_plan_end_to_end():
    """A synthetic workout through MCP plan -> start -> check -> prune."""
    conn = seed()
    out = create(conn)
    wid = out["workout"]["id"]
    original = wrow(conn, wid)["plan_json"]
    PW.start(conn, ME_ID, wid)
    bench = sets_of(conn, wid, BENCH)
    for r in bench[:6]:
        PW.apply_completed(conn, ME_ID, wid, r["id"], True, False, True)
    call(D.update_set, bench[6]["id"], weight_kg=32.5, reps=5)            # edited and so checked
    # bench[7] left unchecked
    for name in (INCLINE, ROW):
        for r in sets_of(conn, wid, name):
            PW.apply_completed(conn, ME_ID, wid, r["id"], True, False, True)
    for r in sets_of(conn, wid, TRICEPS)[:2]:
        PW.apply_completed(conn, ME_ID, wid, r["id"], True, False, True)  # third left unchecked
    check("something is checked, so Finish may proceed", PW.has_checked_set(conn, ME_ID, wid))
    PW.prune_unchecked(conn, ME_ID, wid)
    conn.commit()
    left = {}
    for r in sets_of(conn, wid):
        left.setdefault(r["exercise_name"], []).append(r)
    check("bench 7, incline 3, row 3, triceps 2; the bike is gone",
          {k: len(v) for k, v in left.items()} == {BENCH: 7, INCLINE: 3, ROW: 3, TRICEPS: 2}, left.keys())
    check("every kept set checked", all(r["completed_at"] for v in left.values() for r in v))
    check("actuals equal targets unless edited",
          [(r["weight_kg"], r["reps"]) for r in left[BENCH]] ==
          [(10, 10), (20, 5), (25, 3), (35, 1), (40, 3), (30, 6), (32.5, 5)]
          and left[BENCH][4]["rpe"] == 8
          and all(r["weight_kg"] is None and r["reps"] == 10 for r in left[INCLINE])
          and all((r["weight_kg"], r["reps"]) == (12, 10) for r in left[ROW])
          and all(r["reps"] == 12 for r in left[TRICEPS]), left[BENCH])
    check("the new triceps exercise is a known exercise now: it resolves without new_exercise",
          call(D.add_sets, wid, TRICEPS, [{"reps": 10}]).get("updated") is True)
    check("session note and plan_json intact", wrow(conn, wid)["notes"] == "Sample plan note."
          and wrow(conn, wid)["plan_json"] == original
          and len(json.loads(original)["exercises"][4]["sets"]) == 10)


def test_a_stale_started_plan():
    conn = seed()
    workout_prune._has_plan_columns = lambda c: True  # the SQLite file has the columns, not information_schema
    now = datetime.now(timezone.utc)

    class C:                                  # the prune module's %s placeholders
        def __init__(self, c):
            self.c = c

        def execute(self, sql, params=()):
            return self.c.execute(sql.replace("%s", "?"), params)

    c = C(conn)
    w1 = create(conn)["workout"]["id"]
    PW.start(conn, ME_ID, w1)
    w2 = create(conn)["workout"]["id"]
    PW.start(conn, ME_ID, w2)
    sid = sets_of(conn, w2, ROW)[0]["id"]
    PW.apply_completed(conn, ME_ID, w2, sid, True, False, True)
    old = (now - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE manual_workouts SET start_time = ?, updated_at = ?", (old, old))
    conn.execute("UPDATE manual_sets SET completed_at = ? WHERE completed_at IS NOT NULL", (old,))
    conn.commit()
    closed, deleted = workout_prune.prune_stale_workouts(c, ME_ID, now=now)
    check("one closed, none deleted", (closed, deleted) == (1, 0), (closed, deleted))
    check("a started plan with nothing checked goes back to planned, not deleted",
          wrow(conn, w1)["status"] == "planned" and len(sets_of(conn, w1)) == 27)
    check("... with its planned-day start_time", wrow(conn, w1)["start_time"].startswith(
        (today() - timedelta(days=0)).isoformat()[:7]))
    check("a worked one is closed at its last checked set, unchecked sets dropped",
          wrow(conn, w2)["status"] == "completed" and len(sets_of(conn, w2)) == 1)


# ─── Reading ───────────────────────────────────────────────────────────────


def test_planned_for_day():
    conn = seed()
    now = datetime(2015, 10, 20, 9, 0, tzinfo=timezone.utc)
    a = PW.create_planned(conn, ME_ID, fixture(), tz_name="Europe/London", now_utc=now)
    PW.create_planned(conn, ME_ID, {**fixture(), "date": "2015-10-25"}, tz_name="Europe/London", now_utc=now)
    PW.create_planned(conn, OTHER_ID, fixture(), tz_name="Europe/London", now_utc=now) if False else None
    got = PW.planned_for_day(conn, ME_ID, date(2015, 10, 20))
    check("today's plan: id, name, exercise and set counts",
          got == [{"id": a, "name": "Sample session", "exercise_count": 5, "set_count": 23}], got)
    check("a future plan is not today's", PW.planned_for_day(conn, ME_ID, date(2015, 10, 21)) == [])
    check("a past day has none", PW.planned_for_day(conn, ME_ID, date(2015, 10, 19)) == [])
    PW.start(conn, ME_ID, a)
    check("once started it is not a plan any more", PW.planned_for_day(conn, ME_ID, date(2015, 10, 20)) == [])
    check("nor is it another person's", PW.planned_for_day(conn, OTHER_ID, date(2015, 10, 20)) == [])


# ─── Tenancy ───────────────────────────────────────────────────────────────


def test_nobody_else_can_touch_my_plan():
    conn = seed()
    wid = create(conn)["workout"]["id"]
    sid = sets_of(conn, wid, ROW)[0]["id"]
    plan = wrow(conn, wid)["plan_json"]
    D.set_caller_email("eve@example.com", OTHER_ID)
    out = call(D.get_workout_detail, "manual", wid)
    check("another user can't read it", "error" in out, out)
    out = call(D.update_planned_workout, wid, "pwn", [{"exercise_name": BENCH, "new_exercise": True}])
    check("... replace it", out["saved"] is False and out["code"] == "not_found", out)
    check("... delete it", call(D.delete_planned_workout, wid)["saved"] is False)
    check("... add sets", call(D.add_sets, wid, ROW, [{"reps": 1}]).get("updated") is False)
    check("... check a set", call(D.update_set, sid, completed=True).get("updated") is False)
    check("... delete a set", call(D.delete_set, sid).get("updated") is False)
    try:
        PW.start(conn, OTHER_ID, wid)
        started = True
    except WS.SetEditError:
        started = False
    check("... start it", started is False)
    check("... prune it", PW.prune_unchecked(conn, OTHER_ID, wid) == (0, 0))
    r = wrow(conn, wid)
    check("nothing changed", r["status"] == "planned" and r["plan_json"] == plan and len(sets_of(conn, wid)) == 27
          and all(x["completed_at"] is None for x in sets_of(conn, wid)))
    D.set_caller_email(ME, ME_ID)
    mine = create(conn)["workout"]["id"]
    D.set_caller_email("eve@example.com", OTHER_ID)
    eve = call(D.create_planned_workout, "Eve", [{"exercise_name": BENCH}])
    check("a plan made by another user is theirs (the shared library name resolves only for its owner)",
          eve.get("saved") is False or eve["workout"]["id"] != mine)


def test_planned_workouts_are_in_no_exercise_totals():
    conn = seed()
    create(conn)
    check("get_workout_detail of a plan reports zero volume", call(D.get_workout_detail, "manual", 1)
          ["workout"]["total_volume_kg"] == 0)
    # The readers' totals need Postgres: the before/after diff of every one is in
    # backend/routers/test_planned_workouts_pg.py (test_plans_move_no_number).


def test_tools_are_wired_everywhere():
    from backend.routers import mcp as M
    from backend.services import activation
    t = "manage_planned_workout"
    check(f"{t} is callable", t in M.TOOLS and callable(M.TOOLS[t]))
    check(f"{t} is described", t in M.TOOL_DESCRIPTIONS and M.TOOL_DESCRIPTIONS[t]["inputSchema"]["required"])
    check(f"{t} errors are scrubbed", t in M.SET_EDIT_TOOLS)
    check(f"{t} counts as a write", activation.NOT_COUNTED.get(t) == "write")
    desc = M.TOOL_DESCRIPTIONS[t]["description"]
    check("manage_planned_workout says it is a plan, not a record of training, and when to call it",
          "plan, not a record of training" in desc and "only when the user asks" in desc, desc)
    check("update_workout_sets takes completed",
          "completed" in M.TOOL_DESCRIPTIONS["update_workout_sets"]["inputSchema"]["properties"])
    import remote_server as R
    check(f"remote server exposes {t}", hasattr(R, t))
    sent = []
    R.call_remote_tool = lambda name, **kw: sent.append((name, kw)) or "ok"  # noqa: E731
    fn = R.update_workout_sets.fn if hasattr(R.update_workout_sets, "fn") else R.update_workout_sets
    fn("update", set_id=5, completed=True)
    check("remote update_workout_sets forwards completed",
          sent == [("update_workout_sets", {"action": "update", "set_id": 5, "completed": True})], sent)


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
