"""Unified InBody & DEXA body composition scan upload, extraction, and CRUD API (HUD-577).

PDFs are rendered inside the isolated PDF sandbox (`pdf_sandbox.render`) and
sheet photos are decoded through `image_guard.open_bounded` with EXIF stripped.
Structured extraction runs through the tool-less single-turn `extract_with_images`
path on `MODEL_SONNET` (HUD-69).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
from pathlib import Path
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from PIL import Image, ImageOps

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..middleware import rate_limit
from ..services import blob_store, body_comp_scans as svc, image_guard, pdf_sandbox
from ..services.claude_channel import (
    ClaudeBusy,
    ClaudeChannelError,
    ClaudeChannelUnavailable,
    ClaudeNotConnected,
    cap_buffered_timeout,
)
from ..services.claude_extract import MODEL_SONNET, extract_with_images
from ..utils.http_cache import PRIVATE_IMMUTABLE_HEADERS

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/body-comp-scans", tags=["body-comp-scans"])


def _get_default_upload_dir() -> str:
    data_dir = Path("/data")
    if data_dir.exists() and os.access(data_dir, os.W_OK):
        return "/data/uploads"
    return "./data/uploads"


UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", _get_default_upload_dir()))
MAX_SCAN_FILE_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_PAYLOAD_CHARS = 16 * 1024
MAX_RENDER_PAGES = 6
MAX_IMAGE_BYTES = 3_750_000

_FILE_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
}


def _sniff_scan_file(data: bytes) -> Optional[tuple[str, str, str]]:
    """Return (kind, ext, media_type) where kind is 'pdf' or 'image', else None."""
    if pdf_sandbox.looks_like_pdf(data):
        return ("pdf", ".pdf", "application/pdf")
    if data.startswith(b"\xff\xd8\xff"):
        return ("image", ".jpg", "image/jpeg")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("image", ".png", "image/png")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("image", ".webp", "image/webp")
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (
        b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis",
    ):
        return ("image", ".heic", "image/heic")
    return None


def _ensure_scan_dir(user_email: str) -> Path:
    user_hash = str(uuid.uuid5(uuid.NAMESPACE_DNS, user_email))[:8]
    scan_dir = UPLOAD_DIR / user_hash / "body_comp_scans"
    from ..services import r2_storage
    if not r2_storage.is_uploads_configured():
        scan_dir.mkdir(parents=True, exist_ok=True)
    return scan_dir


def _prepare_sheet_image(image_bytes: bytes) -> tuple[bytes, str]:
    """Decode bounded via image_guard, strip EXIF/metadata, and size for Claude Vision."""
    img = image_guard.open_bounded(image_bytes)
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")
    img.info.clear()
    quality = 88
    for max_dim in (2048, 1536, 1024):
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        if buf.tell() <= MAX_IMAGE_BYTES:
            return buf.getvalue(), "image/jpeg"
        quality = max(65, quality - 10)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=60)
    return buf.getvalue(), "image/jpeg"


@router.post("/extract")
async def extract_body_comp_scan(
    file: UploadFile = File(...),
    scan_type_hint: Optional[str] = Form(None),
    user: User = Depends(require_auth),
):
    """Extract structured InBody or DEXA metrics from an uploaded PDF or sheet photo.

    Does not write to the database or store the file; the client reviews and
    confirms the extracted numbers before submitting to POST /api/body-comp-scans.
    """
    allowed, retry_after = rate_limit.hit_user(user.user_id, "POST", "/api/body-comp-scans/extract")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many scan extraction requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    content = await file.read(MAX_SCAN_FILE_BYTES + 1)
    if len(content) > MAX_SCAN_FILE_BYTES:
        raise HTTPException(status_code=400, detail="File too large. Max size is 20 MB.")
    if not content:
        raise HTTPException(status_code=400, detail="Empty file.")

    sniffed = _sniff_scan_file(content)
    if sniffed is None:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload an InBody or DEXA PDF or a photo of the result sheet.",
        )
    kind, _ext, _media = sniffed

    images: list[tuple[bytes, str]]
    if kind == "pdf":
        try:
            rendered = await pdf_sandbox.render(content, MAX_RENDER_PAGES, all_pages=True)
        except pdf_sandbox.PdfSandboxBusy:
            raise HTTPException(
                status_code=429,
                detail="PDF reader is busy. Try again in a moment.",
                headers={"Retry-After": "30"},
            )
        except pdf_sandbox.PdfTooComplex:
            raise HTTPException(status_code=400, detail=pdf_sandbox.TOO_COMPLEX)
        except pdf_sandbox.PdfRefused as e:
            raise HTTPException(status_code=400, detail=str(e))
        except pdf_sandbox.PdfParseFailed:
            raise HTTPException(status_code=400, detail="Could not read this PDF.")
        except pdf_sandbox.PdfSandboxError:
            raise HTTPException(status_code=503, detail="PDF reading is temporarily unavailable.")
        if not rendered:
            raise HTTPException(status_code=400, detail="No readable pages found in this PDF.")
        images = [(png_bytes, "image/png") for png_bytes in rendered]
    else:
        try:
            img_bytes, img_media = await asyncio.to_thread(_prepare_sheet_image, content)
        except image_guard.ImageRefused as e:
            why = ("This image is too large to read." if "pixels" in str(e)
                   else "This image couldn't be read. Try a JPEG or PNG.")
            raise HTTPException(status_code=400, detail=why)
        images = [(img_bytes, img_media)]

    prompt = svc.EXTRACTION_PROMPT
    hint = (scan_type_hint or "").strip().lower()
    if hint in svc.SCAN_TYPES:
        prompt += f"\n\nHint: the uploader indicated this is a '{hint}' scan (override if the sheet clearly says otherwise)."

    try:
        reply = await extract_with_images(
            prompt,
            images,
            user_id=user.user_id,
            timeout_ms=cap_buffered_timeout(None),
            feature="lab_extract",
            model=MODEL_SONNET,
        )
    except ClaudeNotConnected:
        raise HTTPException(status_code=409, detail="Connect Claude in Settings to auto-read scan PDFs, or enter values manually.")
    except ClaudeBusy:
        raise
    except ClaudeChannelUnavailable:
        logger.warning("body_comp_scans: claude channel unavailable")
        raise HTTPException(status_code=503, detail="Scan reading is temporarily unavailable.")
    except ClaudeChannelError:
        logger.warning("body_comp_scans: claude channel error")
        raise HTTPException(status_code=503, detail="Scan reading couldn't be completed.")

    try:
        extracted = svc.parse_extraction_reply(reply)
    except svc.ScanValidationError as e:
        raise HTTPException(status_code=422, detail=str(e))

    return {
        "extracted": extracted,
        "pages_read": len(images),
    }


@router.get("")
@router.get("/")
def list_body_comp_scans(user: User = Depends(require_auth)):
    """List all InBody & DEXA scans for the signed-in user, newest first."""
    with get_db_context() as conn:
        return svc.list_scans(conn, user.user_id)


@router.post("")
async def create_body_comp_scan(
    payload: str = Form(...),
    file: Optional[UploadFile] = File(None),
    user: User = Depends(require_auth),
):
    """Save a confirmed InBody or DEXA scan with an optional source PDF or sheet image."""
    allowed, retry_after = rate_limit.hit_user(user.user_id, "POST", "/api/body-comp-scans")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many scan saves. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    if len(payload) > MAX_PAYLOAD_CHARS:
        raise HTTPException(status_code=413, detail="Scan payload too large.")

    try:
        raw_obj = json.loads(payload)
        cleaned = svc.clean_scan_payload(raw_obj, require_date=True, apply_mass_unit=False)
    except (json.JSONDecodeError, svc.ScanValidationError) as e:
        raise HTTPException(status_code=400, detail=str(e))

    file_bytes: Optional[bytes] = None
    file_ext: Optional[str] = None
    file_media: Optional[str] = None
    if file is not None:
        file_bytes = await file.read(MAX_SCAN_FILE_BYTES + 1)
        if len(file_bytes) > MAX_SCAN_FILE_BYTES:
            raise HTTPException(status_code=400, detail="File too large. Max size is 20 MB.")
        if file_bytes:
            sniffed = _sniff_scan_file(file_bytes)
            if sniffed is None:
                raise HTTPException(status_code=400, detail="Unsupported source file type.")
            _, file_ext, file_media = sniffed
        else:
            file_bytes = None

    def _persist() -> dict:
        stored_path: Optional[Path] = None
        if file_bytes and file_ext and file_media:
            scan_dir = _ensure_scan_dir(user.email)
            stored_path = scan_dir / f"{uuid.uuid4()}{file_ext}"
            blob_store.put_upload_bytes(stored_path, file_bytes, content_type=file_media, root=UPLOAD_DIR)
        try:
            with get_db_context() as conn:
                return svc.create_scan(
                    conn,
                    user.user_id,
                    cleaned,
                    file_path=str(stored_path) if stored_path else None,
                )
        except Exception:
            if stored_path is not None:
                blob_store.delete_upload(str(stored_path), root=UPLOAD_DIR)
            raise

    return await asyncio.to_thread(_persist)


@router.patch("/{scan_id}")
def update_body_comp_scan(
    scan_id: int,
    body: dict,
    user: User = Depends(require_auth),
):
    """Update metrics or notes on an existing InBody or DEXA scan."""
    allowed, retry_after = rate_limit.hit_user(user.user_id, "PATCH", "/api/body-comp-scans/{scan_id}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many scan updates. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        cleaned = svc.clean_scan_payload(body, require_date=True, apply_mass_unit=False)
    except svc.ScanValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))

    with get_db_context() as conn:
        updated = svc.update_scan(conn, user.user_id, scan_id, cleaned)
    if not updated:
        raise HTTPException(status_code=404, detail="Scan not found")
    return updated


@router.get("/{scan_id}/file")
def get_body_comp_scan_file(scan_id: int, user: User = Depends(require_auth)):
    """Serve the stored PDF or image for a user's InBody or DEXA scan as a sandboxed attachment."""
    with get_db_context() as conn:
        fp = svc.get_scan_file_path(conn, user.user_id, scan_id)
    if not fp:
        raise HTTPException(status_code=404, detail="Scan file not found")

    ext = Path(fp).suffix.lower()
    media_type = _FILE_MEDIA_TYPES.get(ext, "application/octet-stream")
    safe_ext = ext if ext in _FILE_MEDIA_TYPES else ".bin"
    resp = blob_store.upload_http_response(
        fp,
        media_type=media_type,
        filename=f"body-comp-scan-{scan_id}{safe_ext}",
        headers={
            **PRIVATE_IMMUTABLE_HEADERS,
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
        root=UPLOAD_DIR,
    )
    if resp is None:
        raise HTTPException(status_code=404, detail="Scan file not found on disk")
    return resp


@router.delete("/{scan_id}")
def delete_body_comp_scan(scan_id: int, user: User = Depends(require_auth)):
    """Delete an InBody or DEXA scan and its stored source file."""
    allowed, retry_after = rate_limit.hit_user(user.user_id, "DELETE", "/api/body-comp-scans/{scan_id}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many scan deletions. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    with get_db_context() as conn:
        deleted, fp = svc.delete_scan(conn, user.user_id, scan_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Scan not found")
    if fp:
        blob_store.delete_upload(fp, root=UPLOAD_DIR)
    return {"success": True}
