"""Standalone OS worker process for unified async `import_jobs` (HUD-513 / HUD-514).

Runs alongside `uvicorn` inside the app container (started by `scripts/start.sh`)
so hot reloads of the web process never kill active imports.

Tenancy & deploy safety:
- Uses `db_context.cross_user("sweep.import_worker")` ONLY to claim the next
  queued job (`LIMIT 1 FOR UPDATE SKIP LOCKED` on Postgres), heal stale
  heartbeats, and sweep expired failed temp files.
- Immediately enters `db_context.as_user(user_id)` before running any domain
  handler so every read and write runs under the owning person's RLS context.
- Registers `background_work.register_process(f"import-{job_id}")` while a job
  runs so `/health` reports `background_busy: true` and `scripts/ship.py` waits
  before triggering a full Docker deploy.
- Installs `secret_scrub.install_log_scrubbing()` at startup so stderr logs
  never emit unscrubbed tokens, DB URIs, or emails (HUD-108/111/443).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..database import get_db_context
from ..services import background_work, db_context, secret_scrub
from ..services import import_jobs as IJ

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = float(os.environ.get("IMPORT_WORKER_POLL_S", "1.0"))
SWEEP_INTERVAL_S = float(os.environ.get("IMPORT_WORKER_SWEEP_S", "300.0"))
RELOAD_CHECK_INTERVAL_S = float(os.environ.get("IMPORT_WORKER_RELOAD_CHECK_S", "15.0"))
CHUNK_SESSION_TTL = timedelta(hours=6)


def _read_git_head(repo_root: Path) -> Optional[str]:
    """Read the checked-out commit SHA without spawning git or touching index.lock."""
    try:
        head_file = repo_root / ".git" / "HEAD"
        if not head_file.is_file():
            return None
        raw = head_file.read_text(encoding="utf-8").strip()
        if raw.startswith("ref: "):
            ref_path = repo_root / ".git" / raw[5:].strip()
            if ref_path.is_file():
                return ref_path.read_text(encoding="utf-8").strip()[:40]
            packed = repo_root / ".git" / "packed-refs"
            if packed.is_file():
                target = raw[5:].strip()
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if not line or line.startswith("#") or line.startswith("^"):
                        continue
                    parts = line.split(" ", 1)
                    if len(parts) == 2 and parts[1].strip() == target:
                        return parts[0].strip()[:40]
            return None
        return raw[:40] if len(raw) >= 7 else None
    except OSError:
        return None


class JobCanceled(BaseException):
    """Raised when a running job observes `cancel_requested = TRUE`.

    Inherits from `BaseException` (like `KeyboardInterrupt`) so domain services'
    broad `except Exception:` handlers cannot accidentally swallow cooperative
    cancellation while `finally:` cleanup blocks still execute normally.
    """


class ImportHandlerError(Exception):
    """Coded domain failure whose `error_code` maps strictly to closed HUD-78 copy."""

    def __init__(self, error_code: str):
        super().__init__(error_code)
        self.error_code = error_code if error_code in IJ.IMPORT_ERRORS else "error"


@dataclass
class ImportJobContext:
    job_id: str
    user_id: int
    domain: str
    job_type: str
    filename: str
    file_path: Optional[Path]
    secondary_filename: Optional[str]
    secondary_file_path: Optional[Path]
    options: dict[str, Any]
    checkpoint: dict[str, Any]
    _finished: bool = False

    def completed_stages(self) -> set[str]:
        return set(self.checkpoint.get("completed_stages") or [])

    def check_canceled(self) -> None:
        with get_db_context() as conn:
            if IJ.is_cancel_requested(conn, self.job_id):
                raise JobCanceled()

    def stage(
        self,
        stage_key: str,
        *,
        status: str,
        detail: Optional[str] = None,
        current: Optional[int] = None,
        total: Optional[int] = None,
        checkpoint_patch: Optional[dict[str, Any]] = None,
        data_ready: bool = False,
        status_line: Optional[str] = None,
    ) -> None:
        self.check_canceled()
        with get_db_context() as conn:
            IJ.update_stage(
                conn,
                self.job_id,
                stage_key,
                status=status,
                detail=detail,
                current=current,
                total=total,
                checkpoint_patch=checkpoint_patch,
                data_ready=data_ready,
                status_line=status_line,
            )
            conn.commit()
        if checkpoint_patch:
            self.checkpoint.update(checkpoint_patch)
        if status == "completed":
            done = list(self.checkpoint.get("completed_stages") or [])
            if stage_key not in done:
                done.append(stage_key)
            self.checkpoint["completed_stages"] = done

    def complete(
        self,
        *,
        result_summary: Optional[dict[str, Any]] = None,
        status_line: str = "Imported",
        cleanup_files: bool = True,
    ) -> None:
        with get_db_context() as conn:
            IJ.mark_job_completed(
                conn,
                self.job_id,
                result_summary=result_summary,
                status_line=status_line,
                cleanup_files=cleanup_files,
            )
            conn.commit()
        self._finished = True

    def await_confirmation(
        self,
        *,
        result_summary: dict[str, Any],
        status_line: str = "Ready to review",
    ) -> None:
        with get_db_context() as conn:
            IJ.mark_job_awaiting_confirmation(
                conn,
                self.job_id,
                result_summary=result_summary,
                status_line=status_line,
            )
            conn.commit()
        self._finished = True


HandlerFn = Callable[[ImportJobContext], None]
_HANDLERS: dict[str, HandlerFn] = {}


def register_handler(job_type: str, fn: HandlerFn) -> None:
    """Register the executor for a `job_type` (wired per domain in Phase 2)."""
    _HANDLERS[job_type] = fn


def _is_sqlite_conn(conn) -> bool:
    mod = type(conn).__module__
    if "sqlite3" in mod:
        return True
    raw = getattr(conn, "_conn", None)
    return raw is not None and "sqlite3" in type(raw).__module__


def claim_next_job() -> Optional[tuple[str, int]]:
    """Atomically claim the oldest queued job across all users.

    Uses `LIMIT 1 FOR UPDATE SKIP LOCKED` on Postgres so concurrent workers
    never double-claim a job, plus a conditional `AND status = 'queued'` check
    guarding against transient reconnects. Returns `(job_id, user_id)` or None.
    """
    with db_context.cross_user("sweep.import_worker"), get_db_context() as conn:
        now = IJ.utcnow_iso()
        if _is_sqlite_conn(conn):
            row = conn.execute(
                """
                SELECT id, user_id FROM import_jobs
                WHERE status = 'queued'
                ORDER BY created_at ASC
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            cur = conn.execute(
                """
                UPDATE import_jobs
                SET status = 'running',
                    started_at = COALESCE(started_at, ?),
                    heartbeat_at = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (now, now, now, row["id"]),
            )
            conn.commit()
            if getattr(cur, "rowcount", 1) == 0:
                return None
            return str(row["id"]), int(row["user_id"])

        row = conn.execute(
            """
            SELECT id, user_id FROM import_jobs
            WHERE status = 'queued'
            ORDER BY created_at ASC
            LIMIT 1
            FOR UPDATE SKIP LOCKED
            """
        ).fetchone()
        if not row:
            conn.commit()
            return None
        cur = conn.execute(
            """
            UPDATE import_jobs
            SET status = 'running',
                started_at = COALESCE(started_at, ?),
                heartbeat_at = ?,
                updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (now, now, now, row["id"]),
        )
        conn.commit()
        if getattr(cur, "rowcount", 1) == 0:
            return None
        return str(row["id"]), int(row["user_id"])


def heal_stale_jobs(stale_minutes: int = IJ.STALE_HEARTBEAT_MINUTES) -> int:
    """Mark `running` jobs with expired heartbeats as failed (`interrupted`) so they can be retried."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=stale_minutes)).isoformat()
    healed = 0
    with db_context.cross_user("sweep.import_worker"), get_db_context() as conn:
        rows = conn.execute(
            """
            SELECT id FROM import_jobs
            WHERE status = 'running'
              AND COALESCE(heartbeat_at, started_at, created_at) < ?
            """,
            (cutoff,),
        ).fetchall()
        for r in rows:
            if IJ.mark_job_failed(conn, r["id"], error_code="interrupted", only_if_status="running"):
                healed += 1
        if healed:
            conn.commit()
    return healed


def sweep_expired_confirmations() -> int:
    """Cancel abandoned `awaiting_confirmation` jobs (e.g. unconfirmed food previews)
    past their `retain_until` window and unlink their held upload files."""
    now = IJ.utcnow_iso()
    swept = 0
    to_unlink: list[Optional[str]] = []
    with db_context.cross_user("sweep.import_worker"), get_db_context() as conn:
        rows = conn.execute(
            """
            SELECT id, file_path, secondary_file_path, stages_json FROM import_jobs
            WHERE status = 'awaiting_confirmation'
              AND retain_until IS NOT NULL
              AND retain_until < ?
            """,
            (now,),
        ).fetchall()
        for r in rows:
            stages = IJ._loads_json(r["stages_json"], [])
            for st in stages:
                if st.get("status") in ("pending", "running"):
                    st["status"] = "canceled"
                    st["completed_at"] = now
            cur = conn.execute(
                """
                UPDATE import_jobs
                SET status = 'canceled',
                    stages_json = ?,
                    status_line = ?,
                    error_code = 'canceled',
                    file_path = NULL,
                    secondary_file_path = NULL,
                    retain_until = NULL,
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'awaiting_confirmation'
                  AND retain_until IS NOT NULL
                  AND retain_until < ?
                """,
                (json.dumps(stages), IJ.IMPORT_ERRORS["canceled"], now, now, r["id"], now),
            )
            if getattr(cur, "rowcount", 1) == 1:
                to_unlink.append(r["file_path"])
                to_unlink.append(r["secondary_file_path"])
                swept += 1
        if swept:
            conn.commit()
    for p in to_unlink:
        IJ.safe_unlink_upload(p)
    return swept


def sweep_expired_files() -> int:
    """Delete retained temp archives past their `retain_until` window.

    Uses a conditional `UPDATE ... WHERE status = 'failed' AND retain_until < ?`
    BEFORE unlinking so a concurrent retry can never lose its archive.
    """
    now = IJ.utcnow_iso()
    swept = 0
    to_unlink: list[Optional[str]] = []
    with db_context.cross_user("sweep.import_worker"), get_db_context() as conn:
        rows = conn.execute(
            """
            SELECT id, file_path, secondary_file_path FROM import_jobs
            WHERE status = 'failed'
              AND retain_until IS NOT NULL
              AND retain_until < ?
              AND (file_path IS NOT NULL OR secondary_file_path IS NOT NULL)
            """,
            (now,),
        ).fetchall()
        for r in rows:
            cur = conn.execute(
                """
                UPDATE import_jobs
                SET file_path = NULL,
                    secondary_file_path = NULL,
                    retain_until = NULL,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'failed'
                  AND retain_until IS NOT NULL
                  AND retain_until < ?
                """,
                (now, r["id"], now),
            )
            if getattr(cur, "rowcount", 1) == 1:
                to_unlink.append(r["file_path"])
                to_unlink.append(r["secondary_file_path"])
                swept += 1
        if swept:
            conn.commit()
    for p in to_unlink:
        IJ.safe_unlink_upload(p)
    return swept


def sweep_stale_chunk_sessions(*, upload_root: Optional[Path] = None, ttl: timedelta = CHUNK_SESSION_TTL) -> int:
    """Sweep abandoned or corrupt chunked `.part`/`.meta.json` files across ALL user dirs.

    Confined strictly under `UPLOAD_DIR/imports`; never follows symlinks.
    """
    root = (upload_root or IJ._upload_root()).resolve()
    imports_root = root / "imports"
    if not imports_root.is_dir() or imports_root.is_symlink():
        return 0
    cutoff = datetime.now(timezone.utc) - ttl
    cutoff_ts = cutoff.timestamp()
    removed = 0
    try:
        user_dirs = [d for d in imports_root.iterdir() if d.is_dir() and not d.is_symlink()]
    except OSError:
        return 0
    for user_dir in user_dirs:
        # 1. Expired or corrupt meta files (+ their matching .part)
        try:
            metas = list(user_dir.glob("chunk_*.meta.json"))
        except OSError:
            continue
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
                # Corrupt meta file older than TTL -> sweep
                try:
                    expired = meta_path.stat().st_mtime < cutoff_ts
                except OSError:
                    expired = False
            if not expired:
                continue
            part_path = meta_path.with_name(meta_path.name.replace(".meta.json", ".part"))
            IJ.safe_unlink_upload(str(part_path), upload_root=root)
            if IJ.safe_unlink_upload(str(meta_path), upload_root=root):
                removed += 1
        # 2. Orphan .part files with no matching .meta.json older than TTL
        try:
            parts = list(user_dir.glob("chunk_*.part"))
        except OSError:
            continue
        for part_path in parts:
            if part_path.is_symlink():
                continue
            meta_path = part_path.with_name(part_path.name.replace(".part", ".meta.json"))
            if meta_path.exists():
                continue
            try:
                if part_path.stat().st_mtime < cutoff_ts:
                    if IJ.safe_unlink_upload(str(part_path), upload_root=root):
                        removed += 1
            except OSError:
                continue
    return removed


def run_claimed_job(job_id: str, user_id: int) -> str:
    """Execute one claimed job strictly under `db_context.as_user(user_id)`.

    Returns the terminal/paused status string (`completed`, `awaiting_confirmation`,
    `canceled`, or `failed`).
    """
    uid = int(user_id)
    with background_work.register_process(f"import-{job_id}"), db_context.as_user(uid):
        with get_db_context() as conn:
            row = conn.execute(
                "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
                (job_id, uid),
            ).fetchone()
            if not row:
                return "missing"
            if row["cancel_requested"]:
                IJ.finalize_canceled(conn, job_id)
                conn.commit()
                return "canceled"
            ctx = ImportJobContext(
                job_id=job_id,
                user_id=uid,
                domain=row["domain"],
                job_type=row["job_type"],
                filename=row["filename"],
                file_path=Path(row["file_path"]) if row["file_path"] else None,
                secondary_filename=row["secondary_filename"],
                secondary_file_path=Path(row["secondary_file_path"]) if row["secondary_file_path"] else None,
                options=IJ._loads_json(row["options_json"], {}),
                checkpoint=IJ._loads_json(row["checkpoint_json"], {}),
            )

        handler = _HANDLERS.get(ctx.job_type)
        if handler is None:
            with get_db_context() as conn:
                IJ.mark_job_failed(conn, job_id, error_code="handler_unavailable")
                conn.commit()
            return "failed"

        hb_stop = threading.Event()
        hb_interval = float(os.environ.get("IMPORT_WORKER_HEARTBEAT_S", "60.0"))

        def _heartbeat_loop() -> None:
            while not hb_stop.wait(hb_interval):
                try:
                    with get_db_context() as hb_conn:
                        IJ.touch_heartbeat(hb_conn, job_id)
                        hb_conn.commit()
                except Exception:  # noqa: BLE001
                    pass

        hb_thread = db_context.spawn_inheriting(
            _heartbeat_loop, name=f"import-hb-{job_id[:8]}", daemon=True,
        )
        try:
            handler(ctx)
            if not ctx._finished:
                with get_db_context() as conn:
                    if IJ.is_cancel_requested(conn, job_id):
                        IJ.finalize_canceled(conn, job_id)
                        conn.commit()
                        return "canceled"
                    IJ.mark_job_completed(conn, job_id)
                    conn.commit()
                return "completed"
            with get_db_context() as conn:
                st_row = conn.execute(
                    "SELECT status FROM import_jobs WHERE id = ? AND user_id = ?",
                    (job_id, uid),
                ).fetchone()
                return st_row["status"] if st_row else "completed"
        except JobCanceled:
            with get_db_context() as conn:
                IJ.finalize_canceled(conn, job_id)
                conn.commit()
            return "canceled"
        except ImportHandlerError as exc:
            with get_db_context() as conn:
                IJ.mark_job_failed(conn, job_id, error_code=exc.error_code)
                conn.commit()
            return "failed"
        except Exception as exc:  # noqa: BLE001 — never crash worker loop or leak raw error text
            logger.exception("import_worker: job %s failed with %s", job_id[:8], type(exc).__name__)
            with get_db_context() as conn:
                IJ.mark_job_failed(conn, job_id, error_code="error")
                conn.commit()
            return "failed"
        finally:
            hb_stop.set()
            hb_thread.join(timeout=2.0)


def run_once() -> bool:
    """Claim and run at most one queued job. Returns True if a job was processed."""
    claimed = claim_next_job()
    if not claimed:
        return False
    job_id, user_id = claimed
    run_claimed_job(job_id, user_id)
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    secret_scrub.install_log_scrubbing()
    from .import_handlers import register_default_handlers
    register_default_handlers()
    stop = False

    def _handle_signal(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info("import_worker: started (pid=%d, handlers=%s)", os.getpid(), sorted(_HANDLERS))
    repo_root = Path(__file__).resolve().parents[2]
    startup_head = _read_git_head(repo_root)
    last_reload_check = time.monotonic()
    last_sweep: Optional[float] = None
    while not stop:
        now = time.monotonic()
        if last_sweep is None or (now - last_sweep >= SWEEP_INTERVAL_S):
            try:
                healed = heal_stale_jobs()
                swept = sweep_expired_files()
                abandoned = sweep_expired_confirmations()
                chunks = sweep_stale_chunk_sessions()
                if healed or swept or abandoned or chunks:
                    logger.info(
                        "import_worker: healed=%d swept_files=%d abandoned_confirms=%d swept_chunks=%d",
                        healed, swept, abandoned, chunks,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("import_worker: sweep error (%s)", type(exc).__name__)
            last_sweep = now

        try:
            did_work = run_once()
        except Exception as exc:  # noqa: BLE001
            logger.warning("import_worker: poll error (%s)", type(exc).__name__)
            did_work = False

        if not did_work and not stop:
            if startup_head and (time.monotonic() - last_reload_check >= RELOAD_CHECK_INTERVAL_S):
                last_reload_check = time.monotonic()
                current_head = _read_git_head(repo_root)
                if current_head and current_head != startup_head:
                    logger.info(
                        "import_worker: code updated (%s -> %s); exiting while idle for supervisor restart",
                        startup_head[:8], current_head[:8],
                    )
                    break
            time.sleep(POLL_INTERVAL_S)
    logger.info("import_worker: stopped cleanly")


if __name__ == "__main__":
    # Re-enter via the canonical package path so `__main__` and
    # `backend.workers.import_worker` never split into two module objects
    # (which would leave `__main__._HANDLERS` empty and split exception classes).
    from backend.workers.import_worker import main as _entry
    _entry()
