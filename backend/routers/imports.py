"""Unified Imports v2 API router & shared chunked upload transport (HUD-513 / HUD-514).

Endpoints:
  GET    /api/imports                              Unified active + recent import history
  GET    /api/imports/{job_id}                     Single import job detail (per-user)
  POST   /api/imports/{job_id}/cancel              Cooperative cancel + immediate temp cleanup
  POST   /api/imports/{job_id}/retry               Resume a failed job from its last checkpoint
  POST   /api/imports/chunked                      Open a chunked upload session for any domain
  PUT    /api/imports/chunked/{session_id}         Append one positioned piece (409 carries server offset)
  POST   /api/imports/chunked/{session_id}/finish  Finalize upload and queue async `import_jobs` row
  DELETE /api/imports/chunked/{session_id}         Abort session and delete temp part file

Every route requires authentication (`Depends(require_auth)`), scopes all DB and
filesystem operations strictly to the signed-in person, enforces per-domain size
caps, strict domain/job_type pairing, and free-space checks, and returns closed
HUD-78 error codes (no raw paths or exception text).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..errors import CodedHTTPException
from ..middleware.rate_limit import hit_user
from ..services import import_jobs as IJ

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/imports", tags=["imports"])

# Cloudflare enforces a 100 MB request ceiling; 32 MB pieces stay safely under it.
IMPORT_CHUNK_SIZE = 32 * 1024 * 1024
MAX_OPTIONS_JSON_BYTES = 8 * 1024
SESSION_TTL = timedelta(hours=6)

_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SAFE_SUFFIX_RE = re.compile(r"^[a-z0-9._-]+$")
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_SESSIONS: set[str] = set()

MAX_DOMAIN_UPLOAD_BYTES: dict[str, int] = {
    "genome": int(os.environ.get("MAX_GENOME_UPLOAD_BYTES", str(8 * 1024**3))),
    "array": 64 * 1024 * 1024,
    "lab": 20 * 1024 * 1024,
    "food": 64 * 1024 * 1024,
    "workouts": 32 * 1024 * 1024,
    "imaging": int(os.environ.get("MAX_IMAGING_UPLOAD_BYTES", str(4 * 1024**3))),
    "depth": 512 * 1024 * 1024,
}

# Allowed per-domain option keys on chunked_start (prevents option smuggling).
_ALLOWED_OPTIONS_BY_DOMAIN: dict[str, frozenset[str]] = {
    "genome": frozenset(),
    "array": frozenset(),
    "lab": frozenset(),
    "food": frozenset({"energy_unit"}),
    "workouts": frozenset({"clear_existing"}),
    "imaging": frozenset({"study_type"}),
    "depth": frozenset(),
}
MAX_CONFIRM_CHOICES = 5000
MAX_FINISH_BODY_BYTES = 4096

# Domains that unpack archives beside the uploaded file need ~2x free disk space.
_ARCHIVE_DOMAINS = frozenset({"genome", "imaging"})


class ChunkedStartRequest(BaseModel):
    domain: str
    filename: str = Field(..., min_length=1, max_length=255)
    size: int
    job_type: Optional[str] = None
    options: dict[str, Any] = Field(default_factory=dict)


class ChunkedFinishRequest(BaseModel):
    secondary_session_id: Optional[str] = None


class ImportConfirmRequest(BaseModel):
    choices: dict[str, Literal["skip", "alongside"]] = Field(default_factory=dict)
    energy_unit: Optional[Literal["kcal", "kJ", "kj"]] = None


def _upload_root() -> Path:
    return Path(os.environ.get("UPLOAD_DIR", "/data/uploads")).resolve()


def _user_upload_dir(user: User) -> Path:
    imports_root = _upload_root() / "imports"
    imports_root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(imports_root, 0o700)
    except OSError:
        pass
    d = imports_root / IJ.user_import_folder_name(user.user_id)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _write_meta_atomic(meta_path: Path, meta: dict[str, Any]) -> None:
    """Atomically write session metadata with mode 0600 so crashes never leave corrupt JSON."""
    tmp = meta_path.with_name(f".{meta_path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(meta).encode())
        os.replace(tmp, meta_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _safe_suffix(filename: str) -> str:
    base = Path(filename).name.lower()
    for multi in (".genome.tar.gz", ".genome.tar", ".genome.zip", ".tar.gz", ".vcf.gz", ".bed.gz"):
        if base.endswith(multi):
            return multi
    suf = Path(base).suffix
    if suf and len(suf) <= 16 and _SAFE_SUFFIX_RE.match(suf):
        return suf
    return ".bin"


def _clean_display_filename(filename: str) -> str:
    base = Path(filename).name.strip()
    if not base or base in (".", ".."):
        return f"upload{_safe_suffix(filename)}"
    return base[:255]


def _session_paths(user: User, session_id: str) -> tuple[Path, Path]:
    if not _SESSION_ID_RE.match(session_id):
        raise CodedHTTPException(status_code=404, code="upload_interrupted", detail="Upload session not found.")
    user_dir = _user_upload_dir(user)
    return user_dir / f"chunk_{session_id}.part", user_dir / f"chunk_{session_id}.meta.json"


def _load_session(user: User, session_id: str) -> tuple[dict[str, Any], Path, Path]:
    part, meta_path = _session_paths(user, session_id)
    if not meta_path.is_file() or not part.is_file():
        raise CodedHTTPException(status_code=404, code="upload_interrupted", detail="Upload session not found.")
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        raise CodedHTTPException(status_code=404, code="upload_interrupted", detail="Upload session not found.")
    if str(meta.get("user_id")) != str(user.user_id):
        raise CodedHTTPException(status_code=404, code="upload_interrupted", detail="Upload session not found.")
    return meta, part, meta_path


def _acquire_session_lock(session_id: str) -> None:
    if not _SESSION_ID_RE.match(session_id):
        raise CodedHTTPException(status_code=404, code="upload_interrupted", detail="Upload session not found.")
    with _INFLIGHT_LOCK:
        if session_id in _INFLIGHT_SESSIONS:
            raise CodedHTTPException(
                status_code=409,
                code="busy",
                detail={"message": "Another request is already modifying this upload session."},
            )
        _INFLIGHT_SESSIONS.add(session_id)


def _release_session_lock(session_id: str) -> None:
    with _INFLIGHT_LOCK:
        _INFLIGHT_SESSIONS.discard(session_id)


def _sweep_stale_sessions(user_dir: Path) -> int:
    cutoff = datetime.now(timezone.utc) - SESSION_TTL
    cutoff_ts = cutoff.timestamp()
    removed = 0
    try:
        metas = list(user_dir.glob("chunk_*.meta.json"))
    except OSError:
        return 0
    for meta_path in metas:
        if meta_path.is_symlink():
            continue
        expired = False
        try:
            meta = json.loads(meta_path.read_text())
            created = datetime.fromisoformat(meta["created_at"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            expired = created < cutoff
        except (OSError, ValueError, KeyError, TypeError):
            try:
                expired = meta_path.stat().st_mtime < cutoff_ts
            except OSError:
                expired = False
        if not expired:
            continue
        part = meta_path.with_name(meta_path.name.replace(".meta.json", ".part"))
        part.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        removed += 1
    return removed


def _refuse_without_room(user_dir: Path, size: int, domain: str) -> None:
    needed = size * (2 if domain in _ARCHIVE_DOMAINS else 1)
    free = shutil.disk_usage(user_dir).free
    if free < needed:
        logger.warning("imports chunked: insufficient disk space (%d MB free, %d MB needed)",
                       free // (1024**2), needed // (1024**2))
        raise CodedHTTPException(status_code=507, code="no_room", detail=IJ.error_text_for("no_room"))


@router.get("")
def list_imports(
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(require_auth),
):
    """Unified active + recent import feed across all domains for the current user."""
    uid = int(user.user_id)
    with get_db_context() as conn:
        items = IJ.list_unified_imports(conn, uid, limit=limit)
    active_count = sum(1 for item in items if item["status"] in IJ.ACTIVE_STATUSES)
    return {"imports": items, "active_count": active_count}


@router.get("/{job_id}")
def get_import(
    job_id: str,
    user: User = Depends(require_auth),
):
    """Fetch one import job for the current user."""
    uid = int(user.user_id)
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Import job not found")
    return IJ.serialize_import_job(row)


@router.post("/{job_id}/cancel")
def cancel_import(
    job_id: str,
    user: User = Depends(require_auth),
):
    """Cooperatively cancel an active import job and clean up its temp files."""
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/imports/cancel")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many cancel requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    uid = int(user.user_id)
    with get_db_context() as conn:
        job = IJ.request_cancel(conn, uid, job_id)
        if job is not None:
            conn.commit()
    if job is None:
        raise HTTPException(status_code=404, detail="Import job not found")
    return job


@router.post("/{job_id}/retry")
def retry_import(
    job_id: str,
    user: User = Depends(require_auth),
):
    """Re-queue a failed import job from its last checkpointed stage."""
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/imports/retry")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many retry requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    uid = int(user.user_id)
    with get_db_context() as conn:
        job, err = IJ.request_retry(conn, uid, job_id)
        if err is None:
            conn.commit()
    if err == "not_found":
        raise HTTPException(status_code=404, detail="Import job not found")
    if err == "not_failed":
        raise CodedHTTPException(status_code=409, code="busy", detail="Only failed imports can be retried.")
    if err == "file_expired":
        raise CodedHTTPException(status_code=410, code="file_expired", detail=IJ.error_text_for("file_expired"))
    return job


@router.post("/{job_id}/confirm")
def confirm_import(
    job_id: str,
    body: ImportConfirmRequest,
    user: User = Depends(require_auth),
):
    """Confirm an `awaiting_confirmation` import (e.g. food export preview) and enqueue import."""
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/imports/confirm")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many confirm requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    if len(body.choices) > MAX_CONFIRM_CHOICES:
        raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))
    # Validate date keys to YYYY-MM-DD (defense-in-depth, matches food_import.py).
    clean_choices: dict[str, str] = {}
    for k, v in body.choices.items():
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", k):
            clean_choices[k] = v
    if len(json.dumps({"choices": clean_choices, "energy_unit": body.energy_unit}).encode()) > MAX_OPTIONS_JSON_BYTES:
        raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))
    uid = int(user.user_id)
    with get_db_context() as conn:
        job, err = IJ.confirm_import_job(
            conn, uid, job_id,
            choices=clean_choices,
            energy_unit=body.energy_unit,
        )
        if err is None:
            conn.commit()
    if err == "not_found":
        raise HTTPException(status_code=404, detail="Import job not found")
    if err == "not_awaiting":
        raise CodedHTTPException(status_code=409, code="busy", detail="This import is not awaiting confirmation.")
    if err == "file_expired":
        raise CodedHTTPException(status_code=410, code="file_expired", detail=IJ.error_text_for("file_expired"))
    return job


@router.post("/chunked")
async def chunked_start(
    body: ChunkedStartRequest,
    user: User = Depends(require_auth),
):
    """Open a chunked upload session for any supported domain."""
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/imports/chunked")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many uploads in the last hour. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    domain = body.domain.strip().lower()
    if domain not in IJ.DOMAINS:
        raise CodedHTTPException(status_code=400, code="unsupported_format", detail=IJ.error_text_for("unsupported_format"))
    if body.size <= 0:
        raise CodedHTTPException(status_code=400, code="empty_file", detail=IJ.error_text_for("empty_file"))
    max_bytes = MAX_DOMAIN_UPLOAD_BYTES[domain]
    if body.size > max_bytes:
        raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))

    if body.job_type:
        job_type = body.job_type.strip().lower()
    elif domain == "genome" and body.filename.lower().endswith((".vcf", ".vcf.gz")):
        job_type = "vcf"
    else:
        job_type = IJ.DEFAULT_JOB_TYPE_FOR_DOMAIN[domain]
    if job_type not in IJ.ALLOWED_JOB_TYPES_BY_DOMAIN[domain]:
        raise CodedHTTPException(status_code=400, code="unsupported_format", detail=IJ.error_text_for("unsupported_format"))

    if len(json.dumps(body.options).encode()) > MAX_OPTIONS_JSON_BYTES:
        raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))
    allowed_keys = _ALLOWED_OPTIONS_BY_DOMAIN.get(domain, frozenset())
    clean_options: dict[str, Any] = {}
    for k, v in (body.options or {}).items():
        if k not in allowed_keys:
            continue
        if k == "energy_unit":
            if isinstance(v, str) and v.lower() in ("kcal", "kj"):
                clean_options[k] = v.lower()
        elif k == "clear_existing":
            clean_options[k] = bool(v)
        elif k == "study_type":
            if isinstance(v, str) and v.lower() in ("ct", "mri", "xray", "ultrasound", "dexa", "other"):
                clean_options[k] = v.lower()

    clean_name = _clean_display_filename(body.filename)

    def _open_session():
        user_dir = _user_upload_dir(user)
        _sweep_stale_sessions(user_dir)
        _refuse_without_room(user_dir, body.size, domain)

        session_id = uuid.uuid4().hex
        part, meta_path = _session_paths(user, session_id)
        part.touch(mode=0o600, exist_ok=False)
        meta = {
            "user_id": str(user.user_id),
            "domain": domain,
            "job_type": job_type,
            "filename": clean_name,
            "suffix": _safe_suffix(clean_name),
            "size": body.size,
            "options": clean_options,
            "received": 0,
            "created_at": IJ.utcnow_iso(),
        }
        _write_meta_atomic(meta_path, meta)
        return {"session_id": session_id, "chunk_size": IMPORT_CHUNK_SIZE, "received": 0}

    return await run_in_threadpool(_open_session)


_WRITE_FLUSH_BYTES = 1024 * 1024  # 1 MiB coalesced write buffer for off-loop disk flushes (HUD-524)


@router.put("/chunked/{session_id}")
async def chunked_put(
    session_id: str,
    request: Request,
    offset: int = Query(..., ge=0),
    user: User = Depends(require_auth),
):
    """Append one positioned piece to an open chunked upload session."""
    _acquire_session_lock(session_id)
    try:
        meta, part, meta_path = await run_in_threadpool(_load_session, user, session_id)
        received = int(meta["received"])
        if offset != received:
            raise CodedHTTPException(status_code=409, code="offset_mismatch", detail={"received": received})
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > IMPORT_CHUNK_SIZE:
            raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))

        written = 0
        buf = bytearray()

        def _open_and_seek():
            fh = open(part, "r+b")
            fh.truncate(received)
            fh.seek(received)
            return fh

        def _flush_buf(fh, data: bytes):
            fh.write(data)

        def _rollback_and_close(fh):
            try:
                fh.truncate(received)
            finally:
                fh.close()

        f = await run_in_threadpool(_open_and_seek)
        try:
            async for chunk in request.stream():
                if written + len(chunk) > IMPORT_CHUNK_SIZE:
                    raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))
                if received + written + len(chunk) > int(meta["size"]):
                    raise CodedHTTPException(
                        status_code=400, code="upload_interrupted", detail=IJ.error_text_for("upload_interrupted")
                    )
                buf.extend(chunk)
                written += len(chunk)
                if len(buf) >= _WRITE_FLUSH_BYTES:
                    await run_in_threadpool(_flush_buf, f, bytes(buf))
                    buf.clear()
            if buf:
                await run_in_threadpool(_flush_buf, f, bytes(buf))
                buf.clear()
        except Exception:
            await run_in_threadpool(_rollback_and_close, f)
            raise
        await run_in_threadpool(f.close)

        meta["received"] = received + written
        await run_in_threadpool(_write_meta_atomic, meta_path, meta)
        return {"received": meta["received"], "size": meta["size"]}
    finally:
        _release_session_lock(session_id)


@router.post("/chunked/{session_id}/finish", status_code=202)
async def chunked_finish(
    session_id: str,
    request: Request,
    user: User = Depends(require_auth),
):
    """Finalize the uploaded bytes and enqueue an async `import_jobs` row immediately.

    Optionally accepts JSON `{ "secondary_session_id": "..." }` to pair two
    uploaded sessions into one job (e.g. imaging DICOM ZIP + radiology report PDF).
    Does NOT synchronously hash multi-GB files on the HTTP thread so proxy
    timeouts (e.g. Cloudflare 524) never interrupt completion; the worker
    verifies and hashes asynchronously in the `verify` stage.
    """
    secondary_sid: Optional[str] = None
    raw_body = await request.body()
    if len(raw_body) > MAX_FINISH_BODY_BYTES:
        raise CodedHTTPException(status_code=413, code="too_large", detail=IJ.error_text_for("too_large"))
    if raw_body:
        try:
            parsed = ChunkedFinishRequest.model_validate(json.loads(raw_body))
            secondary_sid = parsed.secondary_session_id
        except Exception:
            raise CodedHTTPException(status_code=400, code="malformed_input", detail="Invalid finish payload.")
    if secondary_sid == session_id:
        raise CodedHTTPException(status_code=400, code="malformed_input", detail="Secondary session cannot match primary.")

    def _finalize_sync():
        # Acquire session locks in deterministic sorted order to prevent deadlocks.
        lock_ids = sorted({session_id, secondary_sid}) if secondary_sid else [session_id]
        acquired: list[str] = []
        try:
            for lid in lock_ids:
                _acquire_session_lock(lid)
                acquired.append(lid)

            meta, part, meta_path = _load_session(user, session_id)
            expected_size = int(meta["size"])
            actual_size = part.stat().st_size
            if actual_size < int(meta["received"]):
                meta["received"] = actual_size
                _write_meta_atomic(meta_path, meta)
            if int(meta["received"]) != expected_size or actual_size != expected_size:
                raise CodedHTTPException(
                    status_code=400,
                    code="upload_interrupted",
                    detail={"message": "Upload is incomplete.", "received": meta["received"], "size": expected_size},
                )

            sec_meta: Optional[dict[str, Any]] = None
            sec_part: Optional[Path] = None
            sec_meta_path: Optional[Path] = None
            if secondary_sid:
                if meta.get("domain") != "imaging":
                    raise CodedHTTPException(
                        status_code=400, code="unsupported_format",
                        detail="Paired uploads are only supported for imaging studies.",
                    )
                sec_meta, sec_part, sec_meta_path = _load_session(user, secondary_sid)
                if sec_meta.get("domain") != meta.get("domain"):
                    raise CodedHTTPException(
                        status_code=400, code="unsupported_format",
                        detail="Paired files must belong to the same import domain.",
                    )
                sec_exp = int(sec_meta["size"])
                sec_act = sec_part.stat().st_size
                if sec_act < int(sec_meta["received"]):
                    sec_meta["received"] = sec_act
                    _write_meta_atomic(sec_meta_path, sec_meta)
                if int(sec_meta["received"]) != sec_exp or sec_act != sec_exp:
                    raise CodedHTTPException(
                        status_code=400,
                        code="upload_interrupted",
                        detail={"message": "Secondary upload is incomplete.", "received": sec_meta["received"], "size": sec_exp},
                    )

            final_path: Optional[Path] = None
            sec_final_path: Optional[Path] = None
            uid = int(user.user_id)
            try:
                final_path = part.with_name(f"import_{session_id}{meta['suffix']}")
                part.rename(final_path)
                os.chmod(final_path, 0o600)
                meta_path.unlink(missing_ok=True)

                if secondary_sid and sec_meta and sec_part and sec_meta_path:
                    sec_final_path = sec_part.with_name(f"import_{secondary_sid}{sec_meta['suffix']}")
                    sec_part.rename(sec_final_path)
                    os.chmod(sec_final_path, 0o600)
                    sec_meta_path.unlink(missing_ok=True)

                with get_db_context() as conn:
                    job_id = IJ.create_import_job(
                        conn,
                        user_id=uid,
                        domain=meta["domain"],
                        job_type=meta["job_type"],
                        filename=meta["filename"],
                        file_path=str(final_path),
                        secondary_filename=sec_meta["filename"] if sec_meta else None,
                        secondary_file_path=str(sec_final_path) if sec_final_path else None,
                        options=meta.get("options") or {},
                    )
                    conn.commit()
                    row = conn.execute(
                        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
                        (job_id, uid),
                    ).fetchone()
                    return IJ.serialize_import_job(row)
            except Exception as exc:
                if final_path is not None:
                    final_path.unlink(missing_ok=True)
                if sec_final_path is not None:
                    sec_final_path.unlink(missing_ok=True)
                logger.warning("imports chunked finish: enqueue failed (%s)", type(exc).__name__)
                raise CodedHTTPException(status_code=500, code="error", detail=IJ.error_text_for("error"))
        finally:
            for lid in reversed(acquired):
                _release_session_lock(lid)

    return await run_in_threadpool(_finalize_sync)


@router.delete("/chunked/{session_id}")
async def chunked_abort(
    session_id: str,
    user: User = Depends(require_auth),
):
    """Abort an in-progress chunked upload session and delete its temp files."""
    def _abort_sync():
        _acquire_session_lock(session_id)
        try:
            _, part, meta_path = _load_session(user, session_id)
            part.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            return {"success": True}
        finally:
            _release_session_lock(session_id)

    return await run_in_threadpool(_abort_sync)
