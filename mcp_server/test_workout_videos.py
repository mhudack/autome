#!/usr/bin/env python3
"""MCP workout video surfacing and get_workout_video frame/URL tests (HUD-505).

All data is synthetic (generated lavfi testsrc MP4 + synthetic workout/set rows).

    .venv/bin/python mcp_server/test_workout_videos.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"
os.environ["R2_ACCOUNT_ID"] = "acct0123456789abcdef"
os.environ["R2_WORKOUT_VIDEOS_BUCKET"] = "autome-workout-videos-test"
os.environ["R2_ACCESS_KEY_ID"] = "test-access-key-32chars-00000000"
os.environ["R2_SECRET_ACCESS_KEY"] = "test-secret-key"

import dna_server as D  # noqa: E402
from backend.middleware import rate_limit as RL  # noqa: E402
from backend.routers import mcp as MCP_ROUTER  # noqa: E402
from backend.services import r2_storage  # noqa: E402
from backend.services import workout_video_reader as WVR  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:350]}"))
    if not cond:
        failures.append(name)


class _KeepOpen:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


SCHEMA = """
CREATE TABLE manual_workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT,
    start_time TEXT,
    end_time TEXT,
    duration_seconds INTEGER,
    notes TEXT,
    status TEXT,
    calories INTEGER,
    source TEXT DEFAULT 'manual',
    plan_json TEXT,
    plan_date TEXT
);
CREATE TABLE manual_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workout_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    exercise_name TEXT NOT NULL,
    set_order INTEGER,
    set_type TEXT DEFAULT 'working',
    weight_kg REAL,
    reps INTEGER,
    rpe REAL,
    distance_meters REAL,
    duration_seconds INTEGER,
    notes TEXT,
    is_warmup_exercise INTEGER DEFAULT 0,
    completed_at TEXT,
    target_weight_kg REAL,
    target_reps INTEGER,
    target_rpe REAL,
    target_duration_seconds INTEGER,
    target_distance_meters REAL
);
CREATE TABLE manual_exercise_notes (
    workout_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    exercise_name TEXT NOT NULL,
    notes TEXT
);
CREATE TABLE oura_workouts (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    day TEXT,
    activity TEXT,
    start_datetime TEXT,
    duration REAL,
    distance REAL,
    calories REAL,
    average_heart_rate REAL,
    max_heart_rate REAL,
    intensity TEXT,
    label TEXT
);
CREATE TABLE workout_videos (
    user_id INTEGER NOT NULL,
    id TEXT NOT NULL,
    workout_id INTEGER NOT NULL,
    set_id INTEGER,
    exercise_name TEXT NOT NULL,
    r2_key TEXT NOT NULL,
    thumb_r2_key TEXT,
    content_type TEXT NOT NULL,
    size_bytes INTEGER,
    duration_seconds REAL,
    width INTEGER,
    height INTEGER,
    original_filename TEXT,
    status TEXT NOT NULL DEFAULT 'ready',
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, id)
);
"""

A_ID, B_ID = 101, 202
VID_SET2 = "11111111-1111-4111-8111-111111111112"
VID_EX = "11111111-1111-4111-8111-111111111113"
VID_PENDING = "11111111-1111-4111-8111-111111111114"
VID_SQUAT = "11111111-1111-4111-8111-111111111115"
VID_UNATTACHED = "11111111-1111-4111-8111-111111111116"
VID_NO_DUR = "11111111-1111-4111-8111-111111111117"
VID_CORRUPT_THUMB = "11111111-1111-4111-8111-111111111118"
VID_PLANNED = "11111111-1111-4111-8111-111111111119"
VID_OTHER = "22222222-2222-4222-8222-222222222222"


def _make_db():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    # User A completed workout 10: Sumo Deadlift (2 sets) + Back Squat (1 set)
    conn.execute(
        "INSERT INTO manual_workouts (id, user_id, name, start_time, duration_seconds, status, source) "
        "VALUES (10, ?, 'Lower Body', '2026-11-30T09:00:00', 2700, 'completed', 'manual')",
        (A_ID,),
    )
    conn.execute(
        "INSERT INTO manual_sets (id, workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
        "VALUES (101, 10, ?, 'Sumo Deadlift', 1, 'working', 120.0, 3)",
        (A_ID,),
    )
    conn.execute(
        "INSERT INTO manual_sets (id, workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
        "VALUES (102, 10, ?, 'Sumo Deadlift', 2, 'working', 140.0, 1)",
        (A_ID,),
    )
    conn.execute(
        "INSERT INTO manual_sets (id, workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
        "VALUES (103, 10, ?, 'Back Squat', 3, 'working', 100.0, 5)",
        (A_ID,),
    )
    # Ready videos on workout 10:
    #   - VID_SET2 on Sumo Deadlift set 102 (valid MP4 + JPEG poster)
    #   - VID_EX on Sumo Deadlift exercise level (corrupt clip, no poster)
    #   - VID_SQUAT on Back Squat set 103 (tests exercise scoping in get_exercise_history)
    #   - VID_UNATTACHED on an exercise whose sets were removed (surfaces in workout.unattached_videos)
    #   - VID_PENDING on set 101 (must be excluded everywhere)
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 10, 102, 'Sumo Deadlift', 'u/101/workouts/10/set2.mp4', 'u/101/workouts/10/set2.jpg', "
        " 'video/mp4', 4096, 2.0, 320, 240, 'sumo_140.mp4', 'ready', '2026-11-30T09:08:00Z')",
        (A_ID, VID_SET2),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 10, NULL, 'Sumo Deadlift', 'u/101/workouts/10/ex.mp4', NULL, "
        " 'video/mp4', 2048, 5.0, 320, 240, 'warmup_form.mp4', 'ready', '2026-11-30T09:05:00Z')",
        (A_ID, VID_EX),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 10, 103, 'Back Squat', 'u/101/workouts/10/squat.mp4', NULL, "
        " 'video/mp4', 4096, NULL, 320, 240, 'squat_100.mp4', 'ready', '2026-11-30T09:12:00Z')",
        (A_ID, VID_SQUAT),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 10, NULL, 'Removed Exercise', 'u/101/workouts/10/removed.mp4', NULL, "
        " 'video/mp4', 1024, 3.0, 320, 240, 'removed.mp4', 'ready', '2026-11-30T09:15:00Z')",
        (A_ID, VID_UNATTACHED),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 10, 101, 'Sumo Deadlift', 'u/101/workouts/10/pend.mp4', NULL, "
        " 'video/mp4', 1024, 1.0, 320, 240, 'pending.mp4', 'pending', '2026-11-30T09:01:00Z')",
        (A_ID, VID_PENDING),
    )
    # Extra videos on workout 11 (planned — non-null UTC-shifted start_time matching
    # Postgres TIMESTAMPTZ NOT NULL, where local midnight for 2026-12-05 east of UTC
    # falls on 2026-12-04 in UTC) and workout 12 (probe + corrupt+thumb tests)
    conn.execute(
        "INSERT INTO manual_workouts (id, user_id, name, start_time, plan_date, status, source) "
        "VALUES (11, ?, 'Planned Pull', '2026-12-04T15:00:00+00:00', '2026-12-05', 'planned', 'manual')",
        (A_ID,),
    )
    conn.execute(
        "INSERT INTO manual_sets (id, workout_id, user_id, exercise_name, set_order, set_type, target_weight_kg, target_reps) "
        "VALUES (111, 11, ?, 'Pull-Up', 1, 'working', 0.0, 8)",
        (A_ID,),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 11, NULL, 'Pull-Up', 'u/101/workouts/11/plan_cue.mp4', NULL, "
        " 'video/mp4', 2048, 2.0, 320, 240, 'pullup_cue.mp4', 'ready', '2026-11-30T11:00:00Z')",
        (A_ID, VID_PLANNED),
    )
    conn.execute(
        "INSERT INTO manual_workouts (id, user_id, name, start_time, duration_seconds, status, source) "
        "VALUES (12, ?, 'Probe & Fallback Session', '2026-11-29T09:00:00', 1800, 'completed', 'manual')",
        (A_ID,),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 12, NULL, 'Bench Press', 'u/101/workouts/12/no_dur.mp4', NULL, "
        " 'video/mp4', 4096, NULL, 320, 240, 'no_dur.mp4', 'ready', '2026-11-29T09:05:00Z')",
        (A_ID, VID_NO_DUR),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 12, NULL, 'Bench Press', 'u/101/workouts/12/corrupt_with_thumb.mp4', "
        " 'u/101/workouts/12/corrupt_with_thumb.jpg', 'video/mp4', 1024, 2.0, 320, 240, "
        " 'corrupt.mp4', 'ready', '2026-11-29T09:06:00Z')",
        (A_ID, VID_CORRUPT_THUMB),
    )
    # User B workout + video (must never leak to user A)
    conn.execute(
        "INSERT INTO manual_workouts (id, user_id, name, start_time, duration_seconds, status, source) "
        "VALUES (20, ?, 'User B Session', '2026-11-30T10:00:00', 1800, 'completed', 'manual')",
        (B_ID,),
    )
    conn.execute(
        "INSERT INTO workout_videos "
        "(user_id, id, workout_id, set_id, exercise_name, r2_key, thumb_r2_key, content_type, "
        " size_bytes, duration_seconds, width, height, original_filename, status, created_at) "
        "VALUES (?, ?, 20, NULL, 'Sumo Deadlift', 'u/202/workouts/20/other.mp4', NULL, "
        " 'video/mp4', 1024, 3.0, 320, 240, 'other.mp4', 'ready', '2026-11-30T10:05:00Z')",
        (B_ID, VID_OTHER),
    )
    conn.commit()
    return conn


def _make_synthetic_mp4(dest: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    p = subprocess.run(
        [
            ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
            "-c:v", "mpeg4", "-pix_fmt", "yuv420p",
            str(dest),
        ],
        capture_output=True,
        timeout=15,
    )
    return p.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def _make_synthetic_jpeg() -> bytes:
    from PIL import Image
    img = Image.new("RGB", (160, 120), color=(40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_workout_tools_surface_videos() -> None:
    conn = _make_db()
    saved_get_db, saved_uid = D.get_db, D.current_user_id
    D.get_db = lambda: _KeepOpen(conn)
    D.current_user_id = lambda: A_ID
    try:
        detail = json.loads(D.get_workout_detail("manual", "10"))
        check("workout.video_count counts all ready videos for caller (excludes pending)",
              detail["workout"]["video_count"] == 4, detail["workout"])
        check("unattached exercise video surfaces on workout.unattached_videos",
              len(detail["workout"].get("unattached_videos") or []) == 1
              and detail["workout"]["unattached_videos"][0]["video_id"] == VID_UNATTACHED,
              detail["workout"].get("unattached_videos"))

        ex_sumo = next(e for e in detail["exercises"] if e["name"] == "Sumo Deadlift")
        check("exercise.videos holds exercise-level clip (set_id IS NULL)",
              len(ex_sumo["videos"]) == 1 and ex_sumo["videos"][0]["video_id"] == VID_EX, ex_sumo["videos"])
        s1, s2 = ex_sumo["sets"][0], ex_sumo["sets"][1]
        check("set without ready video has empty videos list (pending excluded)",
              s1["set_id"] == 101 and s1["videos"] == [], s1)
        check("set 2 carries attached video metadata without raw r2_key",
              s2["set_id"] == 102 and len(s2["videos"]) == 1
              and s2["videos"][0]["video_id"] == VID_SET2
              and s2["videos"][0]["duration_seconds"] == 2.0
              and s2["videos"][0]["has_thumbnail"] is True
              and "r2_key" not in s2["videos"][0]
              and "thumb_r2_key" not in s2["videos"][0],
              s2["videos"])

        # get_workouts list mode surfaces video_count on BOTH completed and planned manual rows
        listing = json.loads(D.get_workouts(days=30, source="manual"))
        w10 = next((w for w in listing["workouts"] if w["id"] == "10"), None)
        w11 = next((w for w in listing["workouts"] if w["id"] == "11"), None)
        check("get_workouts includes video_count on completed manual workouts",
              w10 is not None and w10.get("video_count") == 4, w10)
        check("get_workouts includes video_count on planned manual workouts",
              w11 is not None and w11.get("status") == "planned" and w11.get("video_count") == 1, w11)

        # Planned workout detail + get_workout_video workout_date fallback to plan_date
        planned_detail = json.loads(D.get_workout_detail("manual", "11"))
        check("planned workout detail surfaces video_count and exercise videos",
              planned_detail["workout"]["video_count"] == 1
              and len(planned_detail["exercises"][0]["videos"]) == 1
              and planned_detail["exercises"][0]["videos"][0]["video_id"] == VID_PLANNED,
              planned_detail)
        planned_meta = json.loads(D.get_workout_video(VID_PLANNED, frames=0))
        check("planned workout video uses plan_date for workout_date",
              planned_meta["workout_date"] == "2026-12-05" and planned_meta["workout_id"] == 11,
              planned_meta)

        # get_exercise_history scopes video_count strictly to the queried exercise
        hist_sumo = json.loads(D.get_exercise_history("Sumo Deadlift"))
        h_sumo = next((h for h in hist_sumo["history"] if h["workout_id"] == 10), None)
        check("get_exercise_history counts only Sumo Deadlift videos (excludes Back Squat/unattached)",
              h_sumo is not None and h_sumo.get("video_count") == 2, h_sumo)
        hist_squat = json.loads(D.get_exercise_history("Back Squat"))
        h_squat = next((h for h in hist_squat["history"] if h["workout_id"] == 10), None)
        check("get_exercise_history counts only Back Squat videos in same workout",
              h_squat is not None and h_squat.get("video_count") == 1, h_squat)
    finally:
        D.get_db, D.current_user_id = saved_get_db, saved_uid
        conn.close()


def test_get_workout_video_frames_url_and_isolation() -> None:
    conn = _make_db()
    saved_get_db, saved_uid = D.get_db, D.current_user_id
    saved_dl_file = r2_storage.download_object_to_file
    saved_dl_bytes = r2_storage.download_object_bytes
    D.get_db = lambda: _KeepOpen(conn)
    D.current_user_id = lambda: A_ID

    with tempfile.TemporaryDirectory() as td:
        mp4_path = Path(td) / "synthetic.mp4"
        has_mp4 = _make_synthetic_mp4(mp4_path)
        check("ffmpeg synthesized test MP4 fixture", has_mp4)
        mp4_bytes = mp4_path.read_bytes() if has_mp4 else b""
        jpeg_bytes = _make_synthetic_jpeg()
        downloads: list[str] = []

        def fake_dl_file(key: str, dest_path, *, max_bytes: int = 250 * 1024 * 1024, max_seconds: float = 30.0, cfg=None):
            downloads.append(key)
            if key in ("u/101/workouts/10/set2.mp4", "u/101/workouts/12/no_dur.mp4") and mp4_bytes:
                Path(dest_path).write_bytes(mp4_bytes)
                return len(mp4_bytes)
            if key in ("u/101/workouts/10/ex.mp4", "u/101/workouts/12/corrupt_with_thumb.mp4"):
                Path(dest_path).write_bytes(b"corrupt-non-video-bytes")
                return 23
            return None

        def fake_dl_bytes(key: str, *, max_bytes: int = 2 * 1024 * 1024, max_seconds: float = 30.0, cfg=None):
            if key in ("u/101/workouts/10/set2.jpg", "u/101/workouts/12/corrupt_with_thumb.jpg"):
                return jpeg_bytes
            return None

        r2_storage.download_object_to_file = fake_dl_file
        r2_storage.download_object_bytes = fake_dl_bytes

        try:
            # 1. frames=0 returns metadata + signed URL without downloading video
            downloads.clear()
            raw0 = D.get_workout_video(VID_SET2, frames=0)
            check("frames=0 returns JSON string with signed URL and no download",
                  isinstance(raw0, str) and not downloads, (type(raw0), downloads))
            meta0 = json.loads(raw0)
            check("frames=0 metadata includes signed playback URL, set context, no r2_key",
                  meta0["video_id"] == VID_SET2
                  and meta0["weight_kg"] == 140.0 and meta0["reps"] == 1
                  and "X-Amz-Signature=" in (meta0["video_url"] or "")
                  and meta0["url_expires_in"] == 900
                  and meta0["frame_count"] == 0
                  and "r2_key" not in meta0,
                  meta0)

            # 2. Real ffmpeg keyframe extraction + zoom window (never silently skipped)
            from PIL import Image
            content = D.get_workout_video(VID_SET2, frames=4)
            check("frames=4 returns TextContent + 4 labeled ImageContent blocks",
                  isinstance(content, list) and len(content) == 1 + 4 * 2,
                  len(content) if isinstance(content, list) else type(content))
            if isinstance(content, list) and len(content) >= 3:
                meta4 = json.loads(content[0].text)
                check("meta records 4 timestamps within clip duration",
                      meta4["frame_count"] == 4
                      and len(meta4["frame_timestamps_seconds"]) == 4
                      and all(0 <= t <= 2.0 for t in meta4["frame_timestamps_seconds"]),
                      meta4)
                img0 = Image.open(io.BytesIO(base64.b64decode(content[2].data)))
                check("extracted frame is valid sanitized RGB JPEG",
                      img0.format == "JPEG" and img0.size == (320, 240) and not img0.getexif(),
                      (img0.format, img0.size))

            # Zoom window [0.5, 1.5]
            zoom = D.get_workout_video(VID_SET2, frames=3, start_seconds=0.5, end_seconds=1.5)
            check("start_seconds/end_seconds zoom constrains timestamps to [0.5, 1.5]",
                  isinstance(zoom, list)
                  and json.loads(zoom[0].text)["frame_timestamps_seconds"] == [0.5, 1.0, 1.5],
                  zoom[0].text if isinstance(zoom, list) else zoom)

            # 3. Missing duration_seconds in DB is probed via ffprobe
            probed = D.get_workout_video(VID_NO_DUR, frames=3)
            check("NULL DB duration_seconds probed via ffprobe and extracts 3 frames",
                  isinstance(probed, list) and len(probed) == 1 + 3 * 2,
                  len(probed) if isinstance(probed, list) else probed)
            if isinstance(probed, list):
                probed_meta = json.loads(probed[0].text)
                check("probed duration_seconds surfaces in meta (~2.0s)",
                      probed_meta["duration_seconds"] is not None
                      and 1.8 <= probed_meta["duration_seconds"] <= 2.2,
                      probed_meta)

            # 4. Corrupt clip without thumbnail returns metadata + decode failure note
            corrupt_no_thumb = D.get_workout_video(VID_EX, frames=3)
            check("corrupt clip without thumbnail returns JSON string with note",
                  isinstance(corrupt_no_thumb, str), type(corrupt_no_thumb))
            if isinstance(corrupt_no_thumb, str):
                cm = json.loads(corrupt_no_thumb)
                check("corrupt clip metadata reports frame_count=0, signed URL, and decode note",
                      cm["frame_count"] == 0
                      and "X-Amz-Signature=" in (cm["video_url"] or "")
                      and "could not decode" in (cm.get("note") or "").lower(),
                      cm)

            # 5. Corrupt clip WITH thumbnail falls back to stored JPEG poster thumbnail
            corrupt_thumb = D.get_workout_video(VID_CORRUPT_THUMB, frames=3)
            check("corrupt clip with thumbnail falls back to poster thumbnail",
                  isinstance(corrupt_thumb, list) and len(corrupt_thumb) == 3
                  and corrupt_thumb[1].text == "Poster thumbnail",
                  len(corrupt_thumb) if isinstance(corrupt_thumb, list) else corrupt_thumb)

            # 6. Fallback to stored JPEG poster thumbnail when ffmpeg unavailable
            saved_which = shutil.which
            WVR.shutil.which = lambda _name: None
            try:
                fb = D.get_workout_video(VID_SET2, frames=4)
                check("missing ffmpeg falls back to stored JPEG poster thumbnail",
                      isinstance(fb, list) and len(fb) == 3 and fb[1].text == "Poster thumbnail",
                      len(fb) if isinstance(fb, list) else fb)
                fb_meta = json.loads(fb[0].text)
                check("fallback metadata explains poster fallback and still gives signed video_url",
                      fb_meta["frame_count"] == 1 and "poster thumbnail" in (fb_meta.get("note") or "").lower()
                      and "X-Amz-Signature=" in (fb_meta["video_url"] or ""),
                      fb_meta)
            finally:
                WVR.shutil.which = saved_which

            # 7. Missing R2 configuration returns metadata without URLs or downloads
            saved_bucket = os.environ.pop("R2_WORKOUT_VIDEOS_BUCKET", None)
            try:
                no_r2 = json.loads(D.get_workout_video(VID_SET2, frames=2))
                check("unconfigured R2 returns video_url=None, frame_count=0, informative note",
                      no_r2["video_url"] is None and no_r2["thumbnail_url"] is None
                      and no_r2["url_expires_in"] is None and no_r2["frame_count"] == 0
                      and "not configured" in (no_r2.get("note") or "").lower(),
                      no_r2)
            finally:
                if saved_bucket is not None:
                    os.environ["R2_WORKOUT_VIDEOS_BUCKET"] = saved_bucket

            # 8. Security & input validation
            check("other user's video_id refused",
                  isinstance(D.get_workout_video(VID_OTHER, frames=0), str)
                  and D.get_workout_video(VID_OTHER, frames=0).startswith("Error:"))
            check("pending video refused",
                  isinstance(D.get_workout_video(VID_PENDING, frames=0), str)
                  and D.get_workout_video(VID_PENDING, frames=0).startswith("Error:"))
            bad_vid_res = D.get_workout_video("not-a-uuid-<script>", frames=0)
            check("invalid UUID refused without echoing input",
                  isinstance(bad_vid_res, str) and bad_vid_res.startswith("Error:")
                  and "<script>" not in bad_vid_res, bad_vid_res)
            check("frames > 12 refused",
                  isinstance(D.get_workout_video(VID_SET2, frames=20), str)
                  and D.get_workout_video(VID_SET2, frames=20).startswith("Error:"))
            check("boolean frames refused",
                  isinstance(D.get_workout_video(VID_SET2, frames=True), str)
                  and D.get_workout_video(VID_SET2, frames=True).startswith("Error:"))
            check("end_seconds < start_seconds refused",
                  isinstance(D.get_workout_video(VID_SET2, frames=2, start_seconds=5.0, end_seconds=2.0), str)
                  and D.get_workout_video(VID_SET2, frames=2, start_seconds=5.0, end_seconds=2.0).startswith("Error:"))
            check("boolean start_seconds refused",
                  isinstance(D.get_workout_video(VID_SET2, frames=0, start_seconds=True), str)
                  and D.get_workout_video(VID_SET2, frames=0, start_seconds=True).startswith("Error:"))

            # 9. Fail-closed R2 key prefix, owner mismatch, and traversal defense-in-depth
            base_row = {
                "user_id": A_ID,
                "id": VID_SET2,
                "workout_id": 10,
                "exercise_name": "Sumo Deadlift",
                "r2_key": "u/101/workouts/10/set2.mp4",
                "content_type": "video/mp4",
            }
            for label, row_override, expected_uid in (
                ("cross-user prefix", {"r2_key": "u/202/workouts/20/other.mp4"}, A_ID),
                ("non-workouts prefix", {"r2_key": "u/101/uploads/secret.mp4"}, A_ID),
                ("path traversal", {"r2_key": "u/101/workouts/../20/other.mp4"}, A_ID),
                ("None expected_user_id", {}, None),
                ("bool expected_user_id", {}, True),
                ("mismatched row user_id", {"user_id": B_ID}, A_ID),
            ):
                try:
                    WVR.read_workout_video_for_mcp(
                        {**base_row, **row_override},
                        expected_user_id=expected_uid,  # type: ignore[arg-type]
                        frames=0,
                    )
                    check(f"fail-closed rejects {label}", False)
                except WVR.VideoReadError:
                    check(f"fail-closed rejects {label}", True)

            # 10. Scrubbed subprocess environment omits server secrets and demuxer fails closed
            check("subprocess env omits DATABASE_URL and R2 secrets",
                  "DATABASE_URL" not in WVR._SUBPROCESS_ENV
                  and "R2_SECRET_ACCESS_KEY" not in WVR._SUBPROCESS_ENV
                  and set(WVR._SUBPROCESS_ENV) <= {"PATH", "LANG"},
                  WVR._SUBPROCESS_ENV)
            demuxer_failed_closed = False
            try:
                WVR.extract_frames_from_file(mp4_path, frames=1, content_type=None)
            except WVR.VideoReadError:
                demuxer_failed_closed = True
            check("extract_frames_from_file fails closed when content_type is missing",
                  demuxer_failed_closed)
        finally:
            r2_storage.download_object_to_file = saved_dl_file
            r2_storage.download_object_bytes = saved_dl_bytes
            D.get_db, D.current_user_id = saved_get_db, saved_uid
            conn.close()


def test_http_mcp_transport_validation_off_tool_worker_and_rate_limit() -> None:
    """Exercise backend.routers.mcp.handle_request for get_workout_video."""
    conn = _make_db()
    saved_get_db = D.get_db
    saved_dl_file = r2_storage.download_object_to_file
    saved_render = D.render_workout_video
    D.get_db = lambda: _KeepOpen(conn)

    with tempfile.TemporaryDirectory() as td:
        mp4_path = Path(td) / "mcp_http.mp4"
        check("ffmpeg synthesized MP4 for HTTP MCP test", _make_synthetic_mp4(mp4_path))
        mp4_bytes = mp4_path.read_bytes()

        def fake_dl_file(key: str, dest_path, **_kw):
            if key == "u/101/workouts/10/set2.mp4":
                Path(dest_path).write_bytes(mp4_bytes)
                return len(mp4_bytes)
            return None

        r2_storage.download_object_to_file = fake_dl_file
        render_threads: list[str] = []

        def tracked_render(lookup):
            render_threads.append(threading.current_thread().name)
            return saved_render(lookup)

        D.render_workout_video = tracked_render

        async def _call(args: dict, uid: int = A_ID):
            return await MCP_ROUTER.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "get_workout_video", "arguments": args},
                },
                caller_email="tester@example.com",
                caller_user_id=uid,
                ctx={},
            )

        from backend.services import activation as ACT
        saved_record = ACT.record_call
        activation_calls: list[tuple[int, str]] = []
        ACT.record_call = lambda uid, tool, args, result, **kw: (
            activation_calls.append((uid, tool)) or None
        )

        try:
            # Boolean frames / start_seconds rejected by Pydantic StrictInt/StrictFloat
            r_bool_f = asyncio.run(_call({"video_id": VID_SET2, "frames": True}))
            check("HTTP MCP rejects boolean frames with isError=True",
                  r_bool_f["result"].get("isError") is True, r_bool_f)

            r_bool_s = asyncio.run(_call({"video_id": VID_SET2, "frames": 0, "start_seconds": True}))
            check("HTTP MCP rejects boolean start_seconds with isError=True",
                  r_bool_s["result"].get("isError") is True, r_bool_s)

            # frames=0 HTTP MCP carries data_version stamp and records activation
            r_meta = asyncio.run(_call({"video_id": VID_SET2, "frames": 0}))
            meta_http = json.loads(r_meta["result"]["content"][0]["text"])
            check("HTTP MCP frames=0 carries data_version stamp",
                  not r_meta["result"].get("isError")
                  and {"data_version", "annotated_at", "annotation_run_id"} <= set(meta_http),
                  meta_http)

            # Valid call serializes TextContent + ImageContent, stamps data_version,
            # runs render off _TOOL_WORKER, and records activation
            r_ok = asyncio.run(_call({"video_id": VID_SET2, "frames": 2}))
            content = r_ok["result"]["content"]
            img_meta_http = json.loads(content[0]["text"])
            check("HTTP MCP returns JSON text + 2 labeled inline JPEG ImageContent items",
                  not r_ok["result"].get("isError")
                  and len(content) == 1 + 2 * 2
                  and content[2]["type"] == "image"
                  and content[2]["mimeType"] == "image/jpeg"
                  and {"data_version", "annotated_at", "annotation_run_id"} <= set(img_meta_http),
                  len(content))
            check("HTTP MCP runs R2+ffmpeg on dedicated mcp-video pool (never blocks mcp-tool)",
                  bool(render_threads) and render_threads[0].startswith("mcp-video"),
                  render_threads)
            check("HTTP MCP records workouts activation on both JSON and image-list calls",
                  activation_calls == [(A_ID, "get_workout_video"), (A_ID, "get_workout_video")],
                  activation_calls)

            # Per-user rate limit rejects calls once exhausted
            saved_limit = RL.USER_LIMITS[("MCP", "get_workout_video")]
            RL.USER_LIMITS[("MCP", "get_workout_video")] = RL.Limit(1, 3600)
            rl_uid = 999_505
            try:
                _ = asyncio.run(_call({"video_id": VID_SET2, "frames": 0}, uid=rl_uid))
                r_limited = asyncio.run(_call({"video_id": VID_SET2, "frames": 0}, uid=rl_uid))
                check("HTTP MCP enforces per-user rate limit on get_workout_video",
                      r_limited["result"].get("isError") is True
                      and "rate limit" in r_limited["result"]["content"][0]["text"].lower(),
                      r_limited)
            finally:
                RL.USER_LIMITS[("MCP", "get_workout_video")] = saved_limit
        finally:
            ACT.record_call = saved_record
            D.render_workout_video = saved_render
            r2_storage.download_object_to_file = saved_dl_file
            D.get_db = saved_get_db
            conn.close()


def test_r2_downloads_disable_redirects_and_query_error_handling() -> None:
    import requests as _req

    seen_kwargs: list[dict] = []

    class _FakeResp:
        status_code = 404
        headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    saved_get = _req.get
    _req.get = lambda _url, **kw: (seen_kwargs.append(kw) or _FakeResp())
    try:
        r2_storage.download_object_bytes("u/101/workouts/10/a.jpg")
        with tempfile.TemporaryDirectory() as td:
            r2_storage.download_object_to_file("u/101/workouts/10/a.mp4", Path(td) / "a.mp4")
        check("download_object_bytes and download_object_to_file disable redirects",
              len(seen_kwargs) == 2 and all(kw.get("allow_redirects") is False for kw in seen_kwargs),
              seen_kwargs)
    finally:
        _req.get = saved_get

    # Missing workout_videos table returns empty; missing other tables or tenancy errors propagate.
    minimal = sqlite3.connect(":memory:")
    minimal.row_factory = sqlite3.Row
    try:
        check("_query_workout_videos returns [] when workout_videos table missing",
              D._query_workout_videos(minimal, "SELECT * FROM workout_videos", ()) == [])
        other_missing_raised = False
        try:
            D._query_workout_videos(minimal, "SELECT * FROM manual_workouts", ())
        except sqlite3.OperationalError:
            other_missing_raised = True
        check("_query_workout_videos does not mask missing manual_workouts table", other_missing_raised)
    finally:
        minimal.close()

    class _BoomConn:
        in_transaction = False

        def execute(self, *_a, **_kw):
            raise RuntimeError("tenancy violation")

    raised = False
    try:
        D._query_workout_videos(_BoomConn(), "SELECT * FROM workout_videos", ())
    except RuntimeError as e:
        raised = "tenancy violation" in str(e)
    check("_query_workout_videos re-raises non-missing-table errors", raised)


def test_timestamp_computation_edges() -> None:
    check("single frame defaults to midpoint",
          WVR.compute_sample_timestamps(10.0, 1) == [5.0])
    check("full clip avoids 0.0 and exact end",
          WVR.compute_sample_timestamps(10.0, 3) == [0.5, 5.0, 9.5])
    check("clamps end_seconds to clip duration safely",
          WVR.compute_sample_timestamps(10.0, 2, start_seconds=2.0, end_seconds=99.0) == [2.0, 9.9])


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
