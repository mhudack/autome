"""File upload API endpoints."""

import csv
import io
import os
import asyncio
import re
import json
import time
import uuid
import shutil
import logging
import threading
from pathlib import Path
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, UploadFile, File, Depends, BackgroundTasks, Query, Request
from fastapi.routing import APIRoute
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from ..database import get_db_context, is_postgres
from ..services import db_context
from ..services.secret_scrub import scrub_text
from ..auth.dependencies import require_auth, require_operator, User
from ..services.claude_channel import (
    ClaudeBusy,
    ClaudeChannelError,
    ClaudeChannelUnavailable,
    ClaudeNotConnected,
    cap_buffered_timeout,
)

from ..services import usage as _usage  # HUD-38: genome job machine time
from ..services import dna_notify  # HUD-302: email when the DNA pipeline ends
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/upload", tags=["upload"])

# Upload directory - use /data/uploads in production (writable), local path in development
def _get_default_upload_dir():
    """Determine upload directory based on environment."""
    data_dir = Path("/data")
    # Check if /data exists AND is writable (on macOS /data may exist but be read-only)
    if data_dir.exists() and os.access(data_dir, os.W_OK):
        return "/data/uploads"
    return "./data/uploads"

UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", _get_default_upload_dir()))
MAX_UPLOAD_SIZE = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500")) * 1024 * 1024  # Convert to bytes
MAX_IMAGING_UPLOAD_SIZE = int(os.getenv("MAX_IMAGING_UPLOAD_SIZE_MB", "2048")) * 1024 * 1024  # 2GB default for DICOM
# A genome arrives in pieces (see the chunked endpoints), so this is the whole
# file, not one request. The real ceiling is free space on the volume, which
# is checked at session start.
MAX_GENOME_UPLOAD_SIZE = int(os.getenv("MAX_GENOME_UPLOAD_SIZE_MB", "8192")) * 1024 * 1024
# One PUT. Cloudflare refuses bodies over 100 MB at the edge, so a piece has
# to stay well under that; the page asks for this size and the server refuses
# anything bigger.
GENOME_CHUNK_SIZE = 32 * 1024 * 1024


class UploadJob(BaseModel):
    id: str
    job_type: str
    status: str
    filename: str
    progress_current: int = 0
    progress_total: int = 0
    error_message: Optional[str]
    created_at: str
    started_at: Optional[str]
    completed_at: Optional[str]
    # HUD-78. error_code: a GENOME_ERRORS key when status is 'failed' (a
    # failure recorded before codes existed reads 'error'), else None.
    # status_line: what to show under the job: the progress line while it
    # runs, the fixed failure sentence when it failed, the summary when it
    # completed. error_message still carries the same text for older iOS.
    error_code: Optional[str] = None
    status_line: Optional[str] = None


class BloodTestMarker(BaseModel):
    name: str
    category: Optional[str] = None
    value: Optional[float] = None
    unit: Optional[str] = None
    reference_low: Optional[float] = None
    reference_high: Optional[float] = None
    flag: Optional[str] = None        # 'H' / 'L' / 'A', from the lab or the range
    # HUD-95: the lab marked the result critical or panic ("HH", "Critical
    # Low", "Panic"), whatever its direction.
    critical: bool = False
    # HUD-28: '<', '<=', '>' or '>=' when the lab printed a limit ("<0.5"),
    # with the limit in value; None for a plain number.
    value_comparator: Optional[str] = None
    # HUD-28: why the row was stored as printed (no canonical id, no unit
    # conversion), e.g. 'unit missing'; None for a resolved row.
    unresolved: Optional[str] = None


class BloodTestUploadResult(BaseModel):
    report_id: int
    test_date: str
    lab_name: Optional[str]
    biomarkers_count: int
    # HUD-21: the result is the screen — the panel as stored, what's outside
    # the lab's range, and biological age when the markers are there.
    flagged_count: int = 0
    # HUD-81: of flagged_count, the results the lab flagged abnormal or
    # critical with no direction ('A'). Those may be inside the printed
    # range, so they aren't "outside the lab's range". flagged_count still
    # counts every flag, as it always has.
    abnormal_count: int = 0
    # HUD-95: the results the lab marked critical or panic. They are also in
    # flagged_count, under their H, L or A.
    critical_count: int = 0
    results: list[BloodTestMarker] = []
    phenoage: Optional[dict] = None           # {phenoage, chronological_age, delta, as_of_date}
    phenoage_missing: Optional[list[str]] = None
    # HUD-28: 'rules' (the PDF parser) or 'ai' (the person's Claude read the
    # rendered pages).
    parser: Optional[str] = None
    # True when no usable date was read and test_date is the upload date.
    test_date_from_upload: bool = False
    # 'report' (the date printed on the report) or 'upload' (the day it was
    # uploaded, because no usable date was read). Stored on the report too.
    date_source: str = "report"
    # Results the AI read but that failed validation and weren't stored, and
    # their names as read, for the person to check against the PDF. Never
    # logged or sent to analytics.
    dropped_count: int = 0
    dropped_names: list[str] = []
    # True when the rule parse is stored though it left some result lines
    # unread (dropped_count of them, with no names), because the AI read that
    # would have read them couldn't be used. False for every other upload,
    # including an AI read whose dropped rows failed validation.
    partial: bool = False
    # HUD-78: True when this report was already imported, so nothing was
    # stored: report_id and the rest describe the earlier report, and code is
    # 'already_imported'. duplicate_match says how it matched: 'file' (the
    # same PDF) or 'lab_and_date' (the same lab and collection date).
    duplicate: bool = False
    code: Optional[str] = None
    duplicate_match: Optional[str] = None


# A lab's flag, read word by word (upper-cased, split on anything that isn't a
# letter or digit, so "*", brackets and spaces are decoration), and what each
# word says: a direction, or 'A' for abnormal or critical with none.
_LAB_FLAG_WORDS = {
    "H": "H", "HH": "H", "HI": "H", "HIGH": "H", "CH": "H",
    "L": "L", "LL": "L", "LO": "L", "LOW": "L", "CL": "L",
    "A": "A", "AA": "A", "ABN": "A", "ABNORMAL": "A", "ALERT": "A",
    "CRIT": "A", "CRITICAL": "A", "PANIC": "A",
}
# Not "C": some labs print it for a comment, a corrected or a calculated
# result, and an 'A' raises a "talk to your doctor" action (HUD-81).

# The words that say the lab marked the result critical, beside its direction
# (HUD-95). Not ALERT or ABNORMAL: some labs print those for any result
# outside the range.
_LAB_CRITICAL_WORDS = frozenset({"HH", "LL", "AA", "CH", "CL", "CRIT", "CRITICAL", "PANIC"})


def _lab_flag(lab_flag) -> Optional[str]:
    """'H', 'L' or 'A' from what the lab printed, else None.

    Every word must be one of _LAB_FLAG_WORDS: "H", "High*", "(L)",
    "Critical High", "Panic - Low", "HH". A direction anywhere wins over
    'A' ("Critical High" is H); both directions at once say only that the
    lab flagged it ('A'). A word that isn't a flag ("Hemolyzed", "Lipemic",
    "Normal") makes the whole flag None: a direction is never read off a
    first letter (HUD-81)."""
    if not isinstance(lab_flag, str):
        return None
    words = [w for w in re.split(r"[^A-Z0-9]+", lab_flag.upper()) if w]
    if not words or any(w not in _LAB_FLAG_WORDS for w in words):
        return None
    says = {_LAB_FLAG_WORDS[w] for w in words}
    directions = says & {"H", "L"}
    if len(directions) == 1:
        return directions.pop()
    return "A"


def _lab_flag_critical(lab_flag) -> bool:
    """True when what the lab printed is a flag (_lab_flag reads it) and
    one of its words marks it critical: "HH", "Critical High", "*LL",
    "Panic". "Hemolyzed Critical" is no flag, so it isn't critical either."""
    if _lab_flag(lab_flag) is None:
        return False
    words = re.split(r"[^A-Z0-9]+", lab_flag.upper())
    return any(w in _LAB_CRITICAL_WORDS for w in words)


def _range_flag(value, low, high, comparator=None) -> tuple[Optional[str], bool]:
    """(flag, ambiguous) from the printed range. flag is 'H', 'L' or None.

    A censored value ("<5", ">2000") says only which side of the limit the
    result is on. It is flagged only when every value it allows is outside
    the range on one side; when some are inside and some outside (">2000"
    against a high of 3000, "<5" against a low of 3), the range can't say,
    and ambiguous is True. A low of 0 or less is no bound for a value that
    can't be negative."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None, False
    try:
        lo = float(low) if low is not None else None
        hi = float(high) if high is not None else None
    except (TypeError, ValueError):
        return None, False
    if lo is not None and lo <= 0:
        lo = None
    if comparator in ("<", "<="):
        # The result is below v ("<"), or at most v ("<=").
        strict = comparator == "<"
        if lo is not None and (v <= lo if strict else v < lo):
            return "L", False
        if (hi is not None and v > hi) or (lo is not None and (v > lo if strict else v >= lo)):
            return None, True
        return None, False
    if comparator in (">", ">="):
        strict = comparator == ">"
        if hi is not None and (v >= hi if strict else v > hi):
            return "H", False
        if (lo is not None and v < lo) or (hi is not None and (v < hi if strict else v <= hi)):
            return None, True
        return None, False
    if hi is not None and v > hi:
        return "H", False
    if lo is not None and v < lo:
        return "L", False
    return None, False


def _flag_of(value, low, high, lab_flag, comparator=None) -> Optional[str]:
    """The flag stored and shown: the lab's own H or L if it printed one;
    else H or L from the printed range; else whatever the lab printed without
    a direction ('A' for abnormal or critical), so it stays on /flagged.
    A censored value the range can't place (see _range_flag) keeps the
    lab's flag, never one derived from the range."""
    lab = _lab_flag(lab_flag)
    if lab in ("H", "L"):
        return lab
    derived, ambiguous = _range_flag(value, low, high, comparator)
    if derived and not ambiguous:
        return derived
    return lab


class WorkoutUploadResult(BaseModel):
    workouts_imported: int
    sets_imported: int
    first_date: Optional[str]
    last_date: Optional[str]


class ImagingUploadResult(BaseModel):
    study_id: int
    study_type: str
    study_date: Optional[str]
    body_part: Optional[str]
    series_count: int
    instance_count: int
    has_report: bool


def _ensure_upload_dir(user_email: str) -> Path:
    """Ensure user upload directory exists."""
    # Hash email for privacy in filesystem
    user_hash = str(uuid.uuid5(uuid.NAMESPACE_DNS, user_email))[:8]
    user_dir = UPLOAD_DIR / user_hash
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir


def _ensure_workout_tables(conn):
    """Ensure workout tables exist."""
    if is_postgres():
        return   # the schema step owns them; hh_app has no CREATE on public (HUD-438)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS strong_workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL DEFAULT '',
            date TEXT NOT NULL,
            start_time TEXT,
            name TEXT,
            duration_seconds INTEGER,
            exercise_count INTEGER,
            set_count INTEGER,
            total_volume REAL
        );
        CREATE INDEX IF NOT EXISTS idx_strong_workouts_user ON strong_workouts(user_id);
        CREATE INDEX IF NOT EXISTS idx_strong_workouts_date ON strong_workouts(date);

        CREATE TABLE IF NOT EXISTS strong_sets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workout_id INTEGER NOT NULL,
            exercise_name TEXT NOT NULL,
            set_order TEXT,
            weight_kg REAL,
            reps INTEGER,
            rpe REAL,
            distance_meters REAL,
            duration_seconds INTEGER,
            notes TEXT,
            FOREIGN KEY (workout_id) REFERENCES strong_workouts(id)
        );
        CREATE INDEX IF NOT EXISTS idx_strong_sets_workout ON strong_sets(workout_id);
        CREATE INDEX IF NOT EXISTS idx_strong_sets_exercise ON strong_sets(exercise_name);
    """)


def _ensure_blood_test_tables(conn):
    """Ensure blood test tables exist."""
    if is_postgres():
        return   # the schema step owns them; hh_app has no CREATE on public (HUD-438)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS blood_test_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL DEFAULT '',
            test_date TEXT NOT NULL,
            lab_name TEXT,
            filename TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_blood_test_reports_user ON blood_test_reports(user_id);
        CREATE INDEX IF NOT EXISTS idx_blood_test_reports_date ON blood_test_reports(test_date);

        CREATE TABLE IF NOT EXISTS blood_test_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            biomarker_name TEXT NOT NULL,
            biomarker_category TEXT,
            value REAL,
            unit TEXT,
            reference_low REAL,
            reference_high REAL,
            flag TEXT,
            FOREIGN KEY (report_id) REFERENCES blood_test_reports(id)
        );
        CREATE INDEX IF NOT EXISTS idx_blood_test_results_report ON blood_test_results(report_id);
        CREATE INDEX IF NOT EXISTS idx_blood_test_results_biomarker ON blood_test_results(biomarker_name);
    """)


def _create_job(conn, user_id: str, job_type: str, filename: str, file_path: str = None,
                file_sha256: str = None) -> str:
    """Create an upload job record."""
    job_id = str(uuid.uuid4())
    conn.execute("""
        INSERT INTO upload_jobs (id, user_id, job_type, status, filename, file_path, created_at, file_sha256)
        VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)
    """, (job_id, user_id, job_type, filename, file_path, datetime.now().isoformat(), file_sha256))
    conn.commit()
    return job_id


def _update_job_status(conn, job_id: str, status: str, error_message: str = None,
                       progress_current: int = None, progress_total: int = None,
                       error_code: str = None):
    """Update job status. `error_code` (HUD-78, with status 'failed') also
    writes error_message to status_line: see _set_job_failed."""
    updates = ["status = ?"]
    params = [status]

    if status == 'processing':
        # Only the first transition stamps it. The annotation phase reports
        # progress through this same call, and every message used to move
        # started_at forward with it.
        updates.append("started_at = COALESCE(started_at, ?)")
        params.append(datetime.now().isoformat())
    elif status in ('completed', 'failed'):
        updates.append("completed_at = ?")
        params.append(datetime.now().isoformat())

    if error_message is not None:
        updates.append("error_message = ?")
        params.append(error_message)

    if error_code is not None:
        updates.append("error_code = ?")
        params.append(error_code)
        updates.append("status_line = ?")
        params.append(error_message)

    if progress_current is not None:
        updates.append("progress_current = ?")
        params.append(progress_current)

    if progress_total is not None:
        updates.append("progress_total = ?")
        params.append(progress_total)

    params.append(job_id)
    conn.execute(f"UPDATE upload_jobs SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()


# =============================================================================
# Blood Test PDF Upload
# =============================================================================

# Image-only scans (screenshots, photographed reports) and unknown lab
# layouts yield nothing from the text/regex parsers. For those we rasterize
# the pages and have Claude read the numbers over the webui channel — same
# path the food/photo vision features use, so it stays on the Claude Code
# subscription rather than metered API tokens.
#
# One AI read takes at most this many pages, and a longer PDF is refused
# (too_complex) rather than read in part. Not the sandbox's 30: the whole
# request must answer inside Cloudflare's ~100 s, and the AI read alone is
# allowed 85 s (BUFFERED_TIMEOUT_CAP_MS) after a sandboxed parse and render
# that can each take up to 45 s. Thirty 2,500 px pages would make the render
# and the read both longer in a budget that is already spent, so a long
# bundle fails as a timeout instead of a clear refusal.
BLOOD_TEST_VISION_MAX_PAGES = int(os.getenv("BLOOD_TEST_VISION_MAX_PAGES", "10"))
# A lab report is a few hundred KB; 20 MB covers a scanned one with room to
# spare. Separate from MAX_UPLOAD_SIZE, which the other routes still use.
BLOOD_TEST_MAX_UPLOAD_SIZE = int(os.getenv("BLOOD_TEST_MAX_UPLOAD_MB", "20")) * 1024 * 1024
# The whole request, checked from Content-Length before the body is read: the
# PDF plus 1 MB for the multipart envelope. A body sent without a length
# (chunked) is still read, and refused by the file-size check after it.
BLOOD_TEST_MAX_REQUEST_SIZE = BLOOD_TEST_MAX_UPLOAD_SIZE + 1024 * 1024

# People with a blood-test upload in flight. One at a time per person, so
# nobody can hold both PDF sandbox slots (pdf_sandbox._MAX_CONCURRENT) and
# stall everyone else's uploads. Only touched on the event loop.
_BLOOD_TEST_IN_FLIGHT: set = set()

# Every refusal from POST /api/upload/blood-test: a stable `code` beside the
# `detail` the person reads (backend/errors.py). Clients branch on the code.
# No detail carries exception text: the real cause is logged, by reason.
BLOOD_TEST_ERRORS: dict[str, tuple[int, Optional[str]]] = {
    "results_unreadable": (422, "{dropped} of {total} results in this PDF couldn't be read, so none "
                                "were saved. Upload the original PDF from your lab's portal, or a "
                                "sharper scan."),
    "too_many_results": (422, "This PDF has {total} results, more than one lab report. Upload one "
                              "report at a time."),
    "busy": (429, "Another request is still running. Try this PDF again in a minute."),
    "reader_unavailable": (503, "Reading reports isn't working right now. Try again in a few minutes."),
    "ai_not_connected": (409, "This report needs Claude to read it. Connect Claude in Settings, "
                              "then upload this PDF again."),
    "too_large": (400, "This PDF is over {mb} MB. Upload a smaller copy, such as one report "
                       "rather than a bundle."),
    "too_complex": (400, None),           # the sandbox's own wording
    "not_a_pdf": (400, "This file isn't a PDF. Upload a PDF of your lab report."),
    "nothing_found": (400, "This PDF couldn't be read. Upload the original PDF from your lab's portal."),
    "rate_limited": (429, "Too many uploads in the last hour. Try again later."),
    "upload_failed": (500, "This PDF couldn't be saved. Try again in a few minutes."),
}


def _log_failure(what: str, e: BaseException) -> None:
    """Log an unexpected failure by type and where it happened, without its
    message: the message of an error raised while reading a report can carry
    model output or a value from the page."""
    import traceback
    frames = "".join(traceback.format_tb(e.__traceback__)[-4:])
    logger.error("%s (%s)\n%s", what, type(e).__name__, frames)


def _refusal(code: str, detail: Optional[str] = None, headers: Optional[dict] = None,
             **fmt):
    """The CodedHTTPException for a blood-test refusal. `detail` overrides the
    table's copy (for the codes whose text comes from elsewhere); `fmt` fills
    the table's placeholders."""
    from ..errors import CodedHTTPException
    status, template = BLOOD_TEST_ERRORS[code]
    text = detail if detail is not None else (template or "").format(**fmt)
    return CodedHTTPException(status_code=status, code=code, detail=text, headers=headers)


_VISION_BIOMARKER_PROMPT = """This is a health / blood test report (it may be a screenshot or a photo of a screen). Read every numeric measurement and return it as JSON.

Return exactly one JSON object with this shape:
{
  "lab_name": string or null,        // the lab or provider name if shown, e.g. "Neko Health"
  "test_date": string or null,       // ISO YYYY-MM-DD — the scan / collection / "last updated" date
  "biomarkers": [
    {
      "name": string,                // the test name exactly as printed, e.g. "Glucose, Random", "BUN", "Heart age"
      "value": string,               // the result exactly as printed, e.g. "5.2", "<5", ">2000", "≤0.3"
      "unit": string or null,        // e.g. "mmol/L", "bpm", "%", "ms", "years"; null if unitless
      "category": string or null,    // the report's section heading, e.g. "Blood fats", "Heart & circulation"
      "range_low": number or null,   // lower end of the reference range IF the report shows one
      "range_high": number or null,  // upper end of the reference range IF the report shows one
      "flag": "H" | "L" | "A" | null, // "H" if flagged high/elevated/"monitor" above range, "L" if low,
                                     // "A" if flagged abnormal or critical with no direction, else null
      "critical": true | false       // true ONLY if the report itself marks this result critical or panic
                                     // (e.g. "Critical", "Panic", "HH", "LL", "CH", "CL"); else false.
                                     // Never infer it from the value or from your own medical judgment.
    }
  ]
}

Rules:
- Names: copy each test name verbatim, exactly as the report prints it, with every qualifier it carries:
  "Glucose (Random)", "Fasting Glucose", "Insulin, Fasting", "BUN", "Urea Nitrogen", "Urea", "LDL (calc.)".
  Never shorten, expand, normalize, correct or translate a name; "BUN" stays "BUN" and "Urea" stays "Urea".
- Values: copy each result exactly as printed, including any "<", ">", "≤" or "≥" in front of the number
  ("<5" stays "<5", never 5). Only the result itself: no unit, flag or range in the value.
- Include every single-value NUMERIC metric. Split blood pressure into two entries: "Systolic blood pressure" and "Diastolic blood pressure" (unit "mmHg").
- SKIP anything that is not a single number or one of these printed words: waveform or audio recordings (ECG traces, heart-sound recordings), embedded images, and free-text statements. A result a lab prints in words (Reactive, Non Reactive, Negative, Positive, Detected, Not Detected) is a value: copy the words.
- Do NOT invent values or reference ranges. If you cannot read a number confidently, omit that entry.
- Reference ranges: read them from the report where shown — as "0.0 - 5.0", as "< 5.0" (range_low null,
  range_high 5.0), as "> 1.2" (range_low 1.2, range_high null), or from a labelled normal band on a chart.
  Leave BOTH null when the report shows no range for that marker. A wrong range is worse than none.
- If this is not a health report, return {"lab_name": null, "test_date": null, "biomarkers": []}.
"""

def _opt_float(v):
    """A reference bound if it reads as a number, else None. The model is told
    to omit rather than guess, so anything unparseable is dropped rather than
    coerced into a bound that would silently mis-flag a result."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: an int too large for a float (10**400).
        return None


_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def _parse_json_object(text: str) -> dict:
    """Pull the first JSON object out of Claude's reply, tolerating stray
    prose or code fences if the system hint wasn't fully honoured."""
    if not text or not text.strip():
        raise ValueError("empty reply from vision channel")
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lstrip().lower().startswith("json"):
            cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
    m = _JSON_OBJECT_RE.search(cleaned)
    if not m:
        raise ValueError("no JSON object in vision reply")
    return json.loads(m.group(0))


async def _render_pdf_pages(pdf_bytes: bytes, max_pages: int) -> list:
    """PNG bytes for every page, rendered by pypdfium2 in the PDF sandbox (a
    killable child process with memory, CPU and time limits), each side at
    most 2,500 px however large the page claims to be. A PDF of more than
    max_pages pages is refused (PdfRefused, too_complex), never rendered in
    part: the AI read must see the whole report or none of it."""
    from ..services import pdf_sandbox
    return await pdf_sandbox.render(pdf_bytes, max_pages, all_pages=True)


async def _parse_pdf_text(pdf_bytes: bytes) -> dict:
    """parse_blood_test_pdf() on the bytes, in the PDF sandbox."""
    from ..services import pdf_sandbox
    return await pdf_sandbox.parse(pdf_bytes)


# Treat very short panels as possible partial reads.
_MIN_PLAUSIBLE_BIOMARKERS = 8

# A value (and maybe a unit) glued onto the end of a name: "Creatine Kinase
# 310 U/L", "Globulin 20 g/L". The number has to be a whole word of its own,
# so the digits in "Free T4", "Hemoglobin A1c", "Vitamin B12" and "Vitamin D,
# 25-OH" are not taken for one.
_GLUED_VALUE_AT_END = re.compile(r"\s[<>]?\d[\d,]*(?:\.\d+)?(?:\s+[^\s\d][^\s]*)?$")


def _name_has_glued_value(name: str) -> bool:
    return bool(_GLUED_VALUE_AT_END.search((name or "").strip()))


# The US layouts each checked row for row against a corpus fixture
# (pipeline/fixtures/blood). Only these may report fewer than
# _MIN_PLAUSIBLE_BIOMARKERS rows: a three-marker thyroid panel is a real Quest
# report. An allowlist, not a denylist, so a layout added later starts out
# checked rather than trusted.
_CORPUS_CHECKED_LAYOUTS = frozenset({
    "quest", "labcorp_v1", "labcorp_v2", "labcorp_doc1", "function_health", "mychart"})

# More candidate result lines than this went unparsed, and the parse is
# partial: at least 3, or more than a tenth of the rows that did parse.
_MIN_UNPARSED_TOLERATED = 2
_UNPARSED_FRACTION = 0.10


def _too_many_unparsed(unparsed: int, parsed: int) -> bool:
    return unparsed > max(_MIN_UNPARSED_TOLERATED, parsed * _UNPARSED_FRACTION)


def _text_parse_problems(biomarkers: list, layout: Optional[str] = None,
                         unparsed_rows: int = 0) -> list:
    """Every reason the regex parse only resembles a result set, in order:
    'empty', 'unparsed', 'thin', 'mangled'. Empty when it looks right. See
    _text_parse_looks_wrong for what each means."""
    if not biomarkers:
        return ["empty"]
    problems = []
    if _too_many_unparsed(_unparsed_count(unparsed_rows), len(biomarkers)):
        problems.append("unparsed")
    if layout not in _CORPUS_CHECKED_LAYOUTS and len(biomarkers) < _MIN_PLAUSIBLE_BIOMARKERS:
        problems.append("thin")
    mangled = sum(
        1 for b in biomarkers
        if _name_has_glued_value(str(b.get('name') or ''))
        or len(str(b.get('name') or '')) > 45
        or str(b.get('unit') or '').strip() in {'-', '\u2013', '\u2014'}
    )
    if mangled > len(biomarkers) * 0.2:
        problems.append("mangled")
    return problems


def _unparsed_count(unparsed_rows) -> int:
    try:
        return max(0, int(unparsed_rows or 0))
    except (TypeError, ValueError):
        return 0


def _text_parse_looks_wrong(biomarkers: list, layout: Optional[str] = None,
                            unparsed_rows: int = 0) -> bool:
    """Did the regex parser produce something that only resembles a result set?

    It looks wrong, and the AI read is tried, when any of these holds:
      * it found no rows
      * it passed over more candidate result lines than it parsed allows:
        more than max(2, 10% of the parsed rows). The parser counts the
        lines that look like a result but match no row pattern
        (`unparsed_rows`; 0 when a parser doesn't report it). A Quest report
        once stored 23 of its 43 rows with nothing said, because a known
        layout was trusted whatever it left behind.
      * names carry their own value and unit ("Creatine Kinase 310 U/L"),
        which is what a backtracking regex leaves behind when the range
        separator isn't the character it expected; more than a fifth of
        the rows like that is wrong in every layout
      * the layout is not one of _CORPUS_CHECKED_LAYOUTS and it has fewer
        than _MIN_PLAUSIBLE_BIOMARKERS rows.

    Names with digits are fine everywhere ("Free T4", "A1c", "B12"); the old
    any-digit test refused correct US reads.
    """
    problems = _text_parse_problems(biomarkers, layout, unparsed_rows)
    if problems:
        # Counts and reasons only.
        logger.warning("blood test: text parse looks wrong (%s; %d rows, %d unparsed); "
                       "falling back to vision", ",".join(problems), len(biomarkers or []),
                       _unparsed_count(unparsed_rows))
    return bool(problems)


# The lead's call on a partial report (HUD-28, option 2): a rule parse judged
# wrong only for the result lines it couldn't read, that still read at least
# this share of them (parsed / (parsed + unparsed)), is stored as it is when
# the AI read can't be used, with the unread count said in the response.
_PARTIAL_MIN_COVERAGE = 0.90
# The refusals that mean the AI read couldn't be used at all, as opposed to
# a read that ran and failed.
_AI_UNUSABLE_CODES = frozenset({"ai_not_connected", "busy", "reader_unavailable"})


def _partial_parse_storable(problems: list, parsed: int, unparsed: int) -> bool:
    """Whether a rule parse with these problems may be stored as a partial
    report when the AI read can't be used: unparsed rows are its only
    problem, and coverage is at least _PARTIAL_MIN_COVERAGE."""
    if problems != ["unparsed"] or parsed <= 0 or unparsed <= 0:
        return False
    return parsed / (parsed + unparsed) >= _PARTIAL_MIN_COVERAGE


def _ai_could_not_read(exc) -> bool:
    """A refusal from the AI read that means it couldn't be used: Claude not
    connected, the reader unavailable or busy, or a PDF over the AI's page
    cap."""
    return getattr(exc, "code", None) in _AI_UNUSABLE_CODES or bool(getattr(exc, "ai_page_cap", False))


def _claude_unavailable_sync(user_id) -> Optional[str]:
    """Why this person's AI read can't run, as a refusal code, or None when
    it can (or when the check itself can't tell: the read then decides).
    Blocking: one broker round trip."""
    from ..services import claude_tenants as ct
    try:
        st = ct.status(int(user_id))
    except ct.TenantBrokerUnavailable as e:
        logger.error("blood test: AI reader unavailable (%s)", type(e).__name__)
        return "reader_unavailable"
    except Exception as e:
        logger.warning("blood test: Claude status check failed (%s)", type(e).__name__)
        return None
    if st.get("connected"):
        return None
    from ..services.claude_extract import _operator
    # An operator has no login of their own; without the shared fallback
    # the read can't run, and that is the server's problem, not theirs.
    return "reader_unavailable" if _operator(int(user_id)) else "ai_not_connected"


async def _claude_unavailable(user_id) -> Optional[str]:
    """_claude_unavailable_sync off the event loop. Checked before the PDF
    is rendered, so a person without Claude hears that first, not about the
    AI read's page cap."""
    return await asyncio.to_thread(_claude_unavailable_sync, user_id)


def _clean_row_name(raw):
    """A row's name as validation and storage will see it (clean_name: NFKC,
    no invisible or control characters, capped). A name over the cap is left
    as it is, so validation drops it as too long rather than storing a
    truncated name that may resolve to something else."""
    from ..services.blood_test_validation import MAX_NAME_LEN, clean_name
    if isinstance(raw, str) and len(raw.strip()) > MAX_NAME_LEN:
        return raw
    return clean_name(raw) or ""


def _coerce_ai_row(b: dict, normalize_biomarker_name, get_category, clean_unit) -> Optional[dict]:
    """One AI-read row in the shape the text parsers return, or None for a
    row the normalizer ignores (lab and sample ids). May raise on a malformed
    row; the caller turns that into a dropped row."""
    # Cleaned before anything reads it, so a zero-width space can't make
    # "Glu\u200bcose" miss normalization and the glucose checks.
    raw_name = _clean_row_name(b.get("name"))
    # The value stays as the model returned it: validate_ai_rows parses it,
    # and one that can't be read counts against the read instead of
    # disappearing without trace.
    value = b.get("value")
    if not raw_name:
        return {"name": "", "value": value}

    std_name = normalize_biomarker_name(raw_name)
    if not std_name:  # IGNORE_BIOMARKERS (lab/sample ids, etc.)
        return None

    category = get_category(std_name)
    if category == "Other" and isinstance(b.get("category"), str) and b.get("category"):
        category = b.get("category")

    flag = b.get("flag")
    if not isinstance(flag, str) or flag not in ("H", "L", "A"):
        flag = None
    # HUD-95: only a JSON true counts; "yes", 1 or "true" are not true.
    critical = b.get("critical") is True

    unit = b.get("unit")
    if unit is not None and not isinstance(unit, str):
        # A number, list or dict is not a unit; clean_unit raises on them.
        raise TypeError("unit is not text")

    return {
        "name": std_name,
        "category": category,
        "value": value,
        "value_text": None,
        "unit": clean_unit(unit, std_name),
        # Preserve bounds extracted from the report for validation and charts.
        "range_low": _opt_float(b.get("range_low")),
        "range_high": _opt_float(b.get("range_high")),
        "range_text": None,
        "flag": flag,
        "critical": critical,
    }


async def _extract_blood_test_via_vision(pdf_bytes: bytes, user_id: int) -> dict:
    """Vision fallback for image-only / unknown-format reports. Renders the
    PDF and has Claude read the numbers. Returns the same shape as
    parse_blood_test_pdf: {lab_name, test_date, biomarkers:[...]}."""
    from ..services.pdf_sandbox import PdfRefused, PdfSandboxBusy, PdfSandboxError
    try:
        pages = await _render_pdf_pages(pdf_bytes, BLOOD_TEST_VISION_MAX_PAGES)
    except PdfSandboxBusy:
        raise _refusal("busy", headers={"Retry-After": "30"})
    except PdfRefused as e:
        # Too many pages, unreadable, or over the sandbox's limits. The
        # sandbox's wording is written for the person; its code says which.
        code = getattr(e, "code", "too_complex")
        exc = _refusal(code, str(e) if code == "too_complex" else None)
        # More pages than one AI read takes: the read couldn't be used, which
        # is not the same as a PDF the sandbox can't handle at all.
        exc.ai_page_cap = getattr(e, "kind", None) == "too_many_pages_to_read"
        raise exc
    except PdfSandboxError as e:
        logger.error("blood test: PDF renderer unavailable (%s)", type(e).__name__)
        raise _refusal("reader_unavailable")
    except Exception as e:
        logger.warning("blood test: rendering for the AI read failed (%s)", type(e).__name__)
        raise _refusal("nothing_found")

    if not pages:
        return {"lab_name": None, "test_date": None, "biomarkers": []}

    # Tool-less and single-turn, for everyone including operators: the page
    # is untrusted input, so the model reading it gets no MCP tools and never
    # reaches the operator's session (HUD-28 security review).
    from ..services.claude_extract import MODEL_SONNET, extract_with_images
    reply = await extract_with_images(
        _VISION_BIOMARKER_PROMPT + (
            "\n\nThe report continues on further pages; read all of them."
            if len(pages) > 1 else ""),
        [(png, "image/png") for png in pages],
        user_id=user_id,
        timeout_ms=cap_buffered_timeout(None),
        feature="lab_extract",
        model=MODEL_SONNET,
    )

    # Run vision-read names through the SAME normalization the text/regex
    # parsers use, so a Neko "HDL" merges into the existing "HDL Cholesterol"
    # history (canonical display name + category + unit) instead of forking a
    # new trend. Unknown Neko-only metrics (Heart age, ABI, …) fall through
    # normalize_biomarker_name unchanged; for those we keep the report's own
    # section heading as the category since get_category only knows lab panels.
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent.parent))
    from pipeline.blood_test_parser import (
        normalize_biomarker_name,
        get_category,
        clean_unit,
    )

    try:
        data = _parse_json_object(reply)
    except ValueError:
        # Not JSON: the model couldn't make a result set of the pages. Its
        # reply is untrusted text and stays out of the logs.
        logger.warning("blood test: the AI read returned no JSON")
        raise _refusal("nothing_found")
    if not isinstance(data, dict):
        raise _refusal("nothing_found")
    rows = data.get("biomarkers") or []
    if not isinstance(rows, list):
        rows = []
    biomarkers = []
    for b in rows:
        if not isinstance(b, dict):
            biomarkers.append(b)  # validation counts it as dropped
            continue
        # One malformed row (an int too big for a float, a unit that is a
        # dict) must cost that row, not the read: any error here leaves a
        # row with no value, which validation drops and counts.
        try:
            row = _coerce_ai_row(b, normalize_biomarker_name, get_category, clean_unit)
        except Exception as e:
            logger.warning("blood test: an AI row could not be read (%s)", type(e).__name__)
            try:
                name = _clean_row_name(b.get("name"))
            except Exception:
                name = ""
            row = {"name": name, "value": None}
        if row is not None:
            biomarkers.append(row)

    return {
        "lab_name": data.get("lab_name"),
        "test_date": data.get("test_date"),
        "biomarkers": biomarkers,
    }


class _BloodTestRoute(APIRoute):
    """The blood-test route, with its body size checked from Content-Length
    before FastAPI reads the multipart body: a dependency or the handler
    itself runs only after the whole body has been read and spooled."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def capped(request: Request):
            length = request.headers.get("content-length") or ""
            if length.strip().isdigit() and int(length) > BLOOD_TEST_MAX_REQUEST_SIZE:
                return _coded_response(_refusal(
                    "too_large", mb=BLOOD_TEST_MAX_UPLOAD_SIZE // (1024 * 1024)))
            return await handler(request)
        return capped


def _coded_response(exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": exc.detail, "code": exc.code},
                        headers={"Connection": "close"})


async def upload_blood_test(
    file: UploadFile = File(...),
    user: User = Depends(require_auth),
):
    """
    Upload a blood test PDF and parse biomarkers.
    Supports PDFs from various labs (auto-detected).

    Every refusal is a JSON body {"detail", "code"}; the codes are the keys of
    BLOOD_TEST_ERRORS.
    """
    # Validate file type
    if not (file.filename or "").lower().endswith('.pdf'):
        raise _refusal("not_a_pdf")

    # One in flight per person (security review F4). Checked before the
    # hourly limit, so a busy refusal doesn't use up an upload (N3). No await
    # between the check and the add, so two requests can't both pass it.
    if user.user_id in _BLOOD_TEST_IN_FLIGHT:
        raise _refusal("busy", headers={"Retry-After": "30"})

    # One upload is a sandboxed parse, maybe a render and a Claude read: ten
    # an hour per person (the middleware also limits per address).
    from ..middleware.rate_limit import hit_user
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/upload/blood-test")
    if not allowed:
        raise _refusal("rate_limited", headers={"Retry-After": str(retry_after)})

    _BLOOD_TEST_IN_FLIGHT.add(user.user_id)
    try:
        return await _upload_blood_test(file, user)
    finally:
        _BLOOD_TEST_IN_FLIGHT.discard(user.user_id)


async def _upload_blood_test(file: UploadFile, user: User) -> BloodTestUploadResult:
    # Cheap checks before any parser sees the bytes. Read one byte past the
    # cap rather than the whole body, so a 500 MB upload never sits in memory.
    content = await file.read(BLOOD_TEST_MAX_UPLOAD_SIZE + 1)
    return await _process_blood_test_bytes(content, file.filename, user)


async def _process_blood_test_bytes(
    content: bytes,
    filename: Optional[str],
    user: User,
    *,
    stage_cb=None,
) -> BloodTestUploadResult:
    if len(content) > BLOOD_TEST_MAX_UPLOAD_SIZE:
        raise _refusal("too_large", mb=BLOOD_TEST_MAX_UPLOAD_SIZE // (1024 * 1024))
    from ..services import pdf_sandbox
    if not pdf_sandbox.looks_like_pdf(content):
        raise _refusal("not_a_pdf")

    if stage_cb:
        stage_cb("extract", "running", "Extracting PDF text…")

    # The PDF goes to the sandbox over a pipe, and nothing is written under
    # /data/uploads, so a crash cannot leave a report there. It is not purely
    # in memory: Starlette's multipart parser spools a file part over 1 MB to
    # a temporary file, which it deletes when the request ends.
    try:
        parse_started = time.time()
        parser_used = "rules"
        ai_dropped = 0
        # The dropped rows of the read that is stored: (count, names).
        dropped: tuple[int, list] = (0, [])
        from ..services.blood_test_validation import (
            MAX_FILENAME_LEN, MAX_LAB_NAME_LEN, clean_text, valid_test_date)

        # Parse the PDF in the sandbox. Too many pages or over its limits is
        # refused; the parser raising on a layout it can't handle falls
        # through to the AI read, the same as a parse that found nothing.
        try:
            result = await _parse_pdf_text(content)
        except pdf_sandbox.PdfSandboxBusy:
            raise _refusal("busy", headers={"Retry-After": "30"})
        except pdf_sandbox.PdfRefused as e:
            code = getattr(e, "code", "too_complex")
            raise _refusal(code, str(e) if code == "too_complex" else None)
        except pdf_sandbox.PdfParseFailed:
            logger.warning("blood test: text parse failed; falling back to vision")
            result = {"lab_name": None, "test_date": None, "biomarkers": []}
        except pdf_sandbox.PdfSandboxError as e:
            logger.error("blood test: PDF sandbox unavailable (%s)", type(e).__name__)
            raise _refusal("reader_unavailable")

        # Every name, rules or AI, is cleaned before anything resolves it, so
        # validation, storage and the parse check all see the same name.
        from ..services.blood_test_validation import clean_name
        biomarkers = []
        for b in result.get('biomarkers') or []:
            if isinstance(b, dict):
                name = clean_name(b.get('name'))
                if name:
                    biomarkers.append({**b, 'name': name})

        # Request a second pass for thin or malformed results as well as empty ones.
        # just an empty one.
        # unparsed_rows: the parser's count of result-like lines it couldn't
        # read; absent from a parser that doesn't count, which reads as 0.
        if stage_cb:
            stage_cb("extract", "completed", "Report extracted")
            stage_cb("parse", "running", "Parsing biomarkers…")
        unparsed = _unparsed_count(result.get('unparsed_rows'))
        partial = False
        if not biomarkers or _text_parse_looks_wrong(biomarkers, result.get('layout'), unparsed):
            # Stored as it is if the AI read can't be used (option 2).
            partial_ok = _partial_parse_storable(
                _text_parse_problems(biomarkers, result.get('layout'), unparsed),
                len(biomarkers), unparsed)
            vision, ai_unusable = None, None
            blocked = await _claude_unavailable(user.user_id)
            if blocked is not None:
                ai_unusable = _refusal(blocked)
            else:
                try:
                    vision = await _extract_blood_test_via_vision(content, user.user_id)
                except HTTPException as e:
                    if not _ai_could_not_read(e):
                        raise
                    ai_unusable = e
                except ClaudeNotConnected:
                    ai_unusable = _refusal("ai_not_connected")
                except ClaudeBusy:
                    ai_unusable = _refusal("busy", headers={"Retry-After": "30"})
                except (ClaudeChannelError, ClaudeChannelUnavailable) as e:
                    logger.error("blood test: AI reader unavailable (%s)", type(e).__name__)
                    ai_unusable = _refusal("reader_unavailable")
                except Exception as e:
                    _log_failure("blood test: AI read failed", e)
                    ai_unusable = _refusal("reader_unavailable")

            if ai_unusable is not None:
                if not partial_ok:
                    raise ai_unusable
                # Counts only.
                logger.info("blood test: AI read unusable (%s); storing the rule parse with "
                            "%d rows read and %d unread (%.1f%% coverage)",
                            getattr(ai_unusable, "code", "?"), len(biomarkers), unparsed,
                            100.0 * len(biomarkers) / (len(biomarkers) + unparsed))
                partial = True
                # The parser counts unread lines but keeps no names for them.
                dropped = (unparsed, [])
        else:
            vision = None

        if vision is not None:
            # HUD-28: every AI row must be a number above zero, in a unit the
            # registry can store, and plausible once converted. Failing rows
            # are dropped and counted (logged by reason, never name or value).
            # A read where too many fail is not stored in part, and the text
            # parse already looked wrong, so it is no fallback either. Rows
            # whose unit can't say what scale they're on are kept as printed
            # (checked.unresolved). Names resolve against the alias table, with
            # their unit, exactly as storage will resolve them.
            checked = await asyncio.to_thread(_validate_ai_rows, vision.get('biomarkers') or [])
            ai_dropped = checked.dropped_count
            if checked.dropped:
                from collections import Counter
                logger.warning("blood test: AI read dropped %d/%d rows %s", checked.dropped_count,
                               checked.total, dict(Counter(reason for _, reason in checked.dropped)))
            if checked.unresolved:
                from collections import Counter
                logger.info("blood test: AI read kept %d/%d rows as printed %s", len(checked.unresolved),
                            checked.total, dict(Counter(r.get('unresolved') for r in checked.unresolved)))
            if checked.too_many_rows:
                raise _refusal("too_many_results", total=checked.total)
            if checked.refused:
                raise _refusal("results_unreadable", dropped=checked.dropped_count, total=checked.total)
            vision_biomarkers = checked.kept + checked.unresolved
            # Take whichever read more of the page. A thin text parse that
            # still beat vision is kept; usually it doesn't.
            if len(vision_biomarkers) <= len(biomarkers) and biomarkers:
                logger.info("blood test: keeping text parse (%d rows) over "
                            "vision (%d)", len(biomarkers), len(vision_biomarkers))
            else:
                biomarkers = vision_biomarkers
                parser_used = "ai"
                dropped = (checked.dropped_count, checked.dropped_names)
                # The text parse produced no usable rows, so its metadata (the
                # generic-fallback lab name is a bogus "Alderley…" label, and
                # the date is None) is meaningless here — adopt the vision
                # values. Only when vision's rows are the ones stored.
                result['lab_name'] = vision.get('lab_name')
                result['test_date'] = vision.get('test_date') or result.get('test_date')

        if not biomarkers:
            raise _refusal("nothing_found")

        # Whenever the rule parse is what gets stored, its unread lines are
        # reported, not only when the AI couldn't take over: a parse that read
        # 95% passes the coverage check, and its 5% must still show as "not
        # read" rather than vanish.
        if parser_used == "rules" and unparsed > 0 and not partial:
            partial = True
            dropped = (unparsed, [])

        # Rule-parsed rows get the same unit resolution as an AI read: a row
        # whose unit can't say what scale it is on is stored as printed, with
        # the reason, and a missing unit may be read from the range.
        if parser_used == "rules":
            biomarkers = await asyncio.to_thread(_resolve_rule_rows, biomarkers)

        # The lab name may be model output, and the filename is the person's
        # (often with a patient name in it: never log it). Both are stored and
        # shown, so control characters go and length is capped.
        result['lab_name'] = clean_text(result.get('lab_name'), MAX_LAB_NAME_LEN)
        stored_filename = clean_text(filename, MAX_FILENAME_LEN)

        # test_date is NOT NULL, and a bogus one (2099, or not a date) would
        # be the "latest" panel forever and break PhenoAge's age arithmetic.
        # Without a real date between 1990 and tomorrow, use the upload date
        # and say so in the response and on the report (date_source).
        test_date_from_upload = False
        valid_date = valid_test_date(result.get('test_date'))
        if valid_date is None:
            if result.get('test_date'):
                logger.warning("blood test: test date from the %s parse rejected", parser_used)
            valid_date = datetime.now().strftime('%Y-%m-%d')
            test_date_from_upload = True
        result['test_date'] = valid_date

        if stage_cb:
            stage_cb("parse", "completed", f"Parsed {len(biomarkers):,} biomarkers")
            stage_cb("save", "running", "Saving results…")
        # The inserts and the recomputes (supplements, PhenoAge, the genetic
        # priors) are blocking database work: run them on a worker thread so
        # a slow recompute doesn't hold up every other request.
        stored = await asyncio.to_thread(
            _store_unless_duplicate, user, result, biomarkers, stored_filename,
            parser_used, ai_dropped, parse_started, test_date_from_upload, dropped, partial)
        if stage_cb:
            stage_cb("save", "completed", f"Saved {stored.biomarkers_count} biomarkers")
        return stored

    except HTTPException:
        raise
    except Exception as e:
        _log_failure("blood test: upload failed", e)
        raise _refusal("upload_failed")


# =============================================================================
# Lab report dedup and import_outcome (HUD-78 Phase 0a, 0d)
# =============================================================================
#
# Kept out of the handler above: the route is upload_blood_test_tracked,
# which answers a file already imported before the handler runs, and the
# handler stores through _store_unless_duplicate, which answers the same lab
# and collection date. The matching itself is services/lab_dedup.py.

import contextvars  # noqa: E402

BLOOD_TEST_DUPLICATE_CODE = "already_imported"
# The uploaded PDF's hash, from the route to the store (asyncio.to_thread
# copies the context), so the handler's signature stays as it is.
_LAB_UPLOAD_SHA: contextvars.ContextVar = contextvars.ContextVar("lab_upload_sha", default=None)


def _duplicate_result(user: User, report_id: int, match: str) -> Optional[BloodTestUploadResult]:
    """The earlier report, shaped as an upload result with duplicate set."""
    from ..services import lab_dedup
    with get_db_context() as conn:
        earlier = lab_dedup.earlier_report(conn, user.user_id, report_id)
    if earlier is None:
        return None
    markers = []
    for r in earlier["rows"]:
        try:
            value = float(r["value"]) if r.get("value") is not None else None
        except (TypeError, ValueError):
            value = None
        comparator = r.get("value_comparator")
        markers.append(BloodTestMarker(
            name=str(r.get("biomarker_name") or ""), category=r.get("biomarker_category"), value=value,
            unit=r.get("unit"), reference_low=r.get("reference_low"), reference_high=r.get("reference_high"),
            flag=r.get("flag"), unresolved=r.get("unresolved"),
            value_comparator=comparator if comparator in _VALUE_COMPARATORS else None))
    markers.sort(key=lambda m: (m.flag is None, m.category or "", m.name))
    date_source = earlier.get("date_source") or "report"
    test_date = earlier.get("test_date")
    if hasattr(test_date, "strftime"):
        test_date = test_date.strftime("%Y-%m-%d")
    return BloodTestUploadResult(
        report_id=earlier["report_id"], test_date=str(test_date or "Unknown"),
        lab_name=earlier.get("lab_name"), biomarkers_count=len(markers),
        flagged_count=sum(1 for m in markers if m.flag), results=markers,
        parser=earlier.get("parser"), test_date_from_upload=date_source == "upload",
        date_source=date_source, dropped_count=int(earlier.get("unread_count") or 0),
        duplicate=True, code=BLOOD_TEST_DUPLICATE_CODE, duplicate_match=match)


def _store_unless_duplicate(user: User, result: dict, biomarkers: list, stored_filename,
                            parser_used: str, ai_dropped: int, parse_started: float,
                            test_date_from_upload: bool, *rest, **kw) -> BloodTestUploadResult:
    """_store_blood_test, unless this person already has this report: the
    same lab, collection date and markers (decision 4, refined so a
    different panel drawn the same day isn't lost; services/lab_dedup.py):
    every marker already on the earlier report with equal values. Then that
    report, with duplicate set, and nothing stored. Records the file's hash
    and the marker fingerprint on the report it stores."""
    from ..services import lab_dedup
    earlier = None
    try:
        new = _new_marker_values(biomarkers)
    except Exception as e:  # noqa: BLE001 — without it there is no lab+date match
        _log_failure("blood test: marker fingerprint failed", e)
        new = None
    if not test_date_from_upload and new is not None:
        try:
            with get_db_context() as conn:
                candidates = lab_dedup.reports_by_lab_and_date(
                    conn, user.user_id, result.get("lab_name"), result.get("test_date"))
                if candidates:
                    for rid in candidates:
                        if lab_dedup.same_report(new, lab_dedup.earlier_markers(conn, user.user_id, rid)):
                            earlier = rid
                            break
        except Exception as e:  # noqa: BLE001 — a failed check must not lose the upload
            _log_failure("blood test: lab and date check failed", e)
            earlier = None
        if earlier is not None:
            dup = _duplicate_result(user, earlier, "lab_and_date")
            if dup is not None:
                logger.info("blood test: already imported (lab and date); nothing stored")
                return dup
    stored = _store_blood_test(user, result, biomarkers, stored_filename, parser_used, ai_dropped,
                               parse_started, test_date_from_upload, *rest, **kw)
    sha = _LAB_UPLOAD_SHA.get()
    try:
        with get_db_context() as conn:
            lab_dedup.remember(conn, user.user_id, stored.report_id, sha, new)
    except Exception as e:  # noqa: BLE001 — the report is stored; only its dedup is lost
        _log_failure("blood test: could not record the file hash", e)
    return stored


def _new_marker_values(biomarkers: list) -> list[tuple]:
    """(marker_key, value, comparator, text) for each row about to be
    stored, keyed and converted the way _store_blood_test will store it,
    resolved read-only (nothing recorded for a report that may not be
    stored). `text` is the result as printed when it isn't a number
    ("Negative"), else None."""
    from ..services import biomarker_registry as breg
    from ..services import lab_dedup

    def number(v):
        if isinstance(v, bool) or v is None:
            return None
        if isinstance(v, (int, float)):
            return float(v)
        try:
            return float(str(v).strip())
        except ValueError:
            return None

    def run(resolve):
        out = []
        for b in biomarkers:
            name, unit = b.get('name'), b.get('unit')
            raw = b.get('value')
            num = number(raw)
            text = None
            if num is None:
                text = b.get('value_text') if b.get('value_text') is not None else (
                    raw if isinstance(raw, str) else None)
                text = lab_dedup.norm_text(text)
            comparator = _stored_fields(b).get("value_comparator")
            comparator = comparator if comparator in _VALUE_COMPARATORS else None
            cid = None if b.get('unresolved') else resolve(name, unit)
            value = num
            if cid and num is not None:
                value, _ = _to_canonical(breg, cid, num, unit, name, b.get('range_high'))
            if value is not None and (value != value or value in (float("inf"), float("-inf"))):
                value = None
            key = lab_dedup.marker_key(cid, (breg.display_name_for_id(cid) if cid else None) or name)
            out.append((key, value, comparator, text))
        return out
    return _read_only_resolver_call(run)


def _lab_duplicate_by_file(user: User, sha: str) -> Optional[BloodTestUploadResult]:
    from ..services import lab_dedup
    with get_db_context() as conn:
        earlier = lab_dedup.report_by_sha(conn, user.user_id, sha)
    return _duplicate_result(user, earlier, "file") if earlier is not None else None


def _lab_outcome(user: User, outcome: str, code: Optional[str], started: float) -> None:
    try:
        from ..services import funnel
        funnel.import_outcome(user.user_id, "lab_pdf", outcome, code=code,
                              duration_s=time.time() - started)
    except Exception:  # noqa: BLE001
        logger.debug("import_outcome not sent", exc_info=True)


# Refusals that say "try again later", not "this file": not history entries.
_LAB_FAILURES_NOT_RECORDED = frozenset({"busy", "rate_limited"})


def _record_lab_failure(user: User, code: Optional[str], sha: Optional[str]) -> None:
    """One lab_upload_failures row (m172) for the Add data history: the code
    and the file's hash, never its name or content. Never raises."""
    if code in _LAB_FAILURES_NOT_RECORDED:
        return
    code = code if code in BLOOD_TEST_ERRORS else "upload_failed"
    try:
        with get_db_context() as conn:
            conn.execute("DELETE FROM lab_upload_failures WHERE user_id = %s "
                         "AND created_at < now() - interval '90 days'", (user.user_id,))
            conn.execute("INSERT INTO lab_upload_failures (user_id, error_code, file_sha256) "
                         "VALUES (%s, %s, %s)", (user.user_id, code, sha))
            conn.commit()
    except Exception as e:  # noqa: BLE001
        _log_failure("blood test: could not record the failure", e)


@router.get("/blood-test/failures")
def list_lab_failures(user: User = Depends(require_auth)):
    """The person's refused lab uploads from the last 30 days, newest first,
    for the Add data history (HUD-78). A refused file that was later
    imported (the same hash on a stored report) is left out. Each entry is
    {id, error_code, created_at}; the copy is the client's, keyed on the
    code (BLOOD_TEST_ERRORS)."""
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT f.id, f.error_code, f.created_at FROM lab_upload_failures f
            WHERE f.user_id = %s AND f.created_at >= now() - interval '30 days'
              AND NOT (f.file_sha256 IS NOT NULL AND EXISTS (
                  SELECT 1 FROM blood_test_reports r
                  WHERE r.user_id = f.user_id AND r.file_sha256 = f.file_sha256))
            ORDER BY f.created_at DESC LIMIT 20
        """, (user.user_id,)).fetchall()
    out = []
    for r in rows or []:
        created = r["created_at"]
        out.append({"id": r["id"], "error_code": r["error_code"],
                    "created_at": created.isoformat() if hasattr(created, "isoformat") else created})
    return {"failures": out}


async def upload_blood_test_tracked(
    file: UploadFile = File(...),
    user: User = Depends(require_auth),
):
    """POST /api/upload/blood-test: upload_blood_test, plus the file check
    (a PDF already imported answers 200 with duplicate: true and the earlier
    report, before the busy and hourly limits, since it costs no parse) and
    one import_outcome per attempt."""
    import hashlib
    started = time.time()
    token = None
    try:
        head = await file.read(BLOOD_TEST_MAX_UPLOAD_SIZE + 1)
        if len(head) <= BLOOD_TEST_MAX_UPLOAD_SIZE and head:
            sha = hashlib.sha256(head).hexdigest()
            token = _LAB_UPLOAD_SHA.set(sha)
            try:
                dup = await asyncio.to_thread(_lab_duplicate_by_file, user, sha)
            except Exception as e:  # noqa: BLE001 — the upload goes on without the check
                _log_failure("blood test: file check failed", e)
                dup = None
            if dup is not None:
                logger.info("blood test: already imported (same file); nothing parsed")
                _lab_outcome(user, "duplicate", None, started)
                return dup
        del head
        await file.seek(0)
        try:
            res = await upload_blood_test(file=file, user=user)
        except HTTPException as e:
            _lab_outcome(user, "failed", getattr(e, "code", None), started)
            await asyncio.to_thread(_record_lab_failure, user, getattr(e, "code", None),
                                    _LAB_UPLOAD_SHA.get())
            raise
        if res.duplicate:
            _lab_outcome(user, "duplicate", None, started)
        else:
            _lab_outcome(user, "partial" if (res.partial or res.dropped_count) else "completed",
                         None, started)
        return res
    finally:
        if token is not None:
            _LAB_UPLOAD_SHA.reset(token)


router.add_api_route("/blood-test", upload_blood_test_tracked, methods=["POST"],
                     response_model=BloodTestUploadResult,
                     route_class_override=_BloodTestRoute)


def _validate_ai_rows(rows: list):
    """validate_ai_rows with the alias table as storage will see it, on a
    read-only connection (_read_only_resolver_call). Blocking."""
    from ..services.blood_test_validation import validate_ai_rows
    return _read_only_resolver_call(lambda resolver: validate_ai_rows(rows, resolver=resolver))


def _read_only_resolver_call(fn):
    """fn(resolver) with the alias table as storage will see it, on a
    connection that only reads: no normalized alias is recorded and nothing
    goes to the review queue for a row that may yet be dropped. Blocking."""
    from ..services.blood_test_validation import db_resolver
    with get_db_context() as conn:
        try:
            conn.rollback()
            conn.execute("SET TRANSACTION READ ONLY")
        except Exception:
            # Not every connection takes it (a test double, SQLite); the
            # resolver only ever SELECTs either way.
            try:
                conn.rollback()
            except Exception:
                pass
        try:
            return fn(db_resolver(conn))
        finally:
            try:
                conn.rollback()
            except Exception:
                pass


def _resolve_rule_rows(rows: list) -> list:
    """blood_test_validation.resolve_rule_rows on the rule-parsed rows, with
    the alias table as storage will see it. Each row is marked in place:
    resolved, unresolved (row["unresolved"] = the reason), or with its unit
    read from the range (row["unit_inferred"], row["printed_unit"]), and with
    row["value_comparator"]. A row with no number but a qualitative result
    ("Non Reactive") is kept as value NULL + value_text (HUD-401); any other
    row with no number is left out and not counted as dropped, since nothing
    was misread. Blocking."""
    from ..services.blood_test_validation import resolve_rule_rows
    from collections import Counter
    rr = _read_only_resolver_call(lambda resolver: resolve_rule_rows(rows, resolver=resolver))
    if rr.dropped:
        # Reasons only: "value is not a number", or a number past the
        # magnitude cap a REAL column holds (HUD-81). Never names or values.
        logger.info("blood test: %d rule-parsed rows were not stored %s", len(rr.dropped),
                    dict(Counter(reason for _, reason in rr.dropped)))
    return rr.rows


def _stored_fields(row: dict) -> dict:
    """blood_test_validation.stored_fields: original_unit (None when the unit
    was inferred), unit_inferred and value_comparator for a row."""
    from ..services.blood_test_validation import stored_fields
    return stored_fields(row)


def _to_canonical(breg, canonical_id, x, unit, name, range_high=None):
    """breg.to_canonical_units with the row's name and printed range high:
    urea's conversion depends on them (without the name the BUN factor
    applies; a plain "Urea" whose range ends at or below 30 mg/dL is BUN)."""
    return breg.to_canonical_units(canonical_id, x, unit, name=name, range_high=range_high)


_VALUE_COMPARATORS = frozenset({"<", ">", "<=", ">="})


def _printed_range_comparator(biomarker: dict, low, high) -> Optional[str]:
    """The comparator a one-sided range was printed with, read from the row's
    printed range text (the rule parsers keep it). None when the range has
    both bounds or neither, or no text was kept (the AI reader's rows)."""
    if (low is None) == (high is None):
        return None
    from pipeline.blood_test_parser import range_comparator
    cmp = range_comparator(biomarker.get("range_text"))
    if cmp in ("<", "<=") and high is not None and low is None:
        return cmp
    if cmp in (">", ">=") and low is not None and high is None:
        return cmp
    return None


def _has_columns(conn, *cols, table: str = "blood_test_results") -> bool:
    """Whether the table has these columns, the way
    biomarker_registry.has_unresolved_column probes for m161's. A failed
    probe rolls the transaction back, so call it before writing anything."""
    try:
        conn.execute(f"SELECT {', '.join(cols)} FROM {table} WHERE 1 = 0").fetchall()
        return True
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return False


def _printed_result_text(biomarker: dict, stored_value) -> Optional[str]:
    """What the lab printed for a result that has no number ("Reactive"), for
    blood_test_results.value_text; None when the row has a number (HUD-389)."""
    if stored_value is not None:
        return None
    text = biomarker.get('value_text')
    if text is None and isinstance(biomarker.get('value'), str):
        text = biomarker['value']
    text = " ".join(str(text).split()) if text is not None else ""
    return text[:200] or None


def _store_blood_test(user: User, result: dict, biomarkers: list, stored_filename,
                      parser_used: str, ai_dropped: int, parse_started: float,
                      test_date_from_upload: bool,
                      dropped: tuple = (0, []), partial: bool = False) -> BloodTestUploadResult:
    """_store_blood_test_rows, with the shared-table writes on their own
    connection outside it: the registry seed first, the name tally after the
    person's work is done. Neither holds a second connection while theirs is
    open, and neither can cost them the upload (HUD-438)."""
    from ..services import biomarker_registry as breg
    try:
        breg.seed_reference(get_db_context)
    except Exception as e:  # noqa: BLE001
        logger.error("blood test: registry seed failed: %s", type(e).__name__)
    registry_writes: list = []
    out = _store_blood_test_rows(user, result, biomarkers, stored_filename, parser_used, ai_dropped,
                                 parse_started, test_date_from_upload, registry_writes, dropped, partial)
    breg.apply_deferred(get_db_context, registry_writes)
    return out


def _store_blood_test_rows(user: User, result: dict, biomarkers: list, stored_filename,
                           parser_used: str, ai_dropped: int, parse_started: float,
                           test_date_from_upload: bool, registry_writes: list,
                           dropped: tuple = (0, []), partial: bool = False) -> BloodTestUploadResult:
    """Store the report and its rows and run the recomputes, in one
    connection and one commit, exactly as the handler did inline. Blocking:
    the handler runs it with asyncio.to_thread."""
    date_source = "upload" if test_date_from_upload else "report"
    # Save to database with user_email
    with get_db_context() as conn:
        # m162: the comparator a value was printed with ("<0.5") and whether
        # its unit was read from the range. Probed before anything is written.
        has_m162 = _has_columns(conn, "value_comparator", "unit_inferred")
        # m163: results the report printed that weren't stored, kept on the
        # report so it keeps saying so after the upload screen is gone.
        has_m163 = _has_columns(conn, "unread_count", table="blood_test_reports")
        # m176 (HUD-95): the lab's critical marker, beside the H/L/A flag.
        has_m176 = _has_columns(conn, "flag_critical")
        has_m224 = _has_columns(conn, "range_comparator")
        has_m236 = _has_columns(conn, "value_text")
        _ensure_blood_test_tables(conn)
        report_cols = "test_date, lab_name, filename, user_id, parser, date_source"
        report_vals = [result.get('test_date'), result.get('lab_name'), stored_filename,
                       user.user_id, parser_used, date_source]
        if has_m163:
            report_cols += ", unread_count"
            report_vals.append(int(dropped[0] or 0))
        cursor = conn.execute(
            f"INSERT INTO blood_test_reports ({report_cols}) "
            f"VALUES ({', '.join('?' for _ in report_vals)}) RETURNING id",
            tuple(report_vals))
        row = cursor.fetchone()
        report_id = row[0] if row else None
        if report_id is None:
            logger.error("blood test: report insert returned no id")
            raise _refusal("upload_failed")

        # Insert biomarkers, resolving each to a canonical analyte (#71)
        # so split lab-name histories (CRP/hs-CRP, etc.) trend together.
        from ..services import biomarker_registry as breg
        stored: list[BloodTestMarker] = []
        for biomarker in biomarkers:
            name = biomarker.get('name')
            raw_value, raw_unit = biomarker.get('value'), biomarker.get('unit')
            raw_low, raw_high = biomarker.get('range_low'), biomarker.get('range_high')
            unresolved = biomarker.get('unresolved') or None
            if unresolved:
                # Its unit can't say what scale it is on (missing, or one the
                # registry can't convert for this analyte). Stored exactly as
                # printed, with no canonical id, so nothing converts it or
                # charts it against the canonical series; the reason is kept.
                canonical_id = None
                value, unit, low, high = raw_value, raw_unit, raw_low, raw_high
                stored_name = name
                category = biomarker.get('category')
            else:
                # Resolved with the unit, as validation resolved it: a "%"
                # differential is the percentage, not the count (for_unit).
                canonical_id, _ = breg.resolve(conn, name, unit=raw_unit, defer=registry_writes)
                # The row is stored in canonical form — name, category, unit
                # and value — with the lab's own name, unit and value kept
                # beside it. An unknown name stays as the lab wrote it and is
                # logged in unmapped_biomarkers by resolve().
                value, unit = _to_canonical(breg, canonical_id, raw_value, raw_unit, name, raw_high)
                stored_name = breg.display_name_for_id(canonical_id) or name
                category = breg.category_of(canonical_id) or biomarker.get('category')
                low, _ = _to_canonical(breg, canonical_id, raw_low, raw_unit, name, raw_high)
                high, _ = _to_canonical(breg, canonical_id, raw_high, raw_unit, name, raw_high)
            # raw_unit is row["unit"], the inferred unit when there is one
            # (what the value converts from); original_unit is what the lab
            # printed, None when the unit was inferred.
            extra = _stored_fields(biomarker)
            comparator = extra.get("value_comparator")
            comparator = comparator if comparator in _VALUE_COMPARATORS else None
            # The flag stored is the flag shown: the lab's own H/L, or, when
            # it printed none, H/L from the lab's own printed range (never
            # ours), or the lab's directionless 'A'. Storing only the lab's
            # flag left the result screen counting values outside the range
            # that /flagged never listed.
            flag = _flag_of(value, low, high, biomarker.get('flag'), comparator)
            if value is None and flag in ('H', 'L'):
                # HUD-401: "Reactive" isn't above anything. A result in words
                # keeps the lab's mark as abnormal with no direction.
                flag = 'A'
            # HUD-95: the parser's or the AI's critical marker, or a critical
            # word in a flag passed as printed. A critical result is flagged,
            # so one with no direction and no range to give it one is 'A'.
            critical = bool(extra.get("flag_critical")) or _lab_flag_critical(biomarker.get('flag'))
            if critical and flag is None:
                flag = 'A'
            params = [
                report_id,
                stored_name,
                category,
                value,
                unit,
                low,
                high,
                flag,
                canonical_id,
                breg.assay_of(name),
                breg.sample_condition_of(name),
                name, extra.get("original_unit"), raw_value,
                unresolved,
            ]
            cols = ("report_id, biomarker_name, biomarker_category, value, unit, "
                    "reference_low, reference_high, flag, canonical_id, assay, sample_condition, "
                    "original_name, original_unit, original_value, unresolved")
            if has_m162:
                params += [comparator, bool(extra.get("unit_inferred"))]
                cols += ", value_comparator, unit_inferred"
            if has_m176:
                params.append(critical)
                cols += ", flag_critical"
            if has_m224:
                # HUD-134: the comparator the lab printed on a one-sided range.
                params.append(_printed_range_comparator(biomarker, raw_low, raw_high))
                cols += ", range_comparator"
            if has_m236:
                # HUD-389: the words printed for a result with no number.
                params.append(_printed_result_text(biomarker, value))
                cols += ", value_text"
            conn.execute(
                f"INSERT INTO blood_test_results ({cols}) "
                f"VALUES ({', '.join('?' for _ in params)})",
                tuple(params))
            try:
                num = float(value) if value is not None else None
            except (TypeError, ValueError):
                num = None
            stored.append(BloodTestMarker(
                name=str(stored_name), category=category, value=num,
                unit=unit, reference_low=low, reference_high=high,
                flag=flag, critical=critical, unresolved=unresolved,
                value_comparator=comparator if comparator in _VALUE_COMPARATORS else None))

        conn.commit()
        try:
            from ..services.genome_brief import invalidate_inputs_hash_cache
            invalidate_inputs_hash_cache(user.user_id)
        except Exception:
            pass
        try:
            from ..services.dna_insights_cache import invalidate_dna_insights_cache
            invalidate_dna_insights_cache(user.user_id, include_gwas_tail=False)
        except Exception:
            pass

        # HUD-81: a result the lab flagged with no direction ('A') gets a
        # "talk to your doctor" health action, one per result, and so does a
        # critical one, with or without a direction (HUD-95). Best effort
        # after the results are committed: a failure here never loses the
        # upload, and the next upload (or the repair script) adds what's missing.
        if any(m.flag == 'A' or m.critical for m in stored):
            try:
                from ..services import blood_flag_actions
                blood_flag_actions.sync_actions(conn, user.user_id, report_id)
                conn.commit()
            except Exception as e:
                # The type only: a constraint error's detail would carry the
                # row, and the row names the result.
                logger.warning("blood test: flag actions not written (%s)", type(e).__name__)
                try:
                    conn.rollback()
                except Exception:
                    pass

        # Convert test_date to string if it's a datetime object
        test_date = result.get('test_date', 'Unknown')
        if hasattr(test_date, 'strftime'):
            test_date = test_date.strftime('%Y-%m-%d')
        elif test_date is None:
            test_date = 'Unknown'

        # Auto-generate supplement recommendations based on new data
        try:
            from ..services.supplement_engine import generate_recommendations
            generate_recommendations(user.user_id)
        except Exception:
            pass  # Non-critical; user can regenerate manually

        # Recompute biological age (PhenoAge) on new-panel ingest (#68).
        phenoage_view, phenoage_missing = None, None
        try:
            from .phenoage import compute_and_store
            pa = compute_and_store(conn, user.user_id)
            if pa.get("available"):
                phenoage_view = {k: pa.get(k) for k in
                                 ("phenoage", "chronological_age", "delta", "as_of_date")}
            else:
                phenoage_missing = list(pa.get("missing") or [])
                if pa.get("dob_missing"):
                    phenoage_missing.append("date_of_birth")
        except Exception:
            pass  # Non-critical; the tab recomputes on view / on demand

        # The observed side changed: re-evaluate every genetic prior against it.
        try:
            from ..services.prior_phenotype import run_stage as _prior_stage
            _prior_stage(conn, user.user_id)
            from ..services.absolute_risk import run_stage as _risk_stage
            _risk_stage(conn, user.user_id)
        except Exception as e:
            # Non-critical; the stages also run on demand. But say so: a
            # query refused for want of a principal raises here now
            # (HUD-491), and used to vanish (HUD-492).
            logger.warning("lab upload: prior/risk stage skipped for user %s (%s)",
                           user.user_id, type(e).__name__)

        flagged = sum(1 for m in stored if m.flag)
        abnormal = sum(1 for m in stored if m.flag == 'A')
        critical_n = sum(1 for m in stored if m.critical)
        # HUD-24: counts bucketed, nothing about the values themselves.
        try:
            from ..services import funnel
            n_reports = conn.execute("SELECT count(*) AS n FROM blood_test_reports WHERE user_id = %s",
                                     (user.user_id,)).fetchone()["n"]
            funnel.track(user.user_id, "blood_test_parsed",
                         markers_bucket=funnel.count_bucket(len(stored)),
                         phenoage_available=phenoage_view is not None, parser=parser_used,
                         dropped_bucket=funnel.count_bucket(ai_dropped),
                         duration_s=int(time.time() - parse_started), first=n_reports == 1)
            funnel.note_active(user.user_id, "upload")
        except Exception:
            logger.debug("blood_test_parsed not sent", exc_info=True)

        # Flagged first, so the screen leads with what's outside the range.
        stored.sort(key=lambda m: (m.flag is None, m.category or "", m.name))
        return BloodTestUploadResult(
            report_id=report_id,
            test_date=str(test_date),
            lab_name=result.get('lab_name'),
            biomarkers_count=len(biomarkers),
            flagged_count=flagged,
            abnormal_count=abnormal,
            critical_count=critical_n,
            results=stored,
            phenoage=phenoage_view,
            phenoage_missing=phenoage_missing,
            parser=parser_used,
            test_date_from_upload=test_date_from_upload,
            date_source=date_source,
            dropped_count=dropped[0],
            dropped_names=list(dropped[1]),
            partial=bool(partial),
        )



def _sweep_blood_test_leftovers() -> int:
    """Delete blood-test PDFs an older version wrote under the upload
    directory and lost to a crash. Uploads no longer touch the disk."""
    n = 0
    try:
        for p in UPLOAD_DIR.glob("*/blood_test_*.pdf"):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass
    except OSError:
        pass
    if n:
        logger.info("blood test: removed %d leftover upload(s)", n)
    return n


router.add_event_handler("startup", _sweep_blood_test_leftovers)


# =============================================================================
# Job Status Endpoints
# =============================================================================

# Loaders run as background tasks in this process. A job still marked
# `processing` from before this process started has no worker: the restart
# (a deploy, a reload, a crash) took it. Left alone it reads as running
# forever and can be neither retried nor cancelled.
_PROCESS_STARTED_AT = datetime.now().isoformat()


def _delete_raw_array_file(r) -> None:
    """Delete a failed array job's raw file. Never raises: any error (a
    directory in the way, a null byte in the path) is an operator alert that
    names the job and user by id and the error by type, never the path."""
    try:
        Path(r["file_path"]).unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 — must not stop startup or the emails
        from ..services.account_data import alert_operators
        alert_operators(f"Raw array upload {r['id']} (user {r['user_id']}) was not deleted "
                        f"after a restart failed its job: {type(e).__name__}",
                        title="Raw upload left on the volume")


def _fail_orphaned_jobs() -> int:
    """Mark jobs orphaned by a process restart as failed. Runs at startup."""
    try:
        with db_context.cross_user("sweep.uploads"), get_db_context() as conn:
            rows = conn.execute("""
                UPDATE upload_jobs
                SET status = 'failed', completed_at = ?, error_code = 'interrupted',
                    status_line = ?, error_message = ?
                WHERE (status = 'processing' AND (started_at IS NULL OR started_at < ?))
                   -- An array job is never resumed: still pending from before
                   -- this process started, its background task died with the
                   -- old one, and its raw file must not stay on the volume.
                   OR (status = 'pending' AND job_type = 'array' AND created_at < ?)
                RETURNING id, job_type, file_path, user_id
            """, (datetime.now().isoformat(), GENOME_ERRORS["interrupted"][1], GENOME_ERRORS["interrupted"][1],
                  _PROCESS_STARTED_AT, _PROCESS_STARTED_AT)).fetchall()
            conn.commit()
    except Exception as e:  # noqa: BLE001 — never keep the app from starting
        logger.warning("upload jobs: could not sweep orphaned jobs: %s", e)
        return 0
    # A raw-data upload never outlives its job (spec §7 D1). A file that
    # can't be deleted is for an operator to clear up. It must not stop the
    # failure emails below, as it did when the unlink ran inside the try
    # above and its exception skipped them (HUD-381).
    for r in rows:
        if r["job_type"] == 'array' and r["file_path"]:
            _delete_raw_array_file(r)
    if rows:
        logger.warning("upload jobs: %d job(s) were mid-run when the server restarted; "
                       "marked failed", len(rows))
        # Their workers died with the process, so the email decision they'd
        # have made on the way out is made here (HUD-302).
        for uid in {r["user_id"] for r in rows if r["user_id"] is not None}:
            try:
                with db_context.as_user(uid):
                    dna_notify.check(uid, job_finished=True)
            except Exception as e:  # noqa: BLE001 — one user's check must not skip the rest
                logger.warning("upload jobs: restart email check failed for user %s: %s",
                               uid, type(e).__name__)
    return len(rows)


router.add_event_handler("startup", _fail_orphaned_jobs)


def _delete_stranded_raw_files() -> int:
    """Retry raw array files a failed job still points at. The sweep marks a
    job failed before it deletes the file, so a file that wouldn't delete
    then is found here on the next start (HUD-382, spec §7 D1). Returns the
    number of files still on the volume afterward."""
    try:
        with db_context.cross_user("sweep.uploads"), get_db_context() as conn:
            rows = conn.execute("""
                SELECT id, user_id, file_path FROM upload_jobs
                WHERE job_type = 'array' AND status = 'failed' AND file_path IS NOT NULL
            """).fetchall()
    except Exception as e:  # noqa: BLE001 — never keep the app from starting
        logger.warning("upload jobs: could not look for stranded raw files: %s", e)
        return 0
    left = 0
    for r in rows:
        if not os.path.lexists(r["file_path"]):
            continue
        _delete_raw_array_file(r)
        left += os.path.lexists(r["file_path"])
    return left


router.add_event_handler("startup", _delete_stranded_raw_files)


def _job_view(row) -> dict:
    """A job as the API returns it (HUD-78). A failure from before error
    codes has exception text in error_message, so it is shown as the generic
    sentence with code 'error', and error_message is replaced by the same."""
    job = dict(row)
    # Legacy upload_jobs rows can carry NULL progress counts; coerce to >= 0 int
    # so response validation never 500s GET /api/upload/jobs (HUD-512).
    for field in ("progress_current", "progress_total"):
        val = job.get(field)
        job[field] = max(0, int(val)) if isinstance(val, int) and not isinstance(val, bool) else 0
    if job.get("status") == "failed":
        if not job.get("error_code"):
            job["error_code"] = "error"
            job["status_line"] = GENOME_ERRORS["error"][1]
            job["error_message"] = job["status_line"]
        elif not job.get("status_line"):
            job["status_line"] = _genome_text(job["error_code"])
    else:
        job["error_code"] = None
        job["status_line"] = job.get("error_message")
    return job


@router.get("/jobs", response_model=list[UploadJob])
def list_jobs(
    user: User = Depends(require_auth),
):
    """List all upload jobs for the current user."""
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT id, job_type, status, filename, progress_current, progress_total,
                   error_message, created_at, started_at, completed_at, error_code, status_line
            FROM upload_jobs
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT 20
        """, (user.user_id,)).fetchall()

        return [_job_view(r) for r in rows]


@router.get("/jobs/{job_id}", response_model=UploadJob)
def get_job(
    job_id: str,
    user: User = Depends(require_auth),
):
    """Get status of a specific upload job."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT id, job_type, status, filename, progress_current, progress_total,
                   error_message, created_at, started_at, completed_at, error_code, status_line
            FROM upload_jobs
            WHERE id = ? AND user_id = ?
        """, (job_id, user.user_id)).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Job not found")

        return _job_view(row)


@router.delete("/jobs/{job_id}")
def cancel_job(
    job_id: str,
    user: User = Depends(require_auth),
):
    """Cancel a job and remove its upload.

    A `processing` job can be cancelled too: a worker that is genuinely
    running keeps going (its later status writes hit a row that is gone,
    harmlessly), but a job that only says it is running — stuck, orphaned —
    is otherwise wedged forever. `failed` is allowed so the upload kept for
    retry can be deleted by hand.
    """
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT status, file_path FROM upload_jobs
            WHERE id = ? AND user_id = ?
        """, (job_id, user.user_id)).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Job not found")

        if row['status'] not in ('pending', 'processing', 'failed'):
            raise HTTPException(status_code=400, detail="Can only cancel pending, processing or failed jobs")

        # Delete file if exists
        if row['file_path']:
            try:
                Path(row['file_path']).unlink()
            except:
                pass

        conn.execute("DELETE FROM upload_jobs WHERE id = ?", (job_id,))
        conn.commit()

        return {"success": True, "message": "Job cancelled"}


@router.post("/depth")
async def upload_depth(
    file: UploadFile = File(...),
    user: User = Depends(require_auth),
):
    """Read depth at the sites the product asserts about: the output of
    `samtools depth -a -b assertion-sites.bed` (chrom, pos, depth) or a
    mosdepth regions BED made with `--by assertion-sites.bed`, plain or
    gzipped. Rows outside the assertion set are ignored. Loading it
    recomputes the APOE call and PharmCAT's missing-position check."""
    name = (file.filename or "").lower()
    if not (name.endswith(".tsv") or name.endswith(".txt") or name.endswith(".bed")
            or name.endswith(".gz") or name.endswith(".depth")):
        raise HTTPException(400, "Expected samtools depth output (.tsv/.txt) or a mosdepth .bed(.gz)")
    content = await file.read()
    if len(content) > 200 * 1024 * 1024:
        raise HTTPException(400, "Depth file too large (200MB limit); export the assertion sites and depth only those")
    user_dir = _ensure_upload_dir(user.email)
    suffix = ".gz" if name.endswith(".gz") else ".tsv"
    path = user_dir / f"depth_{uuid.uuid4()}{suffix}"
    with open(path, "wb") as f:
        f.write(content)
    from pipeline.depth import after_depth_loaded, import_depth
    from ..services.genome_store import ImportInProgress
    log: list[str] = []
    try:
        with get_db_context() as conn:
            stats = import_depth(conn, user.user_id, path, source=file.filename, log=log.append)
            after = after_depth_loaded(conn, user.user_id, log=log.append)
        from ..services.disclosure import apoe_hidden, mentions_apoe
        with get_db_context() as conn:
            hidden = apoe_hidden(conn, user.user_id)
    except ImportInProgress as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        path.unlink(missing_ok=True)
    if hidden:
        # The recall happened; its result is not shown (HUD-66).
        return {"sites_read": stats["read"], "sites_stored": stats["stored"], "apoe": None,
                "apoe_hidden": True, "pharmcat": after.get("pharmcat"),
                "log": [line for line in log if not mentions_apoe(line)]}
    return {"sites_read": stats["read"], "sites_stored": stats["stored"],
            "apoe": after.get("apoe"), "apoe_hidden": False, "pharmcat": after.get("pharmcat"), "log": log}


@router.post("/jobs/{job_id}/retry")
def retry_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_auth),
):
    """Retry a failed upload job."""
    from ..errors import CodedHTTPException
    from ..middleware.rate_limit import hit_user

    allowed, retry_after = hit_user(user.user_id, "POST", "/api/upload/jobs/retry")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many retries in the last hour. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    with get_db_context() as conn:
        row = conn.execute("""
            SELECT status, file_path, job_type FROM upload_jobs
            WHERE id = ? AND user_id = ?
        """, (job_id, user.user_id)).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Job not found")

        if row['status'] != 'failed':
            raise HTTPException(status_code=400, detail="Can only retry failed jobs")

        # Verify file still exists
        if not row['file_path'] or not Path(row['file_path']).exists():
            raise HTTPException(status_code=400, detail="Upload file no longer exists. Please re-upload.")

        if row['job_type'] in ('vcf', 'genome', 'array'):
            active = conn.execute("""
                SELECT id FROM upload_jobs
                WHERE user_id = ? AND job_type IN ('vcf', 'genome', 'array')
                  AND status IN ('pending', 'processing')
                LIMIT 1
            """, (user.user_id,)).fetchone()
            if active:
                raise CodedHTTPException(
                    status_code=409,
                    code="already_in_progress",
                    detail="A genome import is already running. Wait for it to finish before retrying.",
                )

        # Atomic state transition: only a still-failed job transitions to pending.
        updated = conn.execute("""
            UPDATE upload_jobs
            SET status = 'pending', error_message = NULL, error_code = NULL, status_line = NULL,
                progress_current = 0, started_at = NULL
            WHERE id = ? AND user_id = ? AND status = 'failed'
            RETURNING id
        """, (job_id, user.user_id)).fetchone()
        if not updated:
            raise HTTPException(status_code=409, detail="Job is no longer in failed state")
        conn.commit()

    # Dispatch DNA jobs onto the dedicated bounded executor (never blocks AnyIO).
    worker = {
        'vcf': _process_vcf_background,
        'genome': _process_genome_background,
        'array': _process_array_background,
    }.get(row['job_type'])
    if worker is not None:
        try:
            _enqueue_dna_worker(worker, job_id, row['file_path'], user.user_id, user_id=user.user_id)
        except CodedHTTPException:
            with get_db_context() as conn:
                _update_job_status(conn, job_id, 'failed', error_message='Server busy; please retry.')
                conn.commit()
            raise

    return {"success": True, "message": "Job queued for retry"}


@router.post("/run-annotations")
def run_annotations_manual(
    background_tasks: BackgroundTasks,
    user: User = Depends(require_operator),
):
    """
    Manually trigger annotation processing for already-loaded variants.
    Use this if VCF loading completed but annotations failed.
    """
    import traceback

    def log(msg):
        print(f"[ManualAnnotate] {scrub_text(str(msg))}", flush=True)

    log(f"Manual annotation triggered by user {user.user_id}")

    # Check if user has variants
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT COUNT(*) as count FROM variants WHERE user_id = ?",
            (user.user_id,)
        ).fetchone()
        variant_count = row['count'] if row else 0

    if variant_count == 0:
        raise HTTPException(status_code=400, detail="No variants found. Upload a VCF file first.")

    log(f"Found {variant_count:,} variants for user {user.user_id}")

    # Create a tracking job for the annotation
    with get_db_context() as conn:
        job_id = str(uuid.uuid4())
        conn.execute("""
            INSERT INTO upload_jobs (id, user_id, job_type, status, filename, created_at)
            VALUES (?, ?, 'annotation', 'processing', 'manual_annotation', ?)
        """, (job_id, user.user_id, datetime.now().isoformat()))
        conn.commit()

    # Run annotations in background
    def run_annotations_task():
        log(f"Starting annotation task for job {job_id}")
        try:
            _run_annotations(user.email, job_id)

            # Regenerate supplement recommendations after annotations
            try:
                from ..services.supplement_engine import generate_recommendations
                rec_count = generate_recommendations(user.user_id)
                log(f"Generated {rec_count} supplement recommendations")
            except Exception as e:
                log(f"Supplement generation error (non-fatal): {e}")

            # Refresh the wiki [[gene:…]] autocomplete cache so newly
            # imported variants surface in the popover.
            try:
                from ..services.gene_cache import refresh_user_gene_cache
                n = refresh_user_gene_cache(user.user_id)
                log(f"Refreshed gene cache: {n} symbols")
            except Exception as e:
                log(f"Gene cache refresh error (non-fatal): {e}")

            # Mark complete
            with get_db_context() as conn:
                conn.execute("""
                    UPDATE upload_jobs
                    SET status = 'completed', error_message = 'Annotations complete', completed_at = ?
                    WHERE id = ?
                """, (datetime.now().isoformat(), job_id))
                conn.commit()
            log(f"Annotation task {job_id} completed")
        except Exception as e:
            log(f"Annotation task {job_id} failed: {e}")
            log(traceback.format_exc())
            try:
                _set_job_failed(job_id, "error")
            except Exception:
                pass

    background_tasks.add_task(run_annotations_task)

    return {
        "job_id": job_id,
        "status": "processing",
        "message": f"Annotation started for {variant_count:,} variants. Poll /api/upload/jobs/{job_id} for status."
    }


# Mount imaging, workout, and DNA upload sub-routers on /api/upload and
# re-export helpers/constants imported directly by services and tests.
from .upload_imaging import (  # noqa: E402, F401
    router as _imaging_router,
    IMAGING_REPORT_MAX_UPLOAD_SIZE,
    _IMAGING_REPORT_IN_FLIGHT,
    _clean_imaging_result,
    upload_imaging,
    _process_dicom_zip,
    _process_dicom_with_report,
    _process_imaging_report_pdf,
)
from .upload_workout import (  # noqa: E402, F401
    router as _workout_router,
    STRONG_ERRORS,
    upload_workout,
    _upload_workout,
)
from .upload_dna import (  # noqa: E402, F401
    router as _dna_router,
    ANNOTATION_STATUS,
    ARRAY_FAILED,
    ARRAY_REFUSED,
    ARRAY_TOO_LARGE,
    ARRAY_ZIP_TOO_MANY,
    DISPATCH_FAILED,
    GENOME_BUNDLE_REFUSED,
    GENOME_BUNDLE_UNREADABLE,
    GENOME_ERRORS,
    GENOME_KEPT,
    MAX_ARRAY_UPLOAD_SIZE,
    MIXED_BUILDS,
    VCF_COPY_COLUMNS,
    ChunkedStart,
    VCFRejected,
    _INFLIGHT_LOCK,
    _INFLIGHT_PUTS,
    _VCF_MAX_LINE,
    _classify_dna_filename,
    _create_private,
    _decide_vcf_build,
    _dispatch_dna_job,
    _drain_dna_executor,
    _enqueue_dna_worker,
    _genome_kept_line,
    _genome_text,
    _head_vendor,
    _preflight_vcf,
    _process_array_background,
    _process_genome_background,
    _process_vcf_background,
    _refuse_without_room,
    _resolve_by_content,
    _run_annotations,
    _session_files,
    _set_job_failed,
    _trim_alleles,
    _vcf_chrom_style,
    _vcf_header_build,
    _vcf_marker_positions,
    _vcf_record_lines,
    _vcf_rsid,
    _vcf_text_lines,
    chunked_abort,
    chunked_finish,
    chunked_put,
    chunked_start,
    upload_dna,
)

router.include_router(_imaging_router)
router.include_router(_workout_router)
router.include_router(_dna_router)
