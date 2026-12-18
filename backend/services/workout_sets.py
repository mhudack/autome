"""Changing the sets inside a workout that already exists (HUD-287).

MCP `log_workout` can only create a session, and `update_workout` edits the
session's own fields, so mid-workout "add Arnold press 15 kg x 12 to this
workout" had no path. These three writes are that path: `add_sets`,
`update_set` and `delete_set`, for manual sessions only, in progress or
completed. Each returns the id of the workout it touched; the caller reads it
back in whatever shape it serves.

Rules, from the issue:

* Names go through the one resolver (services/exercise_names.py), strict, as
  `log_workout` does. No second resolver here.
* `add_sets` fills the lowest-set_order empty placeholder of that exercise
  before it appends. The app creates those placeholders when an exercise is
  added, with every data field null.
  A session started from a template has its sets pre-filled with the
  template's weight and reps; those are not empty, so new sets are appended
  to them rather than overwriting what a person may have typed.
* `update_set` changes only the fields passed; null clears one.
* `delete_set` removes one row and renumbers nothing.
* The workout's status is never touched, except that a set write to a
  planned workout starts it (HUD-355: in_progress, start_time = now).
* `completed` (HUD-355): True checks the set off (empty actuals are copied from
  its plan targets, completed_at stamped), False clears completed_at and keeps
  the actuals. Left out, writing an actual value marks the set done on a
  workout that came from a plan.
* After each write the session's calories are recomputed (completed sessions;
  volume is derived from the sets on every read) and the exercise summary
  cache is refreshed after the commit.

Every statement is owner-scoped by `user_id`. Nothing here logs a name, a
weight or a rep.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from . import workout_log
from .exercise_names import ExerciseNameError, Names, name_key, resolve_one
from .workout_log import WorkoutInvalid

logger = logging.getLogger(__name__)

MAX_SETS_PER_CALL = workout_log.MAX_SETS_PER_EXERCISE
MAX_SET_NOTES = 500
EDITABLE_TYPES = ("working", "warmup")
SET_FIELDS = ("weight_kg", "reps", "rpe", "set_type", "duration_seconds",
              "distance_meters", "notes")
DATA_FIELDS = ("weight_kg", "reps", "duration_seconds", "distance_meters")

# manual_workouts.source -> what to call it in the refusal.
_SOURCE_LABELS = {"strong": "Strong", "oura": "Oura", "healthkit": "Apple Health",
                  "apple_health": "Apple Health"}


class SetEditError(ValueError):
    """Refused; nothing was written. The message never quotes a typed value."""

    def __init__(self, message: str, *, code: str = "invalid", **extra: Any):
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra


def _name_error(e: ExerciseNameError) -> SetEditError:
    return SetEditError(f"{e.field} {e.message}", code=e.code,
                        exercise=e.name, did_you_mean=e.suggestion)


def _invalid(e: WorkoutInvalid) -> SetEditError:
    return SetEditError(f"{e.field} {e.message}")


def _as_int(value: Any, field: str) -> int:
    """A whole number that fits the id column; anything else is refused before
    it reaches the database, so a driver error never echoes the input."""
    if isinstance(value, bool):
        raise SetEditError(f"{field} must be an integer")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        raise SetEditError(f"{field} must be an integer")
    if not 0 < n < 2**31:
        raise SetEditError(f"{field} must be an integer id", code="not_found")
    return n


# ─── Reading ───────────────────────────────────────────────────────────────


def _manual_workout(conn, user_id, workout_id: Any) -> dict:
    workout_id = _as_int(workout_id, "workout_id")
    row = conn.execute(
        "SELECT id, source, status FROM manual_workouts WHERE id = ? AND user_id = ?",
        (workout_id, user_id),
    ).fetchone()
    if row is None:
        raise SetEditError(
            f"no manual workout with id {workout_id}. Sets can only be changed in "
            "a workout logged in the app or through Claude; Oura sessions have no sets.",
            code="not_found")
    _require_manual(row["source"])
    return {"id": int(row["id"]), "status": row["status"]}


def _require_manual(source: Optional[str]) -> None:
    src = (source or "manual").strip().lower()
    if src != "manual":
        label = _SOURCE_LABELS.get(src, src)
        raise SetEditError(
            f"this workout was imported from {label}; its sets belong to that "
            f"source and the next sync would undo an edit. Only manual workouts "
            f"can have sets added, changed or deleted.",
            code="imported", source=label)


def _completed_flag(value: Any) -> Optional[bool]:
    if value is None or isinstance(value, bool):
        return value
    raise SetEditError("completed must be true or false")


def _is_empty(row) -> bool:
    return all(row[k] is None for k in DATA_FIELDS)


def _clean_notes(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return workout_log.clean_text(value, "notes", MAX_SET_NOTES) or None
    except WorkoutInvalid as e:
        raise _invalid(e)


def _validated(raw: Any) -> dict:
    """The fields of one set, bounds as log_workout's, for the keys present.
    Returns only keys that were in `raw` (set_type defaults to working on add,
    not here)."""
    if not isinstance(raw, dict):
        raise SetEditError("each set must be an object")
    unknown = sorted(k for k in raw if k not in SET_FIELDS)
    if unknown:
        raise SetEditError(f"unknown set field(s): {', '.join(unknown)}")
    if "set_type" in raw and raw["set_type"] not in EDITABLE_TYPES:
        raise SetEditError("set_type must be working or warmup")
    try:
        clean = workout_log._set({k: v for k, v in raw.items() if k != "notes"})
    except WorkoutInvalid as e:
        raise _invalid(e)
    out = {k: clean[k] for k in SET_FIELDS if k in raw and k != "notes"}
    if "notes" in raw:
        out["notes"] = _clean_notes(raw["notes"])
    return out


# ─── Shared write tail ─────────────────────────────────────────────────────


def _touch(conn, user_id, workout_id: int) -> None:
    """An edit is activity (a backdated session must not look idle), and the
    stored calories follow the sets for a finished session; an open one gets
    its calories when it is finished."""
    from ..utils.calories import estimate_strength_calories
    w = conn.execute(
        "SELECT status, duration_seconds FROM manual_workouts WHERE id = ? AND user_id = ?",
        (workout_id, user_id),
    ).fetchone()
    conn.execute(
        "UPDATE manual_workouts SET updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
        (workout_id, user_id),
    )
    if w is None or w["status"] != "completed":
        return
    vol = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN set_type = 'working' "
        "THEN COALESCE(weight_kg, 0) * COALESCE(reps, 0) ELSE 0 END), 0) AS v "
        "FROM manual_sets WHERE workout_id = ? AND user_id = ?",
        (workout_id, user_id),
    ).fetchone()
    conn.execute(
        "UPDATE manual_workouts SET calories = ? WHERE id = ? AND user_id = ?",
        (estimate_strength_calories(w["duration_seconds"] or 0, (vol["v"] if vol else 0) or 0),
         workout_id, user_id),
    )


def _refresh_summary(user_id) -> None:
    """Rebuild user_exercise_summary once the write is committed. It runs on
    the app's own connection, so it only sees committed rows. Best effort: a
    stale autocomplete cache must not fail a write that succeeded."""
    try:
        from .exercise_cache import refresh_user_exercise_cache
        refresh_user_exercise_cache(user_id)
    except Exception:
        logger.warning("workout sets: exercise summary refresh failed for user %s", user_id,
                       exc_info=True)


def _resolve(conn, user_id, typed: Any, new_exercise: bool) -> str:
    if not isinstance(typed, str):
        raise SetEditError("exercise_name must be text")
    try:
        name = workout_log.clean_text(typed, "exercise_name", workout_log.MAX_NAME)
    except WorkoutInvalid as e:
        raise _invalid(e)
    if not name:
        raise SetEditError("exercise_name is required")
    names = Names(conn, user_id)
    try:
        res = resolve_one(names, name)
    except ExerciseNameError as e:
        raise _name_error(e)
    if res.status == "new" and new_exercise is not True:
        hint = ("is not a known exercise; use the suggested name, or set "
                "new_exercise to create it" if res.suggestion else
                "is not a known exercise; set new_exercise to create it")
        raise _name_error(ExerciseNameError("exercise_name", hint, name=res.name,
                                            suggestion=res.suggestion,
                                            code="unknown_exercise"))
    return res.name


# ─── The three writes ──────────────────────────────────────────────────────


def add_sets(conn, user_id, workout_id: int, exercise_name: Any, sets: Any, *,
             new_exercise: bool = False, completed: Optional[bool] = None,
             refresh: Optional[Callable[[Any], None]] = None) -> int:
    """Put `sets` into the workout under `exercise_name`; returns the workout id.
    `completed` is the default for every set; a set may carry its own."""
    from . import planned_workouts as PW
    if not isinstance(sets, list) or not sets:
        raise SetEditError("sets must be a non-empty list")
    if len(sets) > MAX_SETS_PER_CALL:
        raise SetEditError(f"sets: at most {MAX_SETS_PER_CALL} per call")
    default_done = _completed_flag(completed)
    incoming = []
    for raw in sets:
        own_done = None
        if isinstance(raw, dict) and "completed" in raw:
            own_done = _completed_flag(raw["completed"])
            raw = {k: v for k, v in raw.items() if k != "completed"}
        s = _validated(raw)
        s.setdefault("set_type", "working")
        s["_done"] = own_done if own_done is not None else default_done
        incoming.append(s)

    workout = _manual_workout(conn, user_id, workout_id)
    name = _resolve(conn, user_id, exercise_name, new_exercise)

    with workout_log._transaction(conn):
        PW.start_if_planned(conn, user_id, workout["id"])
        plan = PW.is_plan(conn, user_id, workout["id"])
        rows = conn.execute(
            "SELECT id, exercise_name, set_order, set_type, weight_kg, reps, "
            "duration_seconds, distance_meters, is_warmup_exercise FROM manual_sets "
            "WHERE workout_id = ? AND user_id = ? ORDER BY set_order, id",
            (workout["id"], user_id),
        ).fetchall()
        key = name_key(name)
        # The exercise as the workout already spells it (a placeholder row may
        # carry a spelling the resolver now treats as the same name).
        mine = [r for r in rows if name_key(r["exercise_name"]) == key]
        stored_name = mine[0]["exercise_name"] if mine else name
        empties = [r for r in mine if _is_empty(r)]
        # One running order across the workout, as the app numbers a new set
        # (MAX + 1). An exercise's sets stay together on read because the
        # detail groups by name, so no other exercise's order is reused.
        next_order = max((r["set_order"] for r in rows), default=0) + 1
        warmup_exercise = bool(mine[0]["is_warmup_exercise"]) if mine else False
        first_working = next((r for r in mine if (r["set_type"] or "working") != "warmup"), None)
        inserted_warmup_ids: list[int] = []
        inserted_other_ids: list[int] = []

        for s in incoming:
            # Adding a set is writing it: done, unless said otherwise. On a
            # plan, only a set that carries a number counts as done.
            done = s.pop("_done")
            if not plan:
                done = True         # `completed` only means something on a plan
            elif done is None:
                done = any(s.get(k) is not None for k in PW.ACTUAL_FIELDS)
            stamp = "COALESCE(completed_at, CURRENT_TIMESTAMP)" if done else "NULL"
            target = next((r for r in empties if (r["set_type"] or "working") == s["set_type"]), None)
            if target is not None:
                empties.remove(target)
                conn.execute(
                    "UPDATE manual_sets SET weight_kg = ?, reps = ?, rpe = COALESCE(?, rpe), "
                    "duration_seconds = ?, distance_meters = ?, notes = COALESCE(?, notes), "
                    f"completed_at = {stamp} "
                    "WHERE id = ? AND workout_id = ? AND user_id = ?",
                    (s.get("weight_kg"), s.get("reps"), s.get("rpe"), s.get("duration_seconds"),
                     s.get("distance_meters"), s.get("notes"), target["id"], workout["id"], user_id),
                )
                continue
            row = conn.execute(
                "INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, "
                "set_type, weight_kg, reps, rpe, distance_meters, duration_seconds, notes, "
                "is_warmup_exercise, completed_at) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {'CURRENT_TIMESTAMP' if done else 'NULL'}) "
                "RETURNING id",
                (workout["id"], user_id, stored_name, next_order, s["set_type"],
                 s.get("weight_kg"), s.get("reps"), s.get("rpe"), s.get("distance_meters"),
                 s.get("duration_seconds"), s.get("notes"), warmup_exercise),
            ).fetchone()
            new_id = int(row["id"])
            if s["set_type"] == "warmup":
                inserted_warmup_ids.append(new_id)
            else:
                inserted_other_ids.append(new_id)
            next_order += 1

        # HUD-480: when warm-up sets are added to an exercise that already has
        # working sets, place them immediately before that exercise's first
        # working set and renumber set_order across the workout. Working sets
        # added later stay appended at the end.
        if inserted_warmup_ids and first_working is not None:
            ordered_ids = [int(r["id"]) for r in rows]
            insert_at = ordered_ids.index(int(first_working["id"]))
            ordered_ids[insert_at:insert_at] = inserted_warmup_ids
            ordered_ids.extend(inserted_other_ids)
            for new_order, sid in enumerate(ordered_ids, start=1):
                conn.execute(
                    "UPDATE manual_sets SET set_order = ? WHERE id = ? AND workout_id = ? AND user_id = ?",
                    (new_order, sid, workout["id"], user_id),
                )
        _touch(conn, user_id, workout["id"])
    (refresh or _refresh_summary)(user_id)
    return workout["id"]


def _set_row(conn, user_id, set_id: Any):
    set_id = _as_int(set_id, "set_id")
    row = conn.execute(
        "SELECT ms.id, ms.workout_id, mw.source FROM manual_sets ms "
        "JOIN manual_workouts mw ON mw.id = ms.workout_id AND mw.user_id = ms.user_id "
        "WHERE ms.id = ? AND ms.user_id = ?",
        (set_id, user_id),
    ).fetchone()
    if row is None:
        raise SetEditError(f"no set with id {set_id}; read set_id from get_workout_detail",
                           code="not_found")
    _require_manual(row["source"])
    return row


def update_set(conn, user_id, set_id: Any, fields: dict, *, exercise_name: Any = None,
               rename: bool = False, new_exercise: bool = False,
               completed: Optional[bool] = None,
               refresh: Optional[Callable[[Any], None]] = None) -> int:
    """Change only the keys in `fields` (None clears), and the exercise when
    `rename`; returns the workout id."""
    from . import planned_workouts as PW
    changes = _validated(fields)
    done = _completed_flag(completed)
    if "set_type" in fields and fields["set_type"] is None:
        raise SetEditError("set_type can't be cleared")
    if not changes and not rename and done is None:
        raise SetEditError("nothing to change — pass at least one field")

    row = _set_row(conn, user_id, set_id)
    if rename:
        if exercise_name is None:
            raise SetEditError("exercise_name can't be cleared")
        changes["exercise_name"] = _resolve(conn, user_id, exercise_name, new_exercise)

    sets_sql = ", ".join(f"{k} = ?" for k in changes)
    with workout_log._transaction(conn):
        PW.start_if_planned(conn, user_id, row["workout_id"])
        if changes:
            conn.execute(
                f"UPDATE manual_sets SET {sets_sql} WHERE id = ? AND workout_id = ? AND user_id = ?",
                (*changes.values(), row["id"], row["workout_id"], user_id),
            )
        plan = PW.is_plan(conn, user_id, row["workout_id"])
        PW.apply_completed(
            conn, user_id, row["workout_id"], row["id"], done if plan else None,
            wrote_actual=any(changes.get(k) is not None for k in PW.ACTUAL_FIELDS),
            plan=plan)
        _touch(conn, user_id, row["workout_id"])
    (refresh or _refresh_summary)(user_id)
    return int(row["workout_id"])


def delete_set(conn, user_id, set_id: Any, *,
               refresh: Optional[Callable[[Any], None]] = None) -> int:
    """Hard-delete one set, renumbering nothing; returns the workout id."""
    row = _set_row(conn, user_id, set_id)
    from . import planned_workouts as PW
    with workout_log._transaction(conn):
        PW.start_if_planned(conn, user_id, row["workout_id"])
        conn.execute("DELETE FROM manual_sets WHERE id = ? AND workout_id = ? AND user_id = ?",
                     (row["id"], row["workout_id"], user_id))
        _touch(conn, user_id, row["workout_id"])
    (refresh or _refresh_summary)(user_id)
    return int(row["workout_id"])
