"""Progress photos for the read-only MCP tools (HUD-404).

The photo goes to the client's model as bytes: no server-side model call
touches it (HUD-69). Before it leaves it is turned upright, shrunk to a long
edge of 1568 px, and re-encoded as JPEG, which drops EXIF, GPS and any other
metadata the original carried.
"""

import io
import os
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

MAX_IDS = 4
MAX_LONG_EDGE = 1568
JPEG_QUALITY = 85
WITHINGS_WINDOW_DAYS = 3
# Phone photos are far below both; they bound what the decoder will read and allocate.
MAX_PIXELS = 40_000_000
MAX_FILE_BYTES = 20 * 1024 * 1024   # the upload cap in routers/progress_photos.py
FORMATS = ["JPEG", "PNG", "WEBP"]


class PhotoError(Exception):
    """A refusal the tool shows the caller as-is."""


def upload_roots() -> list[Path]:
    """Where the backend writes uploads: UPLOAD_DIR, or the local-dev default."""
    configured = os.getenv("UPLOAD_DIR")
    return [Path(configured).resolve()] if configured else [Path("/data/uploads").resolve(), Path("./data/uploads").resolve()]


def read_inside_uploads(file_path: str) -> bytes:
    """Bytes of a stored photo, only if the path resolves inside an upload root."""
    from . import blob_store
    roots = upload_roots()
    matched_root = None
    for r in roots:
        if blob_store.upload_key_for_path(file_path, root=r) is not None:
            matched_root = r
            break
    if matched_root is None:
        raise PhotoError("photo file is outside the upload directory")
    try:
        res = blob_store.read_upload_bytes(file_path, max_bytes=MAX_FILE_BYTES, root=matched_root)
    except ValueError:
        raise PhotoError("photo file is too large") from None
    except Exception as e:  # noqa: BLE001
        # The message would carry the path, which holds the owner's address.
        raise PhotoError("photo file could not be read") from e
    if res is None:
        raise PhotoError("photo file is missing")
    return res[0]


def prepare_for_model(data: bytes) -> bytes:
    """Upright, long edge <= 1568, JPEG q85, no metadata."""
    from PIL import Image, ImageOps
    formats = list(FORMATS)
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        formats.append("HEIF")
    except Exception:  # noqa: BLE001 - HEIC support is optional
        pass
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            # Only these decoders run, whatever the file is named: Pillow would
            # otherwise sniff EPS (Ghostscript) and others from the bytes.
            img = Image.open(io.BytesIO(data), formats=formats)
            if img.width * img.height > MAX_PIXELS:
                raise PhotoError("photo is too large")
            img.draft("RGB", (MAX_LONG_EDGE * 2, MAX_LONG_EDGE * 2))   # JPEG: decode smaller
            img = ImageOps.exif_transpose(img)  # apply orientation before it is dropped
            img = img.convert("RGB")
    except PhotoError:
        raise
    except Exception as e:  # noqa: BLE001
        raise PhotoError("photo could not be read") from e
    img.thumbnail((MAX_LONG_EDGE, MAX_LONG_EDGE), Image.LANCZOS)
    out = io.BytesIO()
    # Nothing is passed to carry EXIF or ICC, but convert and thumbnail keep
    # the info dict and the JPEG writer falls back to it for a comment
    # segment: clear it (HUD-492).
    img.info.clear()
    img.save(out, format="JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _day(value) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def nearest_withings(readings: list, day: Optional[date]) -> Optional[dict]:
    """The reading closest to `day` within +/-3 days (ties go to the earlier
    one), as {date, weight_kg, fat_percent}; None when nothing falls in the window."""
    if day is None:
        return None
    best = None
    for r in readings:
        d = _day(r["date"])
        if d is None:
            continue
        gap = abs((d - day).days)
        if gap > WITHINGS_WINDOW_DAYS:
            continue
        key = (gap, d)
        if best is None or key < best[0]:
            best = (key, d, r)
    if best is None:
        return None
    _, d, r = best
    return {
        "date": d.isoformat(),
        "days_apart": (d - day).days,   # negative: the reading came before the photo
        "weight_kg": r["weight"],
        "fat_percent": r["fat_ratio"],
        "note": "Scale bioimpedance: swings several points with hydration and time of day. Trust weeks of trend over one reading.",
    }


def withings_between(conn, user_id: int, first: Optional[date], last: Optional[date]) -> list:
    if first is None or last is None:
        return []
    pad = timedelta(days=WITHINGS_WINDOW_DAYS)
    return conn.execute("""
        SELECT date, weight, fat_ratio FROM withings_measurements
        WHERE user_id = ? AND date >= ? AND date < ?
          AND COALESCE(is_outlier, FALSE) = FALSE
        ORDER BY date
    """, (user_id, (first - pad).isoformat(), (last + pad + timedelta(days=1)).isoformat())).fetchall()
