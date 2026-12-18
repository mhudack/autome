"""Workout exercise & set video attachments stored in private Cloudflare R2 (HUD-504).

Mounted on backend.routers.workouts.router (prefix /api/workouts).

Flow:
  1. POST /api/workouts/log/{workout_id}/videos/prepare
       Validates workout/set ownership, MIME type, size, and user quota; records
       a 'pending' row and returns short-lived SigV4 presigned PUT URLs for the
       video (and optional client-captured JPEG poster thumbnail).
  2. Browser uploads directly to R2 via PUT (supports >100 MB, real progress).
  3. POST /api/workouts/log/{workout_id}/videos/{video_id}/complete
       Server verifies the R2 object exists, checks actual byte size and
       leading container magic bytes (MP4/MOV/WebM; JPEG for thumbnail), flips
       the row to 'ready', and returns short-lived presigned GET playback URLs.
  4. GET /api/workouts/log/{workout_id}/videos
     GET /api/workouts/exercises/{exercise_name}/videos
       Returns 'ready' videos with short-lived presigned GET URLs (15 min TTL).
  5. PATCH /api/workouts/log/{workout_id}/videos/{video_id}
       Reassigns set_id (set-level <-> exercise-level or another set in the
       same workout).
  6. DELETE /api/workouts/log/{workout_id}/videos/{video_id}
       Deletes the DB row and best-effort deletes the backing R2 objects.
"""

from __future__ import annotations

import logging
import math
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth.dependencies import User, require_auth
from ..services import r2_storage

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_VIDEO_BYTES = 250 * 1024 * 1024       # 250 MB per clip
MAX_THUMB_BYTES = 2 * 1024 * 1024         # 2 MB per JPEG poster thumbnail
MAX_VIDEOS_PER_WORKOUT = 20
MAX_USER_VIDEO_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB per user quota
PRESIGN_PUT_TTL_SECONDS = 600             # 10 min
PRESIGN_GET_TTL_SECONDS = 900             # 15 min
PENDING_TTL_MINUTES = 60

ALLOWED_VIDEO_TYPES: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}

_CONTENT_TYPE_ALIASES: dict[str, str] = {
    "video/x-m4v": "video/mp4",
    "video/m4v": "video/mp4",
}

_EXT_TO_CONTENT_TYPE: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def get_db_context():
    from . import workouts as _parent
    return _parent.get_db_context()


def _get_aliases(exercise_name: str) -> list[str]:
    from . import workouts as _parent
    return _parent._get_aliases(exercise_name)


def _normalize_content_type(raw_type: Optional[str], filename: Optional[str]) -> Optional[str]:
    ct = (raw_type or "").split(";")[0].strip().lower()
    if ct in _CONTENT_TYPE_ALIASES:
        ct = _CONTENT_TYPE_ALIASES[ct]
    if ct in ALLOWED_VIDEO_TYPES:
        return ct
    # Mobile browsers (notably iOS Safari / WebViews) occasionally omit MIME
    # for .mov or .mp4 files picked from Files/Camera Roll.
    if not ct or ct == "application/octet-stream":
        if filename:
            ext = os.path.splitext(filename.strip().lower())[1]
            return _EXT_TO_CONTENT_TYPE.get(ext)
    return None


def _clean_filename(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    base = os.path.basename(str(name).replace("\\", "/")).strip()
    base = "".join(ch for ch in base if ord(ch) >= 32 and ch != "\x7f")
    return base[:120] or None


def _valid_video_id(video_id: str) -> bool:
    return bool(_UUID_RE.match(video_id or ""))


def _make_r2_keys(user_id: int, workout_id: int, video_id: str, ext: str, has_thumb: bool) -> tuple[str, Optional[str]]:
    base = f"u/{user_id}/workouts/{workout_id}/{video_id}"
    return f"{base}{ext}", (f"{base}.jpg" if has_thumb else None)


def _hydrate_video(row: dict, *, include_context: bool = False) -> dict:
    ct = row["content_type"]
    video_url = None
    thumbnail_url = None
    if r2_storage.is_configured():
        if ct not in ALLOWED_VIDEO_TYPES:
            raise HTTPException(status_code=500, detail="Unsupported stored video content type.")
        video_url = r2_storage.presign_get(
            row["r2_key"],
            expires_seconds=PRESIGN_GET_TTL_SECONDS,
            response_content_type=ct,
            response_content_disposition="inline",
        )
        if row.get("thumb_r2_key"):
            thumbnail_url = r2_storage.presign_get(
                row["thumb_r2_key"],
                expires_seconds=PRESIGN_GET_TTL_SECONDS,
                response_content_type="image/jpeg",
                response_content_disposition="inline",
            )
    out = {
        "id": row["id"],
        "workout_id": row["workout_id"],
        "set_id": row.get("set_id"),
        "exercise_name": row["exercise_name"],
        "content_type": ct,
        "size_bytes": row.get("size_bytes"),
        "duration_seconds": row.get("duration_seconds"),
        "width": row.get("width"),
        "height": row.get("height"),
        "original_filename": row.get("original_filename"),
        "created_at": str(row["created_at"]) if row.get("created_at") is not None else None,
        "video_url": video_url,
        "thumbnail_url": thumbnail_url,
        "url_expires_in": PRESIGN_GET_TTL_SECONDS if video_url else None,
    }
    if include_context:
        out["workout_date"] = str(row["workout_date"])[:10] if row.get("workout_date") else None
        out["workout_name"] = row.get("workout_name")
        out["set_order"] = row.get("set_order")
        out["set_type"] = row.get("set_type")
        out["weight_kg"] = row.get("weight_kg")
        out["reps"] = row.get("reps")
        out["set_duration_seconds"] = row.get("set_duration_seconds")
        out["rpe"] = row.get("rpe")
    return out


# ─── Schemas ───────────────────────────────────────────────────────────────

class VideoPrepareRequest(BaseModel):
    set_id: Optional[int] = None
    exercise_name: Optional[str] = Field(None, max_length=120)
    content_type: str = Field(..., max_length=80)
    size_bytes: int = Field(..., ge=1, le=MAX_VIDEO_BYTES)
    original_filename: Optional[str] = Field(None, max_length=240)
    thumb_size_bytes: Optional[int] = Field(None, ge=1, le=MAX_THUMB_BYTES)


class VideoCompleteRequest(BaseModel):
    duration_seconds: Optional[float] = Field(None, gt=0)
    width: Optional[int] = Field(None, ge=1, le=8192)
    height: Optional[int] = Field(None, ge=1, le=8192)
    has_thumbnail: bool = False


class VideoReassignRequest(BaseModel):
    set_id: Optional[int] = None


# ─── Routes ────────────────────────────────────────────────────────────────

@router.get("/videos/status")
def get_video_storage_status(user: User = Depends(require_auth)):
    """Report whether R2 workout video storage is configured and its upload limits."""
    return {
        "configured": r2_storage.is_configured(),
        "max_bytes": MAX_VIDEO_BYTES,
        "max_per_workout": MAX_VIDEOS_PER_WORKOUT,
        "allowed_types": sorted(ALLOWED_VIDEO_TYPES.keys()),
    }


@router.post("/log/{workout_id}/videos/prepare")
def prepare_workout_video(
    workout_id: int,
    req: VideoPrepareRequest,
    user: User = Depends(require_auth),
):
    """Validate ownership and quotas, create a pending row, and return R2 presigned PUT URLs."""
    from ..middleware.rate_limit import hit_user
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/workouts/videos/prepare")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many video upload requests. Please try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    if not r2_storage.is_configured():
        raise HTTPException(
            status_code=503,
            detail="Workout video storage (Cloudflare R2) is not configured yet.",
        )

    content_type = _normalize_content_type(req.content_type, req.original_filename)
    if not content_type:
        raise HTTPException(
            status_code=400,
            detail="Unsupported video format. Please upload an MP4, MOV, or WebM clip.",
        )
    ext = ALLOWED_VIDEO_TYPES[content_type]
    clean_name = _clean_filename(req.original_filename)

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=PENDING_TTL_MINUTES)
    stale_keys: list[str] = []
    with get_db_context() as conn:
        # Reap expired pending uploads for this user so abandoned uploads never
        # linger in DB or R2 or distort quotas.
        stale_rows = conn.execute(
            "DELETE FROM workout_videos "
            "WHERE user_id = %s AND status = 'pending' AND created_at < %s "
            "RETURNING r2_key, thumb_r2_key",
            (user.user_id, cutoff),
        ).fetchall()
        if stale_rows:
            conn.commit()
            for sr in stale_rows:
                if sr.get("r2_key"):
                    stale_keys.append(sr["r2_key"])
                if sr.get("thumb_r2_key"):
                    stale_keys.append(sr["thumb_r2_key"])

    if stale_keys:
        r2_storage.delete_objects_best_effort(stale_keys)

    with get_db_context() as conn:
        workout = conn.execute(
            "SELECT id FROM manual_workouts WHERE id = %s AND user_id = %s",
            (workout_id, user.user_id),
        ).fetchone()
        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        exercise_name: Optional[str] = None
        if req.set_id is not None:
            srow = conn.execute(
                "SELECT id, exercise_name FROM manual_sets "
                "WHERE id = %s AND workout_id = %s AND user_id = %s",
                (req.set_id, workout_id, user.user_id),
            ).fetchone()
            if not srow:
                raise HTTPException(status_code=404, detail="Set not found in this workout")
            exercise_name = str(srow["exercise_name"]).strip()[:120]
        else:
            exercise_name = (req.exercise_name or "").strip()[:120]
            if not exercise_name:
                raise HTTPException(
                    status_code=400,
                    detail="Either set_id or exercise_name is required.",
                )

        # Per-workout count cap (ready + unexpired pending)
        cnt_row = conn.execute(
            "SELECT COUNT(*) AS c FROM workout_videos "
            "WHERE user_id = %s AND workout_id = %s "
            "AND (status = 'ready' OR created_at >= %s)",
            (user.user_id, workout_id, cutoff),
        ).fetchone()
        if (cnt_row["c"] if cnt_row else 0) >= MAX_VIDEOS_PER_WORKOUT:
            raise HTTPException(
                status_code=400,
                detail=f"Maximum of {MAX_VIDEOS_PER_WORKOUT} videos per workout reached.",
            )

        # Per-user total byte quota (ready + unexpired pending)
        quota_row = conn.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) AS total FROM workout_videos "
            "WHERE user_id = %s AND (status = 'ready' OR created_at >= %s)",
            (user.user_id, cutoff),
        ).fetchone()
        used_bytes = int(quota_row["total"] or 0) if quota_row else 0
        if used_bytes + req.size_bytes > MAX_USER_VIDEO_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Workout video storage quota exceeded (5 GB limit).",
            )

        video_id = str(uuid.uuid4())
        want_thumb = req.thumb_size_bytes is not None
        r2_key, thumb_r2_key = _make_r2_keys(user.user_id, workout_id, video_id, ext, want_thumb)

        conn.execute(
            """
            INSERT INTO workout_videos
                (user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key,
                 content_type, size_bytes, original_filename, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')
            """,
            (
                user.user_id,
                video_id,
                workout_id,
                req.set_id,
                exercise_name,
                r2_key,
                thumb_r2_key,
                content_type,
                req.size_bytes,
                clean_name,
            ),
        )
        conn.commit()

    upload_url = r2_storage.presign_put(
        r2_key,
        content_type=content_type,
        content_length=req.size_bytes,
        expires_seconds=PRESIGN_PUT_TTL_SECONDS,
    )
    resp: dict = {
        "video_id": video_id,
        "upload_url": upload_url,
        "upload_headers": {
            "Content-Type": content_type,
        },
        "expires_in": PRESIGN_PUT_TTL_SECONDS,
    }
    if want_thumb and thumb_r2_key and req.thumb_size_bytes:
        resp["thumb_upload_url"] = r2_storage.presign_put(
            thumb_r2_key,
            content_type="image/jpeg",
            content_length=req.thumb_size_bytes,
            expires_seconds=PRESIGN_PUT_TTL_SECONDS,
        )
        resp["thumb_upload_headers"] = {"Content-Type": "image/jpeg"}
    return resp


@router.post("/log/{workout_id}/videos/{video_id}/complete")
def complete_workout_video(
    workout_id: int,
    video_id: str,
    req: VideoCompleteRequest,
    user: User = Depends(require_auth),
):
    """Verify the uploaded R2 object (existence, size, magic bytes) and mark ready."""
    from ..middleware.rate_limit import hit_user
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/workouts/videos/complete")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many video completion requests. Please try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    if not _valid_video_id(video_id):
        raise HTTPException(status_code=404, detail="Video not found")
    if not r2_storage.is_configured():
        raise HTTPException(
            status_code=503,
            detail="Workout video storage (Cloudflare R2) is not configured yet.",
        )

    with get_db_context() as conn:
        row = conn.execute(
            "SELECT user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, "
            "content_type, size_bytes, duration_seconds, width, height, original_filename, "
            "status, created_at "
            "FROM workout_videos WHERE user_id = %s AND workout_id = %s AND id = %s",
            (user.user_id, workout_id, video_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Video not found")
        row_d = dict(row)

    if row_d["status"] == "ready":
        return _hydrate_video(row_d)

    r2_key = row_d["r2_key"]
    thumb_key = row_d.get("thumb_r2_key")

    def _reject_and_cleanup(detail: str, status_code: int = 400) -> None:
        r2_storage.delete_objects_best_effort([k for k in (r2_key, thumb_key) if k])
        with get_db_context() as conn:
            conn.execute(
                "DELETE FROM workout_videos WHERE user_id = %s AND workout_id = %s AND id = %s AND status = 'pending'",
                (user.user_id, workout_id, video_id),
            )
            conn.commit()
        raise HTTPException(status_code=status_code, detail=detail)

    created_at = row_d.get("created_at")
    if isinstance(created_at, str):
        try:
            created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError:
            created_at = None
    if isinstance(created_at, datetime):
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        if created_at < datetime.now(timezone.utc) - timedelta(minutes=PENDING_TTL_MINUTES):
            _reject_and_cleanup("Upload session expired; please upload again.", status_code=400)

    try:
        meta = r2_storage.head_object(r2_key)
    except r2_storage.R2RequestError as e:
        logger.warning("workout_videos: R2 HEAD error for %s: %s", video_id, e)
        raise HTTPException(status_code=502, detail="Could not verify uploaded video with storage.")

    if not meta:
        _reject_and_cleanup("Uploaded video was not found in storage.")

    actual_size = int(meta["content_length"])
    if actual_size <= 0 or actual_size > MAX_VIDEO_BYTES:
        _reject_and_cleanup("Uploaded video size is outside the allowed limit (max 250 MB).")

    try:
        header = r2_storage.get_object_range(r2_key, 0, 15)
    except r2_storage.R2RequestError as e:
        logger.warning("workout_videos: R2 range GET error for %s: %s", video_id, e)
        raise HTTPException(status_code=502, detail="Could not verify uploaded video header.")

    if not r2_storage.validate_video_header(header, row_d["content_type"]):
        _reject_and_cleanup("File does not look like a valid MP4, MOV, or WebM video.")

    final_thumb_key: Optional[str] = None
    if req.has_thumbnail and thumb_key:
        try:
            tmeta = r2_storage.head_object(thumb_key)
            if tmeta and 0 < int(tmeta["content_length"]) <= MAX_THUMB_BYTES:
                theader = r2_storage.get_object_range(thumb_key, 0, 3)
                if r2_storage.validate_jpeg_header(theader):
                    final_thumb_key = thumb_key
        except r2_storage.R2RequestError:
            pass
        if final_thumb_key is None:
            r2_storage.delete_objects_best_effort([thumb_key])
    elif thumb_key:
        r2_storage.delete_objects_best_effort([thumb_key])

    dur = req.duration_seconds
    if dur is not None and (not math.isfinite(dur) or dur <= 0 or dur > 14400):
        dur = None

    quota_err: Optional[tuple[int, str]] = None
    with get_db_context() as conn:
        # Re-verify ready-video quotas at commit time so racing or delayed
        # completions can never exceed per-workout or per-user caps.
        ready_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM workout_videos "
            "WHERE user_id = %s AND workout_id = %s AND status = 'ready'",
            (user.user_id, workout_id),
        ).fetchone()
        if (ready_cnt["c"] if ready_cnt else 0) >= MAX_VIDEOS_PER_WORKOUT:
            quota_err = (400, f"Maximum of {MAX_VIDEOS_PER_WORKOUT} videos per workout reached.")
        else:
            ready_bytes_row = conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) AS total FROM workout_videos "
                "WHERE user_id = %s AND status = 'ready'",
                (user.user_id,),
            ).fetchone()
            ready_bytes = int(ready_bytes_row["total"] or 0) if ready_bytes_row else 0
            if ready_bytes + actual_size > MAX_USER_VIDEO_BYTES:
                quota_err = (413, "Workout video storage quota exceeded (5 GB limit).")

        if quota_err is None:
            updated = conn.execute(
                """
                UPDATE workout_videos
                SET status = 'ready',
                    size_bytes = %s,
                    thumb_r2_key = %s,
                    duration_seconds = %s,
                    width = %s,
                    height = %s
                WHERE user_id = %s AND workout_id = %s AND id = %s AND status = 'pending'
                RETURNING user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key,
                          content_type, size_bytes, duration_seconds, width, height,
                          original_filename, status, created_at
                """,
                (
                    actual_size,
                    final_thumb_key,
                    round(dur, 2) if dur is not None else None,
                    req.width,
                    req.height,
                    user.user_id,
                    workout_id,
                    video_id,
                ),
            ).fetchone()
            conn.commit()
            if not updated:
                raise HTTPException(status_code=404, detail="Video not found")
            return _hydrate_video(dict(updated))

    _reject_and_cleanup(quota_err[1], status_code=quota_err[0])


@router.get("/log/{workout_id}/videos")
def list_workout_videos(workout_id: int, user: User = Depends(require_auth)) -> dict:
    """List ready videos for a manual workout, with short-lived presigned playback URLs."""
    with get_db_context() as conn:
        workout = conn.execute(
            "SELECT id FROM manual_workouts WHERE id = %s AND user_id = %s",
            (workout_id, user.user_id),
        ).fetchone()
        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        rows = conn.execute(
            """
            SELECT user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key,
                   content_type, size_bytes, duration_seconds, width, height,
                   original_filename, status, created_at
            FROM workout_videos
            WHERE user_id = %s AND workout_id = %s AND status = 'ready'
            ORDER BY created_at ASC
            """,
            (user.user_id, workout_id),
        ).fetchall()
    return {
        "configured": r2_storage.is_configured(),
        "videos": [_hydrate_video(dict(r)) for r in rows],
    }


@router.get("/exercises/{exercise_name}/videos")
def list_exercise_videos(exercise_name: str, user: User = Depends(require_auth)) -> dict:
    """List ready videos across workouts for an exercise (resolving aliases)."""
    aliases = _get_aliases(exercise_name)
    lower_aliases = [a.lower() for a in aliases]
    placeholders = ", ".join(["%s"] * len(lower_aliases))

    with get_db_context() as conn:
        rows = conn.execute(
            f"""
            SELECT v.user_id, v.id, v.workout_id, v.set_id, v.exercise_name,
                   v.r2_key, v.thumb_r2_key, v.content_type, v.size_bytes,
                   v.duration_seconds, v.width, v.height, v.original_filename,
                   v.status, v.created_at,
                   w.start_time AS workout_date, w.name AS workout_name,
                   s.set_order, s.set_type, s.weight_kg, s.reps,
                   s.duration_seconds AS set_duration_seconds, s.rpe
            FROM workout_videos v
            JOIN manual_workouts w
              ON w.id = v.workout_id AND w.user_id = v.user_id
            LEFT JOIN manual_sets s
              ON s.id = v.set_id AND s.workout_id = v.workout_id AND s.user_id = v.user_id
            WHERE v.user_id = %s
              AND v.status = 'ready'
              AND LOWER(v.exercise_name) IN ({placeholders})
            ORDER BY w.start_time DESC NULLS LAST, v.created_at DESC
            LIMIT 50
            """,
            (user.user_id, *lower_aliases),
        ).fetchall()

    return {
        "configured": r2_storage.is_configured(),
        "videos": [_hydrate_video(dict(r), include_context=True) for r in rows],
    }


@router.patch("/log/{workout_id}/videos/{video_id}")
def reassign_workout_video(
    workout_id: int,
    video_id: str,
    req: VideoReassignRequest,
    user: User = Depends(require_auth),
):
    """Move a video to a different set in the same workout, or to exercise-level (set_id=null)."""
    if not _valid_video_id(video_id):
        raise HTTPException(status_code=404, detail="Video not found")

    with get_db_context() as conn:
        existing = conn.execute(
            "SELECT id, exercise_name FROM workout_videos "
            "WHERE user_id = %s AND workout_id = %s AND id = %s AND status = 'ready'",
            (user.user_id, workout_id, video_id),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Video not found")

        new_exercise_name = existing["exercise_name"]
        if req.set_id is not None:
            srow = conn.execute(
                "SELECT id, exercise_name FROM manual_sets "
                "WHERE id = %s AND workout_id = %s AND user_id = %s",
                (req.set_id, workout_id, user.user_id),
            ).fetchone()
            if not srow:
                raise HTTPException(status_code=404, detail="Set not found in this workout")
            new_exercise_name = str(srow["exercise_name"]).strip()[:120]

        updated = conn.execute(
            """
            UPDATE workout_videos
            SET set_id = %s, exercise_name = %s
            WHERE user_id = %s AND workout_id = %s AND id = %s AND status = 'ready'
            RETURNING user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key,
                      content_type, size_bytes, duration_seconds, width, height,
                      original_filename, status, created_at
            """,
            (req.set_id, new_exercise_name, user.user_id, workout_id, video_id),
        ).fetchone()
        conn.commit()
        if not updated:
            raise HTTPException(status_code=404, detail="Video not found")
        return _hydrate_video(dict(updated))


@router.delete("/log/{workout_id}/videos/{video_id}")
def delete_workout_video(
    workout_id: int,
    video_id: str,
    user: User = Depends(require_auth),
):
    """Delete a workout video record and its backing R2 objects."""
    if not _valid_video_id(video_id):
        raise HTTPException(status_code=404, detail="Video not found")

    with get_db_context() as conn:
        removed = conn.execute(
            "DELETE FROM workout_videos "
            "WHERE user_id = %s AND workout_id = %s AND id = %s "
            "RETURNING r2_key, thumb_r2_key",
            (user.user_id, workout_id, video_id),
        ).fetchone()
        conn.commit()
        if not removed:
            raise HTTPException(status_code=404, detail="Video not found")
        keys = [k for k in (removed["r2_key"], removed.get("thumb_r2_key")) if k]

    r2_storage.delete_objects_best_effort(keys)
    return {"status": "deleted"}
