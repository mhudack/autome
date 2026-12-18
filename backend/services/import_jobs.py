"""Unified async import job model, stage tracking, cancellation, retry & history (HUD-513/HUD-514).

Every file upload domain (genome, array, lab, food, workouts, imaging, depth)
uses one canonical `import_jobs` row with structured `stages_json`, a
`heartbeat_at` timestamp, cooperative `cancel_requested`, and a `checkpoint_json`
dict so interrupted or failed jobs can resume from their last completed stage.

Privacy & hygiene invariants:
- `file_path`, `secondary_file_path`, `file_sha256`, and `checkpoint_json`
  never leave the server in API responses.
- Failed jobs always emit a closed `error_code` and its fixed user-facing
  `status_line` from `IMPORT_ERRORS` — raw exception text and filesystem paths
  never reach the client (HUD-78).
- Raw SNP array uploads (`domain == "array"` or `job_type == "array"`) are
  deleted immediately on completion, failure, or cancellation and never get a
  `retain_until` window (HUD-382 D1).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DOMAINS = frozenset({"genome", "array", "lab", "food", "workouts", "imaging", "depth"})
ACTIVE_STATUSES = frozenset({"queued", "running", "awaiting_confirmation"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "canceled"})
ALL_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES

STAGE_STATUSES = frozenset({"pending", "running", "completed", "failed", "skipped", "canceled"})

FAILED_RETENTION_HOURS = 24
AWAITING_CONFIRMATION_MINUTES = 30
STALE_HEARTBEAT_MINUTES = 15

# Strict allowlist mapping each domain to its permitted worker `job_type` values.
# Prevents domain/job_type mismatches from bypassing per-domain size limits or D1 deletion.
ALLOWED_JOB_TYPES_BY_DOMAIN: dict[str, frozenset[str]] = {
    "genome": frozenset({"genome_bundle", "vcf"}),
    "array": frozenset({"array"}),
    "lab": frozenset({"lab_pdf"}),
    "food": frozenset({"food_export"}),
    "workouts": frozenset({"strong_csv"}),
    "imaging": frozenset({"imaging_study"}),
    "depth": frozenset({"depth"}),
}

DEFAULT_JOB_TYPE_FOR_DOMAIN: dict[str, str] = {
    "genome": "genome_bundle",
    "array": "array",
    "lab": "lab_pdf",
    "food": "food_export",
    "workouts": "strong_csv",
    "imaging": "imaging_study",
    "depth": "depth",
}

# Default ordered stage definitions per domain so a freshly queued job
# immediately renders a complete, honest pipeline checklist in the UI.
DEFAULT_STAGES: dict[str, list[tuple[str, str]]] = {
    "genome": [
        ("verify", "Verify archive"),
        ("unpack", "Unpack & check build"),
        ("callability", "Read callable regions"),
        ("load_variants", "Load variants"),
        ("qc", "Genotype QC"),
        ("annotations", "Annotate variants"),
        ("scoring", "PRS, PGx & ancestry"),
        ("synthesis", "Brief & DNA insights"),
    ],
    "array": [
        ("parse", "Read raw data"),
        ("load_variants", "Load calls"),
        ("qc", "Genotype QC"),
        ("annotations", "Annotate variants"),
        ("scoring", "PRS, PGx & ancestry"),
        ("synthesis", "Brief & DNA insights"),
    ],
    "lab": [
        ("extract", "Extract report"),
        ("parse", "Parse biomarkers"),
        ("save", "Save results"),
    ],
    "food": [
        ("parse", "Read export"),
        ("confirm", "Review & confirm"),
        ("import", "Import food log"),
    ],
    "workouts": [
        ("parse", "Read CSV"),
        ("import", "Import workouts"),
    ],
    "imaging": [
        ("extract", "Process study files"),
        ("parse", "Analyze radiology report"),
        ("save", "Save study"),
    ],
    "depth": [
        ("load_depth", "Load read depth"),
        ("recall_apoe", "Update callability"),
    ],
}

# Closed user-facing error copy (HUD-78): never emit raw exception strings or paths.
IMPORT_ERRORS: dict[str, str] = {
    "error": "This file couldn't be imported.",
    "interrupted": "The import was interrupted before it finished. You can retry it.",
    "unsupported_format": "This file format isn't supported.",
    "malformed_input": "This file couldn't be read. Check that it isn't damaged and try again.",
    "empty_file": "This file is empty.",
    "too_large": "This file is larger than the upload limit.",
    "no_room": "The server doesn't have enough free space for this upload right now.",
    "busy": "Another import for this source is already running.",
    "wrong_build": "This genome file uses an unsupported reference build.",
    "unknown_build": "The reference build of this genome file couldn't be determined.",
    "qc_failed": "Genotype quality checks failed; downstream analysis was not run.",
    "upload_interrupted": "The upload didn't finish. Try uploading the file again.",
    "handler_unavailable": "This import type isn't wired to the background worker yet.",
    "file_expired": "The uploaded file is no longer on the server. Upload it again to retry.",
    "canceled": "Import canceled.",
    # Genome / VCF / Array domain codes (HUD-131 / HUD-382)
    "multi_sample": "This VCF contains more than one sample; upload a single-sample VCF.",
    "no_sample": "This VCF has no sample genotype column.",
    "no_variants": "No variants were found in this file.",
    "chrom_names": "This VCF uses chromosome names that aren't recognized.",
    "refused_vendor": "This DNA provider format isn't supported.",
    "zip_contents": "This archive doesn't contain a supported DNA file.",
    "damaged": "This file appears damaged or incomplete.",
    "would_overwrite": "This file has already been imported.",
    "providers": "Reference data needed to import this file isn't available right now.",
    # Lab & Imaging PDF / DICOM codes (HUD-28 / HUD-75)
    "not_a_pdf": "This file doesn't look like a valid PDF.",
    "nothing_found": "No importable records were found in this file.",
    "too_complex": "This PDF has too many pages or elements to read safely.",
    "ai_not_connected": "Connect an AI reader in Settings to parse scanned lab PDFs.",
    "reader_unavailable": "The document reader is temporarily unavailable. Try again shortly.",
    "results_unreadable": "Too many lab rows couldn't be verified cleanly to store safely.",
    "too_many_results": "This report contains more biomarker rows than a single import supports.",
    "dicom_unreadable": "No readable DICOM study files were found in this archive.",
    "upload_failed": "This file couldn't be imported.",
    # Food log export refusal codes (nutrition/errors.py)
    "no_nutrition": "No nutrition log rows were found in this export.",
    "no_nutrients": "This export doesn't include calorie or nutrient columns.",
    "encoding": "This file's text encoding couldn't be read.",
    "not_english": "Only English nutrition exports are supported right now.",
    "ambiguous_dates": "The date format in this export is ambiguous.",
    "invalid_rows": "The rows in this export couldn't be parsed.",
    "forbidden_content": "This file contains unsupported formulas or content.",
    "unknown_member": "This archive doesn't match a supported food export.",
    "too_many_sheets": "This spreadsheet has more sheets than supported.",
    "duplicate_table": "This export contains duplicate data tables.",
    "timeout": "Reading this file timed out. Try a smaller export.",
    "energy_unit": "Select whether this export's energy values are in kcal or kJ.",
    "vendor_unavailable": "This food export format is temporarily disabled.",
    "server_busy": "The import server is busy right now. Try again in a moment.",
}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def user_import_folder_name(user_id: int | str) -> str:
    """Stable private per-user directory name under `UPLOAD_DIR/imports/`."""
    return hashlib.sha256(f"uid:{int(user_id)}".encode()).hexdigest()[:16]


def _is_raw_array(row) -> bool:
    return bool(row and (row["domain"] == "array" or row["job_type"] == "array"))


def _safe_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _loads_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
        if default is None:
            return parsed
        return parsed if isinstance(parsed, type(default)) else default
    except (ValueError, TypeError):
        return default


def initial_stages(domain: str) -> list[dict[str, Any]]:
    specs = DEFAULT_STAGES.get(domain, [("import", "Import file")])
    return [
        {
            "key": key,
            "label": label,
            "status": "pending",
            "started_at": None,
            "completed_at": None,
            "detail": None,
            "current": None,
            "total": None,
        }
        for key, label in specs
    ]


def error_text_for(code: Optional[str]) -> str:
    if code and code in IMPORT_ERRORS:
        return IMPORT_ERRORS[code]
    return IMPORT_ERRORS["error"]


def _upload_root() -> Path:
    return Path(os.environ.get("UPLOAD_DIR", "/data/uploads")).resolve()


def safe_unlink_upload(path_str: Optional[str], *, upload_root: Optional[Path] = None) -> bool:
    """Unlink a temp upload file only if it is a regular file confined under UPLOAD_DIR.

    Never follows symlinks and never deletes outside the upload directory.
    """
    if not path_str:
        return False
    root = (upload_root or _upload_root()).resolve()
    p = Path(path_str)
    try:
        if p.is_symlink():
            return False
        resolved_parent = p.parent.resolve(strict=False)
        if resolved_parent != root and root not in resolved_parent.parents:
            logger.warning("import_jobs: refusing to unlink path outside upload root")
            return False
        if not p.exists():
            return False
        if not p.is_file():
            return False
        p.unlink()
        return True
    except OSError:
        return False


def create_import_job(
    conn,
    *,
    user_id: int | str,
    domain: str,
    job_type: str,
    filename: str,
    file_path: Optional[str] = None,
    file_sha256: Optional[str] = None,
    secondary_filename: Optional[str] = None,
    secondary_file_path: Optional[str] = None,
    options: Optional[dict[str, Any]] = None,
    stages: Optional[list[dict[str, Any]]] = None,
    status: str = "queued",
    status_line: Optional[str] = "Queued",
) -> str:
    if domain not in DOMAINS:
        raise ValueError(f"unknown import domain: {domain!r}")
    if job_type not in ALLOWED_JOB_TYPES_BY_DOMAIN[domain]:
        raise ValueError(f"job_type {job_type!r} not allowed for domain {domain!r}")
    if status not in ALL_STATUSES:
        raise ValueError(f"unknown import status: {status!r}")
    uid = int(user_id)
    job_id = str(uuid.uuid4())
    now = utcnow_iso()
    stage_list = stages if stages is not None else initial_stages(domain)
    conn.execute(
        """
        INSERT INTO import_jobs (
            id, user_id, domain, job_type, status, filename, file_path, file_sha256,
            secondary_filename, secondary_file_path, options_json, stages_json,
            current_stage, progress_current, progress_total, status_line,
            error_code, data_ready_at, result_summary_json, checkpoint_json,
            cancel_requested, heartbeat_at, retain_until,
            created_at, started_at, completed_at, updated_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, 0, 0, ?,
            NULL, NULL, NULL, '{}',
            ?, NULL, NULL,
            ?, NULL, NULL, ?
        )
        """,
        (
            job_id,
            uid,
            domain,
            job_type,
            status,
            filename,
            file_path,
            file_sha256,
            secondary_filename,
            secondary_file_path,
            json.dumps(options or {}),
            json.dumps(stage_list),
            stage_list[0]["key"] if stage_list else None,
            status_line,
            False,
            now,
            now,
        ),
    )
    return job_id


def touch_heartbeat(conn, job_id: str) -> None:
    """Refresh `heartbeat_at` on a running job (called by the worker's heartbeat thread)."""
    now = utcnow_iso()
    conn.execute(
        """
        UPDATE import_jobs
        SET heartbeat_at = ?, updated_at = ?
        WHERE id = ? AND status = 'running'
        """,
        (now, now, job_id),
    )


def update_stage(
    conn,
    job_id: str,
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
    if status not in STAGE_STATUSES:
        raise ValueError(f"unknown stage status: {status!r}")
    row = conn.execute(
        "SELECT stages_json, checkpoint_json, progress_current, progress_total, data_ready_at "
        "FROM import_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if not row:
        return
    now = utcnow_iso()
    stages = _loads_json(row["stages_json"], [])
    found = False
    for st in stages:
        if st.get("key") == stage_key:
            found = True
            st["status"] = status
            if status == "running" and not st.get("started_at"):
                st["started_at"] = now
            if status in ("completed", "failed", "skipped", "canceled"):
                if not st.get("started_at"):
                    st["started_at"] = now
                st["completed_at"] = now
            if detail is not None:
                st["detail"] = detail
            if current is not None:
                st["current"] = _safe_int(current)
            if total is not None:
                st["total"] = _safe_int(total)
            break
    if not found:
        stages.append({
            "key": stage_key,
            "label": stage_key.replace("_", " ").capitalize(),
            "status": status,
            "started_at": now,
            "completed_at": now if status in ("completed", "failed", "skipped", "canceled") else None,
            "detail": detail,
            "current": _safe_int(current) if current is not None else None,
            "total": _safe_int(total) if total is not None else None,
        })

    checkpoint = _loads_json(row["checkpoint_json"], {})
    if checkpoint_patch:
        checkpoint.update(checkpoint_patch)
    if status == "completed":
        completed_stages = list(checkpoint.get("completed_stages") or [])
        if stage_key not in completed_stages:
            completed_stages.append(stage_key)
        checkpoint["completed_stages"] = completed_stages

    prog_cur = _safe_int(current) if current is not None else _safe_int(row["progress_current"])
    prog_tot = _safe_int(total) if total is not None else _safe_int(row["progress_total"])
    ready_at = row["data_ready_at"] or (now if data_ready else None)
    line = status_line if status_line is not None else detail

    conn.execute(
        """
        UPDATE import_jobs
        SET stages_json = ?,
            current_stage = ?,
            progress_current = ?,
            progress_total = ?,
            status_line = COALESCE(?, status_line),
            data_ready_at = ?,
            checkpoint_json = ?,
            heartbeat_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            json.dumps(stages),
            stage_key,
            prog_cur,
            prog_tot,
            line,
            ready_at,
            json.dumps(checkpoint),
            now,
            now,
            job_id,
        ),
    )


def mark_job_completed(
    conn,
    job_id: str,
    *,
    result_summary: Optional[dict[str, Any]] = None,
    status_line: Optional[str] = "Imported",
    cleanup_files: bool = True,
) -> None:
    row = conn.execute(
        "SELECT domain, job_type, file_path, secondary_file_path, stages_json, data_ready_at "
        "FROM import_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if not row:
        return
    # D1 privacy rule: raw SNP array files are ALWAYS deleted on completion.
    must_cleanup = bool(cleanup_files) or _is_raw_array(row)
    now = utcnow_iso()
    stages = _loads_json(row["stages_json"], [])
    for st in stages:
        if st.get("status") == "running":
            st["status"] = "completed"
            st["completed_at"] = now
    if must_cleanup:
        safe_unlink_upload(row["file_path"])
        safe_unlink_upload(row["secondary_file_path"])
    new_fp = None if must_cleanup else row["file_path"]
    new_sfp = None if must_cleanup else row["secondary_file_path"]
    conn.execute(
        """
        UPDATE import_jobs
        SET status = 'completed',
            stages_json = ?,
            status_line = ?,
            error_code = NULL,
            data_ready_at = COALESCE(data_ready_at, ?),
            result_summary_json = ?,
            file_path = ?,
            secondary_file_path = ?,
            retain_until = NULL,
            completed_at = ?,
            heartbeat_at = ?,
            updated_at = ?
        WHERE id = ? AND status IN ('running', 'awaiting_confirmation')
        """,
        (
            json.dumps(stages),
            status_line,
            now,
            json.dumps({k: v for k, v in result_summary.items() if k not in ("file_sha256", "apoe")})
            if result_summary is not None else None,
            new_fp,
            new_sfp,
            now,
            now,
            now,
            job_id,
        ),
    )


def mark_job_awaiting_confirmation(
    conn,
    job_id: str,
    *,
    result_summary: dict[str, Any],
    status_line: str = "Ready to review",
    retain_minutes: int = AWAITING_CONFIRMATION_MINUTES,
) -> None:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    retain_until = (now_dt + timedelta(minutes=retain_minutes)).isoformat() if retain_minutes > 0 else None
    row = conn.execute("SELECT stages_json FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
    stages = _loads_json(row["stages_json"], []) if row else []
    for st in stages:
        if st.get("key") == "confirm":
            st["status"] = "running"
            st["started_at"] = st.get("started_at") or now
            st["detail"] = status_line
    safe_summary = {k: v for k, v in result_summary.items() if k not in ("file_sha256", "apoe")}
    conn.execute(
        """
        UPDATE import_jobs
        SET status = 'awaiting_confirmation',
            stages_json = ?,
            current_stage = 'confirm',
            status_line = ?,
            result_summary_json = ?,
            retain_until = ?,
            heartbeat_at = ?,
            updated_at = ?
        WHERE id = ? AND status = 'running'
        """,
        (json.dumps(stages), status_line, json.dumps(safe_summary), retain_until, now, now, job_id),
    )


def confirm_import_job(
    conn,
    user_id: int | str,
    job_id: str,
    *,
    choices: Optional[dict[str, str]] = None,
    energy_unit: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Confirm an `awaiting_confirmation` job (e.g. food export preview) and re-queue it.

    Returns `(serialized_job, error_code)`. `error_code` is None on success,
    `'not_found'`, `'not_awaiting'`, or `'file_expired'`.
    """
    uid = int(user_id)
    row = conn.execute(
        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
        (job_id, uid),
    ).fetchone()
    if not row:
        return None, "not_found"
    if row["status"] != "awaiting_confirmation":
        return None, "not_awaiting"
    now = utcnow_iso()
    if row["retain_until"] and str(row["retain_until"]) < now:
        return None, "file_expired"
    fp = row["file_path"]
    if not fp or not Path(fp).is_file() or Path(fp).is_symlink():
        return None, "file_expired"

    options = _loads_json(row["options_json"], {})
    if choices is not None:
        options["choices"] = dict(choices)
    if energy_unit is not None:
        eu = energy_unit.lower()
        if eu in ("kcal", "kj"):
            options["energy_unit"] = eu
    elif "energy_unit" in options and str(options["energy_unit"]).lower() not in ("kcal", "kj"):
        options.pop("energy_unit", None)
    checkpoint = _loads_json(row["checkpoint_json"], {})
    checkpoint["confirmed"] = True
    completed_stages = list(checkpoint.get("completed_stages") or [])
    if "confirm" not in completed_stages:
        completed_stages.append("confirm")
    checkpoint["completed_stages"] = completed_stages

    stages = _loads_json(row["stages_json"], [])
    for st in stages:
        if st.get("key") == "confirm":
            st["status"] = "completed"
            st["started_at"] = st.get("started_at") or now
            st["completed_at"] = now
            st["detail"] = "Confirmed"
        elif st.get("key") == "import":
            st["status"] = "pending"

    cur = conn.execute(
        """
        UPDATE import_jobs
        SET status = 'queued',
            options_json = ?,
            checkpoint_json = ?,
            stages_json = ?,
            current_stage = 'import',
            status_line = 'Queued to import',
            retain_until = NULL,
            updated_at = ?
        WHERE id = ? AND user_id = ? AND status = 'awaiting_confirmation'
        """,
        (json.dumps(options), json.dumps(checkpoint), json.dumps(stages), now, job_id, uid),
    )
    if getattr(cur, "rowcount", 1) == 0:
        return None, "not_awaiting"
    updated = conn.execute(
        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
        (job_id, uid),
    ).fetchone()
    return (serialize_import_job(updated) if updated else None), None


def mark_job_failed(
    conn,
    job_id: str,
    *,
    error_code: str = "error",
    retain_hours: int = FAILED_RETENTION_HOURS,
    only_if_status: Optional[str] = None,
) -> bool:
    """Mark a job failed using strictly closed HUD-78 copy.

    Returns True if the row transitioned, False if missing or if `only_if_status`
    did not match (e.g. a job completed just before a stale-heartbeat sweep).
    """
    row = conn.execute(
        "SELECT domain, job_type, status, file_path, secondary_file_path, stages_json, current_stage "
        "FROM import_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if not row:
        return False
    if only_if_status and row["status"] != only_if_status:
        return False

    code = error_code if error_code in IMPORT_ERRORS else "error"
    line = error_text_for(code)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()

    stages = _loads_json(row["stages_json"], [])
    for st in stages:
        if st.get("status") == "running" or (
            row["current_stage"] and st.get("key") == row["current_stage"] and st.get("status") == "pending"
        ):
            st["status"] = "failed"
            st["completed_at"] = now
            break

    is_array = _is_raw_array(row)
    has_file = bool(row["file_path"] or row["secondary_file_path"])
    if is_array:
        retain_until = None
        new_fp = None
        new_sfp = None
    else:
        retain_until = (now_dt + timedelta(hours=retain_hours)).isoformat() if (has_file and retain_hours > 0) else None
        new_fp = row["file_path"]
        new_sfp = row["secondary_file_path"]

    where_clause = "WHERE id = ? AND status = ?" if only_if_status else "WHERE id = ?"
    params: list[Any] = [
        json.dumps(stages),
        code,
        line,
        new_fp,
        new_sfp,
        retain_until,
        now,
        now,
        now,
        job_id,
    ]
    if only_if_status:
        params.append(only_if_status)

    cur = conn.execute(
        f"""
        UPDATE import_jobs
        SET status = 'failed',
            stages_json = ?,
            error_code = ?,
            status_line = ?,
            file_path = ?,
            secondary_file_path = ?,
            retain_until = ?,
            completed_at = ?,
            heartbeat_at = ?,
            updated_at = ?
        {where_clause}
        """,
        tuple(params),
    )
    changed = getattr(cur, "rowcount", 1) != 0
    if changed and is_array:
        # D1 privacy rule: delete raw SNP array files immediately once the row transitioned.
        safe_unlink_upload(row["file_path"])
        safe_unlink_upload(row["secondary_file_path"])
    return changed


def request_cancel(conn, user_id: int | str, job_id: str) -> Optional[dict[str, Any]]:
    uid = int(user_id)
    row = conn.execute(
        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
        (job_id, uid),
    ).fetchone()
    if not row:
        return None
    status = row["status"]
    now = utcnow_iso()
    if status in ("queued", "awaiting_confirmation"):
        stages = _loads_json(row["stages_json"], [])
        for st in stages:
            if st.get("status") in ("pending", "running"):
                st["status"] = "canceled"
                st["completed_at"] = now
        cur = conn.execute(
            """
            UPDATE import_jobs
            SET status = 'canceled',
                cancel_requested = ?,
                stages_json = ?,
                status_line = ?,
                error_code = 'canceled',
                file_path = NULL,
                secondary_file_path = NULL,
                retain_until = NULL,
                completed_at = ?,
                updated_at = ?
            WHERE id = ? AND user_id = ? AND status IN ('queued', 'awaiting_confirmation')
            """,
            (True, json.dumps(stages), IMPORT_ERRORS["canceled"], now, now, job_id, uid),
        )
        if getattr(cur, "rowcount", 1) == 1:
            safe_unlink_upload(row["file_path"])
            safe_unlink_upload(row["secondary_file_path"])
        else:
            # Worker claimed the job concurrently; fall through to cooperative running cancel.
            conn.execute(
                """
                UPDATE import_jobs
                SET cancel_requested = ?,
                    status_line = 'Canceling…',
                    updated_at = ?
                WHERE id = ? AND user_id = ? AND status = 'running'
                """,
                (True, now, job_id, uid),
            )
    elif status == "running":
        conn.execute(
            """
            UPDATE import_jobs
            SET cancel_requested = ?,
                status_line = 'Canceling…',
                updated_at = ?
            WHERE id = ? AND user_id = ? AND status = 'running'
            """,
            (True, now, job_id, uid),
        )
    updated = conn.execute(
        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
        (job_id, uid),
    ).fetchone()
    return serialize_import_job(updated) if updated else None


def is_cancel_requested(conn, job_id: str) -> bool:
    row = conn.execute(
        "SELECT cancel_requested FROM import_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    return bool(row and row["cancel_requested"])


def finalize_canceled(conn, job_id: str) -> None:
    row = conn.execute(
        "SELECT file_path, secondary_file_path, stages_json FROM import_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if not row:
        return
    now = utcnow_iso()
    safe_unlink_upload(row["file_path"])
    safe_unlink_upload(row["secondary_file_path"])
    stages = _loads_json(row["stages_json"], [])
    for st in stages:
        if st.get("status") in ("pending", "running"):
            st["status"] = "canceled"
            st["completed_at"] = now
    conn.execute(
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
            heartbeat_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (json.dumps(stages), IMPORT_ERRORS["canceled"], now, now, now, job_id),
    )


def can_retry_row(row) -> bool:
    """Whether a failed job has either a post-load checkpoint or every required temp file on disk."""
    if not row or row["status"] != "failed":
        return False
    checkpoint = _loads_json(row["checkpoint_json"], {})
    completed = set(checkpoint.get("completed_stages") or [])
    if "load_variants" in completed:
        return True
    if _is_raw_array(row):
        return False
    recorded = [p for p in (row["file_path"], row["secondary_file_path"]) if p]
    if not recorded:
        return False
    return all(Path(p).is_file() and not Path(p).is_symlink() for p in recorded)


def request_retry(conn, user_id: int | str, job_id: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Re-queue a failed job from its last checkpointed stage.

    Returns `(serialized_job, error_code)`. `error_code` is None on success,
    `'not_found'`, `'not_failed'`, or `'file_expired'`.
    """
    uid = int(user_id)
    row = conn.execute(
        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
        (job_id, uid),
    ).fetchone()
    if not row:
        return None, "not_found"
    if row["status"] != "failed":
        return None, "not_failed"
    if not can_retry_row(row):
        return None, "file_expired"

    now = utcnow_iso()
    stages = _loads_json(row["stages_json"], [])
    first_pending = None
    for st in stages:
        if st.get("status") not in ("completed", "skipped"):
            st["status"] = "pending"
            st["started_at"] = None
            st["completed_at"] = None
            st["detail"] = None
            st["current"] = None
            st["total"] = None
            if first_pending is None:
                first_pending = st.get("key")

    cur = conn.execute(
        """
        UPDATE import_jobs
        SET status = 'queued',
            stages_json = ?,
            current_stage = ?,
            error_code = NULL,
            status_line = 'Queued for retry',
            cancel_requested = ?,
            retain_until = NULL,
            completed_at = NULL,
            updated_at = ?
        WHERE id = ? AND user_id = ? AND status = 'failed'
        """,
        (json.dumps(stages), first_pending, False, now, job_id, uid),
    )
    if getattr(cur, "rowcount", 1) == 0:
        return None, "not_failed"
    updated = conn.execute(
        "SELECT * FROM import_jobs WHERE id = ? AND user_id = ?",
        (job_id, uid),
    ).fetchone()
    return (serialize_import_job(updated) if updated else None), None


def serialize_import_job(row) -> dict[str, Any]:
    """Convert an `import_jobs` DB row into its safe public API shape.

    Never exposes `file_path`, `secondary_file_path`, `file_sha256`, or
    `checkpoint_json`, and strictly enforces closed HUD-78 failure copy.
    """
    r = dict(row)
    status = r.get("status") or "queued"
    error_code = r.get("error_code")
    status_line = r.get("status_line")
    if status == "failed":
        if not error_code or error_code not in IMPORT_ERRORS:
            error_code = "error"
        # Strict HUD-78 hygiene: failed jobs always emit fixed closed copy.
        status_line = error_text_for(error_code)
    elif status == "canceled":
        error_code = "canceled"
        status_line = IMPORT_ERRORS["canceled"]
    else:
        error_code = None

    stages = _loads_json(r.get("stages_json"), [])
    result_summary = _loads_json(r.get("result_summary_json"), None)
    if isinstance(result_summary, dict):
        # Never expose file hashes or raw APOE diplotypes in public API responses (HUD-66).
        result_summary = {k: v for k, v in result_summary.items() if k not in ("file_sha256", "apoe")}
    return {
        "id": r["id"],
        "source": "import_jobs",
        "domain": r["domain"],
        "job_type": r["job_type"],
        "status": status,
        "filename": r.get("filename") or "",
        "secondary_filename": r.get("secondary_filename"),
        "stages": stages,
        "current_stage": r.get("current_stage"),
        "progress_current": _safe_int(r.get("progress_current")),
        "progress_total": _safe_int(r.get("progress_total")),
        "status_line": status_line,
        "error_code": error_code,
        "can_retry": can_retry_row(r),
        "can_cancel": status in ACTIVE_STATUSES and not bool(r.get("cancel_requested")),
        "cancel_requested": bool(r.get("cancel_requested")),
        "data_ready_at": r.get("data_ready_at"),
        "result_summary": result_summary,
        "heartbeat_at": r.get("heartbeat_at"),
        "created_at": r.get("created_at"),
        "started_at": r.get("started_at"),
        "completed_at": r.get("completed_at"),
        "updated_at": r.get("updated_at"),
    }


def _legacy_upload_job_to_import(row) -> dict[str, Any]:
    """Adapt a legacy `upload_jobs` row into the unified `/api/imports` shape."""
    r = dict(row)
    raw_status = r.get("status") or "completed"
    status_map = {
        "pending": "queued",
        "processing": "running",
        "completed": "completed",
        "failed": "failed",
    }
    status = status_map.get(raw_status, raw_status)
    jtype = r.get("job_type") or "genome"
    domain = "array" if jtype == "array" else "genome"
    error_code = r.get("error_code") if status == "failed" else None
    if status == "failed":
        error_code = error_code if error_code in IMPORT_ERRORS else "error"
        # Strict HUD-78 hygiene: legacy failures never pass raw status_line/error_message through.
        status_line = error_text_for(error_code)
    else:
        status_line = r.get("status_line") or r.get("error_message")

    return {
        "id": f"legacy-upload:{r['id']}",
        "legacy_id": r["id"],
        "source": "upload_jobs",
        "domain": domain,
        "job_type": jtype,
        "status": status,
        "filename": r.get("filename") or "",
        "secondary_filename": None,
        "stages": [],
        "current_stage": None,
        "progress_current": _safe_int(r.get("progress_current")),
        "progress_total": _safe_int(r.get("progress_total")),
        "status_line": status_line,
        "error_code": error_code,
        "can_retry": False,
        "can_cancel": False,
        "cancel_requested": False,
        "data_ready_at": r.get("completed_at") if status == "completed" else None,
        "result_summary": None,
        "heartbeat_at": None,
        "created_at": r.get("created_at"),
        "started_at": r.get("started_at"),
        "completed_at": r.get("completed_at"),
        "updated_at": r.get("completed_at") or r.get("started_at") or r.get("created_at"),
    }


def list_unified_imports(conn, user_id: int | str, *, limit: int = 50, include_legacy: bool = True) -> list[dict[str, Any]]:
    """Return all active and recent imports for `user_id`, active first then newest first."""
    uid = int(user_id)
    cap = max(1, min(int(limit), 200))
    items: list[dict[str, Any]] = []

    # Order active rows first in SQL so an older active job (e.g. awaiting_confirmation)
    # is never dropped behind `cap` newer completed rows.
    rows = conn.execute(
        """
        SELECT * FROM import_jobs
        WHERE user_id = ?
        ORDER BY CASE WHEN status IN ('queued', 'running', 'awaiting_confirmation') THEN 0 ELSE 1 END,
                 created_at DESC
        LIMIT ?
        """,
        (uid, cap),
    ).fetchall()
    for r in rows:
        items.append(serialize_import_job(r))

    if include_legacy:
        try:
            legacy_rows = conn.execute(
                """
                SELECT id, job_type, status, filename, progress_current, progress_total,
                       error_message, created_at, started_at, completed_at, error_code, status_line
                FROM upload_jobs
                WHERE user_id = ?
                ORDER BY CASE WHEN status IN ('pending', 'processing') THEN 0 ELSE 1 END,
                         created_at DESC
                LIMIT ?
                """,
                (uid, cap),
            ).fetchall()
            for r in legacy_rows:
                items.append(_legacy_upload_job_to_import(r))
        except Exception:  # noqa: BLE001 — legacy table may not exist in isolated unit tests
            pass

    active = sorted(
        [x for x in items if x["status"] in ACTIVE_STATUSES],
        key=lambda x: x.get("created_at") or "",
        reverse=True,
    )
    rest = sorted(
        [x for x in items if x["status"] not in ACTIVE_STATUSES],
        key=lambda x: x.get("completed_at") or x.get("created_at") or "",
        reverse=True,
    )
    return (active + rest)[:cap]
