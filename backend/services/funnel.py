"""Server-side funnel events (HUD-24) and the once-a-week activity marker.

Every event names its allowed properties here; anything else is refused at
the call, so a health value can't slip into analytics by being passed along.
Counts are bucketed. distinct_id is the person's analytics id (HUD-125): a
random value on their users row, the same one the web app identifies with.
Never their address or name.

Device and waitlist events live with their code (services/device_connect.py,
routers/waitlist.py); this module covers onboarding, the ways in, AI
connection, activation and weekly activity.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from ..database import get_db_context

logger = logging.getLogger(__name__)

EVENT_PROPS: dict[str, set[str]] = {
    "access_granted": {"source", "has_inviter"},
    "onboarding_answered": {"tracks_count", "ai", "has_blood_test", "has_dna_file", "has_wgs",
                            "prefilled", "changed_from_waitlist"},
    "onboarding_step_completed": {"step"},
    "onboarding_completed": {"steps_done", "seconds_since_signup"},
    "onboarding_skipped": {"steps_done", "seconds_since_signup"},
    # parser: 'rules' or 'ai' (HUD-28). dropped_bucket: AI-read rows that
    # failed validation, bucketed. Never marker names or values.
    "blood_test_parsed": {"markers_bucket", "phenoage_available", "parser",
                          "dropped_bucket", "duration_s", "first"},
    "ai_connected": {"client"},
    "first_question_asked": {"question_id", "sources"},
    "food_logged_first": {"method"},
    "genome_imported": {"kind", "variants_bucket"},
    # HUD-29: every genome import's outcome, server-side. Enums and buckets only.
    # `source` says where the genome came from (array, Genome Computer, a
    # VCF or bundle upload), so the funnel can tell the two "connect" paths apart.
    "genome_import_completed": {"kind", "source", "vendor", "chip", "primary", "sites_bucket"},
    "genome_import_failed": {"kind", "source", "reason"},
    "genome_import_duplicate": {"kind", "source"},
    # HUD-27: nutrition file imports (N-L2). Enums and a row-count bucket
    # only: never a food name, a calorie figure or a date. blanked_bucket
    # (HUD-117): how many unread cells over the 1 KB cap were blanked.
    "nutrition_import_started": {"vendor", "container"},
    "nutrition_import_completed": {"vendor", "container", "rows_bucket", "days_bucket", "blanked_bucket",
                                   "conflicts"},
    "nutrition_import_failed": {"vendor", "container", "reason"},
    "nutrition_import_duplicate": {"vendor", "container"},
    # HUD-78: one outcome event for every import path (lab, genome, food
    # export, Strong), so success rates compare across types. Enums only;
    # import_outcome() clamps every value. `code` only when outcome=failed.
    "import_outcome": {"type", "outcome", "code", "first", "duration_bucket"},
    "activated": {"seconds_since_signup", "sources", "source_count", "client"},
    "weekly_active": {"kinds"},
}

# Every StepKey in frontend/src/lib/onboarding.ts except "track", which is
# answered rather than marked done, plus the older "connect"; test_activation
# checks the two agree.
ONBOARDING_STEPS = {"connect", "oura", "withings", "apple_health", "blood_test", "ai", "food", "genome",
                    "food_goals", "mood", "diary"}
AI_CLIENTS = ("in_app", "claude", "chatgpt", "other")


def count_bucket(n: int) -> str:
    for limit, label in ((0, "0"), (5, "1-5"), (20, "6-20"), (50, "21-50"), (100, "51-100")):
        if n <= limit:
            return label
    return "100+"


def variants_bucket(n: int) -> str:
    for limit, label in ((0, "0"), (1_000_000, "<1M"), (5_000_000, "1M-5M")):
        if n <= limit:
            return label
    return "5M+"


def sites_bucket(n: int) -> str:
    for limit, label in ((0, "0"), (100_000, "<100k"), (500_000, "100k-500k"), (1_000_000, "500k-1M")):
        if n <= limit:
            return label
    return "1M+"


GENOME_IMPORT_KINDS = ("vcf", "genome_bundle", "array")
GENOME_IMPORT_SOURCES = ("array", "genome_computer", "vcf", "bundle")
_SOURCE_OF_KIND = {"vcf": "vcf", "genome_bundle": "bundle", "array": "array"}
GENOME_IMPORT_REASONS = ("unsupported_format", "malformed_input", "too_large", "would_overwrite",
                         "import_error", "busy", "providers", "error")


_OUTCOME_OF_EVENT = {"completed": "completed", "failed": "failed", "duplicate": "duplicate"}


def _bridge_outcome(user_id, type_: str, event: str, code, duration_s) -> None:
    """The import_outcome twin of a per-type event; never raises."""
    outcome = _OUTCOME_OF_EVENT.get(event.rsplit("_", 1)[-1])
    if outcome is None:
        return
    try:
        import_outcome(user_id, type_, outcome, code=code, duration_s=duration_s)
    except Exception:  # noqa: BLE001
        logger.debug("import_outcome not sent", exc_info=True)


def genome_import_event(user_id, event: str, *, duration_s=None, code: Optional[str] = None,
                        **props) -> None:
    """genome_import_completed | failed | duplicate. Values outside the
    enums are replaced, never passed through: a reason is a code, not a
    message. Also sends import_outcome (HUD-78), with `code` (the job's
    error_code, finer than `reason`) when given and `duration_s` bucketed;
    neither goes on the genome event itself."""
    if props.get("kind") not in GENOME_IMPORT_KINDS:
        props["kind"] = "other"
    if props.get("source") is None:
        props["source"] = _SOURCE_OF_KIND.get(props["kind"], "other")
    if props["source"] not in GENOME_IMPORT_SOURCES:
        props["source"] = "other"
    if "reason" in props and props["reason"] not in GENOME_IMPORT_REASONS:
        props["reason"] = "error"
    if "vendor" in props and props["vendor"] not in ("23andme", "ancestry", None):
        props["vendor"] = "other"
    if "chip" in props and props["chip"] not in ("v3", "v4", "v5", "ancestry_v1", "ancestry_v2", "unknown"):
        props["chip"] = "unknown"
    try:
        track(int(user_id) if user_id else None, event, **props)
    except ValueError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("%s not sent", event, exc_info=True)
    _bridge_outcome(user_id, _IMPORT_TYPE_OF_GENOME_KIND.get(props["kind"], "genome_wgs"), event,
                    code or props.get("reason"), duration_s)


NUTRITION_VENDORS = ("mfp", "cronometer", "macrofactor")
_NUTRITION_VENDOR_OF = {"myfitnesspal": "mfp", "mfp": "mfp", "cronometer": "cronometer",
                        "macrofactor": "macrofactor"}
NUTRITION_CONTAINERS = ("csv", "zip", "xlsx")
NUTRITION_REASONS = ("unsupported_format", "no_nutrition", "no_nutrients", "too_large", "encoding",
                     "not_english", "ambiguous_dates", "invalid_rows", "damaged", "forbidden_content",
                     "unknown_member", "timeout", "busy", "server_busy", "energy_unit", "vendor_unavailable",
                     "too_many_sheets", "duplicate_table", "interrupted", "error")
_NUTRITION_BUCKETS = ("0", "1-5", "6-20", "21-50", "51-100", "100+")


def nutrition_import_event(user_id, event: str, *, duration_s=None, **props) -> None:
    """nutrition_import_started | completed | failed | duplicate. Every value
    is clamped to its enum: an unknown vendor is "other", an unknown reason
    "error", a bucket outside the set is dropped. completed, failed and
    duplicate also send import_outcome (HUD-78)."""
    props["vendor"] = _NUTRITION_VENDOR_OF.get(props.get("vendor"), "other")
    if props.get("container") not in NUTRITION_CONTAINERS:
        props["container"] = "other"
    if "reason" in props and props["reason"] not in NUTRITION_REASONS:
        props["reason"] = "error"
    for k in ("rows_bucket", "days_bucket", "blanked_bucket"):
        if k in props and props[k] not in _NUTRITION_BUCKETS:
            props.pop(k)
    if "conflicts" in props:
        props["conflicts"] = bool(props["conflicts"])
    try:
        track(int(user_id) if user_id else None, event, **props)
    except ValueError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("%s not sent", event, exc_info=True)
    _bridge_outcome(user_id, "nutrition", event, props.get("reason"), duration_s)


# ─── import_outcome (HUD-78) ──────────────────────────────────────────

IMPORT_TYPES = ("lab_pdf", "genome_array", "genome_wgs", "nutrition", "workouts")
IMPORT_OUTCOMES = ("completed", "partial", "duplicate", "failed")
# The closed failure codes per type. Anything else is sent as "error". The
# lab and genome lists mirror BLOOD_TEST_ERRORS and GENOME_ERRORS in
# routers/upload.py; test_import_outcome.py fails when those grow a code
# that isn't here.
IMPORT_CODES: dict[str, tuple[str, ...]] = {
    "lab_pdf": ("results_unreadable", "too_many_results", "busy", "reader_unavailable",
                "ai_not_connected", "too_large", "too_complex", "not_a_pdf", "nothing_found",
                "rate_limited", "upload_failed", "error"),
    "genome_array": ("unsupported_format", "refused_vendor", "too_large", "zip_contents", "damaged",
                     "empty_file", "malformed_input", "multi_sample", "no_sample", "no_variants",
                     "chrom_names", "wrong_build", "unknown_build", "would_overwrite", "busy", "providers",
                     "no_room", "upload_interrupted", "interrupted", "error"),
    "genome_wgs": ("unsupported_format", "refused_vendor", "too_large", "zip_contents", "damaged",
                   "empty_file", "malformed_input", "multi_sample", "no_sample", "no_variants",
                     "chrom_names", "wrong_build", "unknown_build", "would_overwrite", "busy", "providers",
                   "no_room", "upload_interrupted", "interrupted", "error"),
    "nutrition": NUTRITION_REASONS,
    "workouts": ("unsupported_format", "nothing_found", "too_large", "error"),
}
_IMPORT_TYPE_OF_GENOME_KIND = {"array": "genome_array", "vcf": "genome_wgs", "genome_bundle": "genome_wgs"}


def duration_bucket(seconds) -> Optional[str]:
    if seconds is None:
        return None
    s = max(0.0, float(seconds))
    if s < 10:
        return "<10s"
    if s < 60:
        return "10-60s"
    if s < 600:
        return "1-10m"
    return "10m+"


# How many successful imports of a type the person has, for `first`. Every
# query is scoped to the person.
_SUCCESS_COUNT_SQL = {
    "lab_pdf": "SELECT count(*) AS n FROM blood_test_reports WHERE user_id = %s",
    "genome_array": ("SELECT count(*) AS n FROM upload_jobs WHERE user_id = %s "
                     "AND job_type = 'array' AND status = 'completed'"),
    "genome_wgs": ("SELECT count(*) AS n FROM upload_jobs WHERE user_id = %s "
                   "AND job_type IN ('vcf', 'genome') AND status = 'completed'"),
    "nutrition": "SELECT count(*) AS n FROM nutrition_imports WHERE user_id = %s AND status = 'done'",
    "workouts": "SELECT count(*) AS n FROM strong_workouts WHERE user_id = %s",
}


def _first_of(user_id, type_: str, outcome: str) -> Optional[bool]:
    """Whether this is the person's first successful import of the type: a
    success that is the only one, or a failure or duplicate with none
    before. None when it can't be told."""
    sql = _SUCCESS_COUNT_SQL.get(type_)
    if not sql or not user_id:
        return None
    try:
        with get_db_context() as conn:
            n = conn.execute(sql, (int(user_id),)).fetchone()["n"]
        return int(n or 0) <= (1 if outcome in ("completed", "partial") else 0)
    except Exception:  # noqa: BLE001
        return None


def import_outcome(user_id, type_: str, outcome: str, code: Optional[str] = None,
                   first: Optional[bool] = None, duration_s=None) -> None:
    """Send import_outcome. Every value is clamped to its enum, never passed
    through: an unknown type is refused (a programming error), an unknown
    code is "error". `first` is looked up when not given. Never raises on
    delivery."""
    if type_ not in IMPORT_TYPES:
        raise ValueError(f"import_outcome: unknown type {type_!r}")
    if outcome not in IMPORT_OUTCOMES:
        raise ValueError(f"import_outcome: unknown outcome {outcome!r}")
    props: dict = {"type": type_, "outcome": outcome}
    if outcome == "failed":
        props["code"] = code if code in IMPORT_CODES[type_] else "error"
    if first is None:
        first = _first_of(user_id, type_, outcome)
    if first is not None:
        props["first"] = bool(first)
    bucket = duration_bucket(duration_s)
    if bucket:
        props["duration_bucket"] = bucket
    try:
        track(int(user_id) if user_id else None, "import_outcome", **props)
    except ValueError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("import_outcome not sent", exc_info=True)


def check_props(event: str, props: dict) -> None:
    allowed = EVENT_PROPS[event]
    unknown = set(props) - allowed
    if unknown:
        raise ValueError(f"{event}: properties not allowed: {sorted(unknown)}")


def track(user_id: Optional[int], event: str, *, email: Optional[str] = None, **props) -> None:
    """Send one funnel event. Never raises on delivery; raises on a property
    that isn't allowlisted (a programming error, caught by the tests).

    The event is about `user_id`'s analytics id. `email` is only for an
    event before there is an account (access_granted): it picks the id
    stored on the grant or waitlist row, and is never sent."""
    check_props(event, props)
    try:
        from . import analytics
        if user_id:
            analytics.capture_user(user_id, event, props)
        elif email:
            analytics.capture_email(email, event, props)
    except Exception:
        logger.debug("funnel event %s not sent", event, exc_info=True)


def seconds_since_signup(conn, user_id: int) -> Optional[int]:
    """From the grant's first sign-in when there is one, else account creation."""
    row = conn.execute(
        "SELECT u.created_at, "
        "(SELECT min(g.first_sign_in_at) FROM access_grants g WHERE lower(g.email) = lower(u.email)) AS fsi "
        "FROM users u WHERE u.id = %s", (user_id,)).fetchone()
    if not row:
        return None
    start = row.get("fsi") or row.get("created_at")
    if not start:
        return None
    if isinstance(start, str):
        try:
            start = datetime.fromisoformat(start)
        except ValueError:
            return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - start).total_seconds()))


# ─── Weekly activity ──────────────────────────────────────────────────

WEEKLY_KINDS = {"query", "upload", "sync", "log"}
_week_seen: set[tuple[int, str]] = set()


def iso_week(now: Optional[datetime] = None) -> str:
    y, w, _ = (now or datetime.now(timezone.utc)).isocalendar()
    return f"{y}-W{w:02d}"


def note_active(user_id: Optional[int], kind: str) -> None:
    """Record activity; fire weekly_active the first time in an ISO week.
    Cheap after the first call of the week (in-process memo). Never raises."""
    if not user_id or kind not in WEEKLY_KINDS:
        return
    user_id = int(user_id)
    week = iso_week()
    key = (user_id, week)
    if key in _week_seen:
        return
    try:
        with get_db_context() as conn:
            row = conn.execute(
                "INSERT INTO weekly_activity (user_id, iso_week, kinds) VALUES (%s, %s, %s::jsonb) "
                "ON CONFLICT (user_id, iso_week) DO NOTHING RETURNING user_id",
                (user_id, week, f'["{kind}"]')).fetchone()
            conn.commit()
        _week_seen.add(key)
        if row:
            track(user_id, "weekly_active", kinds=[kind])
    except Exception:
        logger.debug("weekly activity not recorded for %s", user_id, exc_info=True)


# ─── First-of-a-kind ways in ──────────────────────────────────────────


# The marker food_logged_first leaves in onboarding.steps_done. Not a step:
# FIRST_MARKERS are left out of the steps_done count onboarding reports.
FOOD_FIRST_MARKER = "food_logged_first"
FIRST_MARKERS = frozenset({FOOD_FIRST_MARKER, "first_question"})
# Longer than any first log can be backdated by, shorter than anyone who
# logged before the marker existed has been logging.
_FOOD_FIRST_WINDOW_DAYS = 7


def food_logged(user_id: Optional[int], method: str) -> None:
    """After a food_log insert: food_logged_first once, and weekly activity.

    "Once" is a stored marker, set by a conditional UPDATE (HUD-56). It used
    to be "this person now has exactly one row", which fired again after the
    first entry was deleted and not at all when two first logs landed
    together (each saw two rows). The UPDATE takes the row lock, so of two
    racing first logs exactly one sets the marker; a deletion can't unset it.

    People who were logging before the marker existed have no marker, so
    their next log would look like a first. It fires only if nothing in
    their log (logged here, not imported) is older than a week; their marker
    is set either way."""
    if not user_id:
        return
    try:
        uid = int(user_id)
        with get_db_context() as conn:
            conn.execute("INSERT INTO onboarding (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING", (uid,))
            row = conn.execute(
                "UPDATE onboarding SET steps_done = steps_done || %s::jsonb, updated_at = now() "
                "WHERE user_id = %s AND NOT jsonb_exists(steps_done, %s) "
                "RETURNING NOT EXISTS (SELECT 1 FROM food_log f WHERE f.user_id = %s "
                "AND coalesce(f.source, 'fulldna') = 'fulldna' "
                "AND f.created_at < now() - make_interval(days => %s)) AS first",
                (f'["{FOOD_FIRST_MARKER}"]', uid, FOOD_FIRST_MARKER, uid, _FOOD_FIRST_WINDOW_DAYS)).fetchone()
            conn.commit()
        if row and row["first"]:
            track(uid, "food_logged_first", method=method)
    except Exception:
        logger.debug("food_logged_first check failed", exc_info=True)
    note_active(user_id, "log")


def genome_imported(user_id, kind: str, variants: int) -> None:
    """After a genome job completes: genome_imported once per person."""
    if not user_id:
        return
    try:
        uid = int(user_id)
        with get_db_context() as conn:
            n = conn.execute(
                "SELECT count(*) AS n FROM upload_jobs WHERE user_id = %s "
                "AND job_type IN ('vcf', 'genome', 'array') AND status = 'completed'", (uid,)).fetchone()["n"]
        if n <= 1:
            track(uid, "genome_imported", kind=kind, variants_bucket=variants_bucket(int(variants or 0)))
        note_active(uid, "upload")
    except Exception:
        logger.debug("genome_imported not sent", exc_info=True)


def ai_client_seen(user_id: Optional[int], client: str) -> None:
    """ai_connected the first time each client reads this person's data."""
    if not user_id or client not in AI_CLIENTS:
        return
    user_id = int(user_id)
    try:
        with get_db_context() as conn:
            row = conn.execute(
                "INSERT INTO ai_clients (user_id, client) VALUES (%s, %s) "
                "ON CONFLICT (user_id, client) DO UPDATE SET last_seen_at = now() "
                "RETURNING (xmax = 0) AS inserted",
                (user_id, client)).fetchone()
            conn.commit()
        if row and row["inserted"]:
            track(user_id, "ai_connected", client=client)
    except Exception:
        logger.debug("ai client not recorded", exc_info=True)
