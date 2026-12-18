#!/usr/bin/env python3
"""Progress photos over MCP (HUD-404): list_progress_photos, get_progress_photos.

What has to hold:
  - Another person's photo ids are refused, and their rows never listed.
  - Images come out as JPEG with no EXIF (GPS included), long edge <= 1568.
  - More than 4 ids is an error naming the cap.
  - The Withings join takes the nearest reading within 3 days, else null.
  - A stored path outside the upload directory is refused.

    .venv/bin/python mcp_server/test_progress_photos.py
"""

import base64
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_mcp_tenancy as T  # noqa: E402
from PIL import Image  # noqa: E402

UPLOADS = tempfile.mkdtemp()
os.environ["UPLOAD_DIR"] = UPLOADS

SCHEMA = """
CREATE TABLE progress_photos (
    id INTEGER PRIMARY KEY, user_id INTEGER, photo_date DATE, file_path TEXT,
    estimated_bf_pct REAL, claude_analysis TEXT, created_at TIMESTAMP,
    bf_low REAL, bf_high REAL, markers TEXT);
CREATE TABLE withings_measurements (
    id INTEGER PRIMARY KEY, user_id INTEGER, date TEXT, weight REAL, fat_ratio REAL,
    is_outlier BOOLEAN DEFAULT FALSE);
"""


def _jpeg_with_exif(path, size=(3000, 2000)):
    img = Image.new("RGB", size, (120, 80, 60))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    exif[0x8825] = {1: "N", 2: (51.0, 30.0, 0.0), 3: "W", 4: (0.0, 7.0, 0.0)}   # GPS IFD
    img.save(path, format="JPEG", exif=exif)


def _seed():
    conn = T._seed()
    conn.executescript(SCHEMA)
    os.makedirs(f"{UPLOADS}/ab", exist_ok=True)
    rows = []
    for pid, uid, day in ((1, 1, "2026-10-20"), (2, 1, "2026-08-01"), (3, 2, "2026-10-20"),
                          (4, 1, "2026-10-01"), (5, 1, "2026-09-01"), (6, 1, "2026-07-01")):
        path = f"{UPLOADS}/ab/{pid}.jpg"
        _jpeg_with_exif(path)
        rows.append((pid, uid, day, path, 15.0, "x", day + " 09:00:00", 14.0, 16.0, '["upper abs"]'))
    conn.executemany("INSERT INTO progress_photos VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    conn.execute("INSERT INTO progress_photos VALUES (7,1,'2026-06-01',?,NULL,NULL,'2026-06-01 09:00:00',NULL,NULL,NULL)",
                 ("/etc/passwd",))
    conn.executemany("INSERT INTO withings_measurements (user_id, date, weight, fat_ratio) VALUES (?,?,?,?)", [
        (1, "2026-10-18 07:00:00", 90.0, 18.0),    # 2 days before photo 1
        (1, "2026-10-22 07:00:00", 89.0, 17.5),    # 2 days after photo 1: earlier wins the tie
        (2, "2026-10-20 07:00:00", 60.0, 25.0),    # someone else's
        (1, "2026-07-10 07:00:00", 91.0, 19.0),    # 9 days from photo 6: outside the window
        (1, "2026-09-04 07:00:00", 90.5, 18.5),    # 3 days after photo 5: inside
    ])
    conn.commit()
    return conn


def _write(path, img, **kw):
    img.save(path, **kw)


def _tool(name, args, who=T.ALICE):
    return T._call(name, args, who)["result"]["content"]


def test_list_is_owner_scoped_newest_first():
    _seed(); T._clear_caller()
    out = json.loads(_tool("get_progress_photos", {})[0]["text"])
    ids = [p["id"] for p in out["photos"]]
    assert ids == [1, 4, 5, 2, 6, 7], ids
    assert 3 not in ids
    assert "file_path" not in json.dumps(out)
    hers = json.loads(_tool("get_progress_photos", {}, T.BOB)[0]["text"])
    assert [p["id"] for p in hers["photos"]] == [3]
    assert hers["photos"][0]["withings"]["weight_kg"] == 60.0


def test_withings_join_nearest_within_three_days_else_null():
    _seed(); T._clear_caller()
    by = {p["id"]: p for p in json.loads(_tool("get_progress_photos", {})[0]["text"])["photos"]}
    assert by[1]["withings"]["date"] == "2026-10-18"           # tie: the earlier reading
    assert by[5]["withings"]["fat_percent"] == 18.5            # exactly 3 days
    assert by[6]["withings"] is None                           # 9 days away
    assert by[4]["withings"] is None                           # none at all


def test_date_filter_and_bad_date():
    _seed(); T._clear_caller()
    out = json.loads(_tool("get_progress_photos", {"start_date": "2026-09-01", "end_date": "2026-10-01"})[0]["text"])
    assert [p["id"] for p in out["photos"]] == [4, 5]
    assert _tool("get_progress_photos", {"start_date": "yesterday"})[0]["text"].startswith("Error")


def test_get_returns_stripped_resized_jpeg():
    _seed(); T._clear_caller()
    content = _tool("get_progress_photos", {"ids": [1, 2]})
    assert [c["type"] for c in content] == ["text", "image", "text", "image"]
    assert json.loads(content[0]["text"])["taken"] == "2026-10-20"
    raw = base64.b64decode(content[1]["data"])
    assert content[1]["mimeType"] == "image/jpeg" and raw[:2] == b"\xff\xd8"
    img = Image.open(io.BytesIO(raw))
    assert max(img.size) == 1568 and img.size == (1568, 1045), img.size
    assert len(img.getexif()) == 0 and b"SecretCam" not in raw and b"Exif" not in raw
    assert "exif" not in img.info and "icc_profile" not in img.info


def test_other_users_and_unknown_ids_refused():
    _seed(); T._clear_caller()
    first = _tool("get_progress_photos", {"ids": [1, 3]})
    assert len(first) == 1 and first[0]["type"] == "text" and first[0]["text"].startswith("Error"), first
    assert all(c["type"] != "image" for c in first)
    assert _tool("get_progress_photos", {"ids": [1]}, T.BOB)[0]["text"].startswith("Error")
    assert _tool("get_progress_photos", {"ids": [999]})[0]["text"].startswith("Error")


def test_cap_of_four_and_empty():
    _seed(); T._clear_caller()
    over = _tool("get_progress_photos", {"ids": [1, 2, 4, 5, 6]})
    assert len(over) == 1 and "at most 4" in over[0]["text"]
    assert len(_tool("get_progress_photos", {"ids": [1, 2, 4, 5]})) == 8
    assert _tool("get_progress_photos", {"ids": []})[0]["text"].startswith("Error")


def test_path_outside_uploads_refused():
    _seed(); T._clear_caller()
    out = _tool("get_progress_photos", {"ids": [7]})
    assert out[0]["text"].startswith("Error") and "outside" in out[0]["text"]


def test_orientation_applied_then_dropped():
    _seed(); T._clear_caller()
    img = Image.new("RGB", (800, 400), (10, 20, 30))
    exif = Image.Exif()
    exif[0x0112] = 6   # rotate 90 on display
    _write(f"{UPLOADS}/ab/1.jpg", img, format="JPEG", exif=exif)
    out = Image.open(io.BytesIO(base64.b64decode(_tool("get_progress_photos", {"ids": [1]})[1]["data"])))
    assert out.size == (400, 800), out.size
    assert len(out.getexif()) == 0


def test_window_edges_small_images_and_png():
    _seed(); T._clear_caller()
    conn = T._seed.__globals__["D"].get_db()._conn
    conn.execute("INSERT INTO withings_measurements (user_id, date, weight, fat_ratio) VALUES (1,'2026-07-05 07:00:00',9,9)")
    conn.execute("INSERT INTO withings_measurements (user_id, date, weight, fat_ratio) VALUES (1,'2026-06-27 07:00:00',9,9)")
    conn.commit()
    by = {p["id"]: p for p in json.loads(_tool("get_progress_photos", {})[0]["text"])["photos"]}
    assert by[6]["withings"] is None            # 4 days after and 4 days before photo 6 (Jul 1)
    assert by[5]["withings"]["days_apart"] == 3
    _write(f"{UPLOADS}/ab/2.jpg", Image.new("RGBA", (300, 200), (1, 2, 3, 128)), format="PNG")
    img = Image.open(io.BytesIO(base64.b64decode(_tool("get_progress_photos", {"ids": [2]})[1]["data"])))
    assert img.size == (300, 200) and img.mode == "RGB" and img.format == "JPEG"   # not upscaled


def test_duplicates_limit_and_bad_input():
    _seed(); T._clear_caller()
    assert len(_tool("get_progress_photos", {"ids": [1, 1]})) == 2
    assert len(json.loads(_tool("get_progress_photos", {"limit": 2})[0]["text"])["photos"]) == 2
    assert len(json.loads(_tool("get_progress_photos", {"limit": 0})[0]["text"])["photos"]) == 1
    assert _tool("get_progress_photos", {"ids": ["abc"]})[0]["text"].startswith("Error")


def test_hostile_files_refused_without_leaking_the_path():
    _seed(); T._clear_caller()
    open(f"{UPLOADS}/ab/1.jpg", "wb").write(b"not an image")
    msg = _tool("get_progress_photos", {"ids": [1]})[0]["text"]
    assert msg.startswith("Error") and "could not be read" in msg and UPLOADS not in msg
    open(f"{UPLOADS}/ab/2.jpg", "wb").write(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n")
    assert _tool("get_progress_photos", {"ids": [2]})[0]["text"].startswith("Error")   # EPS is not an allowed decoder
    link = f"{UPLOADS}/ab/link.jpg"
    if os.path.lexists(link):
        os.unlink(link)
    os.symlink("/etc/hostname", link)
    conn = T._seed.__globals__["D"].get_db()._conn
    conn.execute("UPDATE progress_photos SET file_path = ? WHERE id = 4", (link,))
    conn.commit()
    assert "outside" in _tool("get_progress_photos", {"ids": [4]})[0]["text"]


def test_labels_and_upload_date_flag():
    _seed(); T._clear_caller()
    conn = T._seed.__globals__["D"].get_db()._conn
    conn.execute("UPDATE progress_photos SET photo_date = NULL WHERE id = 1")
    conn.commit()
    p = json.loads(_tool("get_progress_photos", {})[0]["text"])["photos"]
    one = next(x for x in p if x["id"] == 1)
    assert one["taken"] == "2026-10-20" and one["taken_is_upload_date"] is True
    assert "analysis_at_upload" in one and "not a measurement" in one["estimated_body_fat"]["note"]
    assert "bioimpedance" in one["withings"]["note"]


def test_no_server_side_model_call():
    import inspect
    import dna_server as D
    from backend.services import progress_photo_reader as R
    src = inspect.getsource(D.get_progress_photos) + inspect.getsource(D.list_progress_photos) + inspect.getsource(R)
    for banned in ("claude_extract", "ask_claude", "anthropic", "extract_with_images"):
        assert banned not in src, banned


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {str(e)[:600]}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
