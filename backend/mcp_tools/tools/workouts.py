"""Workout history, exercise catalog, logging, set editing, and planned workout tools."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import Field, StrictFloat, StrictInt, field_validator, model_validator

from ..common import Detail, ToolArgs, ds, err, set_fields
from ..registry import register


class WorkoutsArgs(ToolArgs):
    workout_id: Optional[str] = Field(
        default=None,
        description="Workout ID for full detail (sets/videos for manual/strong; performance graph, HR, Zone 2 & matches for peloton). Pair with source.",
    )
    source: Optional[Literal["all", "oura", "strong", "manual", "healthkit", "peloton"]] = Field(
        default=None,
        description="Filter by source (default 'all'; defaults to 'manual' when workout_id is given).",
    )
    activity_type: Optional[str] = Field(
        default=None,
        description="Filter by activity type or Peloton discipline (e.g. 'strength', 'running', 'cycling', 'rowing').",
    )
    days: Optional[int] = Field(default=None, description="Days to look back (default 30).")
    limit: Optional[int] = Field(default=None, description="Maximum workouts to return (default 50).")
    detail: Detail = Field(
        default="standard",
        description="'summary' returns overall stats (incl. Peloton); 'standard' lists deduplicated workouts; 'full' with source='oura'|'peloton' adds full payloads/performance graphs; pass workout_id for full detail.",
    )


@register(
    name="get_workouts",
    description=(
        "Read workouts across Peloton, Apple Health, Strong, Oura, and manual logs (deduplicated across sources). "
        "Pass workout_id + source for full detail (sets/videos, or Peloton performance graphs, HR, Zone 2 & cross-source matches), "
        "or detail='summary' for overall stats."
    ),
    args_model=WorkoutsArgs,
    read_only=True,
    category="workouts",
)
def get_workouts(args: WorkoutsArgs) -> str:
    d = ds()
    days = 30 if args.days is None else args.days
    limit = 50 if args.limit is None else args.limit
    if args.workout_id is not None:
        src = args.source if args.source and args.source != "all" else "manual"
        return d.get_workout_detail(source=src, workout_id=str(args.workout_id))
    if args.detail == "summary":
        return d.get_workout_summary()
    if args.source == "oura" and args.detail == "full":
        return d.get_oura_workouts(days=days, activity=args.activity_type)
    if args.source == "peloton" and args.detail == "full":
        return d.get_peloton_workouts(days=days, activity_type=args.activity_type, limit=limit, include_graph=True)
    return d.get_workouts(
        days=days,
        source=args.source or "all",
        activity_type=args.activity_type,
        limit=limit,
    )


class WorkoutVideoArgs(ToolArgs):
    video_id: str = Field(
        description="Workout video UUID from get_workouts(workout_id=...).",
    )
    frames: StrictInt = Field(
        default=6,
        ge=0,
        le=12,
        description="JPEG keyframes to extract (0–12, default 6; 0 for metadata + signed URL only).",
    )
    start_seconds: Optional[StrictFloat] = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="Optional clip window start (seconds).",
    )
    end_seconds: Optional[StrictFloat] = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="Optional clip window end (seconds).",
    )


@register(
    name="get_workout_video",
    description=(
        "Inspect a workout video: returns metadata, a 15-min signed playback URL, "
        "and sampled JPEG keyframes as inline images for form review."
    ),
    args_model=WorkoutVideoArgs,
    read_only=True,
    category="workouts",
)
def get_workout_video(args: WorkoutVideoArgs):
    return ds().get_workout_video(
        video_id=args.video_id,
        frames=args.frames,
        start_seconds=args.start_seconds,
        end_seconds=args.end_seconds,
    )


class ExercisesArgs(ToolArgs):
    exercise_name: Optional[str] = Field(
        default=None,
        description="Exact or partial exercise name to fetch progression history (weight, reps, estimated 1RM).",
    )
    query: Optional[str] = Field(
        default=None,
        description="Search string to list matching exercises in the catalog (ignored when exercise_name is set).",
    )
    limit: int = Field(default=50, description="Max results to return.")


@register(
    name="get_exercises",
    description=(
        "Search the exercise catalog (query) or fetch historical sets, 1RM progression, "
        "and Peloton/Oura discipline history for an exercise or activity (exercise_name)."
    ),
    args_model=ExercisesArgs,
    read_only=True,
    category="workouts",
)
def get_exercises(args: ExercisesArgs) -> str:
    d = ds()
    if args.exercise_name:
        return d.get_exercise_history(exercise_name=args.exercise_name, limit=args.limit)
    return d.list_exercises(search=args.query, limit=args.limit)


def _promote_exercise_name(data: Any) -> Any:
    """Accept legacy 'name' key when 'exercise_name' is omitted so cached clients don't drop sets."""
    if isinstance(data, dict) and "exercise_name" not in data and "name" in data:
        promoted = dict(data)
        promoted["exercise_name"] = promoted.pop("name")
        return promoted
    return data


class LogWorkoutSet(ToolArgs):
    weight_kg: Optional[StrictFloat] = Field(default=None, description="Weight in kg (convert pounds by ÷2.20462).")
    reps: Optional[StrictInt] = None
    rpe: Optional[StrictFloat] = None
    set_type: Optional[Literal["working", "warmup", "failure", "drop"]] = None
    duration_seconds: Optional[StrictFloat] = None
    distance_meters: Optional[StrictFloat] = None
    notes: Optional[str] = None


class LogWorkoutExercise(ToolArgs):
    exercise_name: str = Field(description="Exercise name (matched to catalog; never put weight in the name).")
    sets: Optional[list[LogWorkoutSet]] = Field(default=None, description="Sets performed for this exercise.")
    new_exercise: Optional[bool] = Field(
        default=None,
        description="Set true to allow creating this exercise name if it is not yet in the catalog.",
    )

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_name(cls, data: Any) -> Any:
        return _promote_exercise_name(data)

    @field_validator("exercise_name")
    @classmethod
    def _require_non_blank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("exercise_name must be non-empty")
        return value


class LogWorkoutArgs(ToolArgs):
    name: str = Field(description="Workout title (e.g. 'Upper Body', 'Morning Run').")
    exercises: Optional[list[LogWorkoutExercise]] = Field(
        default=None,
        description="Exercises performed, each with 'exercise_name' and 'sets' ([{weight_kg, reps, rpe, set_type, duration_seconds, distance_meters, notes}]).",
    )
    date: Optional[str] = Field(default=None, description="Date (YYYY-MM-DD; defaults to today).")
    start_time: Optional[str] = Field(default=None, description="Start time (HH:MM, 24h).")
    duration_minutes: Optional[float] = Field(default=None, description="Total duration in minutes.")
    notes: Optional[str] = Field(default=None, description="Workout notes.")
    new_exercise: bool = Field(
        default=False,
        description="Set true to allow creating a brand-new exercise name not yet in the catalog.",
    )


@register(
    name="log_workout",
    description="Log a workout with sets (set_type: working|warmup). Weights in kg (lb ÷2.20462).",
    args_model=LogWorkoutArgs,
    read_only=False,
    destructive=False,
    idempotent=False,
    not_counted_reason="write",
)
def log_workout(args: LogWorkoutArgs) -> str:
    exercises = (
        [ex.model_dump(exclude_none=True) for ex in args.exercises]
        if args.exercises is not None
        else None
    )
    return ds().log_workout(
        name=args.name,
        exercises=exercises,
        date=args.date,
        start_time=args.start_time,
        duration_minutes=args.duration_minutes,
        notes=args.notes,
        new_exercise=args.new_exercise,
    )


_UPDATE_WORKOUT_FIELDS = ("name", "date", "start_time", "duration_minutes", "notes")


class UpdateWorkoutArgs(ToolArgs):
    workout_id: int = Field(description="Manual workout ID to update.")
    name: Optional[str] = None
    date: Optional[str] = Field(default=None, description="Date (YYYY-MM-DD).")
    start_time: Optional[str] = Field(default=None, description="Start time (HH:MM) or null.")
    duration_minutes: Optional[float] = None
    notes: Optional[str] = None


@register(
    name="update_workout",
    description="Update metadata on an existing manual workout (omitted fields stay unchanged).",
    args_model=UpdateWorkoutArgs,
    read_only=False,
    destructive=False,
    idempotent=True,
    not_counted_reason="write",
    clearable_fields=("start_time", "duration_minutes", "notes"),
)
def update_workout(args: UpdateWorkoutArgs) -> str:
    return ds().update_workout(workout_id=args.workout_id, **set_fields(args, _UPDATE_WORKOUT_FIELDS))


_UPDATE_SET_FIELDS = (
    "exercise_name", "weight_kg", "reps", "rpe", "set_type",
    "duration_seconds", "distance_meters", "notes", "new_exercise", "completed",
)


class AddSetItem(ToolArgs):
    weight_kg: Optional[StrictFloat] = None
    reps: Optional[StrictInt] = None
    rpe: Optional[StrictFloat] = None
    set_type: Optional[Literal["working", "warmup"]] = None
    duration_seconds: Optional[StrictFloat] = None
    distance_meters: Optional[StrictFloat] = None
    notes: Optional[str] = None
    completed: Optional[bool] = None


class UpdateWorkoutSetsArgs(ToolArgs):
    action: Literal["add", "update", "delete"] = Field(description="Set mutation action.")
    workout_id: Optional[int] = Field(default=None, description="Workout ID (required for action='add').")
    set_id: Optional[int] = Field(default=None, description="Set ID (required for action='update' or 'delete').")
    exercise_name: Optional[str] = Field(default=None, description="Exercise name (required for action='add').")
    sets: Optional[list[AddSetItem]] = Field(
        default=None,
        description="Sets to append for action='add' ([{weight_kg, reps, rpe, set_type, duration_seconds, distance_meters, notes}]).",
    )
    weight_kg: Optional[float] = None
    reps: Optional[int] = None
    rpe: Optional[float] = None
    set_type: Optional[str] = None
    duration_seconds: Optional[int] = None
    distance_meters: Optional[float] = None
    notes: Optional[str] = None
    new_exercise: bool = False
    completed: Optional[bool] = Field(
        default=None,
        description="Mark sets completed (true) or planned/prescribed (false).",
    )


@register(
    name="update_workout_sets",
    description=(
        "WRITES to the health record: add, update, or delete individual sets on a workout "
        "(only log sets the user stated — never invent values; weight_kg is in kg, convert pounds by ÷2.20462). "
        "Use completed=false for prescribed/planned sets and completed=true when ticked off."
    ),
    args_model=UpdateWorkoutSetsArgs,
    read_only=False,
    destructive=True,
    idempotent=False,
    not_counted_reason="write",
    scrub_group="sets",
    clearable_fields=(
        "weight_kg", "reps", "rpe", "duration_seconds", "distance_meters", "notes",
    ),
)
def update_workout_sets(args: UpdateWorkoutSetsArgs) -> str:
    d = ds()
    if args.action == "add":
        if args.workout_id is None or not args.exercise_name or not args.sets:
            return err("action='add' requires workout_id, exercise_name, and sets.")
        return d.add_sets(
            workout_id=args.workout_id,
            exercise_name=args.exercise_name,
            sets=[s.model_dump(exclude_none=True) for s in args.sets],
            new_exercise=args.new_exercise,
            completed=args.completed,
        )
    if args.action == "update":
        if args.set_id is None:
            return err("action='update' requires set_id.")
        return d.update_set(set_id=args.set_id, **set_fields(args, _UPDATE_SET_FIELDS))
    if args.set_id is None:
        return err("action='delete' requires set_id.")
    return d.delete_set(set_id=args.set_id)


class PlannedSetItem(ToolArgs):
    set_type: Optional[Literal["working", "warmup"]] = None
    target_weight_kg: Optional[StrictFloat] = None
    target_reps: Optional[StrictInt] = None
    target_rpe: Optional[StrictFloat] = None
    target_duration_seconds: Optional[StrictFloat] = None
    target_distance_meters: Optional[StrictFloat] = None


class PlannedExerciseItem(ToolArgs):
    exercise_name: str = Field(description="Exercise name (matched to catalog).")
    new_exercise: Optional[bool] = None
    notes: Optional[str] = None
    sets: Optional[list[PlannedSetItem]] = None

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_name(cls, data: Any) -> Any:
        return _promote_exercise_name(data)

    @field_validator("exercise_name")
    @classmethod
    def _require_non_blank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("exercise_name must be non-empty")
        return value


class ManagePlannedWorkoutArgs(ToolArgs):
    action: Literal["create", "update", "delete"] = Field(description="Planned workout action.")
    workout_id: Optional[int] = Field(default=None, description="Planned workout ID (required for update/delete).")
    name: Optional[str] = Field(default=None, description="Plan title (required for create/update).")
    exercises: Optional[list[PlannedExerciseItem]] = Field(
        default=None,
        description="Prescribed exercises, each with 'exercise_name' and 'sets' ([{set_type, target_weight_kg, target_reps, target_rpe, target_duration_seconds, target_distance_meters}]).",
    )
    date: Optional[str] = Field(default=None, description="Scheduled date (YYYY-MM-DD).")
    notes: Optional[str] = Field(default=None, description="Coaching/session notes.")


@register(
    name="manage_planned_workout",
    description=(
        "Create, replace, or delete a planned (upcoming, uncompleted) workout for the user "
        "to start and tick off during their session — a plan, not a record of training. "
        "Call only when the user asks to plan or schedule a workout. Prescribed sets are stored "
        "uncompleted (completed=false) and never count toward logged volume until ticked off."
    ),
    args_model=ManagePlannedWorkoutArgs,
    read_only=False,
    destructive=True,
    idempotent=False,
    not_counted_reason="write",
    scrub_group="sets",
)
def manage_planned_workout(args: ManagePlannedWorkoutArgs) -> str:
    d = ds()
    exercises = (
        [ex.model_dump(exclude_none=True) for ex in args.exercises]
        if args.exercises is not None
        else None
    )
    if args.action == "create":
        if not args.name or exercises is None:
            return err("action='create' requires name and exercises.")
        return d.create_planned_workout(
            name=args.name,
            exercises=exercises,
            date=args.date,
            notes=args.notes,
        )
    if args.action == "update":
        if args.workout_id is None or not args.name or exercises is None:
            return err("action='update' requires workout_id, name, and exercises.")
        return d.update_planned_workout(
            workout_id=args.workout_id,
            name=args.name,
            exercises=exercises,
            date=args.date,
            notes=args.notes,
        )
    if args.workout_id is None:
        return err("action='delete' requires workout_id.")
    return d.delete_planned_workout(workout_id=args.workout_id)
