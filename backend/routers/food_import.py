"""Nutrition file imports: MyFitnessPal, Cronometer, MacroFactor (HUD-27 §4–§5).

    GET    /api/food/import/vendors          which apps this person can import from
    POST   /api/food/import                  upload → a job (or "Already imported.")
    GET    /api/food/import/{job}            state; the preview once it's read
    POST   /api/food/import/{job}/confirm    import, with per-day conflict choices
    DELETE /api/food/import/{job}            cancel a job that hasn't imported
    GET    /api/food/imports                 past imports
    DELETE /api/food/imports/{id}            "Delete this import"

The job is a `nutrition_imports` row (its `job_id` is the uuid handed out).
The upload is held on the volume as an owner-only file named by that uuid
until the job ends: deleted at every terminal state, abandoned previews
after 30 minutes, and jobs a restart interrupted are failed with theirs
(N-L3, D1, S3). One live job per person (S1); at most two parses at once
across the server; the upload route is rate-limited in
middleware/rate_limit.py. A person with no vendor open to them gets a 404
before anything is read (S2). Nothing parsed is persisted before Import:
the preview is computed from the held file and kept in memory only, and
Import re-parses the file.

Every refusal is a fixed string from §4 plus counts (N-P4). Another
person's job or import is a 404 (N-C5). Analytics events carry enums only
(N-L2).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import db_context

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/food", tags=["food-import"])

MAX_BYTES = 32 * 1024 * 1024
ABANDON_SECONDS = 30 * 60          # a preview nobody confirmed
STALE_READING_SECONDS = 10 * 60    # parse budget is 120 s; a reading job this old was interrupted
STALE_IMPORTING_SECONDS = 30 * 60
SWEEP_INTERVAL_SECONDS = 5 * 60
LIVE = ("reading", "preview", "importing")
TERMINAL = ("done", "failed", "cancelled", "deleted")
FAILED_COPY = "This file couldn't be imported."
INTERRUPTED_COPY = "This import was interrupted. Upload the file again."
ALREADY = "Already imported."

# At most two parses at once across the server (S1): each may hold up to
# 64 MB decompressed and 120 s of CPU.
_PARSE_SLOTS = threading.BoundedSemaphore(2)

# A parse waiting for a slot holds a thread from the shared request pool
# (background tasks run there too), so the wait is bounded: two running and
# eight waiting, then refuse at once (HUD-82). Without the bound, a burst of
# uploads fills the pool and unrelated API requests stall behind it.
PARSE_QUEUE_LIMIT = 10


class _ParseGate:
    def __init__(self, limit: int):
        self.limit = limit
        self.active = 0                 # running + waiting for a slot
        self._lock = threading.Lock()

    def full(self) -> bool:
        with self._lock:
            return self.active >= self.limit

    @contextmanager
    def admit(self):
        with self._lock:
            if self.active >= self.limit:
                from ..services.imports.nutrition.errors import fail
                raise fail("server_busy")
            self.active += 1
        try:
            yield
        finally:
            with self._lock:
                self.active -= 1


_PARSE_GATE = _ParseGate(PARSE_QUEUE_LIMIT)

# job_id → preview dict. Memory only: a restart recomputes it from the held
# file, and nothing staged is ever written to the database.
_PREVIEWS: dict[str, dict] = {}
_PREVIEW_LOCK = threading.Lock()


def _upload_path(user: User, job_id: str) -> Path:
    from .upload import _ensure_upload_dir
    uuid.UUID(job_id)                       # a uuid, or ValueError: never a path piece
    return _ensure_upload_dir(user.email) / f"nutrition_{job_id}.upload"


def _available(user: User) -> set:
    """Vendors anyone may import from: all of them, minus the kill switch."""
    from ..services.imports.nutrition import DISABLED_VENDORS, FORMATS
    return set(FORMATS) - set(DISABLED_VENDORS)


def _vendor_allowed(user: User, vendor: Optional[str]) -> bool:
    return vendor in _available(user)


def _ctx(user_id: int, options: Optional[dict] = None, providers: Optional[dict] = None):
    from ..services.imports.contract import ImportContext
    return ImportContext(user_id=int(user_id), filename="upload", now=datetime.now(),
                         options=options or {}, providers=providers or {})


def _parse(path: Path, user_id: int):
    from ..services.imports import nutrition as N
    with _PARSE_GATE.admit(), _PARSE_SLOTS:
        # preview: a guessed energy unit is asked about, not refused (HUD-78).
        return N.parse(path, _ctx(user_id, options={"preview": True}))


def _parse_confirmed(path: Path, user_id: int, energy_unit: Optional[str] = None):
    """The re-parse after the person said yes. It takes a slot but skips the
    queue bound: refusing here would throw away an import they confirmed, and
    one live job per person already bounds how many of these can wait."""
    from ..services.imports import nutrition as N
    with _PARSE_SLOTS:
        return N.parse(path, _ctx(user_id, options={"energy_unit": energy_unit} if energy_unit else None))


def energy_unit_source(detected: dict) -> str:
    """The preview's `energy_unit_source` (HUD-78): "default" when any table's
    unit was a guess (the "kcal or kJ?" question applies), "labeled" when
    every table's header named it, else "detected" (from the ratio to the
    macros)."""
    sources = set(detected.get("energy_unit_sources") or [detected.get("energy_unit_source")])
    if "default" in sources:
        return "default"
    if sources == {"header"}:
        return "labeled"
    return "detected"


# Preview rebuilds in flight (job ids). After a reload the preview cache is
# empty, and every poll would otherwise start its own parse of the same file.
_REBUILDING: set[str] = set()


def _detect(path: Path) -> Optional[str]:
    from ..services.imports import nutrition as N
    with _PARSE_GATE.admit(), _PARSE_SLOTS:
        return N.detect(path, b"")


def _job(conn, user: User, job_id: str):
    try:
        uuid.UUID(job_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Not found")
    row = conn.execute("SELECT * FROM nutrition_imports WHERE job_id = ? AND user_id = ?",
                       (job_id, user.user_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    return row


def _set(job_id: str, user_id: int, *, only_if: Optional[tuple] = None, **cols) -> bool:
    """Update the job; with `only_if`, only while its status is one of
    those. Returns whether a row changed."""
    cols["updated_at"] = datetime.now()
    sets = ", ".join(f"{k} = ?" for k in cols)
    where, params = "job_id = ? AND user_id = ?", [job_id, user_id]
    if only_if:
        where += " AND status IN (" + ", ".join("?" for _ in only_if) + ")"
        params += list(only_if)
    with get_db_context() as conn:
        hit = conn.execute(f"UPDATE nutrition_imports SET {sets} WHERE {where} RETURNING job_id",
                           (*cols.values(), *params)).fetchall()
        conn.commit()
    return bool(hit)


def _discard(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("nutrition import: could not remove an upload")


def _message(code: Optional[str], vendor: Optional[str] = None) -> str:
    from ..services.imports.nutrition import COPY, VENDOR_LABEL
    if code == "vendor_unavailable":
        return COPY[code].format(vendor=VENDOR_LABEL.get(vendor, "These"))
    if code == "interrupted":
        return INTERRUPTED_COPY
    if code in COPY and "{" not in COPY[code]:
        return COPY[code]
    return FAILED_COPY


def _fail(job_id: str, user_id: int, path: Path, code: str, vendor=None, container=None,
          message: Optional[str] = None, only_if: Optional[tuple] = LIVE) -> None:
    """`message` is an importer refusal's own text: a fixed sentence from
    §4 plus counts (contract.ImportError guarantees it), never file content."""
    from ..services import funnel
    try:
        _set(job_id, user_id, only_if=only_if, status="failed", error_code=code,
             error_message=(message or _message(code, vendor))[:300])
    except Exception:  # noqa: BLE001
        logger.warning("nutrition import: could not record a failure")
    _discard(path)
    with _PREVIEW_LOCK:
        _PREVIEWS.pop(job_id, None)
    funnel.nutrition_import_event(user_id, "nutrition_import_failed", vendor=vendor,
                                  container=container, reason=code)


# ---------------------------------------------------------------- preview --

def _build_preview(user: User, job_id: str, path: Path) -> dict:
    """Parse the held file and compute the preview. Raises the importer's
    ImportError on a refusal."""
    from ..services.imports.nutrition import LABELS, VENDOR_LABEL
    from ..services.imports.nutrition.load import conflicts_for
    result = _parse(path, user.user_id)
    d = result.summary.detected
    with get_db_context() as conn:
        conflicts = conflicts_for(conn, int(user.user_id), result)
    preview = {
        "vendor": d["vendor"],
        "vendor_label": VENDOR_LABEL[d["vendor"]],
        "container": d["container"],
        "granularity": d["granularity"],
        "granularity_label": [LABELS["granularity"][g] for g in d["granularity"]],
        "date_from": d["date_from"],
        "date_to": d["date_to"],
        "days": d["days"],
        "rows": result.summary.stored,
        "skipped": dict(result.summary.skipped),
        "energy_unit": d["energy_unit"],
        # HUD-78: whether the unit was labeled, detected or a guess, and the
        # median day as read in kcal, for the "kcal or kJ?" question.
        "energy_unit_source": energy_unit_source(d),
        "median_day_kcal": d.get("median_day_kcal"),
        "conflicts": conflicts,
        "conflicts_message": LABELS["conflicts"].format(n=len(conflicts)) if conflicts else None,
        "file_sha256": d.get("file_sha256"),
    }
    with _PREVIEW_LOCK:
        _PREVIEWS[job_id] = preview
    return preview


def _read_job(job_id: str, user: User, path: Path) -> None:
    """Background: name the vendor first (so the job says what it's reading,
    and a gated vendor is refused by name, never as "not an export"), then
    read the upload into a preview, or fail the job."""
    from ..services import funnel
    from ..services.imports.contract import ImportError as ContractError
    try:
        vendor = _detect(path)
    except Exception:  # noqa: BLE001 — detect never raises; belt and braces
        vendor = None
    if vendor:
        if not _vendor_allowed(user, vendor):
            _fail(job_id, user.user_id, path, "vendor_unavailable", vendor=vendor)
            return
        _set(job_id, user.user_id, only_if=("reading",), vendor=vendor)
    try:
        preview = _build_preview(user, job_id, path)
    except ContractError as e:
        _fail(job_id, user.user_id, path, getattr(e, "code", "error"), vendor=vendor, message=str(e))
        return
    except Exception as e:  # noqa: BLE001
        logger.warning("nutrition import: read failed (%s)", type(e).__name__)
        _fail(job_id, user.user_id, path, "error", vendor=vendor)
        return
    vendor, container = preview["vendor"], preview["container"]
    if not _vendor_allowed(user, vendor):
        _fail(job_id, user.user_id, path, "vendor_unavailable", vendor=vendor, container=container)
        return
    if not _set(job_id, user.user_id, only_if=("reading",), status="preview", vendor=vendor,
                container=container):
        # Cancelled or swept while it was being read.
        _discard(path)
        with _PREVIEW_LOCK:
            _PREVIEWS.pop(job_id, None)
        return
    funnel.nutrition_import_event(user.user_id, "nutrition_import_started", vendor=vendor,
                                  container=container)


def _import_job(job_id: str, import_id: int, user: User, path: Path, choices: dict,
                energy_unit: Optional[str] = None) -> None:
    """Background: re-parse the held file (N-L3) and load it."""
    from ..services import funnel
    from ..services.imports import nutrition as N
    from ..services.imports.contract import ImportError as ContractError, WouldOverwrite
    from ..services.imports.nutrition.load import production_wall_time
    vendor = container = None
    try:
        result = _parse_confirmed(path, user.user_id, energy_unit)
        vendor = result.summary.detected.get("vendor")
        container = result.summary.detected.get("container")
        ctx = _ctx(user.user_id, options={"import_id": import_id, "choices": choices},
                   providers={"wall_time": production_wall_time(int(user.user_id))})
        summary = N.load(None, result, ctx)
    except WouldOverwrite:
        _set(job_id, user.user_id, only_if=("importing",), status="cancelled", error_code="duplicate")
        _discard(path)
        funnel.nutrition_import_event(user.user_id, "nutrition_import_duplicate", vendor=vendor,
                                      container=container)
        return
    except ContractError as e:
        _fail(job_id, user.user_id, path, getattr(e, "code", "error"), vendor, container, message=str(e))
        return
    except Exception as e:  # noqa: BLE001
        logger.warning("nutrition import: load failed (%s)", type(e).__name__)
        _fail(job_id, user.user_id, path, "error", vendor, container)
        return
    finally:
        with _PREVIEW_LOCK:
            _PREVIEWS.pop(job_id, None)
    _discard(path)
    funnel.nutrition_import_event(
        user.user_id, "nutrition_import_completed", vendor=vendor, container=container,
        rows_bucket=funnel.count_bucket(summary.stored),
        days_bucket=funnel.count_bucket(summary.detected.get("days_imported") or 0),
        blanked_bucket=funnel.count_bucket(summary.detected.get("blanked_fields") or 0),
        conflicts=bool(summary.detected.get("days_skipped_conflict")))


# ---------------------------------------------------------------- sweeps --

def _age(ts, now: float) -> float:
    if ts is None:
        return float("inf")
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return float("inf")
    return now - ts.timestamp() if hasattr(ts, "timestamp") else float("inf")


def sweep_abandoned(now: Optional[float] = None, *, startup: bool = False) -> int:
    """Enforce the held-upload lifetime, for every person (S3):

    - a preview nobody confirmed for 30 minutes is cancelled;
    - a job still `reading` or `importing` past what a parse or load can
      take was interrupted (a restart, `--reload`) and is failed; at startup
      every such job is, since no worker of this process is running it;
    - each update is guarded by the status it read, and a job's upload is
      deleted only when its update hit a row;
    - any held upload with no live job left is deleted.

    Runs at startup, every few minutes (main.py), and on each upload and
    poll. Returns the number of uploads deleted."""
    from .upload import UPLOAD_DIR
    now = now if now is not None else time.time()
    removed = 0
    live: set = set()
    try:
        with db_context.cross_user("sweep.nutrition"), get_db_context() as conn:
            rows = conn.execute(
                "SELECT job_id, user_id, status, updated_at FROM nutrition_imports "
                "WHERE status IN ('reading', 'preview', 'importing')").fetchall()
            ended = []
            for r in rows:
                age = _age(r["updated_at"], now)
                st = r["status"]
                if st == "preview" and age > ABANDON_SECONDS:
                    new, code = "cancelled", "abandoned"
                elif st == "reading" and (startup or age > STALE_READING_SECONDS):
                    new, code = "failed", "interrupted"
                elif st == "importing" and (startup or age > STALE_IMPORTING_SECONDS):
                    new, code = "failed", "interrupted"
                else:
                    live.add(r["job_id"])
                    continue
                hit = conn.execute(
                    "UPDATE nutrition_imports SET status = ?, error_code = ?, error_message = ?, "
                    "updated_at = ? WHERE job_id = ? AND status = ? RETURNING job_id",
                    (new, code, INTERRUPTED_COPY if new == "failed" else None, datetime.now(),
                     r["job_id"], st)).fetchall()
                if hit:
                    ended.append(r["job_id"])
                else:
                    live.add(r["job_id"])
            conn.commit()
        for job_id in ended:
            with _PREVIEW_LOCK:
                _PREVIEWS.pop(job_id, None)
    except Exception:  # noqa: BLE001 — the table may not exist yet on a fresh boot
        logger.debug("nutrition import sweep: no job table", exc_info=True)
        return 0
    for p in UPLOAD_DIR.glob("*/nutrition_*.upload"):
        job_id = p.name[len("nutrition_"):-len(".upload")]
        if job_id in live:
            continue
        try:
            p.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def _sweep_on_startup() -> None:
    sweep_abandoned(startup=True)


router.add_event_handler("startup", _sweep_on_startup)


# ---------------------------------------------------------------- routes --

class ImportChoices(BaseModel):
    # {"2026-03-04": "alongside"}; any day not named is skipped.
    choices: dict[str, Literal["skip", "alongside"]] = {}
    # HUD-78: the answer to "kcal or kJ?". Applied only when the file didn't
    # say and the ratio couldn't tell; ignored when the file labeled its unit.
    energy_unit: Optional[Literal["kcal", "kJ", "kj"]] = None


@router.get("/import/vendors")
def import_vendors(user: User = Depends(require_auth)):
    """The apps this person can import from, with whether each has been
    checked against a real export."""
    from ..services.imports.nutrition import FORMATS, VENDOR_LABEL, VERIFIED_VENDORS
    open_ = _available(user)
    return {"vendors": [{"vendor": v, "label": VENDOR_LABEL[v], "verified": v in VERIFIED_VENDORS,
                         "available": v in open_} for v in FORMATS]}


@router.post("/import")
async def start_import(request: Request, background_tasks: BackgroundTasks,
                       file: UploadFile = File(...), user: User = Depends(require_auth)):
    """Upload an export. Classified by content, never by name. Returns the
    job to poll, or `duplicate: true` with "Already imported."."""
    from ..services import funnel
    from ..services.imports.nutrition import COPY
    from ..services.imports.nutrition.load import LOCK_NAMESPACE
    from .upload import _create_private
    # S2: nothing is written or read for someone with no vendor open to them.
    if not await run_in_threadpool(_available, user):
        raise HTTPException(status_code=404, detail="Not found")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES + 64 * 1024:
        raise HTTPException(status_code=413, detail=COPY["too_large"])
    await run_in_threadpool(sweep_abandoned)
    if _PARSE_GATE.full():
        # Refuse before the body is stored; the gate in _parse still holds
        # if the queue fills between here and the read.
        raise HTTPException(status_code=503, detail=COPY["server_busy"], headers={"Retry-After": "120"})
    job_id = str(uuid.uuid4())
    path = _upload_path(user, job_id)
    digest = hashlib.sha256()
    total = 0
    try:
        with _create_private(path) as f:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise HTTPException(status_code=413, detail=COPY["too_large"])
                digest.update(chunk)
                f.write(chunk)
    except HTTPException:
        _discard(path)
        raise
    except Exception as e:  # noqa: BLE001
        _discard(path)
        logger.warning("nutrition import: upload failed (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="The upload couldn't be started. Try again.")
    if total == 0:
        _discard(path)
        raise HTTPException(status_code=400, detail=COPY["unsupported_format"])
    sha = digest.hexdigest()

    def record():
        with get_db_context() as conn:
            # One live job per person (S1), decided under the same lock a load takes.
            # A try-lock: if the person's import is loading, they're busy, and
            # waiting on the lock would hold a pool thread for the whole load.
            got = conn.execute("SELECT pg_try_advisory_xact_lock(?, ?) AS ok",
                               (LOCK_NAMESPACE, int(user.user_id))).fetchone()
            if not got or not got["ok"]:
                conn.commit()
                return "busy", None
            dup = conn.execute("SELECT id, vendor, container FROM nutrition_imports "
                               "WHERE user_id = ? AND file_sha256 = ? AND status = 'done' LIMIT 1",
                               (user.user_id, sha)).fetchone()
            if dup:
                conn.commit()
                return "duplicate", dict(dup)
            busy = conn.execute("SELECT id FROM nutrition_imports WHERE user_id = ? "
                                "AND status IN ('reading', 'preview', 'importing') LIMIT 1",
                                (user.user_id,)).fetchone()
            if busy:
                conn.commit()
                return "busy", None
            conn.execute("INSERT INTO nutrition_imports (user_id, job_id, file_sha256, status, updated_at) "
                         "VALUES (?, ?, ?, 'reading', ?)", (user.user_id, job_id, sha, datetime.now()))
            conn.commit()
        return "ok", None

    outcome, dup = await run_in_threadpool(record)
    if outcome == "duplicate":
        _discard(path)
        funnel.nutrition_import_event(user.user_id, "nutrition_import_duplicate",
                                      vendor=dup.get("vendor"), container=dup.get("container"))
        return {"job_id": None, "import_id": dup["id"], "status": "done", "duplicate": True,
                "message": ALREADY}
    if outcome == "busy":
        _discard(path)
        raise HTTPException(status_code=409, detail=COPY["busy"])
    background_tasks.add_task(_read_job, job_id, user, path)
    return {"job_id": job_id, "status": "reading", "duplicate": False}


def _skipped(v) -> dict:
    if isinstance(v, dict):
        return v
    try:
        import json
        out = json.loads(v or "{}")
        return out if isinstance(out, dict) else {}
    except (TypeError, ValueError):
        return {}


@router.get("/import/{job_id}")
async def get_import(job_id: str, user: User = Depends(require_auth)):
    """The job's state. In `preview`, the preview (§4 state 4)."""
    from ..services.imports.contract import ImportError as ContractError
    from ..services.imports.nutrition import VENDOR_LABEL

    def work():
        with get_db_context() as conn:
            _job(conn, user, job_id)              # 404 before anything else
        sweep_abandoned()                          # an interrupted job reads as failed, not forever "reading"
        with get_db_context() as conn:
            row = dict(_job(conn, user, job_id))
        out = {"job_id": job_id, "status": row["status"], "import_id": row["id"],
               "vendor": row.get("vendor"),
               "vendor_label": VENDOR_LABEL.get(row.get("vendor")) if row.get("vendor") else None}
        if row["status"] == "preview":
            with _PREVIEW_LOCK:
                preview = _PREVIEWS.get(job_id)
            if preview is None:
                path = _upload_path(user, job_id)
                if not path.exists():
                    _fail(job_id, user.user_id, path, "interrupted", vendor=row.get("vendor"),
                          only_if=("preview",))
                else:
                    with _PREVIEW_LOCK:
                        mine = job_id not in _REBUILDING
                        if mine:
                            _REBUILDING.add(job_id)
                    if not mine:
                        # Another poll is rebuilding it: report it as still
                        # being read, and let the next poll pick it up.
                        out["status"] = "reading"
                        return out
                    try:
                        preview = _build_preview(user, job_id, path)
                    except ContractError as e:     # S7: a refusal, never a 500
                        if getattr(e, "code", None) == "server_busy":
                            # A full queue isn't the file's fault: keep the
                            # job and its upload, try again on the next poll.
                            out["status"] = "reading"
                            return out
                        _fail(job_id, user.user_id, path, getattr(e, "code", "error"),
                              vendor=row.get("vendor"), message=str(e), only_if=("preview",))
                    except Exception as e:  # noqa: BLE001
                        logger.warning("nutrition import: preview failed (%s)", type(e).__name__)
                        _fail(job_id, user.user_id, path, "error", vendor=row.get("vendor"),
                              only_if=("preview",))
                    finally:
                        with _PREVIEW_LOCK:
                            _REBUILDING.discard(job_id)
            if preview is not None:
                out["preview"] = {k: v for k, v in preview.items() if k != "file_sha256"}
                return out
            with get_db_context() as conn:
                row = dict(_job(conn, user, job_id))
            out["status"] = row["status"]
        if row["status"] == "failed":
            out["error"] = {"code": row.get("error_code") or "error",
                            "message": row.get("error_message") or _message(row.get("error_code"),
                                                                            row.get("vendor"))}
        elif row["status"] == "cancelled" and row.get("error_code") == "duplicate":
            out["message"] = ALREADY
        elif row["status"] == "done":
            out["result"] = {"date_from": str(row["date_from"]) if row.get("date_from") else None,
                             "date_to": str(row["date_to"]) if row.get("date_to") else None,
                             "days_imported": row["days_imported"],
                             "days_skipped_conflict": row["days_skipped_conflict"],
                             "rows_stored": row["rows_stored"],
                             "skipped": _skipped(row.get("skipped"))}
        return out
    return await run_in_threadpool(work)


@router.post("/import/{job_id}/confirm")
async def confirm_import(job_id: str, body: ImportChoices, background_tasks: BackgroundTasks,
                         user: User = Depends(require_auth)):
    """Import the previewed file. Days in `choices` marked "alongside" are
    imported next to what's already logged; every other conflict day is
    skipped."""
    def claim():
        with get_db_context() as conn:
            row = _job(conn, user, job_id)
            # S2: the gate again, in case the flag changed since the upload.
            if not _vendor_allowed(user, row.get("vendor")):
                raise HTTPException(status_code=404, detail="Not found")
            if row["status"] != "preview":
                raise HTTPException(status_code=409, detail="This import isn't waiting to be confirmed.")
            hit = conn.execute("UPDATE nutrition_imports SET status = 'importing', updated_at = ? "
                               "WHERE job_id = ? AND user_id = ? AND status = 'preview' RETURNING id",
                               (datetime.now(), job_id, user.user_id)).fetchall()
            conn.commit()
            if not hit:
                raise HTTPException(status_code=409, detail="This import isn't waiting to be confirmed.")
            return row["id"], row.get("vendor")
    import_id, vendor = await run_in_threadpool(claim)
    path = _upload_path(user, job_id)
    if not path.exists():
        await run_in_threadpool(_fail, job_id, user.user_id, path, "interrupted", vendor)
        raise HTTPException(status_code=410, detail=INTERRUPTED_COPY)
    choices = {k[:10]: v for k, v in (body.choices or {}).items()}
    energy_unit = body.energy_unit.lower() if body.energy_unit else None
    background_tasks.add_task(_import_job, job_id, import_id, user, path, choices, energy_unit)
    return {"job_id": job_id, "status": "importing"}


@router.delete("/import/{job_id}")
async def cancel_import(job_id: str, user: User = Depends(require_auth)):
    """Cancel a job that hasn't imported; its upload is deleted."""
    def work():
        with get_db_context() as conn:
            row = _job(conn, user, job_id)
            if row["status"] not in ("reading", "preview"):
                raise HTTPException(status_code=409, detail="This import can't be cancelled.")
        if _set(job_id, user.user_id, only_if=("reading", "preview"), status="cancelled"):
            _discard(_upload_path(user, job_id))
            with _PREVIEW_LOCK:
                _PREVIEWS.pop(job_id, None)
            return {"job_id": job_id, "status": "cancelled"}
        raise HTTPException(status_code=409, detail="This import can't be cancelled.")
    return await run_in_threadpool(work)


@router.get("/imports")
def list_imports(user: User = Depends(require_auth)):
    """Past imports (§4 state 9): vendor, range, day count, date."""
    from ..services.imports.nutrition import VENDOR_LABEL
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT id, vendor, container, date_from, date_to, days_imported,
                   days_skipped_conflict, rows_stored, skipped, created_at
            FROM nutrition_imports WHERE user_id = ? AND status = 'done'
            ORDER BY created_at DESC LIMIT 200
        """, (user.user_id,)).fetchall()
    return {"imports": [{
        "id": r["id"], "vendor": r["vendor"], "vendor_label": VENDOR_LABEL.get(r["vendor"], r["vendor"]),
        "container": r["container"],
        "date_from": str(r["date_from"]) if r["date_from"] else None,
        "date_to": str(r["date_to"]) if r["date_to"] else None,
        "days_imported": r["days_imported"], "days_skipped_conflict": r["days_skipped_conflict"],
        "rows_stored": r["rows_stored"], "skipped": _skipped(r["skipped"]),
        "imported_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else r["created_at"],
    } for r in rows]}


@router.delete("/imports/{import_id}")
def delete_import(import_id: int, user: User = Depends(require_auth)):
    """Remove exactly this import's rows and day records. Rows logged here,
    and other imports, are untouched; nothing is tombstoned."""
    from ..services.imports.nutrition import COPY
    from ..services.imports.nutrition.load import Locked, delete_import as _delete
    with get_db_context() as conn:
        try:
            out = _delete(conn, int(user.user_id), import_id)
        except Locked:
            conn.rollback()
            raise HTTPException(status_code=409, detail=COPY["busy"])
        if out is None:
            raise HTTPException(status_code=404, detail="Not found")
        conn.commit()
    return {"status": "deleted", **out}
