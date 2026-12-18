"""Planned workouts (HUD-355): a session Claude programs through MCP and the user
checks off, set by set, in the app.

Lifecycle: planned -> in_progress -> completed. Nothing else changes status.

* `create_planned` writes a manual_workouts row with status 'planned', one
  manual_sets row per target (actuals null, completed_at null), the exercise
  notes in manual_exercise_notes, and `plan_json`, an immutable snapshot of
  the plan as created or last updated while planned.
* `manual_workouts.start_time` is NOT NULL and much code leans on it, so a
  planned row holds the planned day's local midnight there; every API shows
  null while the status is 'planned'. `plan_date` is the day itself. Start
  overwrites start_time with now.
* `update_planned` replaces the whole plan, `delete_planned` hard-deletes it,
  both only while planned and both refused after with an error that names the
  status.
* A set write of any kind (the app's check, MCP add_sets/update_set) starts a
  planned workout: `start_if_planned`.
* `plan_json IS NOT NULL` is what makes a workout "from a plan". The checkbox
  rules and Finish's pruning apply to those only: an ordinary session's
  template and placeholder sets have no completed_at and must survive Finish.

Names go through workout_sets._resolve, the one resolver. Every statement is
owner-scoped by user_id. Parsing (`validate_plan`) is pure. Nothing here logs
a name, a weight or a rep.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

from . import workout_log
from .exercise_names import name_key
from .workout_log import WorkoutInvalid
from .workout_sets import SetEditError, _resolve

MAX_DAYS_AHEAD = 14
MAX_OPEN_PLANNED = 50
MAX_EXERCISE_NOTES = 1000
PLAN_SET_TYPES = ("working", "warmup")
TARGET_FIELDS = ("target_weight_kg", "target_reps", "target_rpe",
                 "target_duration_seconds", "target_distance_meters")
# actual column <- the target it is copied from when the set is checked off
ACTUAL_FROM_TARGET = (("weight_kg", "target_weight_kg"), ("reps", "target_reps"),
                      ("rpe", "target_rpe"), ("duration_seconds", "target_duration_seconds"),
                      ("distance_meters", "target_distance_meters"))
ACTUAL_FIELDS = tuple(a for a, _ in ACTUAL_FROM_TARGET)


# ─── Pure parsing ──────────────────────────────────────────────────────────


def _target_set(raw: Any) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SetEditError("each set must be an object")
    st = raw.get("set_type") or "working"
    if st not in PLAN_SET_TYPES:
        raise SetEditError("set_type must be working or warmup")
    try:
        clean = workout_log._set({
            "set_type": st,
            "weight_kg": raw.get("target_weight_kg"),
            "reps": raw.get("target_reps"),
            "rpe": raw.get("target_rpe"),
            "duration_seconds": raw.get("target_duration_seconds"),
            "distance_meters": raw.get("target_distance_meters"),
        })
    except WorkoutInvalid as e:
        raise SetEditError(f"target_{e.field} {e.message}") from None
    return {"set_type": st,
            "target_weight_kg": clean["weight_kg"], "target_reps": clean["reps"],
            "target_rpe": clean["rpe"], "target_duration_seconds": clean["duration_seconds"],
            "target_distance_meters": clean["distance_meters"]}


def _plan_date(value: Any, today: date) -> date:
    if value is None or value == "":
        return today
    if isinstance(value, date) and not isinstance(value, datetime):
        day = value
    elif isinstance(value, str):
        try:
            day = date.fromisoformat(value.strip())
        except ValueError:
            raise SetEditError("date must be YYYY-MM-DD") from None
    else:
        raise SetEditError("date must be YYYY-MM-DD")
    if day < today:
        raise SetEditError("date can't be in the past")
    if day > today + timedelta(days=MAX_DAYS_AHEAD):
        raise SetEditError(f"date can be at most {MAX_DAYS_AHEAD} days ahead")
    return day


def validate_plan(raw: Any, today: date, *, keep_date: Optional[date] = None) -> dict:
    """A clean plan spec from untrusted input, or SetEditError. Nothing is
    clamped. `keep_date` is the date to keep when an update omits `date`."""
    if not isinstance(raw, dict):
        raise SetEditError("plan must be an object")
    name_raw = raw.get("name")
    try:
        name = workout_log.clean_text(name_raw, "name", workout_log.MAX_NAME) if name_raw is not None else ""
        notes = raw.get("notes")
        notes = (workout_log.clean_text(notes, "notes", workout_log.MAX_NOTES, multiline=True) or None
                 if notes is not None else None)
    except WorkoutInvalid as e:
        raise SetEditError(f"{e.field} {e.message}") from None
    if not name:
        raise SetEditError("name is required")

    exercises_raw = raw.get("exercises")
    if not isinstance(exercises_raw, list) or not exercises_raw:
        raise SetEditError("exercises must be a non-empty list")
    if len(exercises_raw) > workout_log.MAX_EXERCISES:
        raise SetEditError(f"exercises: at most {workout_log.MAX_EXERCISES}")
    exercises, total = [], 0
    for ex in exercises_raw:
        if not isinstance(ex, dict):
            raise SetEditError("each exercise must be an object")
        try:
            ex_name = workout_log.clean_text(ex.get("exercise_name"), "exercise_name",
                                             workout_log.MAX_NAME)
            ex_notes = ex.get("notes")
            ex_notes = (workout_log.clean_text(ex_notes, "notes", MAX_EXERCISE_NOTES, multiline=True)
                        or None if ex_notes is not None else None)
        except WorkoutInvalid as e:
            raise SetEditError(f"{e.field} {e.message}") from None
        if not ex_name:
            raise SetEditError("exercise_name is required")
        sets_raw = ex.get("sets")
        if sets_raw is None or sets_raw == []:
            sets_raw = [{}]
        if not isinstance(sets_raw, list):
            raise SetEditError("sets must be a list")
        if len(sets_raw) > workout_log.MAX_SETS_PER_EXERCISE:
            raise SetEditError(f"sets: at most {workout_log.MAX_SETS_PER_EXERCISE} per exercise")
        sets = [_target_set(s) for s in sets_raw]
        total += len(sets)
        exercises.append({"exercise_name": ex_name, "new_exercise": ex.get("new_exercise") is True,
                          "notes": ex_notes, "sets": sets})
    if total > workout_log.MAX_SETS:
        raise SetEditError(f"sets: at most {workout_log.MAX_SETS} in all")

    date_given = raw.get("date") not in (None, "")
    day = _plan_date(raw.get("date"), today) if (date_given or keep_date is None) else keep_date
    return {"name": name, "notes": notes, "date": day, "exercises": exercises}


def snapshot(spec: dict) -> dict:
    """The plan as stored in plan_json: resolved names, the targets, nothing
    that changes once the user starts."""
    return {
        "name": spec["name"],
        "date": spec["date"].isoformat(),
        "notes": spec["notes"],
        "exercises": [{"exercise_name": ex["exercise_name"], "notes": ex["notes"],
                       "sets": [dict(s) for s in ex["sets"]]} for ex in spec["exercises"]],
    }


def local_midnight_utc(day, tz) -> datetime:
    if isinstance(day, str):                 # SQLite hands a DATE back as text
        day = date.fromisoformat(day[:10])
    return datetime.combine(day, time(0, 0), tzinfo=tz).astimezone(timezone.utc)


def load_json(value: Any) -> Optional[dict]:
    """plan_json as a dict: Postgres hands back a parsed value, SQLite text."""
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


# ─── Reading ───────────────────────────────────────────────────────────────


def _own(conn, user_id, workout_id: Any) -> dict:
    from .workout_sets import _as_int
    wid = _as_int(workout_id, "workout_id")
    row = conn.execute(
        "SELECT id, status, source, timezone, plan_date FROM manual_workouts "
        "WHERE id = ? AND user_id = ?", (wid, user_id)).fetchone()
    if row is None:
        raise SetEditError(f"no workout with id {wid}", code="not_found")
    return {"id": int(row["id"]), "status": row["status"], "source": row["source"],
            "timezone": row["timezone"], "plan_date": row["plan_date"]}


def _require_planned(w: dict, verb: str) -> None:
    if w["status"] != "planned":
        raise SetEditError(
            f"this workout is {w['status'] or 'not planned'}; only a planned workout can be "
            f"{verb}. Use add_sets, update_set or delete_set on a workout that has started.",
            code="not_planned", status=w["status"])


def is_plan(conn, user_id, workout_id: int) -> bool:
    row = conn.execute("SELECT 1 AS x FROM manual_workouts WHERE id = ? AND user_id = ? "
                       "AND plan_json IS NOT NULL", (workout_id, user_id)).fetchone()
    return row is not None


def has_checked_set(conn, user_id, workout_id: int) -> bool:
    return conn.execute("SELECT 1 AS x FROM manual_sets WHERE workout_id = ? AND user_id = ? "
                        "AND completed_at IS NOT NULL LIMIT 1", (workout_id, user_id)).fetchone() is not None


def planned_for_day(conn, user_id, day: date) -> list[dict]:
    """Planned workouts dated `day` (the caller's today), for the home card."""
    rows = conn.execute(
        "SELECT mw.id, mw.name, COUNT(DISTINCT ms.exercise_name) AS exercise_count, "
        "COUNT(CASE WHEN ms.set_type = 'working' THEN 1 END) AS set_count FROM manual_workouts mw "
        "LEFT JOIN manual_sets ms ON ms.workout_id = mw.id AND ms.user_id = mw.user_id "
        "WHERE mw.user_id = ? AND mw.status = 'planned' AND mw.plan_date = ? "
        "GROUP BY mw.id, mw.name ORDER BY mw.id",
        (user_id, day)).fetchall()
    return [{"id": int(r["id"]), "name": r["name"], "exercise_count": int(r["exercise_count"] or 0),
             "set_count": int(r["set_count"] or 0)} for r in rows]


# ─── Writing ───────────────────────────────────────────────────────────────


def _resolve_names(conn, user_id, spec: dict) -> None:
    seen = set()
    for ex in spec["exercises"]:
        ex["exercise_name"] = _resolve(conn, user_id, ex["exercise_name"], ex["new_exercise"])
        key = name_key(ex["exercise_name"])
        if key in seen:
            raise SetEditError("an exercise is listed twice; put all its sets in one entry",
                               code="duplicate_exercise")
        seen.add(key)


def _write_children(conn, user_id, workout_id: int, spec: dict) -> None:
    order = 0
    for ex in spec["exercises"]:
        for st in ex["sets"]:
            order += 1
            conn.execute(
                "INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, "
                "target_weight_kg, target_reps, target_rpe, target_duration_seconds, "
                "target_distance_meters) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (workout_id, user_id, ex["exercise_name"], order, st["set_type"],
                 st["target_weight_kg"], st["target_reps"], st["target_rpe"],
                 st["target_duration_seconds"], st["target_distance_meters"]))
        if ex["notes"]:
            conn.execute(
                "INSERT INTO manual_exercise_notes (workout_id, user_id, exercise_name, notes) "
                "VALUES (?, ?, ?, ?)", (workout_id, user_id, ex["exercise_name"], ex["notes"]))


def _stamp(conn, value: datetime):
    import sqlite3
    return value.replace(tzinfo=None) if isinstance(conn, sqlite3.Connection) else value


def create_planned(conn, user_id, raw: Any, *, tz_name: str,
                   now_utc: Optional[datetime] = None) -> int:
    """Validate, resolve names (strict) and write one planned workout;
    returns its id."""
    tz = workout_log.safe_zone(tz_name)
    now = now_utc or datetime.now(timezone.utc)
    spec = validate_plan(raw, now.astimezone(tz).date())
    _resolve_names(conn, user_id, spec)
    plan = json.dumps(snapshot(spec))
    midnight = _stamp(conn, local_midnight_utc(spec["date"], tz))
    with workout_log._transaction(conn):
        open_n = conn.execute("SELECT COUNT(*) AS n FROM manual_workouts WHERE user_id = ? "
                              "AND status = 'planned'", (user_id,)).fetchone()["n"]
        if int(open_n) >= MAX_OPEN_PLANNED:
            raise SetEditError(f"{MAX_OPEN_PLANNED} planned workouts are already open; delete "
                               "one that is no longer needed first", code="too_many_planned")
        row = conn.execute(
            "INSERT INTO manual_workouts (user_id, name, start_time, notes, timezone, status, "
            "plan_json, plan_date) VALUES (?, ?, ?, ?, ?, 'planned', ?, ?) RETURNING id",
            (user_id, spec["name"], midnight, spec["notes"], tz.key, plan, spec["date"])).fetchone()
        workout_id = int(row["id"])
        _write_children(conn, user_id, workout_id, spec)
    return workout_id


def update_planned(conn, user_id, workout_id: Any, raw: Any, *,
                   now_utc: Optional[datetime] = None) -> int:
    """Replace the whole plan of a planned workout: its sets and exercise
    notes are deleted and recreated and plan_json is rewritten."""
    w = _own(conn, user_id, workout_id)
    workout_log_source = (w["source"] or "manual").strip().lower()
    if workout_log_source != "manual":
        raise SetEditError("only a manual workout can be planned", code="imported")
    _require_planned(w, "replaced")
    tz = workout_log.safe_zone(w["timezone"])
    now = now_utc or datetime.now(timezone.utc)
    keep = w["plan_date"]
    if isinstance(keep, str):
        keep = date.fromisoformat(keep[:10])
    spec = validate_plan(raw, now.astimezone(tz).date(), keep_date=keep)
    _resolve_names(conn, user_id, spec)
    plan = json.dumps(snapshot(spec))
    midnight = _stamp(conn, local_midnight_utc(spec["date"], tz))
    with workout_log._transaction(conn):
        # Re-checked inside the write: the status can move between the read
        # above and here (the app's Start), and a started workout is not
        # replaced.
        done = conn.execute(
            "UPDATE manual_workouts SET name = ?, notes = ?, start_time = ?, plan_date = ?, "
            "plan_json = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ? AND status = 'planned'",
            (spec["name"], spec["notes"], midnight, spec["date"], plan, w["id"], user_id))
        if getattr(done, "rowcount", 1) == 0:
            raise SetEditError("this workout has started; only a planned workout can be replaced",
                               code="not_planned", status="in_progress")
        conn.execute("DELETE FROM manual_sets WHERE workout_id = ? AND user_id = ?", (w["id"], user_id))
        conn.execute("DELETE FROM manual_exercise_notes WHERE workout_id = ? AND user_id = ?",
                     (w["id"], user_id))
        _write_children(conn, user_id, w["id"], spec)
    return w["id"]


def delete_planned(conn, user_id, workout_id: Any) -> int:
    """Hard-delete a planned workout; returns the id."""
    w = _own(conn, user_id, workout_id)
    _require_planned(w, "deleted")
    with workout_log._transaction(conn):
        gone = conn.execute("DELETE FROM manual_workouts WHERE id = ? AND user_id = ? "
                            "AND status = 'planned'", (w["id"], user_id))
        if getattr(gone, "rowcount", 1) == 0:
            raise SetEditError("this workout has started; only a planned workout can be deleted",
                               code="not_planned", status="in_progress")
        # Rows go with their workout in Postgres (ON DELETE CASCADE); explicit
        # so a connection without cascades leaves nothing behind either.
        conn.execute("DELETE FROM manual_sets WHERE workout_id = ? AND user_id = ?", (w["id"], user_id))
        conn.execute("DELETE FROM manual_exercise_notes WHERE workout_id = ? AND user_id = ?",
                     (w["id"], user_id))
    return w["id"]


def start_if_planned(conn, user_id, workout_id: int, now_utc: Optional[datetime] = None) -> bool:
    """planned -> in_progress, start_time = now. A no-op for any other status.
    Call inside the caller's transaction so the set write and the start land
    together. True when it started."""
    now = _stamp(conn, now_utc or datetime.now(timezone.utc))
    done = conn.execute(
        "UPDATE manual_workouts SET status = 'in_progress', start_time = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ? AND status = 'planned'",
        (now, workout_id, user_id))
    return getattr(done, "rowcount", 0) == 1


def start(conn, user_id, workout_id: Any, now_utc: Optional[datetime] = None) -> int:
    """The app's Start button."""
    w = _own(conn, user_id, workout_id)
    if w["status"] != "planned":
        raise SetEditError(f"this workout is {w['status']}; only a planned workout can be started",
                           code="not_planned", status=w["status"])
    with workout_log._transaction(conn):
        if not start_if_planned(conn, user_id, w["id"], now_utc):
            raise SetEditError("this workout has already started", code="not_planned",
                               status="in_progress")
    return w["id"]


# ─── The checkbox ──────────────────────────────────────────────────────────


def check_set(conn, user_id, workout_id: int, set_id: int) -> None:
    """Checked: copy each empty actual from its target, stamp completed_at
    (kept if already set). Edited actuals are never overwritten."""
    copies = ", ".join(f"{a} = COALESCE({a}, {t})" for a, t in ACTUAL_FROM_TARGET)
    conn.execute(
        f"UPDATE manual_sets SET {copies}, completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP) "
        "WHERE id = ? AND workout_id = ? AND user_id = ?", (set_id, workout_id, user_id))


def uncheck_set(conn, user_id, workout_id: int, set_id: int) -> None:
    """Unchecked: completed_at cleared, actuals kept."""
    conn.execute("UPDATE manual_sets SET completed_at = NULL "
                 "WHERE id = ? AND workout_id = ? AND user_id = ?", (set_id, workout_id, user_id))


def mark_written(conn, user_id, workout_id: int, set_id: int) -> None:
    """An actual was written without `completed`: the set counts as done."""
    conn.execute("UPDATE manual_sets SET completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP) "
                 "WHERE id = ? AND workout_id = ? AND user_id = ?", (set_id, workout_id, user_id))


def apply_completed(conn, user_id, workout_id: int, set_id: int, completed: Optional[bool],
                    wrote_actual: bool, plan: bool) -> None:
    """The one rule for both callers. `completed` True checks the set (copying
    targets), False unchecks it. Unspecified: writing an actual marks it done,
    but only on a workout that came from a plan."""
    if completed is True:
        check_set(conn, user_id, workout_id, set_id)
    elif completed is False:
        uncheck_set(conn, user_id, workout_id, set_id)
    elif wrote_actual and plan:
        mark_written(conn, user_id, workout_id, set_id)


# ─── Finish ────────────────────────────────────────────────────────────────


def prune_unchecked(conn, user_id, workout_id: int) -> tuple[int, int]:
    """Finish, steps 1 and 2, for a workout that came from a plan: delete every
    set never completed, then every exercise (and its notes) left with none.
    Returns (sets, exercise notes) deleted. Not for an ordinary session."""
    if not is_plan(conn, user_id, workout_id):
        return 0, 0
    sets = conn.execute("DELETE FROM manual_sets WHERE workout_id = ? AND user_id = ? "
                        "AND completed_at IS NULL", (workout_id, user_id))
    notes = conn.execute(
        "DELETE FROM manual_exercise_notes WHERE workout_id = ? AND user_id = ? "
        "AND NOT EXISTS (SELECT 1 FROM manual_sets ms WHERE ms.workout_id = manual_exercise_notes.workout_id "
        "AND ms.user_id = manual_exercise_notes.user_id "
        "AND ms.exercise_name = manual_exercise_notes.exercise_name)", (workout_id, user_id))
    return getattr(sets, "rowcount", 0), getattr(notes, "rowcount", 0)
