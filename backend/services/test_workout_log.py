#!/usr/bin/env python3
"""One save path for a completed workout, with one set of bounds (HUD-135).

services/workout_log.py is what MCP log_workout and the dashboard's
POST /api/workouts/save both write through. This pins:

  S4/S5   every bound in the security checklist refuses (never clamps), for
          both callers: names, counts, weight, reps, RPE, duration, distance,
          date; control characters are removed from names
  11      "bench 200 lb x 5" is 90.7 kg
  14      a session dated yesterday with no start time is at 12:00 that day
          in the person's zone; one dated today ends now
  S8      a second save with the same key returns the first workout and
          writes nothing; the key is per person
  S2      every statement on manual_workouts / manual_sets names the owner
          one service: MCP log_workout and the route both call save()

Saves run on SQLite here (the MCP server's development path, which this
service also has to serve); the Postgres path, including a concurrent double
save and a lagging id sequence, is backend/routers/test_workouts_home_pg.py.
"""

import ast
import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import workout_log as L  # noqa: E402

failures: list[str] = []
TODAY = date(2026, 10, 14)


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


def refused(raw, field=None, today=TODAY):
    try:
        L.validate(raw, today)
    except L.WorkoutInvalid as e:
        return field is None or e.field == field
    return False


def ok(**kw):
    base = {"name": "Full body"}
    base.update(kw)
    return base


def ex(n_sets=1, **set_kw):
    return {"exercise_name": "Squat", "sets": [dict(set_kw) for _ in range(n_sets)]}


# ─── Bounds ────────────────────────────────────────────────────────────────

def test_names():
    check("a name is required", refused({}, "name") and refused({"name": "   "}, "name"))
    check("121 characters is refused", refused(ok(name="x" * 121), "name"))
    check("120 is fine", L.validate(ok(name="x" * 120), TODAY)["name"] == "x" * 120)
    spec = L.validate(ok(name="Leg\x00 day‮\x1b[31m", exercises=[{"exercise_name": "Squat​\n", "sets": []}]),
                      TODAY)
    check("control and format characters are removed", spec["name"] == "Leg day[31m", spec["name"])
    check("from exercise names too", spec["exercises"][0]["exercise_name"] == "Squat")
    check("a name that isn't text is refused", refused(ok(name=12), "name"))
    check("an exercise name over 120 is refused",
          refused(ok(exercises=[{"exercise_name": "y" * 121}]), "exercise_name"))
    check("notes over 2,000 are refused", refused(ok(notes="n" * 2001), "notes"))


def test_counts():
    check("30 exercises is fine", len(L.validate(ok(exercises=[ex()] * 30), TODAY)["exercises"]) == 30)
    check("31 is refused", refused(ok(exercises=[ex()] * 31), "exercises"))
    check("20 sets in one exercise is fine", L.counts(L.validate(ok(exercises=[ex(20)]), TODAY))["set_count"] == 20)
    check("21 is refused", refused(ok(exercises=[ex(21)]), "sets"))
    check("200 sets in all is fine", L.counts(L.validate(ok(exercises=[ex(20)] * 10), TODAY))["set_count"] == 200)
    check("201 is refused", refused(ok(exercises=[ex(20)] * 10 + [ex(1)]), "sets"))
    spec = L.validate(ok(exercises=[{"exercise_name": "Pull Up"}, {"sets": [{}]}, None]), TODAY)
    check("an exercise with no sets gets one empty set; one with no name is skipped",
          [(e["exercise_name"], len(e["sets"])) for e in spec["exercises"]] == [("Pull Up", 1)], spec["exercises"])
    check("an exercise using 'name' instead of 'exercise_name' is refused rather than silently dropped",
          refused(ok(exercises=[{"name": "Bench Press", "sets": [{"weight_kg": 80, "reps": 8}]}]), "exercise_name"))
    check("an exercise with set data but no exercise_name is refused rather than silently dropped",
          refused(ok(exercises=[{"sets": [{"weight_kg": 80, "reps": 8}]}]), "exercise_name"))
    check("empty or whitespace exercise_name with set data is refused rather than silently dropped",
          refused(ok(exercises=[{"exercise_name": "", "sets": [{"weight_kg": 80, "reps": 8}]}]), "exercise_name")
          and refused(ok(exercises=[{"exercise_name": "   ", "sets": [{"reps": 5}]}]), "exercise_name"))
    spec_blank = L.validate(ok(exercises=[{"exercise_name": "", "sets": [{}]}]), TODAY)
    check("empty exercise_name with only an empty placeholder set is still skipped",
          spec_blank["exercises"] == [], spec_blank["exercises"])


def test_numbers():
    for field, good, bad in (
        ("weight_kg", (0, 500), (-0.1, 500.1)),
        ("reps", (0, 200), (-1, 201)),
        ("rpe", (1, 10), (0.5, 10.5)),
        ("distance_meters", (0, 100_000), (-1, 100_001)),
    ):
        for v in good:
            check(f"{field} {v} accepted", not refused(ok(exercises=[ex(**{field: v})])))
        for v in bad:
            check(f"{field} {v} refused", refused(ok(exercises=[ex(**{field: v})]), field))
    check("reps must be whole", refused(ok(exercises=[ex(reps=2.5)]), "reps"))
    check("a bool is not a number", refused(ok(exercises=[ex(weight_kg=True)]), "weight_kg"))
    check("a string is not a number", refused(ok(exercises=[ex(weight_kg="100")]), "weight_kg"))
    check("NaN is refused", refused(ok(exercises=[ex(weight_kg=float("nan"))]), "weight_kg"))
    check("infinity is refused", refused(ok(duration_minutes=float("inf")), "duration_minutes"))
    check("duration 1 and 600 minutes accepted",
          not refused(ok(duration_minutes=1)) and not refused(ok(duration_minutes=600)))
    check("duration 0.5 and 601 refused",
          refused(ok(duration_minutes=0.5), "duration_minutes") and refused(ok(duration_minutes=601), "duration_minutes"))
    check("an unknown set type is refused", refused(ok(exercises=[ex(set_type="superset")]), "set_type"))
    check("an activity that isn't lower_snake-able is refused", refused(ok(activity_type="!!!"), "activity_type"))
    check("activity is normalized", L.validate(ok(activity_type="Strength Training"), TODAY)["activity_type"]
          == "strength_training")


def test_dates_and_times():
    check("no date is today", L.validate(ok(), TODAY)["date"] == TODAY)
    check("tomorrow is refused", refused(ok(date="2026-10-15"), "date"))
    check("one year ago is fine", L.validate(ok(date="2025-10-14"), TODAY)["date"] == date(2025, 10, 14))
    check("a year and a day is refused", refused(ok(date="2025-10-13"), "date"))
    check("Feb 29 a year on", L.one_year_before(date(2028, 2, 29)) == date(2027, 2, 28))
    check("a bad date is refused", refused(ok(date="14/10/2026"), "date"))
    check("HH:MM parses", L.validate(ok(start_time="07:05"), TODAY)["start_time"] == time(7, 5))
    check("25:00 is refused", refused(ok(start_time="25:00"), "start_time"))
    check("a datetime is not HH:MM", refused(ok(start_time="2026-10-14T07:00"), "start_time"))


def test_placeholder_sets_are_not_hard():
    spec = L.validate(ok(name="Pull-ups, hack squat, arms", exercises=[
        {"exercise_name": "Pull Up", "sets": []},
        {"exercise_name": "Hack Squat"},
        {"exercise_name": "Arms", "sets": [{}]},
    ]), TODAY)
    c = L.counts(spec)
    check("'pull-ups, hack squat, arms': three exercises on record",
          c["exercise_count"] == 3 and c["set_count"] == 3, c)
    check("and no hard sets", c["hard_sets"] == 0, c)
    spec = L.validate(ok(exercises=[{"exercise_name": "Squat", "sets": [{"reps": 5}, {}, {"weight_kg": 60}]}]),
                      TODAY)
    check("a set with reps or weight is hard, an empty one isn't", L.counts(spec)["hard_sets"] == 2)
    check("duration or distance alone is enough",
          L.is_hard_set("working", False, L.has_set_data({"duration_seconds": 60}))
          and L.is_hard_set("working", False, L.has_set_data({"distance_meters": 500}))
          and not L.has_set_data({"rpe": 8}))


def test_keys():
    check("a uuid hex is a key", L.valid_key("4f1c2e0b9a7d4c55b1e2a3f4c5d6e7f8"))
    check("a uuid with dashes is a key", L.valid_key("4f1c2e0b-9a7d-4c55-b1e2-a3f4c5d6e7f8"))
    for bad in (None, "", "short", "x" * 65, "has space in it 123", "semi;colon;12345678"):
        try:
            L.valid_key(bad)
            check(f"key {bad!r} refused", False)
        except L.WorkoutInvalid:
            check(f"key {str(bad)[:12]!r} refused", True)


def test_pounds():
    check("200 lb is 90.7 kg", L.to_kg(200, "lb") == 90.7)
    check("lbs and pounds too", L.to_kg(200, "lbs") == 90.7 and L.to_kg(200, "pounds") == 90.7)
    check("kg stays kg", L.to_kg(115, "kg") == 115.0 and L.to_kg(115, None) == 115.0)
    try:
        L.to_kg(10, "stone")
        check("an unknown unit is refused", False)
    except L.WorkoutInvalid:
        check("an unknown unit is refused", True)


def test_session_times():
    ldn = ZoneInfo("Europe/London")
    now = datetime(2026, 10, 14, 9, 30, tzinfo=timezone.utc)      # 10:30 BST
    spec = L.validate(ok(duration_minutes=30), TODAY)
    start, end, dur = L.session_times(spec, ldn, now)
    check("today without a start ends now", end == now.replace(second=0) and dur == 1800, (start, end))
    spec = L.validate(ok(date="2026-10-13", duration_minutes=30), TODAY)
    start, _, _ = L.session_times(spec, ldn, now)
    check("yesterday without a start is 12:00 local", start.astimezone(ldn).time() == time(12, 0)
          and start.astimezone(ldn).date() == date(2026, 10, 13), start)
    ny = ZoneInfo("America/New_York")
    spec = L.validate(ok(date="2026-10-13", start_time="23:30", duration_minutes=60), TODAY)
    start, end, _ = L.session_times(spec, ny, now)
    check("23:30 New York is 03:30 UTC the next day",
          start == datetime(2026, 10, 14, 3, 30, tzinfo=timezone.utc) and end - start == timedelta(hours=1), start)
    late = datetime(2026, 10, 13, 23, 10, tzinfo=timezone.utc)    # 00:10 BST on the 14th
    spec = L.validate(ok(duration_minutes=67), TODAY)
    start, _, _ = L.session_times(spec, ldn, late)
    check("a long session logged just after midnight stays on today",
          start.astimezone(ldn).date() == TODAY, start)


# ─── Saving, on SQLite ─────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE manual_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, start_time TIMESTAMP,
    end_time TIMESTAMP, duration_seconds INTEGER, notes TEXT, timezone TEXT, status TEXT,
    calories INTEGER, activity_type TEXT, source TEXT, client_key TEXT);
CREATE UNIQUE INDEX idx_manual_workouts_client_key ON manual_workouts (user_id, client_key)
    WHERE client_key IS NOT NULL;
CREATE TABLE manual_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER, user_id INTEGER, exercise_name TEXT,
    set_order INTEGER, set_type TEXT, weight_kg REAL, reps INTEGER, rpe REAL,
    distance_meters REAL, duration_seconds REAL, notes TEXT, is_warmup_exercise INTEGER DEFAULT 0);
"""

DB = os.path.join(tempfile.mkdtemp(prefix="workout_log_test_"), "t.db")


def connect():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def setup_db():
    c = connect()
    c.executescript(SCHEMA)
    c.commit()
    c.close()


def q(sql, params=()):
    c = connect()
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


KEY = "a" * 32
NOW = datetime(2026, 10, 14, 9, 30, tzinfo=timezone.utc)


def test_save_and_double_save():
    spec = L.validate(ok(name="Full body", activity_type="strength_training", duration_minutes=67,
                         exercises=[{"exercise_name": "Squat", "sets": [{"set_type": "warmup", "weight_kg": 60, "reps": 5},
                                                                        {"weight_kg": 115, "reps": 3}]},
                                    {"exercise_name": "Bench Press", "sets": [{"weight_kg": L.to_kg(200, "lb"), "reps": 5}]}]),
                      TODAY)
    c = connect()
    first = L.save(c, 7, spec, tz_name="Europe/London", now_utc=NOW, client_key=KEY)
    c.close()
    check("created", first["created"] is True and isinstance(first["id"], int), first)
    check("counts read back", (first["exercises"], first["sets"], first["hard_sets"]) == (2, 3, 2), first)
    check("dated today, ending now", first["date"] == "2026-10-14" and first["start_time"] == "09:23", first)
    check("stored completed, owned, with its key",
          q("SELECT user_id, status, client_key, activity_type FROM manual_workouts") ==
          [{"user_id": 7, "status": "completed", "client_key": KEY, "activity_type": "strength_training"}])
    check("200 lb stored as 90.7 kg",
          q("SELECT weight_kg FROM manual_sets WHERE exercise_name = 'Bench Press'") == [{"weight_kg": 90.7}])
    check("one running set order, grouped by exercise",
          [r["set_order"] for r in q("SELECT set_order FROM manual_sets ORDER BY id")] == [1, 2, 3])
    check("calories estimated", (q("SELECT calories FROM manual_workouts")[0]["calories"] or 0) > 0)

    c = connect()
    again = L.save(c, 7, spec, tz_name="Europe/London", now_utc=NOW, client_key=KEY)
    c.close()
    check("a second save with the key returns the first", again["id"] == first["id"] and again["created"] is False,
          again)
    check("and writes nothing", len(q("SELECT id FROM manual_workouts")) == 1
          and len(q("SELECT id FROM manual_sets")) == 3)

    c = connect()
    other = L.save(c, 8, spec, tz_name="Europe/London", now_utc=NOW, client_key=KEY)
    c.close()
    check("the same key for another person is their own workout",
          other["created"] is True and other["id"] != first["id"], other)
    c = connect()
    try:
        L.stored(c, 8, first["id"])
        check("one person can't read back another's workout", False)
    except LookupError:
        check("one person can't read back another's workout", True)
    c.close()

    c = connect()
    nokey = L.save(c, 7, spec, tz_name="Europe/London", now_utc=NOW)
    c.close()
    check("without a key every save writes (MCP's path)", nokey["created"] and nokey["id"] not in (first["id"], other["id"]))


def test_a_failed_set_rolls_back_the_session():
    spec = L.validate(ok(exercises=[ex(2, weight_kg=50, reps=5)]), TODAY)
    c = connect()
    c.execute("CREATE TRIGGER boom BEFORE INSERT ON manual_sets WHEN NEW.set_order = 2 "
              "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    c.commit()
    before = len(q("SELECT id FROM manual_workouts"))
    try:
        L.save(c, 9, spec, tz_name="Europe/London", now_utc=NOW, client_key="b" * 32)
        check("the failure surfaces", False)
    except sqlite3.DatabaseError:
        check("the failure surfaces", True)
    c.execute("DROP TRIGGER boom")
    c.commit()
    c.close()
    check("and nothing half-written remains", len(q("SELECT id FROM manual_workouts")) == before
          and q("SELECT id FROM manual_sets WHERE user_id = 9") == [])


# ─── MCP log_workout goes through the same service ────────────────────────

def _mcp():
    import dna_server as D
    D.get_db = connect
    D.current_user_id = lambda: 42
    D._local_today = lambda: date.today()
    D._zone_now = lambda: "Europe/London"
    D._local_tz_name = lambda day=None: "America/New_York"
    return D


def test_mcp_log_workout():
    D = _mcp()
    out = json.loads(D.log_workout("Push day", exercises=[{"exercise_name": "Bench Press",
                                                            "sets": [{"weight_kg": 90, "reps": 6}]}],
                                   duration_minutes=45, new_exercise=True))
    check("logs, with the keys it always returned",
          set(out) == {"logged", "id", "name", "date", "calories", "start_time", "duration_minutes",
                       "exercises", "sets", "notes"} and out["logged"] is True, out)
    check("owned by the caller", q("SELECT user_id FROM manual_workouts WHERE id = ?", (out["id"],))
          == [{"user_id": 42}])
    check("counts", out["exercises"] == 1 and out["sets"] == 1 and out["duration_minutes"] == 45, out)
    c = connect()
    placeholders = L.save(c, 42, L.validate(ok(name="Pull-ups, hack squat, arms", exercises=[
        {"exercise_name": "Pull Up"}, {"exercise_name": "Hack Squat"}, {"exercise_name": "Arms"}]), TODAY),
        tz_name="Europe/London", now_utc=NOW)
    c.close()
    check("read back, placeholder sets are not hard", placeholders["sets"] == 3
          and placeholders["hard_sets"] == 0, placeholders)
    # Two days back: one day back is still "today" in New York for part of
    # every UTC day, and today's session takes the current time, not 12:00.
    yday = (date.today() - timedelta(days=2)).isoformat()
    out = json.loads(D.log_workout("Run", date=yday, duration_minutes=30))
    check("a backdated session takes that day's zone, at 12:00",
          q("SELECT timezone FROM manual_workouts WHERE id = ?", (out["id"],)) == [{"timezone": "America/New_York"}]
          and out["start_time"] == "12:00" and out["date"] == yday, out)
    for label, kw in (("weight over 500 kg", {"exercises": [{"exercise_name": "Squat", "sets": [{"weight_kg": 900}]}]}),
                      ("31 exercises", {"exercises": [{"exercise_name": "Squat"}] * 31}),
                      ("a future date", {"date": (date.today() + timedelta(days=1)).isoformat()}),
                      ("a date over a year ago", {"date": (date.today() - timedelta(days=400)).isoformat()}),
                      ("a 700-minute session", {"duration_minutes": 700})):
        n = len(q("SELECT id FROM manual_workouts"))
        res = D.log_workout("X", **kw)
        check(f"MCP refuses {label}", res.startswith("Error:") and len(q("SELECT id FROM manual_workouts")) == n, res)
    check("an empty name is still refused", D.log_workout("  ").startswith("Error:"))


def test_hud484_full_payload_and_zero_saved_guard():
    """HUD-484: the exact 3-exercise / 10-set payload (with legacy 'name',
    bodyweight sets without weight_kg, per-set notes, and new_exercise=True)
    saves all 3 exercises and 10 sets atomically; sending exercises that
    would save 0 returns an error and writes nothing."""
    from backend.mcp_tools import TOOLS
    D = _mcp()

    # Exact payload from HUD-484 (dated within the last year of today)
    day = (date.today() - timedelta(days=5)).isoformat()
    res_raw = TOOLS["log_workout"](
        name="Lower + Pull",
        date=day,
        start_time="07:00",
        duration_minutes=60,
        new_exercise=True,
        notes="Lower + Pull session",
        exercises=[
            {"name": "Squat (Barbell)", "sets": [
                {"weight_kg": 100, "reps": 3}, {"weight_kg": 110, "reps": 3},
                {"weight_kg": 115, "reps": 3}, {"weight_kg": 117.5, "reps": 3},
                {"weight_kg": 122.5, "reps": 2},
            ]},
            {"name": "Pull Up (Assisted)", "sets": [
                {"reps": 6, "notes": "Red band"}, {"reps": 6, "notes": "Red band"},
                {"reps": 6, "notes": "Red band"},
            ]},
            {"name": "Single Arm Row (Cable)", "sets": [
                {"weight_kg": 19, "reps": 10, "notes": "Each side"},
                {"weight_kg": 19, "reps": 10, "notes": "Each side"},
            ]},
        ],
    )
    out = json.loads(res_raw)
    check("HUD-484 payload logs 3 exercises and 10 sets",
          out.get("logged") is True and out.get("exercises") == 3 and out.get("sets") == 10, out)
    saved_sets = q(
        "SELECT exercise_name, weight_kg, reps, notes FROM manual_sets WHERE workout_id = ? ORDER BY set_order",
        (out["id"],),
    )
    expected_sets = [
        ("Squat (Barbell)", 100.0, 3, None),
        ("Squat (Barbell)", 110.0, 3, None),
        ("Squat (Barbell)", 115.0, 3, None),
        ("Squat (Barbell)", 117.5, 3, None),
        ("Squat (Barbell)", 122.5, 2, None),
        ("Pull Up (Assisted)", None, 6, "Red band"),
        ("Pull Up (Assisted)", None, 6, "Red band"),
        ("Pull Up (Assisted)", None, 6, "Red band"),
        ("Single Arm Row (Cable)", 19.0, 10, "Each side"),
        ("Single Arm Row (Cable)", 19.0, 10, "Each side"),
    ]
    got_sets = [(r["exercise_name"], r["weight_kg"], r["reps"], r["notes"]) for r in saved_sets]
    check("HUD-484 persists all 10 sets and per-set notes accurately", got_sets == expected_sets, got_sets)

    # Zero-saved & partial-drop guards through both D.log_workout and MCP v2 TOOLS["log_workout"]:
    for bad_exercises in (
        [None],
        [{"exercise_name": ""}],
        [{"exercise_name": "   ", "sets": []}],
        [{"exercise_name": "Squat (Barbell)", "sets": [{"weight_kg": 100, "reps": 3}]},
         {"exercise_name": "", "sets": []}],
        [{"exercise_name": "Squat (Barbell)", "sets": [{"weight_kg": 100, "reps": 3}]},
         {"exercise_name": "  ", "sets": [{"rpe": 8}]}],
    ):
        before = len(q("SELECT id FROM manual_workouts"))
        before_sets = len(q("SELECT id FROM manual_sets"))
        err_direct = D.log_workout("Should fail", exercises=bad_exercises, new_exercise=True)
        err_mcp = TOOLS["log_workout"](name="Should fail", exercises=bad_exercises, new_exercise=True)
        check(f"HUD-484 refuses dropped exercises {bad_exercises!r}",
              isinstance(err_direct, str) and err_direct.startswith("Error:")
              and isinstance(err_mcp, str) and err_mcp.startswith("Error:")
              and len(q("SELECT id FROM manual_workouts")) == before
              and len(q("SELECT id FROM manual_sets")) == before_sets,
              (err_direct, err_mcp))

    # JSON-string exercises is rejected with Error and writes nothing
    before = len(q("SELECT id FROM manual_workouts"))
    err_str = TOOLS["log_workout"](name="Bad JSON string", exercises='[{"exercise_name":"Squat"}]')
    check("HUD-484 refuses JSON-string exercises without writing workout",
          isinstance(err_str, str) and err_str.startswith("Error:")
          and len(q("SELECT id FROM manual_workouts")) == before, err_str)

    # Empty / omitted exercises still logs a no-set session cleanly
    for empty_ex in (None, []):
        res_empty = json.loads(TOOLS["log_workout"](name="Cardio", date=day, duration_minutes=30, exercises=empty_ex))
        check(f"HUD-484 allows exercises={empty_ex!r} for no-set sessions",
              res_empty.get("logged") is True and res_empty.get("exercises") == 0 and res_empty.get("sets") == 0,
              res_empty)

    # Multi-exercise atomic rollback when 2nd exercise has an invalid set
    before = len(q("SELECT id FROM manual_workouts"))
    before_sets = len(q("SELECT id FROM manual_sets"))
    bad_set = TOOLS["log_workout"](
        name="Atomic bad set",
        date=day,
        new_exercise=True,
        exercises=[
            {"exercise_name": "Squat (Barbell)", "sets": [{"weight_kg": 100, "reps": 3}]},
            {"exercise_name": "Bench Press", "sets": [{"weight_kg": 80, "reps": -1}]},
        ],
    )
    check("HUD-484 invalid set on 2nd exercise writes zero workouts and zero sets",
          isinstance(bad_set, str) and bad_set.startswith("Error:")
          and len(q("SELECT id FROM manual_workouts")) == before
          and len(q("SELECT id FROM manual_sets")) == before_sets, bad_set)

    # Atomic failure: an unknown exercise without new_exercise=True writes zero rows.
    before = len(q("SELECT id FROM manual_workouts"))
    before_sets = len(q("SELECT id FROM manual_sets"))
    bad_name_raw = TOOLS["log_workout"](
        name="Partial fail",
        date=day,
        new_exercise=False,
        exercises=[
            {"exercise_name": "Squat (Barbell)", "sets": [{"weight_kg": 100, "reps": 3}]},
            {"exercise_name": "Brand New Exercise XYZ", "sets": [{"weight_kg": 20, "reps": 10}]},
        ],
    )
    bad_name = json.loads(bad_name_raw)
    check("HUD-484 unknown exercise fails atomically naming the exercise",
          bad_name.get("logged") is False
          and bad_name.get("exercise") == "Brand New Exercise XYZ"
          and len(q("SELECT id FROM manual_workouts")) == before
          and len(q("SELECT id FROM manual_sets")) == before_sets,
          bad_name)

    # Set notes length bound is enforced atomically
    before = len(q("SELECT id FROM manual_workouts"))
    long_note = TOOLS["log_workout"](
        name="Too long note",
        date=day,
        new_exercise=True,
        exercises=[{"exercise_name": "Squat (Barbell)", "sets": [{"reps": 5, "notes": "x" * 501}]}],
    )
    check("HUD-484 refuses set notes > 500 chars without writing workout",
          isinstance(long_note, str) and long_note.startswith("Error:")
          and len(q("SELECT id FROM manual_workouts")) == before, long_note)


# ─── Static: one service, owner-scoped ─────────────────────────────────────

def _fn_source(path, name):
    src = open(path).read()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return ast.get_source_segment(src, fn)


def test_one_service_for_both_callers():
    mcp = _fn_source(os.path.join(ROOT, "mcp_server", "dna_server.py"), "log_workout")
    route = _fn_source(os.path.join(ROOT, "backend", "routers", "workouts_logging.py"), "save_workout")
    check("MCP log_workout saves through workout_log.save", "workout_log.save(" in mcp
          and "workout_log.validate(" in mcp)
    check("and has no INSERT of its own", "INSERT" not in mcp)
    check("the route saves through workout_log.save", "workout_log.save(" in route
          and "workout_log.validate(" in route)
    check("and has no INSERT of its own", "INSERT" not in route)


def test_every_statement_names_the_owner():
    src = open(os.path.join(ROOT, "backend", "services", "workout_log.py")).read()
    tree = ast.parse(src)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            t = node.value
            if ("manual_workouts" in t or "manual_sets" in t) and any(
                    v in t.upper() for v in ("SELECT ", "UPDATE ", "INSERT ", "DELETE ")):
                found.append(t)
    for t in found:
        if "setval" in t:
            continue        # sequence upkeep reads MAX(id), no row
        # An INSERT is scoped by the user_id it writes; checked just below
        # for the workout (built from a column list) and here for the sets.
        scoped = ("user_id = ?" in t or ("INSERT INTO manual_sets" in t and "user_id" in t)
                  or t.startswith("INSERT INTO manual_workouts ("))
        check(f"scoped: {' '.join(t.split())[:60]}", scoped)
    route = _fn_source(os.path.join(ROOT, "backend", "services", "workout_log.py"), "_write")
    check("the workout insert writes user_id", '"user_id"' in route and "user_id, spec[\"name\"]" in route)
    check("found the statements", len(found) >= 5, len(found))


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
