"""Biological Age (Levine PhenoAge) API (#68).

Resolves the 9 markers + DOB, enforces the completeness gate, applies the CRP
outlier guard, computes PhenoAge, persists one row per panel, and serves the
dashboard tile + tab. Blocked-safe: returns a "needs data" state rather than a
fabricated number when inputs are missing.
"""

import json
import logging
import statistics
from datetime import date as date_type, datetime

from fastapi import APIRouter, Depends

from ..database import get_db_context
from ..auth.dependencies import require_auth, User
from ..services.phenoage import (
    compute_phenoage, years_between, resolve_markers,
    REQUIRED_MARKERS, MARKER_SOURCES, MARKER_HELP, STALE_MARKER_DAYS,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/health/phenoage", tags=["phenoage"])

CAVEAT = ("PhenoAge is a biomarker-anchored estimate of biological age, not a "
          "diagnosis and not a lifespan prediction.")


def _parse_date(s):
    if not s:
        return None
    s = str(s).split(" ")[0].split("T")[0]
    try:
        return date_type.fromisoformat(s)
    except ValueError:
        return None


def _marker_rows(conn, user_id: str):
    """Every blood_test_results row for this user, shaped for resolve_markers
    (name/value/unit/report_id/date, plus sample_condition, original_name and
    value_comparator). We resolve in Python — draw-aware lymphocyte
    derivation and unit handling don't fit a per-name SQL pick. Since m139 a
    random glucose is stored as "Glucose": only sample_condition and the
    lab's own name say it wasn't fasting, and only value_comparator says a
    CRP of 5 was printed "<5"."""
    rows = conn.execute(
        """
        SELECT b.biomarker_name AS name, b.value, b.unit,
               b.report_id, r.test_date, b.sample_condition, b.original_name,
               b.value_comparator
        FROM blood_test_results b
        JOIN blood_test_reports r ON b.report_id = r.id
        WHERE r.user_id = %s AND b.value IS NOT NULL AND b.unresolved IS NULL
        """,
        (user_id,),
    ).fetchall()
    # Rows stored as printed (unresolved, HUD-28) are left out: PhenoAge
    # matches inputs by name and reads each in its canonical unit, and such a
    # row's unit doesn't say what scale it is on.
    return [
        {"name": r["name"], "value": r["value"], "unit": r["unit"],
         "report_id": r["report_id"], "date": _parse_date(r["test_date"]),
         "sample_condition": r["sample_condition"], "original_name": r["original_name"],
         "value_comparator": r["value_comparator"]}
        for r in rows
    ]


def _egfr_at(rows, on_date):
    """Most recent eGFR on/before on_date, for the creatinine-artifact note."""
    egfr = [r for r in rows if (r["name"] or "").strip().lower() == "egfr"
            and r["date"] and r["date"] <= on_date]
    return max(egfr, key=lambda r: r["date"])["value"] if egfr else None


def _crp_history_from_rows(rows: list[dict]) -> list:
    """Derive CRP history from already-fetched `_marker_rows` (avoids a
    duplicate full scan of `blood_test_results`, HUD-524)."""
    return [
        r["value"]
        for r in rows
        if r.get("name") in ("hs-CRP", "CRP")
        and r.get("value_comparator") not in ("<", "<=")
    ]


def _crp_history(conn, user_id: str):
    rows = conn.execute(
        """
        SELECT b.value FROM blood_test_results b
        JOIN blood_test_reports r ON b.report_id = r.id
        WHERE r.user_id = %s AND b.biomarker_name IN ('hs-CRP', 'CRP')
              AND b.value IS NOT NULL AND b.unresolved IS NULL
              AND (b.value_comparator IS NULL OR b.value_comparator NOT IN ('<', '<='))
        """,
        (user_id,),
    ).fetchall()
    return [r["value"] for r in rows]


def _dob(conn, user_id: str):
    row = conn.execute(
        "SELECT date_of_birth FROM user_profile WHERE user_id = %s", (user_id,)
    ).fetchone()
    return row["date_of_birth"] if row and row["date_of_birth"] else None


def _row_matches_persisted(existing: dict, *, phenoage, age, delta, mortality_risk_10yr,
                           crp_used, phenoage_median_crp, used_markers_json: str,
                           span_days: int, confidence: str, flags_json: str) -> bool:
    """True when the stored `phenoage_results` row already matches what we would
    upsert, so a hot GET can skip an identical write + WAL commit (HUD-524)."""
    def _num_eq(a, b) -> bool:
        if a is None or b is None:
            return a is None and b is None
        return abs(float(a) - float(b)) < 1e-6

    stored_markers = existing.get("used_markers")
    if not isinstance(stored_markers, str):
        stored_markers = json.dumps(stored_markers) if stored_markers is not None else None
    stored_flags = existing.get("flags")
    if not isinstance(stored_flags, str):
        stored_flags = json.dumps(stored_flags) if stored_flags is not None else None

    return (
        _num_eq(existing.get("phenoage"), phenoage)
        and _num_eq(existing.get("chronological_age"), age)
        and _num_eq(existing.get("delta"), delta)
        and _num_eq(existing.get("mortality_risk_10yr"), mortality_risk_10yr)
        and _num_eq(existing.get("crp_used"), crp_used)
        and _num_eq(existing.get("phenoage_median_crp"), phenoage_median_crp)
        and existing.get("max_marker_age_days") == span_days
        and existing.get("confidence") == confidence
        and stored_markers == used_markers_json
        and stored_flags == flags_json
    )


def _compute_persist(conn, user_id, rows, dob, crp_hist, as_of_filter, *,
                     existing_by_date: dict | None = None, force_write: bool = True):
    """Resolve markers as-of `as_of_filter`, and if the required set is complete,
    compute PhenoAge and upsert one row (keyed by the newest used marker date).
    When `force_write=False` and an identical row already exists in
    `existing_by_date`, skips the write + commit (read-only fast path, HUD-524).
    Returns the full state dict, or None when inputs are incomplete."""
    markers, dates, flags, missing = resolve_markers(rows, as_of_filter)
    if missing:
        return None

    used_dates = [d for d in dates.values() if d]
    as_of = max(used_dates)                    # anchor to the newest used marker
    age = round(years_between(dob, as_of), 1)
    result = compute_phenoage(markers, age)

    # CRP outlier guard: if this CRP is >3x the rolling median, also report
    # PhenoAge using the median so a transient spike doesn't read as aging.
    phenoage_median_crp = None
    crp_flagged = False
    if len(crp_hist) >= 3:
        med = statistics.median(crp_hist)
        if med > 0 and markers["crp"] > 3 * med:
            crp_flagged = True
            phenoage_median_crp = compute_phenoage({**markers, "crp": med}, age)["phenoage"]

    # Staleness: age of the oldest input relative to this snapshot.
    span_days = (as_of - min(used_dates)).days
    today = datetime.now().date()
    stale = any((today - d).days > 365 for d in used_dates)
    confidence = "reduced" if span_days > STALE_MARKER_DAYS else "high"
    if confidence == "reduced":
        flags = [*flags, f"markers_span_{span_days}d"]

    # Creatinine artifact note (muscle mass inflates PhenoAge when eGFR normal).
    egfr = _egfr_at(rows, as_of)
    creat_artifact = markers["creatinine"] > 100 and (egfr is None or egfr >= 90)

    as_of_iso = as_of.isoformat()
    used_markers_json = json.dumps({k: [markers[k], dates[k].isoformat() if dates[k] else None]
                                    for k in markers})
    flags_json = json.dumps(flags)

    existing = existing_by_date.get(as_of_iso) if existing_by_date is not None else None
    should_write = force_write or existing is None or not _row_matches_persisted(
        existing,
        phenoage=result["phenoage"],
        age=age,
        delta=result["delta"],
        mortality_risk_10yr=result["mortality_risk_10yr"],
        crp_used=markers["crp"],
        phenoage_median_crp=phenoage_median_crp,
        used_markers_json=used_markers_json,
        span_days=span_days,
        confidence=confidence,
        flags_json=flags_json,
    )
    if should_write:
        conn.execute(
            """
            INSERT INTO phenoage_results
                (user_id, as_of_date, phenoage, chronological_age, delta,
                 mortality_risk_10yr, crp_used, phenoage_median_crp, used_markers,
                 max_marker_age_days, confidence, flags)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, as_of_date) DO UPDATE SET
                phenoage = EXCLUDED.phenoage, chronological_age = EXCLUDED.chronological_age,
                delta = EXCLUDED.delta, mortality_risk_10yr = EXCLUDED.mortality_risk_10yr,
                crp_used = EXCLUDED.crp_used, phenoage_median_crp = EXCLUDED.phenoage_median_crp,
                used_markers = EXCLUDED.used_markers,
                max_marker_age_days = EXCLUDED.max_marker_age_days,
                confidence = EXCLUDED.confidence, flags = EXCLUDED.flags
            """,
            (user_id, as_of_iso, result["phenoage"], age, result["delta"],
             result["mortality_risk_10yr"], markers["crp"], phenoage_median_crp,
             used_markers_json, span_days, confidence, flags_json),
        )
        conn.commit()
        if existing_by_date is not None:
            existing_by_date[as_of_iso] = {
                "as_of_date": as_of_iso,
                "phenoage": result["phenoage"],
                "chronological_age": age,
                "delta": result["delta"],
            }

    return {
        "available": True,
        "phenoage": result["phenoage"],
        "chronological_age": age,
        "delta": result["delta"],
        "mortality_risk_10yr": result["mortality_risk_10yr"],
        "as_of_date": as_of_iso,
        "markers": {k: {"value": markers[k],
                        "date": dates[k].isoformat() if dates[k] else None}
                    for k in markers},
        "marker_span_days": span_days,
        "max_marker_age_days": span_days,
        "span_warning": span_days > 183,
        "stale_warning": stale,
        "confidence": confidence,
        "flags": flags,
        "crp_flagged": crp_flagged,
        "phenoage_median_crp": phenoage_median_crp,
        "creatinine_artifact": creat_artifact,
        "standing_panel": _standing_panel(),
        "caveat": CAVEAT,
    }


def compute_and_store(conn, user_id: str, *, existing_by_date: dict | None = None,
                      force_write: bool = True) -> dict:
    """Compute the current PhenoAge, persist it (per panel), and return the full
    state — including a 'needs data' shape when inputs are missing."""
    rows = _marker_rows(conn, user_id)
    dob = _dob(conn, user_id)
    if isinstance(dob, str):
        dob = _parse_date(dob)

    state = None
    if dob is not None and rows:
        as_of_filter = max(r["date"] for r in rows if r["date"])
        crp_hist = _crp_history_from_rows(rows)
        state = _compute_persist(
            conn, user_id, rows, dob, crp_hist, as_of_filter,
            existing_by_date=existing_by_date, force_write=force_write,
        )

    if state is None:
        # Missing inputs or no DOB: turn the gap into a consolidated, deduped
        # order list via the reusable gap engine (#75).
        from ..services import gap_engine
        gaps = gap_engine.analyze(conn, user_id, "biological_age")
        return {"available": False, "caveat": CAVEAT, **gaps}
    return state


def backfill(conn, user_id: str) -> dict:
    """Recompute PhenoAge as-of every distinct panel date, so history is a time
    series rather than one row. Dates whose required set is incomplete (e.g. no
    lymphocyte differential yet) are reported, not silently filled."""
    rows = _marker_rows(conn, user_id)
    dob = _dob(conn, user_id)
    if isinstance(dob, str):
        dob = _parse_date(dob)
    if dob is None or not rows:
        return {"computed": [], "incomplete": [], "reason": "no DOB or no markers"}

    crp_hist = _crp_history_from_rows(rows)
    panel_dates = sorted({r["date"] for r in rows if r["date"]})
    computed, incomplete = [], []
    for d in panel_dates:
        _, _, _, missing = resolve_markers(rows, d)
        if missing:
            incomplete.append({"date": d.isoformat(), "missing": missing})
            continue
        st = _compute_persist(conn, user_id, rows, dob, crp_hist, d)
        if st:
            computed.append({"as_of_date": st["as_of_date"],
                             "phenoage": st["phenoage"], "delta": st["delta"]})
    # Dedup computed by as_of_date (several filter-dates can anchor to the same
    # newest marker date and upsert the same row).
    seen, uniq = set(), []
    for c in computed:
        if c["as_of_date"] not in seen:
            seen.add(c["as_of_date"]); uniq.append(c)
    return {"computed": uniq, "incomplete": incomplete}


def _standing_panel():
    from ..services.gap_engine import FEATURE_PANELS
    return sorted({m["test"] for m in FEATURE_PANELS["biological_age"]["markers"]})


def _history(conn, user_id: str):
    rows = conn.execute(
        "SELECT as_of_date, phenoage, chronological_age, delta "
        "FROM phenoage_results WHERE user_id = %s ORDER BY as_of_date",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _cardiovascular_age(conn, user_id: str):
    """A second, independent age estimate — vascular rather than metabolic.

    Deliberately not blended into PhenoAge: it comes from a different model
    over different inputs (arterial stiffness, blood pressure, lipids rather
    than the nine PhenoAge markers). Showing the two side by side is the point
    — they disagree in informative ways, and averaging them would destroy
    exactly that.

    Oura's daily series wins when it exists, because it trends; a lab's
    heart-age figure is one point that only moves when a panel happens to
    report one. Falls back to the lab figure otherwise.
    """
    series = conn.execute(
        """
        SELECT day, vascular_age
        FROM oura_daily_cardiovascular_age
        WHERE user_id = %s AND vascular_age IS NOT NULL
        ORDER BY day
        """,
        (user_id,),
    ).fetchall()

    if series:
        latest = series[-1]
        return {
            "value": float(latest["vascular_age"]),
            "as_of_date": str(latest["day"])[:10],
            "source": "Oura",
            "history": [
                {"day": str(r["day"])[:10], "value": float(r["vascular_age"])}
                for r in series
            ],
        }

    row = conn.execute(
        """
        SELECT b.value, r.test_date, r.lab_name
        FROM blood_test_results b
        JOIN blood_test_reports r ON b.report_id = r.id
        WHERE r.user_id = %s
          AND (b.biomarker_name ILIKE '%%heart age%%'
               OR b.biomarker_name ILIKE '%%cardiovascular age%%'
               OR b.biomarker_name ILIKE '%%vascular age%%')
          AND b.value IS NOT NULL
        ORDER BY r.test_date DESC
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "value": float(row["value"]),
        "as_of_date": str(row["test_date"])[:10],
        "source": row["lab_name"],
        "history": [],
    }


def _stored_results(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT as_of_date, phenoage, chronological_age, delta, "
        "mortality_risk_10yr, crp_used, phenoage_median_crp, used_markers, "
        "max_marker_age_days, confidence, flags "
        "FROM phenoage_results WHERE user_id = %s ORDER BY as_of_date",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


@router.get("")
def get_phenoage(user: User = Depends(require_auth)) -> dict:
    with get_db_context() as conn:
        stored = _stored_results(conn, user.user_id)
        by_date = {str(r["as_of_date"])[:10]: r for r in stored}
        state = compute_and_store(conn, user.user_id, existing_by_date=by_date, force_write=False)
        state["history"] = [
            {
                "as_of_date": r["as_of_date"],
                "phenoage": r["phenoage"],
                "chronological_age": r["chronological_age"],
                "delta": r["delta"],
            }
            for _, r in sorted(by_date.items())
        ]
        state["cardiovascular_age"] = _cardiovascular_age(conn, user.user_id)
        return state


@router.get("/required-panel")
def required_panel(feature: str = "biological_age", user: User = Depends(require_auth)) -> dict:
    """Reusable gap analysis for any feature (#75): missing/stale markers, the
    consolidated order list, and the standing panel."""
    from ..services import gap_engine
    with get_db_context() as conn:
        return gap_engine.analyze(conn, user.user_id, feature)


@router.post("/recalculate")
def recalculate(user: User = Depends(require_auth)) -> dict:
    with get_db_context() as conn:
        state = compute_and_store(conn, user.user_id)
        state["history"] = _history(conn, user.user_id)
        return state


@router.post("/backfill")
def backfill_endpoint(user: User = Depends(require_auth)) -> dict:
    """Recompute PhenoAge across every panel date (builds the history series)."""
    with get_db_context() as conn:
        summary = backfill(conn, user.user_id)
        summary["history"] = _history(conn, user.user_id)
        return summary
