"""Progress photos API endpoints. Body-fat estimation runs through the
webui channel into Claude Code rather than calling the Anthropic API."""

import asyncio
from datetime import date, timedelta
import io
import json as _json
import logging
import math
import os
import re
import uuid
from pathlib import Path
from typing import Optional

from PIL import Image
from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Depends
from fastapi.responses import FileResponse

from ..database import get_db_context
from ..auth.dependencies import require_auth, User
from ..middleware import rate_limit
from ..utils.http_cache import PRIVATE_IMMUTABLE_HEADERS
from ..services.claude_channel import (
    ClaudeChannelError,
    ClaudeChannelUnavailable,
    ClaudeNotConnected,
    cap_buffered_timeout,
)
from ..services.claude_extract import MODEL_HAIKU, extract_with_images
from ..services import image_guard, progress_photo_reader

logger = logging.getLogger(__name__)
UNREAD_ESTIMATE = "Couldn't read an estimate from the reply."
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

def _sniff_image_format(data: bytes) -> Optional[tuple[str, str]]:
    """Header-only magic-byte sniff for JPEG, PNG, WebP, or HEIC/HEIF."""
    if data.startswith(b"\xff\xd8\xff"):
        return (".jpg", "image/jpeg")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return (".png", "image/png")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return (".webp", "image/webp")
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (
        b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis",
    ):
        return (".heic", "image/heic")
    return None

router = APIRouter(prefix="/api/progress-photos", tags=["progress-photos"])

# Reuse upload dir logic from upload.py
def _get_default_upload_dir():
    data_dir = Path("/data")
    if data_dir.exists() and os.access(data_dir, os.W_OK):
        return "/data/uploads"
    return "./data/uploads"

UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", _get_default_upload_dir()))
MAX_PHOTO_SIZE = 20 * 1024 * 1024  # 20MB

ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.heic'}
EXTENSION_TO_MEDIA_TYPE = {
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png',
    '.webp': 'image/webp',
    '.heic': 'image/heic',
}


def _ensure_photo_dir(user_email: str) -> Path:
    user_hash = str(uuid.uuid5(uuid.NAMESPACE_DNS, user_email))[:8]
    photo_dir = UPLOAD_DIR / user_hash / "progress_photos"
    from ..services import r2_storage
    if not r2_storage.is_uploads_configured():
        photo_dir.mkdir(parents=True, exist_ok=True)
    return photo_dir


MAX_API_IMAGE_BYTES = 3_750_000  # ~5MB after base64 encoding (x1.33 overhead)
MAX_PRIOR_IMAGE_BYTES = 1_200_000  # compact JPEG for visual continuity reference


def _resize_for_api(image_bytes: bytes, *, max_bytes: int = MAX_API_IMAGE_BYTES,
                    max_dims: tuple[int, ...] = (2048, 1536, 1024, 768)) -> tuple[bytes, str]:
    """Resize image to fit within Claude API size limit. Returns (jpeg_bytes, media_type).
    Raises image_guard.ImageRefused for a photo that declares too many pixels
    or can't be read; nothing is decoded before that check (HUD-492)."""
    from PIL import ImageOps
    img = image_guard.open_bounded(image_bytes)
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")  # Handle HEIC/PNG alpha
    img.info.clear()

    # Progressively shrink until under the limit
    quality = 85
    for max_dim in max_dims:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        if buf.tell() <= max_bytes:
            return buf.getvalue(), "image/jpeg"
        quality = max(60, quality - 10)

    # Final fallback: very small
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=50)
    return buf.getvalue(), "image/jpeg"


def _parse_iso_day(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _build_estimation_prompt(
    *,
    context: Optional[str] = None,
    photo_date: Optional[str] = None,
    prior_photo: Optional[dict] = None,
) -> str:
    """Build the BIA-independent, continuity-aware progress-photo prompt.

    Scale/bioimpedance numbers are deliberately excluded so progress photos
    act as an independent visual signal rather than echoing the scale.
    Continuity comes strictly from prior photos (image + prior visual history)
    plus explicit guidance separating subcutaneous adiposity from transient
    bloating, hydration, lighting, posture, and pump.
    """
    lines = [
        "Estimate this person's body fat percentage purely visually as a RANGE "
        "(visual estimation is honestly +/-2-3%, so a 2-3 point range is expected). "
        "This estimate must be an INDEPENDENT visual assessment — do not assume, "
        "guess, or anchor on bioimpedance scale readings.",
        "Evaluate overall subcutaneous adiposity across multiple landmarks "
        "(upper torso, chest, shoulders/delts, obliques, serratus, waist taper, "
        "arms/forearm vascularity, skinfold sharpness), not stomach protrusion alone.",
        "Separate true fat/muscle composition from short-term transient noise: "
        "abdominal bloating, recent meal fullness, water retention, lighting angle, "
        "posture, flexing, or a workout pump should NOT cause a large jump in "
        "estimated body fat when overall subcutaneous leanness looks unchanged.",
        "Also list 2-4 short visual markers you actually see in the NEW photo "
        "(e.g. 'upper-ab definition', 'forearm vascularity', 'mild abdominal bloating', "
        "'lower abs not yet visible'). Best guess is fine; this is fitness tracking, "
        "not a medical opinion, and no decisions ride on it.",
    ]
    if prior_photo:
        prior_date = prior_photo.get("photo_date") or "earlier"
        days_gap = prior_photo.get("days_gap")
        gap_str = f" ({days_gap} days earlier)" if isinstance(days_gap, int) and days_gap >= 0 else ""
        range_str = ""
        if prior_photo.get("bf_low") is not None and prior_photo.get("bf_high") is not None:
            range_str = f", previously estimated {prior_photo['bf_low']:g}-{prior_photo['bf_high']:g}%"
        markers = prior_photo.get("markers") or []
        markers_str = f", markers: {', '.join(markers[:4])}" if markers else ""
        target_label = f" from {photo_date}" if photo_date else ""
        lines.append(
            f"\nVisual continuity reference: Image 1 is the prior progress photo from "
            f"{prior_date}{gap_str}{range_str}{markers_str}. Image 2 is the NEW photo"
            f"{target_label} to evaluate. Compare Image 2 directly against Image 1 on "
            f"the same visual scale. Real subcutaneous body fat changes slowly (~0.5-1.0% "
            f"per week at most); if Image 2 is close in time to Image 1 and upper-body/"
            f"limb leanness is similar while the abdomen looks fuller or softer, treat "
            f"that as transient bloating or water retention rather than a sharp body-fat "
            f"jump, keep the range continuous with Image 1, and briefly note the transient "
            f"factor in `analysis`."
        )
    if context:
        lines.append(
            f"\nPrior visual timeline for continuity (no scale/BIA data; judge on the "
            f"same visual scale and respect realistic rate of change over time): {context}"
        )
    lines.append(
        '\nReply with only one JSON object, no prose and no code fences: '
        '{"low": 14.0, "high": 16.0, "markers": ["..."], "analysis": "one sentence"}'
    )
    return "\n".join(lines)


async def _estimate_body_fat(
    image_bytes: bytes,
    media_type: str,
    context: Optional[str] = None,
    *,
    user_id: int,
    photo_date: Optional[str] = None,
    prior_photo: Optional[dict] = None,
) -> dict:
    """Ask the channel for an independent visual body-fat RANGE plus markers.

    v3 removes all scale bioimpedance context so photos are an independent
    body-composition instrument, while adding visual + timeline continuity
    against prior photos to filter out short-term bloating, hydration,
    lighting, and posture swings.

    Returns {"low", "high", "midpoint", "markers", "analysis"} with None
    values when estimation failed; "analysis" then carries the reason.
    """
    image_bytes, media_type = await asyncio.to_thread(_resize_for_api, image_bytes)

    images: list[tuple[bytes, str]] = []
    usable_prior = None
    if prior_photo and prior_photo.get("bytes") and prior_photo.get("media_type"):
        images.append((prior_photo["bytes"], prior_photo["media_type"]))
        usable_prior = prior_photo
    images.append((image_bytes, media_type))

    instruction = _build_estimation_prompt(
        context=context,
        photo_date=photo_date,
        prior_photo=usable_prior,
    )

    try:
        # Tool-less and single-turn, for everyone including operators: the
        # photo is untrusted input, so the model reading it gets no MCP tools
        # and never reaches the operator's session (HUD-69).
        response_text = (await extract_with_images(
            instruction,
            images,
            user_id=user_id,
            timeout_ms=cap_buffered_timeout(None),
            feature="progress_photo",
            model=MODEL_HAIKU,
        )).strip()
    except ClaudeNotConnected:
        return {"low": None, "high": None, "midpoint": None, "markers": [],
                "analysis": "Analysis skipped: assistant not connected.",
                "error_kind": "not_connected"}
    except ClaudeChannelUnavailable:
        logger.warning("progress_photo: claude channel unavailable")
        return {"low": None, "high": None, "midpoint": None, "markers": [],
                "analysis": "Analysis temporarily unavailable.",
                "error_kind": "unavailable"}
    except ClaudeChannelError:
        logger.warning("progress_photo: claude channel error")
        return {"low": None, "high": None, "midpoint": None, "markers": [],
                "analysis": "Analysis couldn't be completed.",
                "error_kind": "error"}

    text = response_text
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    try:
        start, end = text.find("{"), text.rfind("}")
        d = _json.loads(text[start:end + 1])
        low, high = float(d["low"]), float(d["high"])
        if not (math.isfinite(low) and math.isfinite(high)):
            raise ValueError("non-finite estimate")
        if high < low:
            low, high = high, low
        if not (2.0 <= low <= 75.0 and 2.0 <= high <= 75.0):
            raise ValueError("out-of-range estimate")
        return {
            "low": low, "high": high,
            "midpoint": round((low + high) / 2, 1),
            "markers": [str(m)[:80] for m in (d.get("markers") or [])][:6],
            # Model text read off an untrusted photo, stored where MCP tools
            # (a Claude with tools) can read it later: bounded (HUD-69).
            "analysis": str(d.get("analysis") or "")[:200],
        }
    except Exception:
        # Never the raw reply: it is free text from a model that read an
        # untrusted photo, and it would be stored where a Claude with tools
        # can read it (HUD-69).
        m = re.search(r"(\d+\.?\d*)", text)
        if m:
            try:
                v = float(m.group(1))
            except ValueError:
                v = float("nan")
            if math.isfinite(v) and 2.0 <= v <= 75.0:
                return {"low": max(2.0, v - 1.5), "high": min(75.0, v + 1.5), "midpoint": v,
                        "markers": [], "analysis": UNREAD_ESTIMATE, "error_kind": "unparsed"}
        return {"low": None, "high": None, "midpoint": None, "markers": [],
                "analysis": UNREAD_ESTIMATE, "error_kind": "unparsed"}


def _prior_photo_rows(
    conn,
    user_id,
    *,
    before_date: Optional[str] = None,
    exclude_photo_id: Optional[int] = None,
    limit: int = 4,
    require_estimate: bool = True,
) -> list:
    """Fetch recent prior progress photos strictly preceding (before_date, exclude_photo_id)."""
    clauses = ["user_id = ?"]
    params: list = [user_id]
    if require_estimate:
        clauses.append("bf_low IS NOT NULL AND bf_high IS NOT NULL")
    if exclude_photo_id is not None:
        clauses.append("id != ?")
        params.append(exclude_photo_id)
        if before_date:
            clauses.append("(photo_date < ? OR (photo_date = ? AND id < ?))")
            params.extend([before_date, before_date, exclude_photo_id])
    elif before_date:
        clauses.append("photo_date <= ?")
        params.append(before_date)
    params.append(limit)
    return conn.execute(
        f"""
        SELECT id, photo_date, file_path, bf_low, bf_high, markers
        FROM progress_photos
        WHERE {' AND '.join(clauses)}
        ORDER BY photo_date DESC, id DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()


def _estimation_context(
    conn,
    user_id,
    *,
    before_date: Optional[str] = None,
    exclude_photo_id: Optional[int] = None,
) -> Optional[str]:
    """Immutable profile height + prior visual photo estimates only.

    Never reads Withings / scale bioimpedance measurements: progress photos
    must remain an independent body-composition signal (HUD-576).
    """
    parts = []
    row = conn.execute(
        "SELECT height_cm FROM user_profile WHERE user_id = ?",
        (user_id,)).fetchone()
    if row and row["height_cm"] is not None:
        parts.append(f"height: {float(row['height_cm']):g} cm")

    target_day = _parse_iso_day(before_date)
    prior = _prior_photo_rows(
        conn,
        user_id,
        before_date=before_date,
        exclude_photo_id=exclude_photo_id,
        limit=4,
        require_estimate=True,
    )
    for r in prior:
        pdate = str(r["photo_date"])
        pday = _parse_iso_day(pdate)
        gap = ""
        if target_day and pday and target_day >= pday:
            gap = f" ({(target_day - pday).days}d earlier)"
        try:
            markers = _json.loads(r["markers"] or "[]")
        except Exception:
            markers = []
        m_str = f" [{', '.join(str(m)[:50] for m in markers[:3])}]" if markers else ""
        parts.append(f"photo on {pdate}{gap}: {r['bf_low']}-{r['bf_high']}%{m_str}")
    return "; ".join(parts) if parts else None


def _prior_reference_meta(
    conn,
    user_id,
    *,
    before_date: Optional[str] = None,
    exclude_photo_id: Optional[int] = None,
) -> Optional[dict]:
    """Fetch DB metadata for the most recent prior photo (no file/R2 I/O while holding conn)."""
    rows = _prior_photo_rows(
        conn,
        user_id,
        before_date=before_date,
        exclude_photo_id=exclude_photo_id,
        limit=1,
        require_estimate=False,
    )
    if not rows:
        return None
    r = rows[0]
    file_path = r["file_path"] if "file_path" in r.keys() else None
    if not file_path:
        return None
    pdate = str(r["photo_date"])
    target_day = _parse_iso_day(before_date)
    pday = _parse_iso_day(pdate)
    days_gap = (target_day - pday).days if (target_day and pday and target_day >= pday) else None
    try:
        markers = [str(m)[:60] for m in _json.loads(r["markers"] or "[]")][:4]
    except Exception:
        markers = []
    return {
        "id": r["id"],
        "photo_date": pdate,
        "file_path": file_path,
        "days_gap": days_gap,
        "bf_low": r["bf_low"],
        "bf_high": r["bf_high"],
        "markers": markers,
    }


def _hydrate_prior_reference_photo(meta: Optional[dict]) -> Optional[dict]:
    """Read and downscale a prior photo outside any DB transaction."""
    if not meta or not meta.get("file_path"):
        return None
    try:
        raw = progress_photo_reader.read_inside_uploads(meta["file_path"])
        ref_bytes, ref_media = _resize_for_api(
            raw,
            max_bytes=MAX_PRIOR_IMAGE_BYTES,
            max_dims=(1024, 768, 512),
        )
    except Exception:
        logger.warning("progress_photo: prior reference image unavailable; using text continuity only")
        return None
    return {
        "id": meta["id"],
        "photo_date": meta["photo_date"],
        "days_gap": meta["days_gap"],
        "bf_low": meta["bf_low"],
        "bf_high": meta["bf_high"],
        "markers": meta["markers"],
        "bytes": ref_bytes,
        "media_type": ref_media,
    }


def _load_prior_reference_photo(
    conn,
    user_id,
    *,
    before_date: Optional[str] = None,
    exclude_photo_id: Optional[int] = None,
) -> Optional[dict]:
    """Convenience wrapper combining metadata query + image load."""
    return _hydrate_prior_reference_photo(
        _prior_reference_meta(
            conn,
            user_id,
            before_date=before_date,
            exclude_photo_id=exclude_photo_id,
        )
    )


def _call_estimation_context(conn, user_id, *, before_date: Optional[str] = None,
                             exclude_photo_id: Optional[int] = None) -> Optional[str]:
    """Invoke _estimation_context while tolerating 2-arg test stubs."""
    try:
        return _estimation_context(
            conn, user_id, before_date=before_date, exclude_photo_id=exclude_photo_id,
        )
    except TypeError:
        return _estimation_context(conn, user_id)


@router.post("/upload")
async def upload_progress_photo(
    file: UploadFile = File(...),
    photo_date: str = Form(...),
    user: User = Depends(require_auth),
):
    """Upload a progress photo and get Claude Vision body fat estimate."""
    allowed, retry_after = rate_limit.hit_user(user.user_id, "POST", "/api/progress-photos/upload")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many progress photo uploads. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Validate photo_date before touching storage or invoking Claude Vision.
    if not _ISO_DATE_RE.fullmatch(photo_date or ""):
        raise HTTPException(status_code=400, detail="Invalid photo_date; expected YYYY-MM-DD")
    try:
        parsed_date = date.fromisoformat(photo_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid photo_date; expected YYYY-MM-DD")
    if parsed_date < date(1900, 1, 1) or parsed_date > date.today() + timedelta(days=2):
        raise HTTPException(status_code=400, detail="photo_date out of allowed range")

    # Validate extension
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type. Allowed: {', '.join(ALLOWED_EXTENSIONS)}")

    # Bounded read so an oversized body cannot exhaust RAM.
    content = await file.read(MAX_PHOTO_SIZE + 1)
    if len(content) > MAX_PHOTO_SIZE:
        raise HTTPException(status_code=400, detail=f"File too large. Max size: {MAX_PHOTO_SIZE // (1024*1024)}MB")
    if not content:
        raise HTTPException(status_code=400, detail="Empty file")

    # Sniff header magic bytes so non-image garbage is rejected up front and
    # stored extension/media_type match the actual bytes (pixel-limit checks
    # still run inside _estimate_body_fat so oversized photos are kept with an
    # explanation rather than lost, per test_image_guard.py).
    sniffed = _sniff_image_format(content)
    if sniffed is None:
        raise HTTPException(status_code=400, detail="Unsupported or unreadable image file.")
    ext, media_type = sniffed

    # Save file (R2 when configured, else local disk) and read anchor context
    # off the event loop so multi-MB R2 PUTs and DB queries never stall uvicorn.
    file_id = str(uuid.uuid4())

    def _store_and_load_context() -> tuple[Path, Optional[str], Optional[dict]]:
        photo_dir = _ensure_photo_dir(user.email)
        fp = photo_dir / f"{file_id}{ext}"
        from ..services import blob_store
        blob_store.put_upload_bytes(fp, content, content_type=media_type, root=UPLOAD_DIR)
        with get_db_context() as conn:
            ctx = _call_estimation_context(conn, user.user_id, before_date=photo_date)
            prior_meta = _prior_reference_meta(conn, user.user_id, before_date=photo_date)
        prior_ref = _hydrate_prior_reference_photo(prior_meta)
        return fp, ctx, prior_ref

    file_path, context, prior_ref = await asyncio.to_thread(_store_and_load_context)
    try:
        est = await _estimate_body_fat(
            content,
            media_type,
            context,
            user_id=user.user_id,
            photo_date=photo_date,
            prior_photo=prior_ref,
        )
    except image_guard.ImageRefused as e:
        why = ("this photo is too large to read." if "pixels" in str(e)
               else "this photo couldn't be read. Try a JPEG or PNG.")
        est = {"low": None, "high": None, "midpoint": None, "markers": [],
               "analysis": f"Analysis skipped: {why}"}
    except Exception:
        logger.exception("progress_photo: unexpected estimation failure")
        est = {"low": None, "high": None, "midpoint": None, "markers": [],
               "analysis": "Analysis couldn't be completed."}

    def _insert_photo() -> dict:
        try:
            with get_db_context() as conn:
                cursor = conn.execute("""
                    INSERT INTO progress_photos
                        (user_id, photo_date, file_path, estimated_bf_pct,
                         claude_analysis, bf_low, bf_high, markers)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id, photo_date, estimated_bf_pct, claude_analysis,
                              bf_low, bf_high, markers
                """, (user.user_id, photo_date, str(file_path), est["midpoint"],
                      est["analysis"], est["low"], est["high"],
                      _json.dumps(est["markers"])))
                row = cursor.fetchone()
                conn.commit()
                return {
                    "id": row["id"],
                    "photo_date": str(row["photo_date"]),
                    "bf_low": row["bf_low"],
                    "bf_high": row["bf_high"],
                    "markers": _json.loads(row["markers"] or "[]"),
                    "claude_analysis": row["claude_analysis"],
                }
        except Exception:
            from ..services import blob_store
            blob_store.delete_upload(str(file_path), root=UPLOAD_DIR)
            raise

    return await asyncio.to_thread(_insert_photo)


@router.get("")
@router.get("/")
def list_progress_photos(user: User = Depends(require_auth)):
    """List all progress photos for the user, newest first."""
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT id, photo_date, estimated_bf_pct, claude_analysis,
                   bf_low, bf_high, markers, created_at
            FROM progress_photos
            WHERE user_id = ?
            ORDER BY photo_date DESC, created_at DESC
        """, (user.user_id,)).fetchall()

        return [
            {
                "id": r["id"],
                "photo_date": str(r["photo_date"]),
                "estimated_bf_pct": r["estimated_bf_pct"],
                "bf_low": r["bf_low"],
                "bf_high": r["bf_high"],
                "markers": __import__("json").loads(r["markers"] or "[]"),
                "claude_analysis": r["claude_analysis"],
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]


@router.post("/{photo_id}/reanalyze")
async def reanalyze_progress_photo(photo_id: int, user: User = Depends(require_auth)):
    """Re-run independent visual body-fat estimation on an existing progress photo."""
    allowed, retry_after = rate_limit.hit_user(
        user.user_id, "POST", "/api/progress-photos/reanalyze"
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many re-analysis requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    def _load_target_and_context():
        with get_db_context() as conn:
            row = conn.execute(
                """
                SELECT id, photo_date, file_path
                FROM progress_photos
                WHERE id = ? AND user_id = ?
                """,
                (photo_id, user.user_id),
            ).fetchone()
            if not row:
                return None
            pdate = str(row["photo_date"])
            ctx = _call_estimation_context(
                conn, user.user_id, before_date=pdate, exclude_photo_id=photo_id
            )
            prior_meta = _prior_reference_meta(
                conn, user.user_id, before_date=pdate, exclude_photo_id=photo_id
            )
        prior_ref = _hydrate_prior_reference_photo(prior_meta)
        raw = progress_photo_reader.read_inside_uploads(row["file_path"])
        sniffed = _sniff_image_format(raw)
        if sniffed is None:
            raise HTTPException(status_code=400, detail="Unsupported or unreadable image file.")
        return pdate, raw, sniffed[1], ctx, prior_ref

    try:
        loaded = await asyncio.to_thread(_load_target_and_context)
    except progress_photo_reader.PhotoError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if loaded is None:
        raise HTTPException(status_code=404, detail="Photo not found")

    pdate, raw, media_type, context, prior_ref = loaded
    try:
        est = await _estimate_body_fat(
            raw,
            media_type,
            context,
            user_id=user.user_id,
            photo_date=pdate,
            prior_photo=prior_ref,
        )
    except image_guard.ImageRefused as e:
        why = ("this photo is too large to read." if "pixels" in str(e)
               else "this photo couldn't be read. Try a JPEG or PNG.")
        raise HTTPException(status_code=400, detail=f"Analysis skipped: {why}")
    except Exception:
        logger.exception("progress_photo: unexpected re-analysis failure")
        raise HTTPException(status_code=503, detail="Analysis couldn't be completed.")

    if est.get("error_kind") == "not_connected":
        raise HTTPException(status_code=409, detail=est["analysis"])
    if est.get("error_kind") in ("unavailable", "error"):
        raise HTTPException(status_code=503, detail=est["analysis"])
    if (
        est.get("error_kind") == "unparsed"
        or est.get("analysis") == UNREAD_ESTIMATE
        or est["low"] is None
        or est["high"] is None
    ):
        raise HTTPException(status_code=502, detail=est["analysis"] or UNREAD_ESTIMATE)

    def _save_reanalysis() -> dict:
        with get_db_context() as conn:
            cursor = conn.execute(
                """
                UPDATE progress_photos
                SET estimated_bf_pct = ?,
                    claude_analysis = ?,
                    bf_low = ?,
                    bf_high = ?,
                    markers = ?
                WHERE id = ? AND user_id = ?
                RETURNING id, photo_date, estimated_bf_pct, claude_analysis,
                          bf_low, bf_high, markers, created_at
                """,
                (
                    est["midpoint"],
                    est["analysis"],
                    est["low"],
                    est["high"],
                    _json.dumps(est["markers"]),
                    photo_id,
                    user.user_id,
                ),
            )
            row = cursor.fetchone()
            conn.commit()
            if not row:
                raise HTTPException(status_code=404, detail="Photo not found")
            return {
                "id": row["id"],
                "photo_date": str(row["photo_date"]),
                "estimated_bf_pct": row["estimated_bf_pct"],
                "bf_low": row["bf_low"],
                "bf_high": row["bf_high"],
                "markers": _json.loads(row["markers"] or "[]"),
                "claude_analysis": row["claude_analysis"],
                "created_at": str(row["created_at"]),
            }

    return await asyncio.to_thread(_save_reanalysis)


@router.get("/trend")
def progress_photo_trend(user: User = Depends(require_auth)):
    """Return photo BF% estimates as trend data for chart overlay."""
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT id, photo_date as date, estimated_bf_pct as value, bf_low, bf_high
            FROM progress_photos
            WHERE user_id = ? AND estimated_bf_pct IS NOT NULL
            ORDER BY photo_date ASC, id ASC
        """, (user.user_id,)).fetchall()

        return {
            "data": [
                {
                    "id": r["id"],
                    "date": str(r["date"]),
                    "value": r["value"],
                    "bf_low": r["bf_low"],
                    "bf_high": r["bf_high"],
                }
                for r in rows
            ]
        }


@router.get("/{photo_id}/image")
def get_progress_photo_image(photo_id: int, user: User = Depends(require_auth)):
    """Serve a progress photo image file."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT file_path FROM progress_photos
            WHERE id = ? AND user_id = ?
        """, (photo_id, user.user_id)).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Photo not found")

    from ..services import blob_store
    resp = blob_store.upload_http_response(
        row["file_path"],
        headers=PRIVATE_IMMUTABLE_HEADERS,
        root=UPLOAD_DIR,
    )
    if resp is None:
        raise HTTPException(status_code=404, detail="Photo file not found on disk")
    return resp


@router.delete("/{photo_id}")
def delete_progress_photo(photo_id: int, user: User = Depends(require_auth)):
    """Delete a progress photo (DB record + file)."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT file_path FROM progress_photos
            WHERE id = ? AND user_id = ?
        """, (photo_id, user.user_id)).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Photo not found")

        # Delete file from R2 and/or local disk
        from ..services import blob_store
        blob_store.delete_upload(row["file_path"], root=UPLOAD_DIR)

        # Delete DB record (owner-scoped per SECURITY.md)
        conn.execute(
            "DELETE FROM progress_photos WHERE id = ? AND user_id = ?",
            (photo_id, user.user_id),
        )
        conn.commit()

    return {"success": True}
