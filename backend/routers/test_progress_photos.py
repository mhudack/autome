#!/usr/bin/env python3
"""Tests for independent progress-photo analysis, continuity, and re-analysis (HUD-576).

Run: python3 backend/routers/test_progress_photos.py
"""

import asyncio
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.middleware import rate_limit  # noqa: E402
from backend.routers import progress_photos as PP  # noqa: E402
from backend.services.claude_channel import ClaudeChannelUnavailable  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" -> {detail}"))
    if not cond:
        failures.append(name)


def _jpeg_bytes(color=(120, 140, 160), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE user_profile (user_id INTEGER PRIMARY KEY, height_cm REAL)")
    conn.execute(
        """
        CREATE TABLE withings_measurements (
            user_id INTEGER,
            date TEXT,
            fat_ratio REAL,
            weight REAL,
            is_outlier INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE progress_photos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            photo_date TEXT NOT NULL,
            file_path TEXT NOT NULL,
            estimated_bf_pct REAL,
            claude_analysis TEXT,
            bf_low REAL,
            bf_high REAL,
            markers TEXT DEFAULT '[]',
            created_at TEXT DEFAULT '2026-12-01T08:00:00'
        )
        """
    )
    return conn


def test_estimation_context_excludes_bia_and_scale_weight():
    conn = _make_db()
    conn.execute("INSERT INTO user_profile (user_id, height_cm) VALUES (7, 182.0)")
    conn.execute(
        "INSERT INTO withings_measurements (user_id, date, fat_ratio, weight) VALUES (7, '2026-12-10', 22.4, 88.5)"
    )
    conn.execute(
        """
        INSERT INTO progress_photos (id, user_id, photo_date, file_path, estimated_bf_pct, bf_low, bf_high, markers)
        VALUES
            (1, 7, '2026-11-15', '/tmp/a.jpg', 16.0, 15.0, 17.0, '["upper-ab definition"]'),
            (2, 7, '2026-12-01', '/tmp/b.jpg', 15.0, 14.0, 16.0, '["forearm vascularity"]'),
            (3, 7, '2026-12-18', '/tmp/c.jpg', 14.5, 13.5, 15.5, '["oblique line"]')
        """
    )
    ctx = PP._estimation_context(conn, 7, before_date="2026-12-10", exclude_photo_id=3)
    check("context is non-empty", ctx is not None, ctx)
    check("context includes immutable height", "182 cm" in (ctx or ""), ctx)
    check("context NEVER includes BIA body fat %", "22.4" not in (ctx or "") and "bioimpedance" not in (ctx or "").lower(), ctx)
    check("context NEVER includes scale weight", "88.5" not in (ctx or "") and "weight" not in (ctx or "").lower(), ctx)
    check("context includes prior photos with elapsed days", "2026-12-01 (9d earlier): 14.0-16.0%" in (ctx or ""), ctx)
    check("context includes prior photo markers", "forearm vascularity" in (ctx or ""), ctx)
    check("context excludes later/self photo", "2026-12-18" not in (ctx or ""), ctx)

    # Also verify source code contains zero reference to withings_measurements in progress_photos.py
    src = Path(PP.__file__).read_text()
    check("progress_photos.py has no withings_measurements query", "withings_measurements" not in src)


def test_prompt_continuity_and_multi_image_call():
    captured = {}

    async def fake_extract(prompt, images, **kw):
        captured["prompt"] = prompt
        captured["images"] = images
        captured["kw"] = kw
        return '{"low": 14.5, "high": 16.5, "markers": ["upper-ab definition", "mild bloating"], "analysis": "Upper body leanness matches prior shot; fuller abdomen appears transient."}'

    saved = PP.extract_with_images
    PP.extract_with_images = fake_extract
    try:
        prior = {
            "id": 10,
            "photo_date": "2026-12-12",
            "days_gap": 4,
            "bf_low": 14.0,
            "bf_high": 16.0,
            "markers": ["upper-ab definition"],
            "bytes": _jpeg_bytes((100, 100, 100)),
            "media_type": "image/jpeg",
        }
        est = asyncio.run(
            PP._estimate_body_fat(
                _jpeg_bytes((140, 140, 140)),
                "image/jpeg",
                context="height: 182 cm; photo on 2026-12-12 (4d earlier): 14.0-16.0%",
                user_id=7,
                photo_date="2026-12-16",
                prior_photo=prior,
            )
        )
        check("sends 2 images [prior, new] when prior photo exists", len(captured["images"]) == 2, len(captured["images"]))
        p = captured["prompt"]
        check("prompt instructs independent visual assessment", "INDEPENDENT visual assessment" in p)
        check("prompt explicitly addresses bloating/water retention", "bloating" in p.lower() and "water retention" in p.lower())
        check("prompt labels Image 1 (prior) and Image 2 (new)", "Image 1 is the prior progress photo from 2026-12-12 (4 days earlier)" in p and "Image 2 is the NEW photo from 2026-12-16" in p, p)
        check("parsed range and midpoint cleanly", est["low"] == 14.5 and est["high"] == 16.5 and est["midpoint"] == 15.5, est)

        # Without prior photo: sends 1 image cleanly
        captured.clear()
        asyncio.run(PP._estimate_body_fat(_jpeg_bytes(), "image/jpeg", context=None, user_id=7, photo_date="2026-12-16"))
        check("sends 1 image when no prior photo exists", len(captured["images"]) == 1)
    finally:
        PP.extract_with_images = saved


def test_reanalyze_route_owner_scoping_and_preservation():
    conn = _make_db()
    with tempfile.TemporaryDirectory() as tmp:
        p1 = Path(tmp) / "p1.jpg"
        p2 = Path(tmp) / "p2.jpg"
        p1.write_bytes(_jpeg_bytes((90, 90, 90)))
        p2.write_bytes(_jpeg_bytes((160, 160, 160)))
        conn.execute(
            """
            INSERT INTO progress_photos (id, user_id, photo_date, file_path, estimated_bf_pct, claude_analysis, bf_low, bf_high, markers)
            VALUES
                (1, 7, '2026-12-01', ?, 16.0, 'old1', 15.0, 17.0, '["old"]'),
                (2, 7, '2026-12-10', ?, 18.0, 'old2', 17.0, 19.0, '["bia-biased"]'),
                (3, 9, '2026-12-10', ?, 20.0, 'other', 19.0, 21.0, '[]')
            """,
            (str(p1), str(p2), str(p2)),
        )
        conn.commit()

        @contextlib.contextmanager
        def db():
            yield conn

        calls = []
        mode = {"fail": False}

        async def fake_extract(prompt, images, **kw):
            calls.append((prompt, len(images)))
            if mode["fail"]:
                raise ClaudeChannelUnavailable("down")
            return '{"low": 14.0, "high": 16.0, "markers": ["shoulder separation"], "analysis": "Consistent with Dec 1."}'

        app = FastAPI()
        app.include_router(PP.router)
        app.dependency_overrides[require_auth] = lambda: User(email="u7@example.com", name="U7", picture="", user_id=7)
        client = TestClient(app)

        saved = (PP.get_db_context, PP.extract_with_images, os.environ.get("UPLOAD_DIR"))
        PP.get_db_context = db
        PP.extract_with_images = fake_extract
        os.environ["UPLOAD_DIR"] = tmp
        rate_limit._counter._hits.clear()
        try:
            # Other user's photo -> 404
            r_other = client.post("/api/progress-photos/3/reanalyze")
            check("other user's photo returns 404", r_other.status_code == 404, r_other.status_code)

            # Transient Claude outage -> 503 and preserves existing DB estimate
            mode["fail"] = True
            r_fail = client.post("/api/progress-photos/2/reanalyze")
            check("channel unavailable returns 503", r_fail.status_code == 503, r_fail.status_code)
            row = conn.execute("SELECT estimated_bf_pct, claude_analysis FROM progress_photos WHERE id = 2").fetchone()
            check("failed reanalyze preserves existing estimate", row["estimated_bf_pct"] == 18.0 and row["claude_analysis"] == "old2", dict(row))

            # Successful reanalyze of photo 2 uses photo 1 as prior visual reference (2 images)
            mode["fail"] = False
            calls.clear()
            r_ok = client.post("/api/progress-photos/2/reanalyze")
            check("reanalyze succeeds (200)", r_ok.status_code == 200, (r_ok.status_code, r_ok.text))
            body = r_ok.json()
            check("reanalyze updates range & markers", body["bf_low"] == 14.0 and body["bf_high"] == 16.0 and body["estimated_bf_pct"] == 15.0 and body["markers"] == ["shoulder separation"], body)
            check("reanalyze passed prior photo image + target image", len(calls) == 1 and calls[0][1] == 2, calls)

            # Trend endpoint returns id, bf_low, bf_high
            r_trend = client.get("/api/progress-photos/trend")
            check("trend returns range fields", r_trend.status_code == 200 and r_trend.json()["data"][1]["bf_low"] == 14.0 and r_trend.json()["data"][1]["bf_high"] == 16.0, r_trend.json())
        finally:
            PP.get_db_context, PP.extract_with_images = saved[0], saved[1]
            if saved[2] is None:
                os.environ.pop("UPLOAD_DIR", None)
            else:
                os.environ["UPLOAD_DIR"] = saved[2]
            rate_limit._counter._hits.clear()


def test_security_and_parse_hardening():
    from backend.middleware import body_limit

    # IP pattern rate limit matches POST /{id}/reanalyze only, not GET /{id}/image
    lim, bucket = rate_limit.limit_for("POST", "/api/progress-photos/42/reanalyze")
    check("IP rate limit matches POST /reanalyze", lim is not None and bucket == "/api/progress-photos/{photo_id}/reanalyze", (lim, bucket))
    lim_get, _ = rate_limit.limit_for("GET", "/api/progress-photos/42/image")
    check("IP rate limit does not catch GET /image", lim_get is None, lim_get)

    # Body cap: /upload keeps 21 MB, /reanalyze gets 4 KB
    check("upload keeps 21 MB cap", body_limit.limit_for("/api/progress-photos/upload") == 21 * 1024 * 1024)
    check("reanalyze gets 4 KB cap", body_limit.limit_for("/api/progress-photos/42/reanalyze") == 4 * 1024)

    # Non-finite / out-of-range JSON and non-JSON "Image 2" refusals are marked unparsed
    saved = PP.extract_with_images
    try:
        async def nan_reply(prompt, images, **kw):
            return '{"low": "NaN", "high": "Infinity", "markers": [], "analysis": "bad"}'

        PP.extract_with_images = nan_reply
        est = asyncio.run(PP._estimate_body_fat(_jpeg_bytes(), "image/jpeg", user_id=7))
        check("NaN/Infinity reply rejected as unparsed", est["low"] is None and est.get("error_kind") == "unparsed", est)

        async def image2_refusal(prompt, images, **kw):
            return "Sorry, Image 2 is too dark to estimate body fat."

        PP.extract_with_images = image2_refusal
        est2 = asyncio.run(PP._estimate_body_fat(_jpeg_bytes(), "image/jpeg", user_id=7))
        check("non-JSON 'Image 2' refusal marked error_kind=unparsed", est2.get("error_kind") == "unparsed" and est2["analysis"] == PP.UNREAD_ESTIMATE, est2)

        # Small photo with EXIF comment is stripped before reaching extract_with_images
        seen_bytes = []

        async def capture_img(prompt, images, **kw):
            seen_bytes.append(images[-1][0])
            return '{"low": 15.0, "high": 17.0, "markers": [], "analysis": "ok"}'

        PP.extract_with_images = capture_img
        buf = io.BytesIO()
        img = Image.new("RGB", (64, 64), (100, 120, 140))
        img.save(buf, format="JPEG", quality=90, comment=b"SECRET_GPS_TAG_12345")
        raw_with_comment = buf.getvalue()
        check("raw photo contains comment marker before sanitization", b"SECRET_GPS_TAG_12345" in raw_with_comment)
        asyncio.run(PP._estimate_body_fat(raw_with_comment, "image/jpeg", user_id=7))
        check("small photo sent to model has comment/EXIF stripped", seen_bytes and b"SECRET_GPS_TAG_12345" not in seen_bytes[0])
    finally:
        PP.extract_with_images = saved


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
