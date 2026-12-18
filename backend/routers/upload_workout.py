"""Workout CSV upload route (Strong App).

Mounted on backend.routers.upload.router (prefix /api/upload).
"""

import csv
import logging
import time
import uuid
from pathlib import Path
from fastapi import APIRouter, Depends, File, UploadFile

from ..auth.dependencies import User, require_auth

logger = logging.getLogger(__name__)
router = APIRouter()


def get_db_context():
    from . import upload as _parent
    return _parent.get_db_context()


def _ensure_upload_dir(user_email: str) -> Path:
    from . import upload as _parent
    return _parent._ensure_upload_dir(user_email)


def _ensure_workout_tables(conn):
    from . import upload as _parent
    return _parent._ensure_workout_tables(conn)


def _log_failure(*args, **kwargs):
    from . import upload as _parent
    return _parent._log_failure(*args, **kwargs)


from .upload import MAX_UPLOAD_SIZE, WorkoutUploadResult  # noqa: E402

# =============================================================================
# Workout CSV Upload (Strong App)
# =============================================================================

# HUD-78: every refusal from POST /api/upload/workout, coded like the lab
# and genome uploads: {"detail": <sentence>, "code": <code>}.
STRONG_ERRORS: dict[str, tuple[int, str]] = {
    "unsupported_format": (400, "This file isn't a Strong export."),
    "nothing_found": (400, "No workouts were found in this file."),
    "too_large": (400, "A Strong export must be at most {mb} MB."),
    "error": (500, "The file couldn't be imported."),
}


def _strong_refusal(code: str):
    from ..errors import CodedHTTPException
    status, template = STRONG_ERRORS[code]
    return CodedHTTPException(status_code=status, code=code,
                              detail=template.format(mb=MAX_UPLOAD_SIZE // (1024 * 1024)))


@router.post("/workout", response_model=WorkoutUploadResult)
async def upload_workout(
    file: UploadFile = File(...),
    clear_existing: bool = False,
    user: User = Depends(require_auth),
):
    """
    Upload a Strong app workout CSV export.
    Optionally clear existing workouts before import.

    Every refusal is a JSON body {"detail", "code"}; the codes are the keys
    of STRONG_ERRORS. Every attempt sends import_outcome (type workouts).
    """
    from ..errors import CodedHTTPException
    from ..services import funnel
    started = time.time()
    first = None
    try:
        with get_db_context() as conn:
            first = conn.execute("SELECT count(*) AS n FROM strong_workouts WHERE user_id = ?",
                                 (user.user_id,)).fetchone()["n"] == 0
    except Exception:  # noqa: BLE001 — table absent, or no database: `first` is unknown
        first = None
    try:
        result = await _upload_workout(file, clear_existing, user)
    except CodedHTTPException as e:
        funnel.import_outcome(user.user_id, "workouts", "failed", code=e.code, first=first,
                              duration_s=time.time() - started)
        raise
    except Exception as e:  # noqa: BLE001
        _log_failure("workout upload failed", e)
        funnel.import_outcome(user.user_id, "workouts", "failed", code="error", first=first,
                              duration_s=time.time() - started)
        raise _strong_refusal("error")
    funnel.import_outcome(user.user_id, "workouts", "completed", first=first,
                          duration_s=time.time() - started)
    funnel.note_active(user.user_id, "upload")
    return result


def import_strong_csv_path(
    conn,
    user_id: int | str,
    csv_path: Path | str,
    *,
    clear_existing: bool = False,
    stage_cb=None,
) -> WorkoutUploadResult:
    """Parse and persist a Strong workouts CSV file for `user_id` on `conn`.

    Shared by both `POST /api/upload/workout` and `import_worker` (HUD-515).
    Raises `CodedHTTPException` with `STRONG_ERRORS` codes on invalid input.
    """
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent.parent))
    from pipeline.strong_client import parse_strong_csv

    uid = int(user_id) if isinstance(user_id, str) and user_id.isdigit() else user_id
    if stage_cb:
        stage_cb("parse", "running", "Reading Strong CSV…")
    try:
        workouts, sets = parse_strong_csv(str(csv_path))
    except (KeyError, ValueError, TypeError, UnicodeDecodeError, IndexError, csv.Error) as e:
        logger.info("workout upload: not a Strong export (%s)", type(e).__name__)
        raise _strong_refusal("unsupported_format")

    if not workouts:
        raise _strong_refusal("nothing_found")

    if stage_cb:
        stage_cb("parse", "completed", f"Read {len(workouts):,} workouts")
        stage_cb("import", "running", f"Importing {len(workouts):,} workouts…")

    _ensure_workout_tables(conn)

    if clear_existing:
        conn.execute(
            "DELETE FROM strong_sets WHERE workout_id IN (SELECT id FROM strong_workouts WHERE user_id = ?)",
            (uid,),
        )
        conn.execute("DELETE FROM strong_workouts WHERE user_id = ?", (uid,))
        conn.commit()

    # Idempotent: a workout already stored for this person (same date,
    # start time and name) is skipped, with its sets, so uploading the
    # same export again adds nothing (HUD-279).
    existing = {
        (r["date"], r["start_time"] or "", r["name"] or "")
        for r in conn.execute(
            "SELECT date, start_time, name FROM strong_workouts WHERE user_id = ?",
            (uid,),
        ).fetchall()
    }
    fresh = []
    for workout in workouts:
        key = (workout['date'], workout.get('start_time') or "", workout.get('name') or "")
        if key in existing:
            continue
        existing.add(key)
        fresh.append(workout)

    workout_id_map = {}

    workout_params = [
        (
            workout['date'],
            workout.get('start_time'),
            workout.get('name'),
            workout.get('duration_seconds'),
            workout.get('exercise_count'),
            workout.get('set_count'),
            workout.get('total_volume'),
            uid,
        )
        for workout in fresh
    ]

    if workout_params:
        conn.executemany("""
            INSERT INTO strong_workouts
            (date, start_time, name, duration_seconds, exercise_count, set_count, total_volume, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, workout_params)

    ids = {}
    for r in conn.execute(
        "SELECT id, date, start_time, name FROM strong_workouts WHERE user_id = ? ORDER BY id",
        (uid,),
    ).fetchall():
        ids.setdefault((r["date"], r["start_time"] or "", r["name"] or ""), r["id"])
    for workout in fresh:
        workout_id_map[workout['id']] = ids.get(
            (workout['date'], workout.get('start_time') or "", workout.get('name') or "")
        )

    set_params = []
    for set_data in sets:
        csv_workout_id = set_data.get('workout_id')
        workout_id = workout_id_map.get(csv_workout_id)
        if workout_id:
            set_params.append((
                workout_id,
                set_data.get('exercise_name'),
                set_data.get('set_order'),
                set_data.get('weight_kg'),
                set_data.get('reps'),
                set_data.get('rpe'),
                set_data.get('distance_meters'),
                set_data.get('duration_seconds'),
                set_data.get('notes'),
                uid,
            ))

    if set_params:
        conn.executemany("""
            INSERT INTO strong_sets
            (workout_id, exercise_name, set_order, weight_kg, reps, rpe, distance_meters, duration_seconds, notes, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, set_params)

    sets_imported = len(set_params)
    conn.commit()

    dates = [w['date'] for w in workouts if w.get('date')]
    result = WorkoutUploadResult(
        workouts_imported=len(fresh),
        sets_imported=sets_imported,
        first_date=min(dates) if dates else None,
        last_date=max(dates) if dates else None,
    )
    if stage_cb:
        stage_cb("import", "completed", f"Imported {result.workouts_imported:,} workouts")
    return result


async def _upload_workout(file, clear_existing: bool, user: User) -> WorkoutUploadResult:
    # Validate file type
    if not (file.filename or "").lower().endswith('.csv'):
        raise _strong_refusal("unsupported_format")

    # Read content, one byte past the cap rather than without limit.
    content = await file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise _strong_refusal("too_large")

    # Save to temp file
    user_dir = _ensure_upload_dir(user.email)
    temp_path = user_dir / f"workout_{uuid.uuid4()}.csv"

    try:
        with open(temp_path, 'wb') as f:
            f.write(content)
        with get_db_context() as conn:
            return import_strong_csv_path(conn, user.user_id, temp_path, clear_existing=clear_existing)
    finally:
        # Cleanup temp file
        if temp_path.exists():
            temp_path.unlink()


