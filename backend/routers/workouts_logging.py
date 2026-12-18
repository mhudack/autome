"""Workout logging, exercise library, templates, HealthKit import, and AI estimation.

Mounted on backend.routers.workouts.router (prefix /api/workouts).
"""

import logging
from datetime import date, datetime, timedelta, timezone as dt_timezone
from typing import List, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth.dependencies import User, require_auth
from ..services import healthkit_workouts as hk
from ..services import planned_workouts as planned_svc
from ..services import units
from ..services import workout_hr as whr
from ..services import zone2 as zone2_svc
from ..services.exercise_names import ExerciseNameError, Names, resolve_one
from ..services.workout_prune import prune_stale_workouts
from ..utils.workout_time import (
    DEFAULT_TZ,
    as_aware as _as_aware,
    iso_utc as _iso_utc,
    local_date_expr as _local_date,
    parse_instant as _parse_instant,
    resolve_tz as _resolve_tz,
    utc_iso_expr as _utc_iso,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def get_db_context():
    from . import workouts as _parent
    return _parent.get_db_context()


def today_for(conn, user_id):
    from . import workouts as _parent
    return _parent.today_for(conn, user_id)


def zone_now(conn, user_id):
    from . import workouts as _parent
    return _parent.zone_now(conn, user_id)


def _get_aliases(exercise_name: str) -> list[str]:
    from . import workouts as _parent
    return _parent._get_aliases(exercise_name)


def _name_error_detail(e: ExerciseNameError) -> str:
    from . import workouts as _parent
    return _parent._name_error_detail(e)


class ExerciseLibraryItem(BaseModel):
    id: int
    name: str
    category: str
    muscle_group: Optional[str]
    equipment: Optional[str]
    is_compound: bool
    is_custom: bool
    is_time_based: bool = False


class WorkoutTemplateExercise(BaseModel):
    exercise_name: str
    sets: int = 3
    default_weight: Optional[float] = None
    default_reps: Optional[int] = None


class WorkoutTemplate(BaseModel):
    id: int
    name: str
    exercises: List[WorkoutTemplateExercise]
    is_default: bool
    created_at: str


class WorkoutTemplateCreate(BaseModel):
    name: str
    exercises: List[WorkoutTemplateExercise]


class ManualSetCreate(BaseModel):
    exercise_name: str = Field(..., max_length=120)
    set_type: str = "working"  # 'warmup', 'working', 'drop', 'failure'
    weight_kg: Optional[float] = None
    reps: Optional[int] = None
    rpe: Optional[float] = Field(None, ge=1, le=10)
    distance_meters: Optional[float] = None
    duration_seconds: Optional[float] = None
    notes: Optional[str] = None
    is_warmup_exercise: bool = False
    band_level: Optional[int] = Field(None, ge=0, le=9)
    # Planned workouts (HUD-355): false leaves the new set unchecked. Omitted
    # or true, a new set is completed now, as it always was.
    completed: Optional[bool] = None


class ManualSetUpdate(BaseModel):
    weight_kg: Optional[float] = None
    reps: Optional[int] = None
    rpe: Optional[float] = Field(None, ge=1, le=10)
    distance_meters: Optional[float] = None
    duration_seconds: Optional[float] = None
    notes: Optional[str] = None
    set_type: Optional[str] = None
    is_warmup_exercise: Optional[bool] = None
    band_level: Optional[int] = Field(None, ge=0, le=9)
    # Only meaningful on a workout that came from a plan (HUD-355). true
    # checks the set: any empty actual is copied from its target and
    # completed_at is stamped. false unchecks it: completed_at cleared,
    # actuals kept. Omitted, writing an actual marks the set completed.
    completed: Optional[bool] = None


class ManualSetResponse(BaseModel):
    id: int
    workout_id: int
    exercise_name: str
    set_order: int
    set_type: str
    weight_kg: Optional[float]
    reps: Optional[int]
    rpe: Optional[float]
    distance_meters: Optional[float]
    duration_seconds: Optional[float]
    notes: Optional[str]
    completed_at: Optional[str]
    is_warmup_exercise: bool = False
    band_level: Optional[int] = None
    # The plan's numbers (HUD-355); null on a set that was never planned.
    # weight_kg/reps/rpe/duration_seconds/distance_meters stay actuals.
    target_weight_kg: Optional[float] = None
    target_reps: Optional[int] = None
    target_rpe: Optional[float] = None
    target_duration_seconds: Optional[float] = None
    target_distance_meters: Optional[float] = None


class ManualWorkoutCreate(BaseModel):
    name: str = "Workout"
    template_id: Optional[int] = None
    # IANA zone of the device starting the session, e.g. "America/New_York".
    # Recorded so the workout still reads back at the hour it was performed
    # after you fly home. When a client omits it the server fills in where he
    # currently is, from his location fixes — see start_workout.
    timezone: Optional[str] = None


class ManualWorkoutUpdate(BaseModel):
    name: Optional[str] = None
    notes: Optional[str] = None
    # Datetimes for backdating a manually logged session; either may be
    # edited independently. A naive value ("2026-05-17T08:30", what
    # <input type="datetime-local"> emits) is wall-clock time and is read in
    # `timezone`; an offset-bearing one is already absolute.
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    # The zone those wall-clock values are expressed in. Clients send the
    # workout's own zone, so editing a New York session from London doesn't
    # silently reinterpret its times as London ones.
    timezone: Optional[str] = None


class ManualWorkoutResponse(BaseModel):
    id: int
    name: str
    # Absolute instants, ISO-8601 UTC. `timezone` is where they happened.
    # Null while status is 'planned' (HUD-355): it has not started.
    start_time: Optional[str]
    end_time: Optional[str]
    timezone: str = DEFAULT_TZ
    duration_seconds: Optional[int]
    notes: Optional[str]
    status: str
    sets: List[ManualSetResponse]
    exercise_count: int
    set_count: int
    total_volume: float
    calories: Optional[int] = None
    # Where the row came from. Defaulted rather than required so nothing that
    # builds this model has to be touched, but present so the detail sheet can
    # stop calling an imported Peloton ride a manual strength session.
    source: str = 'manual'
    source_app: Optional[str] = None
    activity_type: str = 'strength_training'
    average_heart_rate: Optional[int] = None
    max_heart_rate: Optional[int] = None
    # Finished by the app after six idle hours, not by the person (HUD-295).
    auto_closed: bool = False
    # Per-exercise notes, keyed by exercise_name. Only exercises with a
    # non-empty note appear in this map.
    exercise_notes: dict[str, str] = Field(default_factory=dict)
    # Planned workouts (HUD-355). `plan_date` is the day it is planned for,
    # `has_plan` is true for any workout that came from a plan (the checkbox
    # rules and Finish's pruning apply to those only), `plan_json` is the
    # immutable snapshot of the plan.
    plan_date: Optional[str] = None
    has_plan: bool = False
    plan_json: Optional[dict] = None


class ExerciseCreate(BaseModel):
    name: str = Field(..., max_length=120)
    # Creating an exercise that resembles a known one is refused (409, with the
    # closer name) unless the person says it is new.
    confirm_new: bool = False
    category: str
    muscle_group: Optional[str] = None
    equipment: Optional[str] = None
    is_compound: bool = False
    is_time_based: bool = False


# ============= Exercise Library Endpoints =============

@router.get("/exercises/library")
def get_exercise_library(
    search: Optional[str] = None,
    category: Optional[str] = None,
    equipment: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    user: User = Depends(require_auth),
) -> List[ExerciseLibraryItem]:
    """Get exercises from the library."""
    with get_db_context() as conn:
        query = """
            SELECT id, name, category, muscle_group, equipment, is_compound, is_custom, is_time_based
            FROM exercise_library
            WHERE (is_custom = FALSE OR user_id = %s OR user_id IS NULL)
        """
        params = [user.user_id]

        if search:
            query += " AND name ILIKE %s"
            params.append(f"%{search}%")
        if category:
            query += " AND category = %s"
            params.append(category)
        if equipment:
            query += " AND equipment = %s"
            params.append(equipment)

        query += " ORDER BY is_custom DESC, name ASC LIMIT %s"
        params.append(limit)

        results = conn.execute(query, params).fetchall()
        return [ExerciseLibraryItem(**dict(r)) for r in results]


@router.get("/exercises/library/categories")
def get_exercise_categories(user: User = Depends(require_auth)):
    """Get list of exercise categories."""
    with get_db_context() as conn:
        results = conn.execute("""
            SELECT DISTINCT category FROM exercise_library
            WHERE user_id = %s ORDER BY category
        """, (user.user_id,)).fetchall()
        return [r['category'] for r in results]


@router.get("/exercises/library/equipment")
def get_equipment_types(user: User = Depends(require_auth)):
    """Get list of equipment types."""
    with get_db_context() as conn:
        results = conn.execute("""
            SELECT DISTINCT equipment FROM exercise_library
            WHERE user_id = %s AND equipment IS NOT NULL ORDER BY equipment
        """, (user.user_id,)).fetchall()
        return [r['equipment'] for r in results]


@router.post("/exercises/library")
def add_custom_exercise(
    exercise: ExerciseCreate,
    user: User = Depends(require_auth),
) -> ExerciseLibraryItem:
    """Add a custom exercise to the library.

    Deliberate, never a side effect of a typo (HUD-283): a name that is
    already in the library comes back as that entry, one that resembles a
    known exercise is a 409 naming it, and a weight in the name is a 422."""
    with get_db_context() as conn:
        try:
            res = resolve_one(Names(conn, user.user_id), exercise.name.strip())
        except ExerciseNameError as e:
            raise HTTPException(status_code=422, detail=_name_error_detail(e))
        if res.status in ("exact", "alias"):
            existing = conn.execute("""
                SELECT id, name, category, muscle_group, equipment, is_compound, is_custom, is_time_based
                FROM exercise_library
                WHERE name = %s AND (is_custom = FALSE OR user_id = %s OR user_id IS NULL)
                ORDER BY is_custom ASC LIMIT 1
            """, (res.name, user.user_id)).fetchone()
            if existing:
                return ExerciseLibraryItem(**dict(existing))
            # Known from the log but not yet a library entry: add it under
            # its canonical spelling rather than the typed one.
            exercise.name = res.name
            if conn.execute("SELECT 1 FROM exercise_library WHERE name = %s", (res.name,)).fetchone():
                # Someone else's custom entry holds the name (it is unique
                # across the table): not shown, not overwritten.
                raise HTTPException(status_code=409, detail={"code": "name_taken", "suggestion": None})
        elif res.suggestion and not exercise.confirm_new:
            raise HTTPException(status_code=409, detail={"code": "similar_exercise", "suggestion": res.suggestion})
        else:
            exercise.name = exercise.name.strip()
        result = conn.execute("""
            INSERT INTO exercise_library (name, category, muscle_group, equipment, is_compound, is_custom, user_id, is_time_based)
            VALUES (%s, %s, %s, %s, %s, TRUE, %s, %s)
            RETURNING id, name, category, muscle_group, equipment, is_compound, is_custom, is_time_based
        """, (exercise.name, exercise.category, exercise.muscle_group, exercise.equipment, exercise.is_compound, user.user_id, exercise.is_time_based)).fetchone()
        conn.commit()
        return ExerciseLibraryItem(**dict(result))


# ============= Workout Templates Endpoints =============

@router.get("/templates")
def get_workout_templates(user: User = Depends(require_auth)) -> List[WorkoutTemplate]:
    """Get user's workout templates."""
    with get_db_context() as conn:
        results = conn.execute("""
            SELECT id, name, exercises, is_default, created_at
            FROM workout_templates
            WHERE user_id = %s
            ORDER BY is_default DESC, name ASC
        """, (user.user_id,)).fetchall()

        templates = []
        for r in results:
            exercises_data = r['exercises'] if isinstance(r['exercises'], list) else []
            exercises = [WorkoutTemplateExercise(**e) for e in exercises_data]
            templates.append(WorkoutTemplate(
                id=r['id'],
                name=r['name'],
                exercises=exercises,
                is_default=r['is_default'],
                created_at=str(r['created_at'])
            ))
        return templates


@router.post("/templates")
def create_workout_template(
    template: WorkoutTemplateCreate,
    user: User = Depends(require_auth),
) -> WorkoutTemplate:
    """Create a new workout template."""
    import json
    with get_db_context() as conn:
        exercises_json = json.dumps([e.model_dump() for e in template.exercises])
        result = conn.execute("""
            INSERT INTO workout_templates (user_id, name, exercises)
            VALUES (%s, %s, %s)
            RETURNING id, name, exercises, is_default, created_at
        """, (user.user_id, template.name, exercises_json)).fetchone()
        conn.commit()

        exercises = [WorkoutTemplateExercise(**e) for e in result['exercises']]
        return WorkoutTemplate(
            id=result['id'],
            name=result['name'],
            exercises=exercises,
            is_default=result['is_default'],
            created_at=str(result['created_at'])
        )


@router.delete("/templates/{template_id}")
def delete_workout_template(template_id: int, user: User = Depends(require_auth)):
    """Delete a workout template."""
    with get_db_context() as conn:
        result = conn.execute("""
            DELETE FROM workout_templates WHERE id = %s AND user_id = %s RETURNING id
        """, (template_id, user.user_id)).fetchone()
        conn.commit()

        if not result:
            raise HTTPException(status_code=404, detail="Template not found")
        return {"status": "deleted"}


# ============= Manual Workout Endpoints =============

@router.post("/log")
def start_workout(
    workout: ManualWorkoutCreate,
    user: User = Depends(require_auth),
) -> ManualWorkoutResponse:
    """Start a new manual workout."""
    with get_db_context() as conn:
        # An older client (or the API) can start a session without naming a
        # zone. Falling back to London stamped every New York workout five
        # hours off, which moved anything after 7pm onto the next day's log.
        # Where he actually is now is the better guess, and zone_now never
        # fails — worst case it returns the same London it used to.
        tz = _resolve_tz(workout.timezone) if workout.timezone else zone_now(conn, user.user_id)
        now = datetime.now(dt_timezone.utc)

        result = conn.execute("""
            INSERT INTO manual_workouts (user_id, name, start_time, timezone, status)
            VALUES (%s, %s, %s, %s, 'in_progress')
            RETURNING id, name, start_time, end_time, duration_seconds, notes, status
        """, (user.user_id, workout.name, now, tz.key)).fetchone()
        workout_id = result['id']

        # If starting from template, add initial sets
        if workout.template_id:
            template = conn.execute("""
                SELECT exercises FROM workout_templates WHERE id = %s AND user_id = %s
            """, (workout.template_id, user.user_id)).fetchone()

            if template:
                set_order = 1
                for ex in template['exercises']:
                    for _ in range(ex.get('sets', 3)):
                        conn.execute("""
                            INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps)
                            VALUES (%s, %s, %s, %s, 'working', %s, %s)
                        """, (workout_id, user.user_id, ex['exercise_name'], set_order, ex.get('default_weight'), ex.get('default_reps')))
                        set_order += 1

        conn.commit()

        return _get_workout_response(conn, workout_id, user.user_id)


@router.get("/log/active")
def get_active_workout(user: User = Depends(require_auth)) -> Optional[ManualWorkoutResponse]:
    """Get the currently active workout (if any)."""
    with get_db_context() as conn:
        # A stale session is closed before it can be shown as in progress.
        prune_stale_workouts(conn, user.user_id)
        conn.commit()
        workout = conn.execute("""
            SELECT id FROM manual_workouts
            WHERE user_id = %s AND status = 'in_progress'
            ORDER BY start_time DESC LIMIT 1
        """, (user.user_id,)).fetchone()

        if not workout:
            return None

        return _get_workout_response(conn, workout['id'], user.user_id)


@router.get("/log/{workout_id}")
def get_manual_workout(workout_id: int, user: User = Depends(require_auth)) -> ManualWorkoutResponse:
    """Get a manual workout by ID."""
    with get_db_context() as conn:
        return _get_workout_response(conn, workout_id, user.user_id)


@router.post("/log/{workout_id}/start")
def start_planned_workout(workout_id: int, user: User = Depends(require_auth)) -> ManualWorkoutResponse:
    """Start a planned workout (HUD-355): planned -> in_progress, start_time =
    now. Any other status is a 409 naming it. Checking a set on a planned
    workout starts it too."""
    from ..services.workout_sets import SetEditError
    with get_db_context() as conn:
        try:
            planned_svc.start(conn, user.user_id, workout_id)
        except SetEditError as e:
            raise HTTPException(status_code=404 if e.code == "not_found" else 409, detail=e.message)
        return _get_workout_response(conn, workout_id, user.user_id)


@router.put("/log/{workout_id}")
def update_workout(
    workout_id: int,
    updates: ManualWorkoutUpdate,
    user: User = Depends(require_auth),
) -> ManualWorkoutResponse:
    """Update workout name or notes."""
    with get_db_context() as conn:
        workout = conn.execute("""
            SELECT id, status FROM manual_workouts WHERE id = %s AND user_id = %s
        """, (workout_id, user.user_id)).fetchone()

        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")
        if workout['status'] == 'planned' and (
                updates.start_time is not None or updates.end_time is not None
                or updates.timezone is not None):
            # A planned workout has no times yet; Start sets them.
            raise HTTPException(status_code=409, detail="A planned workout has no start or end time until it is started")

        if updates.name:
            conn.execute("UPDATE manual_workouts SET name = %s WHERE id = %s AND user_id = %s", (updates.name, workout_id, user.user_id))
        if updates.notes is not None:
            conn.execute("UPDATE manual_workouts SET notes = %s WHERE id = %s AND user_id = %s", (updates.notes, workout_id, user.user_id))

        # Allow backdating start/end. Accept either a date-time string or
        # null (only the latter for end_time, e.g. to clear it). Wall-clock
        # values are read in the zone the client names — the workout's own,
        # which it may also be changing here (a session logged in the wrong
        # zone gets corrected by re-sending its times against the right one).
        if updates.timezone is not None:
            tz = _resolve_tz(updates.timezone)
            conn.execute(
                "UPDATE manual_workouts SET timezone = %s WHERE id = %s AND user_id = %s",
                (tz.key, workout_id, user.user_id),
            )
        else:
            existing_tz = conn.execute(
                "SELECT timezone FROM manual_workouts WHERE id = %s AND user_id = %s",
                (workout_id, user.user_id)
            ).fetchone()
            tz = _resolve_tz(existing_tz["timezone"] if existing_tz else None)

        def _parse_dt(s: Optional[str]) -> Optional[datetime]:
            if s is None or s == "":
                return None
            return _parse_instant(s, tz)

        # An edit is activity: a backdated session must not look idle.
        conn.execute("UPDATE manual_workouts SET updated_at = CURRENT_TIMESTAMP WHERE id = %s AND user_id = %s",
                     (workout_id, user.user_id))
        new_start = _parse_dt(updates.start_time) if updates.start_time is not None else None
        if new_start is not None:
            conn.execute(
                "UPDATE manual_workouts SET start_time = %s WHERE id = %s AND user_id = %s",
                (new_start, workout_id, user.user_id),
            )
        if updates.end_time is not None:
            new_end = _parse_dt(updates.end_time)
            conn.execute(
                "UPDATE manual_workouts SET end_time = %s WHERE id = %s AND user_id = %s",
                (new_end, workout_id, user.user_id),
            )

        # If either timestamp changed, recompute duration_seconds for any
        # completed (or backdated) session.
        if updates.start_time is not None or updates.end_time is not None:
            row = conn.execute(
                "SELECT start_time, end_time FROM manual_workouts WHERE id = %s AND user_id = %s",
                (workout_id, user.user_id),
            ).fetchone()
            if row and row["start_time"] and row["end_time"]:
                duration = int((row["end_time"] - row["start_time"]).total_seconds())
                if duration < 0:
                    raise HTTPException(status_code=400, detail="end_time is before start_time")
                conn.execute(
                    "UPDATE manual_workouts SET duration_seconds = %s WHERE id = %s AND user_id = %s",
                    (duration, workout_id, user.user_id),
                )
            _recalc_completed_calories(conn, workout_id, user.user_id)

        conn.commit()
        return _get_workout_response(conn, workout_id, user.user_id)


@router.post("/log/{workout_id}/finish")
def finish_workout(workout_id: int, user: User = Depends(require_auth)) -> ManualWorkoutResponse:
    """Finish an active workout. Honours a previously-set end_time
    (backdated via PUT /log/{id}) so a historical session keeps the
    timestamp the user supplied; falls back to NOW otherwise."""
    from ..services import workout_home as WH
    from ..utils.calories import estimate_strength_calories

    refresh_workout: Optional[dict] = None
    with get_db_context() as conn:
        pre = conn.execute(
            "SELECT id, name, source, activity_type, timezone, start_time, status "
            "FROM manual_workouts WHERE id = %s AND user_id = %s",
            (workout_id, user.user_id),
        ).fetchone()
        was_in_progress = bool(pre and pre["status"] == "in_progress")

        # A session left idle for hours is closed at its last set, not "now":
        # tapping Finish on it must not stretch it to the time of the tap.
        prune_stale_workouts(conn, user.user_id)
        conn.commit()
        auto = conn.execute(
            "SELECT id, name, source, activity_type, timezone, start_time, duration_seconds "
            "FROM manual_workouts WHERE id = %s AND user_id = %s AND auto_closed",
            (workout_id, user.user_id),
        ).fetchone()
        if auto:
            resp = _get_workout_response(conn, workout_id, user.user_id)
            if was_in_progress:
                refresh_workout = {
                    "source": auto["source"] or "manual",
                    "activity_type": auto["activity_type"],
                    "name": auto["name"],
                    "duration_seconds": auto["duration_seconds"],
                    "day": WH.manual_local_day(auto["start_time"], auto["timezone"]),
                }
        else:
            workout = conn.execute("""
                SELECT id, name, source, activity_type, timezone, start_time, end_time FROM manual_workouts
                WHERE id = %s AND user_id = %s AND status = 'in_progress'
            """, (workout_id, user.user_id)).fetchone()

            if not workout:
                raise HTTPException(status_code=404, detail="Active workout not found")

            # Finish, steps 1 and 2 (HUD-355): a workout that came from a plan
            # keeps only the sets that were checked off, and only the exercises
            # that still have one. plan_json keeps the original. Ordinary
            # sessions are untouched: their template and placeholder sets carry
            # no completed_at and are not "unchecked".
            if planned_svc.is_plan(conn, user.user_id, workout_id) and not planned_svc.has_checked_set(
                    conn, user.user_id, workout_id):
                raise HTTPException(status_code=409, detail="Check at least one set before finishing")
            planned_svc.prune_unchecked(conn, user.user_id, workout_id)

            start = _as_aware(workout['start_time'])
            end = _as_aware(workout['end_time']) or datetime.now(dt_timezone.utc)
            # Both instants, so a session spanning a DST switch measures the real
            # elapsed time rather than gaining or losing an hour.
            duration = int((end - start).total_seconds()) if start else 0
            if duration < 0:
                raise HTTPException(status_code=400, detail="end_time is before start_time")

            # Calculate total volume for calorie estimation
            volume_result = conn.execute("""
                SELECT COALESCE(SUM(CASE WHEN set_type = 'working' THEN COALESCE(weight_kg, 0) * COALESCE(reps, 0) ELSE 0 END), 0)
                FROM manual_sets WHERE workout_id = %s
            """, (workout_id,)).fetchone()
            total_volume = volume_result[0] if volume_result else 0

            # Estimate calories
            calories = estimate_strength_calories(duration, total_volume)

            conn.execute("""
                UPDATE manual_workouts
                SET status = 'completed', end_time = %s, duration_seconds = %s, calories = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (end, duration, calories, workout_id))
            conn.commit()

            # Refresh the [[exercise:…]] autocomplete cache so any new
            # exercise name in this session shows up in the popover. Best
            # effort — don't fail the request if the cache hiccups.
            try:
                from ..services.exercise_cache import refresh_user_exercise_cache
                refresh_user_exercise_cache(user.user_id)
            except Exception:
                pass

            refresh_workout = {
                "source": workout["source"] or "manual",
                "activity_type": workout["activity_type"],
                "name": workout["name"],
                "duration_seconds": duration,
                "day": WH.manual_local_day(start, workout["timezone"]),
            }
            resp = _get_workout_response(conn, workout_id, user.user_id)

    if refresh_workout is not None:
        from ..services.fitness_insights_brief import maybe_refresh_fitness_brief_after_workout
        maybe_refresh_fitness_brief_after_workout(
            user.user_id,
            workouts=[refresh_workout],
            trigger="workout_finish",
        )
    return resp


@router.delete("/log/{workout_id}")
def delete_workout(workout_id: int, user: User = Depends(require_auth)):
    """Delete a workout and best-effort remove any backing R2 workout videos."""
    video_keys: list[str] = []
    with get_db_context() as conn:
        # Collect backing R2 keys before ON DELETE CASCADE removes workout_videos rows.
        conn.execute("SAVEPOINT del_workout_videos")
        try:
            vrows = conn.execute(
                "SELECT r2_key, thumb_r2_key FROM workout_videos "
                "WHERE workout_id = %s AND user_id = %s",
                (workout_id, user.user_id),
            ).fetchall()
            conn.execute("RELEASE SAVEPOINT del_workout_videos")
            for vr in vrows:
                if vr.get("r2_key"):
                    video_keys.append(vr["r2_key"])
                if vr.get("thumb_r2_key"):
                    video_keys.append(vr["thumb_r2_key"])
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT del_workout_videos")
            conn.execute("RELEASE SAVEPOINT del_workout_videos")

        result = conn.execute("""
            DELETE FROM manual_workouts WHERE id = %s AND user_id = %s RETURNING id
        """, (workout_id, user.user_id)).fetchone()
        conn.commit()

        if not result:
            raise HTTPException(status_code=404, detail="Workout not found")

    if video_keys:
        from ..services import r2_storage
        r2_storage.delete_objects_best_effort(video_keys)
    return {"status": "deleted"}


# ============= Manual Set Endpoints =============

@router.post("/log/{workout_id}/sets")
def add_set(
    workout_id: int,
    set_data: ManualSetCreate,
    user: User = Depends(require_auth),
) -> ManualSetResponse:
    """Add a set to a workout."""
    with get_db_context() as conn:
        # Verify workout exists and belongs to user
        workout = conn.execute("""
            SELECT id, name FROM manual_workouts WHERE id = %s AND user_id = %s
        """, (workout_id, user.user_id)).fetchone()

        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        # Never resurrect a session the app closed (or dropped) for sitting
        # idle: the set starts a new one, and the response says which.
        prune_stale_workouts(conn, user.user_id)
        still = conn.execute("""
            SELECT auto_closed FROM manual_workouts WHERE id = %s AND user_id = %s
        """, (workout_id, user.user_id)).fetchone()
        if still is None or still['auto_closed']:
            workout_id = conn.execute("""
                INSERT INTO manual_workouts (user_id, name, start_time, timezone, status)
                VALUES (%s, %s, %s, %s, 'in_progress') RETURNING id
            """, (user.user_id, workout['name'], datetime.now(dt_timezone.utc),
                  zone_now(conn, user.user_id).key)).fetchone()['id']

        # The picker offers the library, but a typed or templated name still
        # lands here: store the canonical spelling, and refuse a weight in it.
        try:
            res = resolve_one(Names(conn, user.user_id), set_data.exercise_name)
            if res.status == "ambiguous":
                # HUD-286: "Bicep Curl" could be either; the picker lists both.
                raise ExerciseNameError("exercise_name", "matches more than one exercise",
                                        name=res.name, code="ambiguous_exercise", matches=res.matches)
            set_data.exercise_name = res.name
        except ExerciseNameError as e:
            raise HTTPException(status_code=422, detail=_name_error_detail(e))

        # A set written to a planned workout starts it (HUD-355).
        planned_svc.start_if_planned(conn, user.user_id, workout_id)
        plan = planned_svc.is_plan(conn, user.user_id, workout_id)

        # Get next set order
        max_order = conn.execute("""
            SELECT COALESCE(MAX(set_order), 0) FROM manual_sets WHERE workout_id = %s
        """, (workout_id,)).fetchone()[0]

        result = conn.execute("""
            INSERT INTO manual_sets
            (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps, rpe, distance_meters, duration_seconds, notes, is_warmup_exercise, completed_at, band_level)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN CURRENT_TIMESTAMP END, %s)
            RETURNING id, workout_id, exercise_name, set_order, set_type, weight_kg, reps, rpe, distance_meters, duration_seconds, notes, is_warmup_exercise, completed_at, band_level
        """, (
            workout_id, user.user_id, set_data.exercise_name, max_order + 1, set_data.set_type,
            set_data.weight_kg, set_data.reps, set_data.rpe, set_data.distance_meters,
            set_data.duration_seconds, set_data.notes, set_data.is_warmup_exercise,
            (set_data.completed is not False) or not plan, set_data.band_level,
        )).fetchone()
        conn.execute("UPDATE manual_workouts SET updated_at = CURRENT_TIMESTAMP WHERE id = %s AND user_id = %s",
                     (workout_id, user.user_id))
        _recalc_completed_calories(conn, workout_id, user.user_id)
        conn.commit()

        result_dict = dict(result)
        result_dict['completed_at'] = str(result['completed_at']) if result['completed_at'] else None
        result_dict['is_warmup_exercise'] = result_dict.get('is_warmup_exercise', False) or False
        return ManualSetResponse(**result_dict)


@router.put("/log/{workout_id}/sets/{set_id}")
def update_set(
    workout_id: int,
    set_id: int,
    updates: ManualSetUpdate,
    user: User = Depends(require_auth),
) -> ManualSetResponse:
    """Update a set."""
    with get_db_context() as conn:
        existing = conn.execute("""
            SELECT id FROM manual_sets WHERE id = %s AND workout_id = %s AND user_id = %s
        """, (set_id, workout_id, user.user_id)).fetchone()

        if not existing:
            raise HTTPException(status_code=404, detail="Set not found")

        update_fields = []
        params = []
        for field in ['weight_kg', 'reps', 'rpe', 'distance_meters', 'duration_seconds', 'notes', 'set_type', 'is_warmup_exercise', 'band_level']:
            value = getattr(updates, field)
            if value is not None:
                update_fields.append(f"{field} = %s")
                params.append(value)

        # The checkbox (HUD-355) exists only on a workout that came from a
        # plan; on any other `completed` is ignored.
        plan = planned_svc.is_plan(conn, user.user_id, workout_id)
        completed = updates.completed if plan else None
        if update_fields or completed is not None:
            # Any set write starts a planned workout.
            planned_svc.start_if_planned(conn, user.user_id, workout_id)
            if update_fields:
                params.extend([set_id])
                conn.execute(f"UPDATE manual_sets SET {', '.join(update_fields)} WHERE id = %s AND user_id = %s",
                             params + [user.user_id])
            planned_svc.apply_completed(
                conn, user.user_id, workout_id, set_id, completed,
                wrote_actual=any(getattr(updates, f) is not None for f in planned_svc.ACTUAL_FIELDS),
                plan=plan)
            conn.execute("UPDATE manual_workouts SET updated_at = CURRENT_TIMESTAMP WHERE id = %s AND user_id = %s",
                     (workout_id, user.user_id))
            _recalc_completed_calories(conn, workout_id, user.user_id)
            conn.commit()

        result = conn.execute("""
            SELECT id, workout_id, exercise_name, set_order, set_type, weight_kg, reps, rpe, distance_meters, duration_seconds, notes, is_warmup_exercise, completed_at, band_level,
                   target_weight_kg, target_reps, target_rpe, target_duration_seconds, target_distance_meters
            FROM manual_sets WHERE id = %s AND user_id = %s
        """, (set_id, user.user_id)).fetchone()

        result_dict = dict(result)
        result_dict['completed_at'] = str(result['completed_at']) if result['completed_at'] else None
        result_dict['is_warmup_exercise'] = result_dict.get('is_warmup_exercise', False) or False
        return ManualSetResponse(**result_dict)


@router.delete("/log/{workout_id}/sets/{set_id}")
def delete_set(workout_id: int, set_id: int, user: User = Depends(require_auth)):
    """Delete a set from a workout."""
    with get_db_context() as conn:
        result = conn.execute("""
            DELETE FROM manual_sets WHERE id = %s AND workout_id = %s AND user_id = %s RETURNING id
        """, (set_id, workout_id, user.user_id)).fetchone()
        # Nothing deleted means the workout may not be theirs: recalculating
        # first rewrote the calories on whatever workout id the URL named,
        # anyone's (tenancy audit, Oct 2026).
        if not result:
            raise HTTPException(status_code=404, detail="Set not found")
        planned_svc.start_if_planned(conn, user.user_id, workout_id)
        _recalc_completed_calories(conn, workout_id, user.user_id)
        conn.commit()
        return {"status": "deleted"}


class ExerciseNotesBody(BaseModel):
    notes: str


@router.put("/log/{workout_id}/exercises/{exercise_name}/notes")
def set_exercise_notes(
    workout_id: int,
    exercise_name: str,
    body: ExerciseNotesBody,
    user: User = Depends(require_auth),
):
    """Set (or clear with empty string) the per-exercise notes attached
    to a manually-logged workout. UPSERT on (workout_id, exercise_name)."""
    with get_db_context() as conn:
        workout = conn.execute(
            "SELECT id FROM manual_workouts WHERE id = %s AND user_id = %s",
            (workout_id, user.user_id),
        ).fetchone()
        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")
        conn.execute(
            """
            INSERT INTO manual_exercise_notes (workout_id, user_id, exercise_name, notes)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (workout_id, exercise_name)
            DO UPDATE SET notes = EXCLUDED.notes, updated_at = NOW()
            """,
            (workout_id, user.user_id, exercise_name, body.notes),
        )
        conn.commit()
        return {"status": "ok", "exercise_name": exercise_name, "notes": body.notes}


@router.put("/log/{workout_id}/exercises/{exercise_name}/warmup")
def toggle_exercise_warmup(
    workout_id: int,
    exercise_name: str,
    is_warmup: bool = Query(...),
    user: User = Depends(require_auth),
):
    """Toggle warmup status for all sets of an exercise in a workout."""
    with get_db_context() as conn:
        # Verify workout exists and belongs to user
        workout = conn.execute("""
            SELECT id FROM manual_workouts WHERE id = %s AND user_id = %s
        """, (workout_id, user.user_id)).fetchone()

        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        # Update all sets of this exercise
        result = conn.execute("""
            UPDATE manual_sets
            SET is_warmup_exercise = %s
            WHERE workout_id = %s AND exercise_name = %s AND user_id = %s
            RETURNING id
        """, (is_warmup, workout_id, exercise_name, user.user_id)).fetchall()
        conn.commit()

        return {"status": "updated", "sets_updated": len(result), "is_warmup": is_warmup}


@router.get("/log/{workout_id}/previous/{exercise_name}")
def get_previous_sets(
    workout_id: int,
    exercise_name: str,
    user: User = Depends(require_auth),
):
    """Get previous performance for an exercise (for reference while logging).

    `recent_sets` is the *most recent previous session's* working sets in their
    original execution order — so the new workout's set N can show set N from
    last time, not just the all-time top set repeated for every row.
    """
    with get_db_context() as conn:
        # Most recent previous manual session that has this exercise
        manual_session = conn.execute(f"""
            SELECT mw.id, {_local_date('mw.start_time')}::text AS date, mw.start_time
            FROM manual_workouts mw
            JOIN manual_sets ms ON ms.workout_id = mw.id
            WHERE ms.user_id = %s
              AND ms.exercise_name = %s
              AND mw.id != %s
              AND ms.set_type = 'working'
              AND COALESCE(mw.status, '') <> 'planned'
            GROUP BY mw.id, mw.start_time
            ORDER BY mw.start_time DESC
            LIMIT 1
        """, (user.user_id, exercise_name, workout_id)).fetchone()

        # One log now, so there is nothing to pick between.
        prev_session_sets: list[dict] = []
        prev_session_date: str | None = None
        manual_date = str(manual_session['date']) if manual_session else None
        use_manual = bool(manual_session)

        if use_manual:
            # Bug fix: must filter by exercise_name here too. Without it the
            # query returned every working set in that previous session — so
            # logging a second exercise on a fresh workout inherited the
            # first exercise's set list.
            rows = conn.execute("""
                SELECT weight_kg, reps, rpe, duration_seconds, set_order
                FROM manual_sets
                WHERE workout_id = %s
                  AND exercise_name = %s
                  AND set_type = 'working'
                ORDER BY set_order
            """, (manual_session['id'], exercise_name)).fetchall()
            prev_session_sets = [
                {
                    "date": manual_date,
                    "weight_kg": r["weight_kg"],
                    "reps": r["reps"],
                    "rpe": r["rpe"],
                    "duration_seconds": r["duration_seconds"],
                }
                for r in rows
            ]
            prev_session_date = manual_date
        # PRs across every prior working set. One log, so no union — and a
        # union now would count the archive twice.
        pr_row = conn.execute("""
            SELECT MAX(ms.weight_kg) AS pr_weight, MAX(ms.reps) AS pr_reps
            FROM manual_sets ms
            WHERE ms.user_id = %s
              AND ms.exercise_name = %s
              AND ms.workout_id != %s
              AND ms.set_type = 'working'
              AND NOT EXISTS (SELECT 1 FROM manual_workouts pw
                              WHERE pw.id = ms.workout_id AND pw.status = 'planned')
        """, (user.user_id, exercise_name, workout_id)).fetchone()

        return {
            "exercise_name": exercise_name,
            "recent_sets": prev_session_sets,
            "previous_session_date": prev_session_date,
            "pr_weight": pr_row["pr_weight"] if pr_row else None,
            "pr_reps": pr_row["pr_reps"] if pr_row else None,
        }


# ============= Helper Functions =============

def _recalc_completed_calories(conn, workout_id: int, user_id: int) -> None:
    """Recompute and store calories for a *completed* workout based on
    its current duration and working-set volume. Used after post-finish
    edits (set add/update/delete, time backdating) so the stored value
    stays consistent with the underlying data. No-op on workouts that
    aren't completed yet — those get their calories set on finish."""
    from ..utils.calories import estimate_strength_calories
    # Owner-filtered throughout: a caller that skipped its own check once let
    # this rewrite anyone's calories (tenancy audit, Oct 2026).
    row = conn.execute(
        "SELECT status, duration_seconds FROM manual_workouts WHERE id = %s AND user_id = %s",
        (workout_id, user_id),
    ).fetchone()
    if not row or row["status"] != "completed":
        return
    duration = row["duration_seconds"] or 0
    volume_row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN set_type = 'working' "
        "                        THEN COALESCE(weight_kg, 0) * COALESCE(reps, 0) "
        "                        ELSE 0 END), 0) AS v "
        "FROM manual_sets WHERE workout_id = %s AND user_id = %s",
        (workout_id, user_id),
    ).fetchone()
    total_volume = (volume_row["v"] if volume_row else 0) or 0
    calories = estimate_strength_calories(duration, total_volume)
    conn.execute(
        "UPDATE manual_workouts SET calories = %s, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = %s AND user_id = %s",
        (calories, workout_id, user_id),
    )


def _get_workout_response(conn, workout_id: int, user_id: str) -> ManualWorkoutResponse:
    """Helper to build workout response with sets."""
    workout = conn.execute("""
        SELECT id, name, start_time, end_time, timezone, duration_seconds, notes,
               status, calories, source, source_app, activity_type,
               average_heart_rate, max_heart_rate, auto_closed, plan_date, plan_json
        FROM manual_workouts WHERE id = %s AND user_id = %s
    """, (workout_id, user_id)).fetchone()

    if not workout:
        raise HTTPException(status_code=404, detail="Workout not found")

    sets = conn.execute("""
        SELECT id, workout_id, exercise_name, set_order, set_type, weight_kg, reps, rpe, distance_meters, duration_seconds, notes, is_warmup_exercise, completed_at, band_level,
               target_weight_kg, target_reps, target_rpe, target_duration_seconds, target_distance_meters
        FROM manual_sets WHERE workout_id = %s AND user_id = %s ORDER BY is_warmup_exercise DESC, set_order
    """, (workout_id, user_id)).fetchall()

    set_responses = []
    for s in sets:
        set_dict = dict(s)
        set_dict['completed_at'] = str(s['completed_at']) if s['completed_at'] else None
        set_dict['is_warmup_exercise'] = set_dict.get('is_warmup_exercise', False) or False
        set_responses.append(ManualSetResponse(**set_dict))

    exercise_names = set(s.exercise_name for s in set_responses)
    total_volume = sum(
        (s.weight_kg or 0) * (s.reps or 0)
        for s in set_responses
        if s.set_type == 'working'
    )

    notes_rows = conn.execute(
        "SELECT exercise_name, notes FROM manual_exercise_notes "
        "WHERE workout_id = %s AND notes <> ''",
        (workout_id,),
    ).fetchall()
    exercise_notes = {r["exercise_name"]: r["notes"] for r in notes_rows}

    planned = workout['status'] == 'planned'
    return ManualWorkoutResponse(
        id=workout['id'],
        name=workout['name'],
        start_time=None if planned else _iso_utc(workout['start_time']),
        end_time=_iso_utc(workout['end_time']),
        timezone=_resolve_tz(workout['timezone']).key,
        duration_seconds=workout['duration_seconds'],
        notes=workout['notes'],
        status=workout['status'],
        sets=set_responses,
        exercise_count=len(exercise_names),
        set_count=len([s for s in set_responses if s.set_type == 'working']),
        total_volume=total_volume,
        calories=workout['calories'],
        source=workout['source'] or 'manual',
        source_app=workout['source_app'],
        activity_type=workout['activity_type'] or 'strength_training',
        average_heart_rate=workout['average_heart_rate'],
        max_heart_rate=workout['max_heart_rate'],
        auto_closed=bool(workout['auto_closed']),
        exercise_notes=exercise_notes,
        plan_date=str(workout['plan_date']) if workout['plan_date'] else None,
        has_plan=workout['plan_json'] is not None,
        plan_json=planned_svc.load_json(workout['plan_json']),
    )


# ─── Importing from Apple Health ──────────────────────────────────────────
#
# The other direction. Workout sync has always pushed FullDNA's own sessions
# INTO Health and read back only far enough to avoid writing one twice, so
# anything another app recorded — a Peloton ride, a Strava run — was invisible
# here. See services/healthkit_workouts.py for which sources are skipped and
# why the rule lives on this side rather than in the app.


class HealthKitWorkout(BaseModel):
    uid: str = Field(..., min_length=1, max_length=100)
    activity: Optional[str] = Field(None, max_length=80)
    start_time: str
    end_time: Optional[str] = None
    duration_seconds: Optional[int] = Field(None, ge=0, le=86_400)
    calories: Optional[int] = Field(None, ge=0, le=20_000)
    timezone: Optional[str] = Field(None, max_length=64)
    source_name: Optional[str] = Field(None, max_length=120)
    source_bundle_id: Optional[str] = Field(None, max_length=200)
    # bpm. Bounded rather than trusted: these come off a phone, and a stray
    # 0 or 4000 would land in a chart axis and flatten every real reading.
    average_heart_rate: Optional[int] = Field(None, ge=20, le=260)
    max_heart_rate: Optional[int] = Field(None, ge=20, le=260)


class HealthKitWorkoutsBody(BaseModel):
    workouts: List[HealthKitWorkout] = Field(..., max_length=500)


def _naive_utc(value: str) -> Optional[datetime]:
    """An ISO instant as the naive UTC these tables store.

    The phone sends an offset. Storing it bare would file a 7pm ride in New
    York as 7pm UTC — the same class of mistake the day-boundary work exists
    to prevent, arriving from a different direction.
    """
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(dt_timezone.utc).replace(tzinfo=None)


@router.post("/import/healthkit")
def import_healthkit_workouts(body: HealthKitWorkoutsBody,
                              user: User = Depends(require_auth)) -> dict:
    """Take what Apple Health has that we don't.

    Idempotent on the workout's HealthKit UUID, so the phone can re-send
    freely — it uploads a rolling window rather than tracking exactly what was
    acknowledged, and a workout edited in another app arrives again with the
    same identity.
    """
    from ..services import workout_home as WH

    imported = 0
    skipped: dict[str, int] = {}
    already = 0
    newly_imported: list[dict] = []

    with get_db_context() as conn:
        for w in body.workouts:
            reason = hk.skip_reason(w.source_bundle_id, w.source_name)
            if reason:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue

            start = _naive_utc(w.start_time)
            if start is None:
                skipped["unreadable start time"] = skipped.get("unreadable start time", 0) + 1
                continue
            end = _naive_utc(w.end_time) if w.end_time else None

            duration = w.duration_seconds
            if duration is None and end is not None:
                duration = int((end - start).total_seconds())

            cleaned_name = hk.clean_name(w.activity, w.source_name)
            norm_activity = (w.activity or "workout").strip().lower().replace(" ", "_")

            row = conn.execute("""
                INSERT INTO manual_workouts
                    (user_id, name, start_time, end_time, duration_seconds,
                     calories, timezone, status, source, external_uid, source_app,
                     activity_type, average_heart_rate, max_heart_rate)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'completed', 'healthkit', %s, %s, %s,
                        %s, %s)
                -- Inferred against idx_manual_workouts_hk_uid (m116). The
                -- predicate has to be spelled out for Postgres to match a
                -- PARTIAL unique index; without it this raises
                -- InvalidColumnReference at runtime, which is exactly how
                -- this endpoint shipped broken.
                ON CONFLICT (user_id, source, external_uid)
                    WHERE external_uid IS NOT NULL
                DO UPDATE SET
                    name = EXCLUDED.name,
                    end_time = EXCLUDED.end_time,
                    duration_seconds = EXCLUDED.duration_seconds,
                    calories = COALESCE(EXCLUDED.calories, manual_workouts.calories),
                    activity_type = EXCLUDED.activity_type,
                    -- COALESCE, so a re-import from a device that cannot see
                    -- the heart rate does not erase one another device could.
                    average_heart_rate = COALESCE(EXCLUDED.average_heart_rate,
                                                  manual_workouts.average_heart_rate),
                    max_heart_rate = COALESCE(EXCLUDED.max_heart_rate,
                                              manual_workouts.max_heart_rate),
                    updated_at = CURRENT_TIMESTAMP
                RETURNING (xmax = 0) AS inserted
            """, (user.user_id, cleaned_name,
                  start, end, duration, w.calories, w.timezone,
                  w.uid, w.source_name,
                  # "Cycling" -> "cycling". The unified list's activity_type is
                  # lower_snake elsewhere, and a filter that is case-sensitive
                  # would quietly match nothing.
                  norm_activity,
                  w.average_heart_rate, w.max_heart_rate)).fetchone()

            if row and row["inserted"]:
                imported += 1
                newly_imported.append({
                    "source": "healthkit",
                    "activity_type": norm_activity,
                    "name": cleaned_name,
                    "source_name": w.source_name,
                    "source_bundle_id": w.source_bundle_id,
                    "duration_seconds": duration,
                    "day": WH.manual_local_day(start.replace(tzinfo=dt_timezone.utc), w.timezone),
                })
            else:
                already += 1
        conn.commit()

        # Which stored workouts still lack a usable heart-rate series: none,
        # or a sparse one (under a sample a minute) from a ride that ended
        # recently enough that Health may yet fill in (HUD-318). The phone
        # fetches and uploads only these, so a routine sync does not re-send
        # a month of samples it already delivered.
        uids = [w.uid for w in body.workouts]
        need_hr = []
        for r in conn.execute("""
            SELECT w.id, w.external_uid, w.start_time, w.end_time,
                   w.duration_seconds, w.hr_empty_checks, w.hr_checked_at,
                   (SELECT COUNT(*) FROM workout_hr_samples s
                     WHERE s.workout_id = w.id) AS n
            FROM manual_workouts w
            WHERE w.user_id = %s AND w.source = 'healthkit'
              AND w.external_uid = ANY(%s)
        """, (user.user_id, uids)).fetchall():
            n = int(r["n"])
            if n == 0:
                if whr.should_ask_again(r["hr_empty_checks"], r["hr_checked_at"]):
                    need_hr.append(r["external_uid"])
                continue
            if not whr.is_sparse(n, r["start_time"], r["end_time"], r["duration_seconds"]):
                continue
            span = whr.window(r["start_time"], r["end_time"], r["duration_seconds"])
            if span and span[1] > datetime.now(dt_timezone.utc) - timedelta(days=whr.REFRESH_DAYS):
                need_hr.append(r["external_uid"])
                # Oura may already hold the minutes Health is missing.
                if whr.refresh_summary(conn, user.user_id, r["id"]):
                    conn.commit()

    if newly_imported:
        from ..services.fitness_insights_brief import maybe_refresh_fitness_brief_after_workout
        maybe_refresh_fitness_brief_after_workout(
            user.user_id,
            workouts=newly_imported,
            trigger="healthkit_import",
        )
        from .peloton import maybe_trigger_peloton_sync_for_workouts
        maybe_trigger_peloton_sync_for_workouts(
            user.user_id,
            workouts=newly_imported,
            trigger="healthkit_import",
        )

    return {"received": len(body.workouts), "imported": imported,
            "already_had": already, "skipped": skipped,
            "need_heart_rate": need_hr}


class HeartRateSample(BaseModel):
    # Seconds since the epoch, UTC. An instant rather than a formatted string:
    # a series is thousands of these and the parsing is the expensive part.
    # Bounded so a garbage instant can't reach to_timestamp(): 0 to 2100-01-01.
    t: int = Field(..., ge=0, le=4_102_444_800)
    bpm: int = Field(..., ge=20, le=260)


class HeartRateSeriesBody(BaseModel):
    uid: str = Field(..., min_length=1, max_length=100)
    # An hour at one sample per second is 3600. Anything past this is a bug in
    # the sender, not a workout.
    # Empty means Health holds no heart rate for the workout (HUD-408): the
    # server records the answer so it stops asking.
    samples: List[HeartRateSample] = Field(..., max_length=20_000)


@router.post("/import/healthkit/heart-rate")
def import_workout_heart_rate(body: HeartRateSeriesBody,
                              user: User = Depends(require_auth)) -> dict:
    """The per-sample heart rate behind one imported workout.

    Zone 2 needs the series, not a summary: it asks how long the heart rate sat
    inside a band, and an average of 111 bpm is equally consistent with a
    steady half hour in zone 2 and with intervals at 90 and 132 that contain
    none of it.
    """
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT id FROM manual_workouts "
            "WHERE user_id = %s AND source = 'healthkit' AND external_uid = %s",
            (user.user_id, body.uid)).fetchone()
        if not row:
            raise HTTPException(404, "No imported workout with that id")
        workout_id = row["id"]

        if not body.samples:
            conn.execute("""
                UPDATE manual_workouts SET
                    hr_empty_checks = LEAST(hr_empty_checks + 1, %s),
                    hr_checked_at = CURRENT_TIMESTAMP
                WHERE id = %s AND user_id = %s
                  -- A retry or a second device inside the window is the same
                  -- answer, not a second one: the recheck must wait its day.
                  AND (hr_checked_at IS NULL
                       OR hr_checked_at <= CURRENT_TIMESTAMP - %s * INTERVAL '1 second')
            """, (whr.MAX_EMPTY_CHECKS, workout_id, user.user_id,
                  int(whr.EMPTY_RECHECK.total_seconds())))
            conn.commit()
            return {"uid": body.uid, "stored": 0}

        stored = 0
        for smp in body.samples:
            conn.execute("""
                INSERT INTO workout_hr_samples (user_id, workout_id, ts_utc, bpm)
                VALUES (%s, %s, to_timestamp(%s) AT TIME ZONE 'UTC', %s)
                ON CONFLICT (workout_id, ts_utc) DO UPDATE SET bpm = EXCLUDED.bpm
            """, (user.user_id, workout_id, smp.t, smp.bpm))
            stored += 1
        # The summary from the series, where the workout arrived without one.
        # The phone reads only the statistics attached to the workout (HUD-316),
        # so a Peloton ride with the Watch's heart rate gets its average and
        # max here. COALESCE: numbers the writing app attached win. Only
        # samples inside the workout (plus a minute either side for clock
        # skew) count, so a stray reading from the evening can't set the max.
        in_workout = """
            FROM workout_hr_samples s
            WHERE s.workout_id = %s AND s.user_id = %s
              AND s.ts_utc BETWEEN w.start_time - INTERVAL '1 minute'
                  AND COALESCE(w.end_time,
                               w.start_time + make_interval(secs => COALESCE(w.duration_seconds, 86400)))
                      + INTERVAL '1 minute'
        """
        conn.execute(f"""
            UPDATE manual_workouts w SET
                average_heart_rate = COALESCE(w.average_heart_rate,
                    (SELECT CAST(ROUND(AVG(s.bpm)) AS INTEGER) {in_workout})),
                max_heart_rate = COALESCE(w.max_heart_rate,
                    (SELECT MAX(s.bpm) {in_workout}))
            WHERE w.id = %s AND w.user_id = %s
        """, (workout_id, user.user_id, workout_id, user.user_id,
              workout_id, user.user_id))
        # HUD-318: when Oura's series covers the window better than this
        # one, its numbers replace the summary; otherwise the above stands.
        whr.refresh_summary(conn, user.user_id, workout_id)
        conn.commit()

    return {"uid": body.uid, "stored": stored}


# ─── The dashboard card (HUD-135) ─────────────────────────────────────────
#
# One summary for the card, a free-text estimate, and a save shared with MCP
# log_workout (services/workout_log.py). Shapes: docs/plans/hud-135-api.md.
# Swift widgets may decode these, so after ship fields are added, never
# renamed or dropped.


@router.get("/home")
def get_workouts_home(user: User = Depends(require_auth)):
    """Today, this week against the 8 weeks before, the last strength session,
    the two most recent sessions, an in-progress session, whether Oura is
    connected, and 12 weeks of zone 2 minutes and strength tonnage (HUD-141).
    Walks never count; a manual session absorbs Oura's copy of it.
    Rules and why: services/workout_home.py. A failure is a 500, never zeros:
    the card shows an error state rather than "No session"."""
    from ..services import workout_home
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        payload = workout_home.build_home(conn, user.user_id, today, str(zone_now(conn, user.user_id)))
        conn.commit()
        return payload


@router.get("/tonnage/daily")
def get_daily_tonnage(days: int = Query(365, ge=1, le=400), user: User = Depends(require_auth)):
    """Strength tonnage per local day for the last `days` days through today,
    dense (0 on a day without lifting), for the Body comp chart (HUD-560).
    Counted as /home's weekly tonnage counts it."""
    from ..services import workout_home
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        start = today - timedelta(days=days - 1)
        by_day = workout_home.daily_tonnage(conn, user.user_id, start, today)
        daily = [
            {"date": (d := (start + timedelta(days=i)).isoformat()), "tonnage_kg": by_day.get(d, 0)}
            for i in range(days)
        ]
        return {"start_date": start.isoformat(), "end_date": today.isoformat(), "daily": daily}


@router.get("/fitness-brief")
def get_fitness_brief(user: User = Depends(require_auth)):
    """Strength e1RM progression, 90-day composite index, 28-day weekly
    movement-pattern hard-set balance, and 12-week vigorous/peak HR zone
    minutes for the redesigned Workouts Fitness Brief."""
    from ..services import fitness_brief
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        return fitness_brief.build_fitness_brief(
            conn, user.user_id, today, str(zone_now(conn, user.user_id))
        )


class WorkoutEstimateBody(BaseModel):
    # Length checked in the route, so an over-long text is a coded 422 that
    # doesn't echo the text back. BodyLimitMiddleware caps the body at 16 KB.
    text: str


class WorkoutSaveBody(BaseModel):
    # Typed loosely on purpose: services/workout_log.validate is the one
    # place the bounds live (S4/S5), for this route and for MCP alike, and it
    # answers with the field name rather than pydantic's echo of the input.
    key: Optional[str] = None
    name: Optional[str] = None
    activity_type: Optional[str] = None
    date: Optional[str] = None
    start_time: Optional[str] = None
    duration_minutes: Optional[float] = None
    timezone: Optional[str] = None
    exercises: Optional[list] = None
    notes: Optional[str] = None
    # True when a name that resembles a known exercise really is a new one.
    new_exercise: Optional[bool] = None


_ESTIMATE_CAPPED = ("Workout estimates on the shared Claude are limited to 10 a day. "
                    "Connect your own Claude in Settings for more.")


@router.post("/estimate")
async def estimate_workout(body: WorkoutEstimateBody, user: User = Depends(require_auth)):
    """Free text to a structured preview. Writes nothing.

    The text goes to the person's Claude on the extract path: no tools, one
    turn, the text fenced as data (S3). The reply is parsed strictly and held
    to the save's bounds (S4); out of range is 422 `unreadable`. No Claude is
    409, busy or over the daily fallback cap is 429, the runner down is 503
    (S11). Logs carry lengths and the user id, never the text (S9)."""
    import asyncio
    import uuid
    from ..errors import CodedHTTPException
    from ..middleware.rate_limit import hit_user
    from ..services import workout_estimate as E
    from ..services.claude_channel import (
        ClaudeBusy, ClaudeChannelError, ClaudeChannelUnavailable, cap_buffered_timeout,
    )
    from ..services.claude_extract import MODEL_HAIKU, extract_text

    uid = user.user_id
    text = (body.text or "").strip()
    if not text:
        raise CodedHTTPException(422, "empty", "Describe a workout first.")
    if len(text) > E.MAX_TEXT:
        raise CodedHTTPException(422, "too_long", "Keep it under 2,000 characters.")
    allowed, retry = hit_user(uid, "POST", "/api/workouts/estimate")
    if not allowed:
        raise CodedHTTPException(429, "rate_limited", "Too many requests. Try again shortly.",
                                 headers={"Retry-After": str(retry)})

    def _prepare():
        with get_db_context() as conn:
            today = today_for(conn, uid)
            tz_name = zone_now(conn, uid).key
            # Only a confirmed own login is uncapped: unknown counts as the
            # fallback. The count and the note are one locked step.
            own = E.on_shared_fallback(uid) is False
            capped = not own and not E.reserve_fallback_call(conn, uid)
            return today, tz_name, capped

    today, tz_name, capped = await asyncio.to_thread(_prepare)
    if capped:
        logger.info("workout estimate: fallback cap reached for user %s", uid)
        raise ClaudeBusy(_ESTIMATE_CAPPED)

    reply = ""
    try:
        reply = await extract_text(
            E.build_prompt(today), text,
            user_id=uid,
            timeout_ms=cap_buffered_timeout(None),
            format_hint="one JSON object",
            feature="workout_estimate",
            model=MODEL_HAIKU,
        )
    except ClaudeBusy:
        raise   # a ClaudeChannelError, but main.py answers it as 429 claude_busy
    except ClaudeChannelUnavailable:
        logger.warning("workout estimate: runner unavailable for user %s", uid)
        raise CodedHTTPException(503, "claude_unavailable",
                                 "Claude isn't available right now. Try again shortly.")
    except ClaudeChannelError:
        logger.warning("workout estimate: run failed for user %s (%d chars in)", uid, len(text))
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't answer. Try again.")
    # ClaudeNotConnected (409) and ClaudeBusy (429) go to main.py's handlers.

    try:
        spec = E.parse_reply(reply, today)
    except E.Unreadable as e:
        # The reason is our own wording (a field name at most), never the reply.
        logger.info("workout estimate: unreadable reply for user %s (%d chars in, %d out; %s)",
                    uid, len(text), len(reply or ""), e)
        raise CodedHTTPException(422, "unreadable", E.UNREADABLE)
    return E.preview(spec, key=uuid.uuid4().hex, tz_name=tz_name)


@router.post("/save")
def save_workout(body: WorkoutSaveBody, user: User = Depends(require_auth)):
    """Save one completed workout: the Describe preview sent back, or Quick
    add. Re-validated here whatever the preview said (S5). A repeat of the
    same `key` returns the first workout with `created: false` (S8, m195)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    from ..errors import CodedHTTPException
    from ..services import workout_log

    uid = user.user_id
    with get_db_context() as conn:
        today = today_for(conn, uid)
        try:
            key = workout_log.valid_key(body.key)
            spec = workout_log.validate(body.model_dump(), today)
            if body.timezone:
                try:
                    tz_name = ZoneInfo(body.timezone).key
                except (ZoneInfoNotFoundError, ValueError):
                    raise workout_log.WorkoutInvalid("timezone", "is not a known time zone") from None
            else:
                tz_name = zone_now(conn, uid).key
        except workout_log.WorkoutInvalid as e:
            raise CodedHTTPException(422, "invalid", f"{e.field} {e.message}")
        if not spec["activity_type"]:
            spec["activity_type"] = (workout_log.DEFAULT_ACTIVITY if spec["exercises"] else "other")
        try:
            out = workout_log.save(conn, uid, spec, tz_name=tz_name, client_key=key,
                                   new_exercise=body.new_exercise is True)
        except ExerciseNameError as e:
            raise CodedHTTPException(422, e.code, _name_error_detail(e))

    if out["created"] and spec["exercises"]:
        try:
            from ..services.exercise_cache import refresh_user_exercise_cache
            refresh_user_exercise_cache(uid)
        except Exception:
            pass
    if out["created"]:
        from ..services.fitness_insights_brief import maybe_refresh_fitness_brief_after_workout
        dur_min = out.get("duration_minutes")
        maybe_refresh_fitness_brief_after_workout(
            uid,
            workouts=[{
                "source": "manual",
                "activity_type": out.get("activity_type"),
                "name": out.get("name"),
                "duration_seconds": int(round(float(dur_min) * 60)) if dur_min is not None else None,
                "day": out.get("date"),
                "exercise_count": out.get("exercises"),
            }],
            trigger="workout_save",
        )
    return {
        "id": out["id"],
        "created": out["created"],
        "name": out["name"],
        "date": out["date"],
        "start_time": out["start_time"],
        "timezone": out["timezone"],
        "duration_minutes": out["duration_minutes"],
        "activity_type": out["activity_type"],
        "exercises": out["exercises"],
        "sets": out["sets"],
        "hard_sets": out["hard_sets"],
    }
