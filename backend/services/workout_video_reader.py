"""Workout video reader & keyframe extractor for MCP form-review tools (HUD-505).

Downloads a user's verified workout clip from private Cloudflare R2 into a
private temporary directory, extracts evenly-spaced JPEG keyframes via a
resource-bounded local-file-only `ffmpeg` subprocess, re-encodes every frame
through `progress_photo_reader.prepare_for_model()` (stripping EXIF/ICC/comments
and bounding dimensions), and returns the frames alongside a short-lived (15 min)
presigned playback URL.
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

try:
    import resource as _resource
except ImportError:  # pragma: no cover - non-POSIX
    _resource = None

from . import r2_storage
from .progress_photo_reader import PhotoError, prepare_for_model

logger = logging.getLogger(__name__)

DEFAULT_FRAMES = 6
MAX_FRAMES = 12
MAX_FRAME_EDGE = 1024
MAX_DOWNLOAD_BYTES = 250 * 1024 * 1024   # 250 MB (matches upload cap)
MAX_THUMB_BYTES = 2 * 1024 * 1024        # 2 MB
PRESIGN_GET_TTL_SECONDS = 900            # 15 min
EXTRACT_DEADLINE_S = 20.0
PER_FRAME_TIMEOUT_S = 8.0
FFPROBE_TIMEOUT_S = 6.0

ALLOWED_VIDEO_TYPES = frozenset({"video/mp4", "video/quicktime", "video/webm"})

_EXT_BY_MIME = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}

_DEMUXER_BY_MIME = {
    "video/mp4": "mov",
    "video/quicktime": "mov",
    "video/webm": "matroska",
}

_SUBPROCESS_ENV = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
}

_RLIMIT_AS_BYTES = 1536 * 1024 * 1024  # 1.5 GiB virtual address space cap for ffmpeg/ffprobe


class VideoReadError(Exception):
    """A refusal or error safe to surface to the MCP caller."""


def compute_sample_timestamps(
    duration_seconds: float,
    count: int,
    start_seconds: Optional[float] = None,
    end_seconds: Optional[float] = None,
) -> list[float]:
    """Compute `count` evenly-spaced frame timestamps (seconds) within a clip or window."""
    if count <= 0:
        return []
    dur = float(duration_seconds)
    if not math.isfinite(dur) or dur <= 0:
        return [0.0]

    # Guard against seeking past the very end of the container where ffmpeg
    # can produce zero frames.
    safe_max = max(0.0, dur - min(0.1, dur * 0.02))

    if start_seconds is None and end_seconds is None:
        if count == 1:
            return [round(min(safe_max, dur * 0.5), 3)]
        lo = dur * 0.05
        hi = min(safe_max, dur * 0.95)
        if hi <= lo:
            lo, hi = 0.0, safe_max
    else:
        lo = 0.0 if start_seconds is None else max(0.0, min(safe_max, float(start_seconds)))
        hi = safe_max if end_seconds is None else max(0.0, min(safe_max, float(end_seconds)))
        if hi < lo:
            raise VideoReadError("end_seconds must be greater than or equal to start_seconds")
        if count == 1:
            return [round((lo + hi) / 2.0, 3)]

    if hi <= lo:
        return [round(lo, 3)]
    step = (hi - lo) / (count - 1)
    return [round(lo + i * step, 3) for i in range(count)]


def _subprocess_limits() -> None:
    """Bound CPU time, memory, core dumps, and output file size inside ffmpeg/ffprobe."""
    if _resource is None:
        return
    for limit_name, bounds in (
        ("RLIMIT_CPU", (15, 15)),
        ("RLIMIT_FSIZE", (32 * 1024 * 1024, 32 * 1024 * 1024)),
        ("RLIMIT_CORE", (0, 0)),
        ("RLIMIT_AS", (_RLIMIT_AS_BYTES, _RLIMIT_AS_BYTES)),
    ):
        limit = getattr(_resource, limit_name, None)
        if limit is None:
            continue
        try:
            _resource.setrlimit(limit, bounds)
        except Exception:  # noqa: BLE001
            pass


def _run_bounded(cmd: list[str], timeout_s: float, *, capture_stdout: bool = False) -> tuple[int, bytes]:
    """Run a command in its own process group with a scrubbed env; kill the group on timeout."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_SUBPROCESS_ENV,
        start_new_session=True,
        preexec_fn=_subprocess_limits,
    )
    try:
        out, _err = proc.communicate(timeout=max(0.5, timeout_s))
        return proc.returncode, out or b""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=2)
        except Exception:  # noqa: BLE001
            pass
        return -9, b""


def _probe_duration(video_path: Path, ffprobe_bin: str, *, demuxer: Optional[str] = None) -> Optional[float]:
    cmd = [
        ffprobe_bin,
        "-v", "error",
        "-protocol_whitelist", "file",
    ]
    if demuxer:
        cmd.extend(["-f", demuxer])
    cmd.extend([
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        "-i", str(video_path),
    ])
    rc, out = _run_bounded(cmd, FFPROBE_TIMEOUT_S, capture_stdout=True)
    if rc != 0:
        return None
    try:
        val = float(out.decode("ascii", errors="ignore").strip().splitlines()[0])
    except (IndexError, ValueError):
        return None
    if math.isfinite(val) and 0 < val <= 14400:
        return round(val, 2)
    return None


def extract_frames_from_file(
    video_path: Path,
    *,
    frames: int,
    content_type: Optional[str] = None,
    duration_seconds: Optional[float] = None,
    start_seconds: Optional[float] = None,
    end_seconds: Optional[float] = None,
) -> tuple[list[tuple[float, bytes]], Optional[float], Optional[str]]:
    """Extract up to `frames` sanitized JPEG frames from a local video file.

    Returns `(extracted_frames, resolved_duration_s, note)` where each frame is
    `(timestamp_s, jpeg_bytes)`. Never passes network URLs to ffmpeg.
    """
    if frames <= 0:
        return [], duration_seconds, None

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return [], duration_seconds, "ffmpeg is not installed on the server; frame extraction unavailable."

    demuxer = _DEMUXER_BY_MIME.get((content_type or "").split(";")[0].strip().lower())
    if not demuxer:
        raise VideoReadError("Unsupported stored video content type.")

    dur = duration_seconds if (duration_seconds is not None and math.isfinite(duration_seconds) and duration_seconds > 0) else None
    if dur is None:
        ffprobe_bin = shutil.which("ffprobe")
        if ffprobe_bin:
            dur = _probe_duration(video_path, ffprobe_bin, demuxer=demuxer)

    if dur is not None:
        timestamps = compute_sample_timestamps(dur, frames, start_seconds=start_seconds, end_seconds=end_seconds)
    else:
        ts0 = 0.0 if start_seconds is None else max(0.0, float(start_seconds))
        timestamps = [round(ts0, 3)]

    scale_filter = (
        f"scale='if(gt(iw,ih),min({MAX_FRAME_EDGE},iw),-2)'"
        f":'if(gt(iw,ih),-2,min({MAX_FRAME_EDGE},ih))'"
    )

    extracted: list[tuple[float, bytes]] = []
    deadline = time.monotonic() + EXTRACT_DEADLINE_S
    timed_out = False

    with tempfile.TemporaryDirectory(prefix="wv_out_") as out_dir:
        out_root = Path(out_dir)
        for idx, ts in enumerate(timestamps):
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                timed_out = True
                break
            out_path = out_root / f"frame_{idx:02d}.jpg"
            cmd = [
                ffmpeg_bin,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-protocol_whitelist", "file",
                "-ss", f"{ts:.3f}",
            ]
            if demuxer:
                cmd.extend(["-f", demuxer])
            cmd.extend([
                "-i", str(video_path),
                "-frames:v", "1",
                "-an", "-sn", "-dn",
                # Single-frame encode (`-frames:v 1`): keep `-threads 1` so Linux
                # mjpeg does not spawn frame-encoder threads and hit RLIMIT_AS.
                "-threads", "1",
                "-vf", scale_filter,
                "-q:v", "4",
                "-f", "image2",
                "-vcodec", "mjpeg",
                str(out_path),
            ])
            rc, _ = _run_bounded(cmd, min(PER_FRAME_TIMEOUT_S, remaining))
            if rc == -9:
                timed_out = True
                break
            if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
                continue
            try:
                clean_jpeg = prepare_for_model(out_path.read_bytes())
            except PhotoError:
                continue
            extracted.append((ts, clean_jpeg))

    note = None
    if timed_out:
        note = f"Frame extraction hit the time budget after {len(extracted)} of {len(timestamps)} frames."
    elif not extracted:
        note = "Could not decode video frames from this clip."
    return extracted, dur, note


def _validate_r2_key(key: object, expected_user_id: int) -> str:
    """Fail-closed check that stored R2 object keys stay inside the caller's workout prefix."""
    if isinstance(expected_user_id, bool) or not isinstance(expected_user_id, int) or expected_user_id <= 0:
        raise VideoReadError("Invalid caller identity for stored video key.")
    if not isinstance(key, str) or not key or key.startswith("/") or "\\" in key:
        raise VideoReadError("Invalid stored video key.")
    parts = key.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise VideoReadError("Invalid stored video key.")
    if not key.startswith(f"u/{expected_user_id}/workouts/"):
        raise VideoReadError("Stored video key is outside the caller's storage prefix.")
    return key


def read_workout_video_for_mcp(
    row: dict,
    *,
    expected_user_id: int,
    frames: int = DEFAULT_FRAMES,
    start_seconds: Optional[float] = None,
    end_seconds: Optional[float] = None,
) -> dict:
    """Build metadata + short-lived signed playback URL + optional sampled JPEG frames."""
    if isinstance(expected_user_id, bool) or not isinstance(expected_user_id, int) or expected_user_id <= 0:
        raise VideoReadError("Invalid caller identity.")
    row_uid = row.get("user_id")
    if isinstance(row_uid, bool) or row_uid != expected_user_id:
        raise VideoReadError("Stored video does not belong to caller.")

    ct = (row.get("content_type") or "").split(";")[0].strip().lower()
    if ct not in ALLOWED_VIDEO_TYPES:
        raise VideoReadError("Unsupported stored video content type.")

    r2_key = _validate_r2_key(row.get("r2_key"), expected_user_id)
    thumb_key = _validate_r2_key(row["thumb_r2_key"], expected_user_id) if row.get("thumb_r2_key") else None

    if isinstance(frames, bool):
        raise VideoReadError("frames must be an integer.")
    if start_seconds is not None:
        if isinstance(start_seconds, bool) or not math.isfinite(start_seconds) or start_seconds < 0:
            raise VideoReadError("start_seconds must be a non-negative number.")
    if end_seconds is not None:
        if isinstance(end_seconds, bool) or not math.isfinite(end_seconds) or end_seconds < 0:
            raise VideoReadError("end_seconds must be a non-negative number.")
    if start_seconds is not None and end_seconds is not None and end_seconds < start_seconds:
        raise VideoReadError("end_seconds must be greater than or equal to start_seconds.")

    frames = max(0, min(int(frames), MAX_FRAMES))
    duration_s = row.get("duration_seconds")
    video_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    extracted: list[tuple[Optional[float], bytes]] = []
    note: Optional[str] = None

    if not r2_storage.is_configured():
        note = "Cloudflare R2 storage is not configured on this server."
    else:
        video_url = r2_storage.presign_get(
            r2_key,
            expires_seconds=PRESIGN_GET_TTL_SECONDS,
            response_content_type=ct,
            response_content_disposition="inline",
        )
        if thumb_key:
            thumbnail_url = r2_storage.presign_get(
                thumb_key,
                expires_seconds=PRESIGN_GET_TTL_SECONDS,
                response_content_type="image/jpeg",
                response_content_disposition="inline",
            )

        if frames > 0:
            ext = _EXT_BY_MIME.get(ct, ".mp4")
            try:
                with tempfile.TemporaryDirectory(prefix="wv_dl_") as dl_dir:
                    local_path = Path(dl_dir) / f"clip{ext}"
                    written = r2_storage.download_object_to_file(
                        r2_key,
                        local_path,
                        max_bytes=MAX_DOWNLOAD_BYTES,
                    )
                    if written is None:
                        note = "Video file was not found in storage."
                    else:
                        f_list, resolved_dur, extract_note = extract_frames_from_file(
                            local_path,
                            frames=frames,
                            content_type=ct,
                            duration_seconds=duration_s,
                            start_seconds=start_seconds,
                            end_seconds=end_seconds,
                        )
                        if resolved_dur is not None:
                            duration_s = resolved_dur
                        extracted = [(ts, b) for ts, b in f_list]
                        note = extract_note
            except r2_storage.R2RequestError as e:
                logger.warning("workout_video_reader: R2 download failed for %s: %s", row.get("id"), e)
                note = "Could not download video from storage for frame extraction."

            # Graceful fallback to stored JPEG poster thumbnail if frame extraction yielded nothing.
            if not extracted and thumb_key:
                try:
                    tbytes = r2_storage.download_object_bytes(
                        thumb_key,
                        max_bytes=MAX_THUMB_BYTES,
                    )
                    if tbytes:
                        clean_thumb = prepare_for_model(tbytes)
                        extracted = [(None, clean_thumb)]
                        base = (note + " ") if note else ""
                        note = base + "Returned the stored poster thumbnail instead."
                except (r2_storage.R2RequestError, PhotoError):
                    pass

    meta = {
        "video_id": row["id"],
        "workout_id": row["workout_id"],
        "set_id": row.get("set_id"),
        "exercise_name": row["exercise_name"],
        "content_type": ct,
        "size_bytes": row.get("size_bytes"),
        "duration_seconds": duration_s,
        "width": row.get("width"),
        "height": row.get("height"),
        "original_filename": row.get("original_filename"),
        "created_at": str(row["created_at"]) if row.get("created_at") is not None else None,
        "workout_date": str(row["workout_date"])[:10] if row.get("workout_date") else None,
        "workout_name": row.get("workout_name"),
        "set_order": row.get("set_order"),
        "set_type": row.get("set_type"),
        "weight_kg": row.get("weight_kg"),
        "reps": row.get("reps"),
        "rpe": row.get("rpe"),
        "video_url": video_url,
        "thumbnail_url": thumbnail_url,
        "url_expires_in": PRESIGN_GET_TTL_SECONDS if video_url else None,
        "frame_count": len(extracted),
        "frame_timestamps_seconds": [ts for ts, _ in extracted],
    }
    if note:
        meta["note"] = note
    return {"meta": meta, "frames": extracted}
