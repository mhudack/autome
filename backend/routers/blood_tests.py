"""Blood test API endpoints."""

from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel
from datetime import datetime
from typing import Optional
from datetime import date
from ..database import get_db, get_db_context
from ..services import biomarker_registry as breg
from ..auth.dependencies import require_auth, User
from ..utils.http_cache import private_etag_response

router = APIRouter(prefix="/api/blood", tags=["blood-tests"])


class BloodTestReport(BaseModel):
    id: int
    test_date: str
    lab_name: Optional[str]
    filename: Optional[str]
    biomarker_count: int
    # HUD-28: 'rules' or 'ai'; None for reports from before it was recorded.
    parser: Optional[str] = None
    # HUD-28: 'report' (the date printed on it) or 'upload' (no usable date
    # was read, so the upload date stands in); None for older reports.
    date_source: Optional[str] = None
    # HUD-28: results printed on the report that weren't stored (unread by
    # the parser, or dropped by validation); None for older reports.
    unread_count: Optional[int] = None
    # HUD-78: when the report was imported (the Add data history's date).
    created_at: Optional[datetime] = None


class BloodTestResult(BaseModel):
    id: int
    report_id: int
    test_date: str
    biomarker_name: str
    biomarker_category: Optional[str]
    value: Optional[float]
    value_text: Optional[str] = None
    unit: Optional[str]
    range_low: Optional[float]
    range_high: Optional[float]
    range_text: Optional[str]
    # HUD-134: '<', '<=', '>' or '>=' as the lab printed a one-sided range.
    range_comparator: Optional[str] = None
    flag: Optional[str]
    # HUD-95: the lab marked it critical or panic, whatever its direction.
    critical: bool = False


def _row(r) -> dict:
    """A stored result for the API: the m176 column flag_critical goes out
    as `critical`, a plain boolean (NULL, or a database before m176, is
    false). Every other field is as stored."""
    d = dict(r)
    d["critical"] = bool(d.pop("flag_critical", None))
    return d


class BiomarkerTrend(BaseModel):
    biomarker_name: str
    category: Optional[str]
    unit: Optional[str]
    canonical_id: Optional[str] = None
    data_points: list[dict]  # [{result_id, date, value, flag, range_low, range_high, range_comparator}]
    # HUD-28: set on a series of rows stored as printed (the reason, e.g.
    # 'unit missing'). Such a series is never converted or merged into the
    # analyte's canonical one.
    unresolved: Optional[str] = None


class BloodTestsResponse(BaseModel):
    reports: list[BloodTestReport]
    total: int


class BiomarkerResultsResponse(BaseModel):
    results: list[BloodTestResult]
    total: int


class CategoriesResponse(BaseModel):
    categories: list[dict]  # [{name, count}]


@router.get("/reports", response_model=BloodTestsResponse)
def get_blood_test_reports(user: User = Depends(require_auth)):
    """Get all blood test reports with biomarker counts."""
    with get_db_context() as conn:
        reports = conn.execute("""
            SELECT r.id, r.test_date, r.lab_name, r.filename, r.parser, r.date_source, r.unread_count,
                   r.created_at, COUNT(b.id) as biomarker_count
            FROM blood_test_reports r
            LEFT JOIN blood_test_results b ON r.id = b.report_id
            WHERE r.user_id = ?
            GROUP BY r.id
            ORDER BY r.test_date DESC
        """, (user.user_id,)).fetchall()

        return {
            "reports": [dict(r) for r in reports],
            "total": len(reports)
        }


@router.get("/reports/{report_id}", response_model=dict)
def get_blood_test_report(report_id: int, user: User = Depends(require_auth)):
    """Get a single blood test report with all results."""
    with get_db_context() as conn:
        report = conn.execute("""
            SELECT * FROM blood_test_reports WHERE id = ? AND user_id = ?
        """, (report_id, user.user_id)).fetchone()

        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        results = conn.execute("""
            SELECT * FROM blood_test_results
            WHERE report_id = ?
            ORDER BY biomarker_category, biomarker_name
        """, (report_id,)).fetchall()

        # Group by category
        by_category = {}
        for r in results:
            cat = r['biomarker_category'] or 'Other'
            if cat not in by_category:
                by_category[cat] = []
            by_category[cat].append(_row(r))

        report = dict(report)
        # HUD-78: the file's hash is for dedup only, never sent to a client.
        report.pop("file_sha256", None)
        report.pop("marker_fingerprint", None)
        report.setdefault("date_source", None)
        report.setdefault("unread_count", None)
        return {
            "report": report,
            "results_by_category": by_category,
            "total_biomarkers": len(results)
        }


@router.get("/results", response_model=BiomarkerResultsResponse)
def get_all_results(
    category: Optional[str] = None,
    biomarker: Optional[str] = None,
    flag: Optional[str] = None,
    user: User = Depends(require_auth)
):
    """Get all blood test results with optional filters."""
    with get_db_context() as conn:
        query = """
            SELECT b.*, r.test_date
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ?
        """
        params = [user.user_id]

        if category:
            query += " AND b.biomarker_category = ?"
            params.append(category)

        if biomarker:
            query += " AND b.biomarker_name LIKE ?"
            params.append(f"%{biomarker}%")

        if flag:
            query += " AND b.flag = ?"
            params.append(flag)

        query += " ORDER BY r.test_date DESC, b.biomarker_category, b.biomarker_name"

        results = conn.execute(query, params).fetchall()

        return {
            "results": [_row(r) for r in results],
            "total": len(results)
        }


@router.get("/trends/{biomarker_name}", response_model=BiomarkerTrend)
def get_biomarker_trend(biomarker_name: str, user: User = Depends(require_auth)):
    """Get trend data for a specific biomarker across all tests."""
    with get_db_context() as conn:
        # A row stored as printed is its own series, named by
        # _unresolved_series_name, never part of the canonical one that
        # happens to share its name.
        results = [r for r in conn.execute("""
            SELECT b.*, r.test_date
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ? AND (b.biomarker_name = ? OR b.unresolved IS NOT NULL)
            ORDER BY r.test_date ASC
        """, (user.user_id, biomarker_name)).fetchall()
            if _series_name(r) == biomarker_name]

        if not results:
            raise HTTPException(status_code=404, detail=f"No data found for biomarker: {biomarker_name}")

        data_points = []
        for r in results:
            data_points.append({
                # The stored result, so one reading can be referenced (a
                # support report from the chart, HUD-68). Added, never renamed.
                "result_id": r['id'],
                "date": r['test_date'],
                "value": r['value'],
                "flag": r['flag'],
                "range_low": r['reference_low'],
                "range_high": r['reference_high'],
                # HUD-134, additive: how the lab printed a one-sided range.
                "range_comparator": r.get('range_comparator'),
            })

        return {
            "biomarker_name": biomarker_name,
            "category": results[0]['biomarker_category'],
            "unit": results[0]['unit'],
            "data_points": data_points,
            "unresolved": results[0].get('unresolved'),
        }


def _normalize_unit(unit: str | None) -> str | None:
    """Normalize unit strings to handle common variations."""
    if not unit:
        return unit
    # Lowercase for consistency
    u = unit.strip()
    # Common equivalences
    if u in ('IU/L', 'U/L'):
        return 'U/L'
    if u in ('uIU/mL', 'mIU/L', 'mU/L'):
        return 'mIU/L'
    if u.lower() == 'pmol/l':
        return 'pmol/L'
    if u.lower() == 'nmol/l':
        return 'nmol/L'
    return u


# How a stored reason (blood_test_validation.UNRESOLVED_*) reads in a series
# name. The stored strings are internal and stay as they are.
_UNRESOLVED_LABELS = {"unit missing": "no unit"}


def _unresolved_series_name(name: str, unit: Optional[str], reason: Optional[str]) -> str:
    """The series a row stored as printed charts under: its printed name
    with its printed unit, or "(no unit)" when it has none, so it never
    lands in the canonical series of the same name."""
    if unit:
        return f"{name} ({unit})"
    return f"{name} ({_UNRESOLVED_LABELS.get(reason or '', 'no unit')})"


def _series_name(r) -> str:
    """The series a stored row belongs to: the registry's display name for a
    resolved row; the printed name and unit for a row stored as printed."""
    if r.get('unresolved'):
        return _unresolved_series_name(r['biomarker_name'], r.get('unit'), r.get('unresolved'))
    return r['biomarker_name']


def _normalize_biomarker_name(name: str) -> str:
    """The name an analyte should chart under.

    Use the same registry at ingest and display time so synonyms share a series.
    """
    return breg.display_name_of(name)


@router.get("/trends", response_model=list[BiomarkerTrend])
def get_all_trends(
    category: Optional[str] = None,
    user: User = Depends(require_auth),
    request: Request = None,
):
    """Get trend data for all biomarkers (optionally filtered by category).

    Synonyms of one analyte (Free T3 and Free Triiodothyronine) are merged
    into a single series. CRP and hs-CRP are different assays and stay apart,
    as do Lp(a) in nmol/L and in mg/dL.
    """
    from ..services import lab_units
    from ..services.units import units_for
    with get_db_context() as conn:
        trends = load_trends(conn, user.user_id, category)
        lab_unit = units_for(conn, user.user_id)["units.labs"]
        # HUD-123: units.labs = us shows each convertible series in the unit
        # a US lab prints; the single-series and report views stay as stored.
        payload = lab_units.apply_to_trends(trends, lab_unit)
    return private_etag_response(
        request,
        payload,
        scope=("blood_trends", user.user_id, category or "", lab_unit),
    )


def load_trends(conn, user_id, category: Optional[str] = None) -> list[dict]:
    """Every biomarker series for one person, as /trends serves it. Shared
    with the doctor summary (HUD-40) so both read the same merged,
    unit-converted series."""
    # Get all results with values
    query = """
        SELECT b.id, b.biomarker_name, b.biomarker_category, b.value, b.flag,
               b.reference_low, b.reference_high, b.unit, r.test_date,
               b.canonical_id, b.unresolved, b.range_comparator
        FROM blood_test_results b
        JOIN blood_test_reports r ON b.report_id = r.id
        WHERE r.user_id = ? AND b.value IS NOT NULL
    """
    params = [user_id]

    if category:
        query += " AND b.biomarker_category = ?"
        params.append(category)

    query += " ORDER BY r.test_date ASC"

    results = conn.execute(query, params).fetchall()

    # Group by normalized biomarker name
    biomarker_data: dict = {}
    for r in results:
        if r.get('unresolved'):
            # Stored as printed (HUD-28): its unit doesn't say what scale
            # it is on. Never re-resolved by name or converted: it charts
            # as its own series, in the unit it was printed in.
            normalized_name = _unresolved_series_name(
                r['biomarker_name'], r['unit'], r['unresolved'])
            canonical = None
        else:
            normalized_name = _normalize_biomarker_name(r['biomarker_name'])
            # The stored id when there is one (resolved with the unit at
            # ingest); the name and unit otherwise, for older rows.
            canonical = r.get('canonical_id') or breg.canonical_of(r['biomarker_name'], r['unit'])

        # Put the whole series in one unit before it is charted. Two of
        # these histories span a unit change: serum folate moved from ug/L
        # to nmol/L (x2.266, so an unchanged reading looked like it
        # doubled), and HbA1c has a 5.0% point sitting in a series of
        # mmol/mol. Reference ranges move with the value or the band
        # ends up round the wrong numbers.
        value, unit = breg.to_canonical_units(canonical, r['value'], r['unit'])
        low, _ = breg.to_canonical_units(canonical, r['reference_low'], r['unit'])
        high, _ = breg.to_canonical_units(canonical, r['reference_high'], r['unit'])

        if normalized_name not in biomarker_data:
            biomarker_data[normalized_name] = {
                'category': r['biomarker_category'],
                'unit': _normalize_unit(unit),
                'canonical': canonical,
                'unresolved': r.get('unresolved'),
                'points_by_date': {}
            }
        point = {
            # The stored result this point shows (HUD-68: "Report a
            # problem with this" on one reading). Added, never renamed.
            "result_id": r['id'],
            "date": r['test_date'],
            "value": value,
            "flag": r['flag'],
            "range_low": low,
            "range_high": high,
            # HUD-134, additive: '<', '<=', '>' or '>=' as the lab printed a
            # one-sided range; None when it didn't say.
            "range_comparator": r.get('range_comparator'),
            # HUD-40, additive: the point's own unit. It differs from the
            # series unit only when a reading couldn't be converted.
            "unit": _normalize_unit(unit),
        }
        # One test, one point. A lab can report the same analyte twice on
        # one report in two units — Dr Martin gave HbA1c as both 5.0% and
        # 31 mmol/mol on 2025-09-30 — which used to be two series and,
        # once merged, would be two points a day apart in value on the
        # same date. Prefer the reading that was already in the canonical
        # unit; a converted duplicate adds rounding, not information.
        was_native = (r['unit'] or '').strip().lower() == (unit or '').strip().lower()
        existing = biomarker_data[normalized_name]['points_by_date'].get(r['test_date'])
        if existing is None or (was_native and not existing['_native']):
            point['_native'] = was_native
            biomarker_data[normalized_name]['points_by_date'][r['test_date']] = point
        # Update unit to most recent
        biomarker_data[normalized_name]['unit'] = _normalize_unit(unit)

    # Build sorted trends list
    trends = []
    for name, data in sorted(biomarker_data.items(), key=lambda x: (x[1]['category'] or '', x[0])):
        points = sorted(data['points_by_date'].values(), key=lambda p: p['date'])
        for p in points:
            p.pop('_native', None)
        trends.append({
            "biomarker_name": name,
            "category": data['category'],
            "unit": data['unit'],
            "canonical_id": data.get('canonical'),
            "data_points": points,
            "unresolved": data.get('unresolved'),
        })

    return trends


@router.get("/categories", response_model=CategoriesResponse)
def get_categories(user: User = Depends(require_auth)):
    """Get all biomarker categories with counts."""
    with get_db_context() as conn:
        categories = conn.execute("""
            SELECT b.biomarker_category as name, COUNT(DISTINCT b.biomarker_name) as count
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ? AND b.biomarker_category IS NOT NULL
            GROUP BY b.biomarker_category
            ORDER BY count DESC
        """, (user.user_id,)).fetchall()

        return {"categories": [dict(c) for c in categories]}


@router.get("/flagged")
def get_flagged_results(user: User = Depends(require_auth)):
    """Get all results that are outside normal range (flagged H or L)."""
    with get_db_context() as conn:
        # The columns are reference_low/reference_high, but /trends hands the
        # frontend range_low/range_high. `SELECT b.*` alone left this endpoint
        # the odd one out, so the table rendered "undefined - undefined" for
        # every reference range: the guard tested `!== null`, and an absent
        # field is undefined, which passes that test. Alias to the shape the
        # rest of the API already uses.
        results = conn.execute("""
            SELECT b.*,
                   b.reference_low  AS range_low,
                   b.reference_high AS range_high,
                   r.test_date, r.lab_name
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ? AND b.flag IS NOT NULL
            ORDER BY r.test_date DESC, b.biomarker_category
        """, (user.user_id,)).fetchall()

        # What is out of range *now*: each marker's most recent result, kept
        # only if that result is flagged. The full history above is largely
        # redundant with the trend charts, which show every excursion in place;
        # what they can't answer is "what is wrong today", because a marker
        # measured once has no chart, and a marker flagged in September but
        # normal in January should not still be shouting.
        current = conn.execute("""
            SELECT * FROM (
                SELECT DISTINCT ON (b.biomarker_name, b.unresolved IS NOT NULL)
                       b.*,
                       b.reference_low  AS range_low,
                       b.reference_high AS range_high,
                       r.test_date, r.lab_name
                FROM blood_test_results b
                JOIN blood_test_reports r ON b.report_id = r.id
                WHERE r.user_id = ?
                ORDER BY b.biomarker_name, b.unresolved IS NOT NULL, r.test_date DESC
            ) latest
            WHERE flag IS NOT NULL
            ORDER BY test_date DESC, biomarker_name
        """, (user.user_id,)).fetchall()

        # HUD-123: the same unit as the trend charts on this page.
        from ..services import lab_units
        from ..services.units import units_for
        labs = units_for(conn, user.user_id)["units.labs"]
        return {
            "flagged_results": lab_units.apply_to_rows([_row(r) for r in results], labs),
            "current_flagged": lab_units.apply_to_rows([_row(r) for r in current], labs),
            "total": len(results),
        }


@router.get("/latest")
def get_latest_results(user: User = Depends(require_auth)):
    """Get the most recent result for each biomarker."""
    with get_db_context() as conn:
        # Get the latest report for this user
        latest_report = conn.execute("""
            SELECT * FROM blood_test_reports WHERE user_id = ? ORDER BY test_date DESC LIMIT 1
        """, (user.user_id,)).fetchone()

        if not latest_report:
            return {"report": None, "results": [], "total": 0}

        results = conn.execute("""
            SELECT b.*, r.test_date
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE b.report_id = ?
            ORDER BY b.biomarker_category, b.biomarker_name
        """, (latest_report['id'],)).fetchall()

        # Group by category
        by_category = {}
        for r in results:
            cat = r['biomarker_category'] or 'Other'
            if cat not in by_category:
                by_category[cat] = []
            by_category[cat].append(_row(r))

        report = dict(latest_report)
        report.pop("file_sha256", None)   # HUD-78: dedup only
        report.pop("marker_fingerprint", None)
        return {
            "report": report,
            "results_by_category": by_category,
            "total": len(results)
        }


@router.get("/summary")
def get_blood_test_summary(user: User = Depends(require_auth)):
    """Get summary statistics for blood tests."""
    with get_db_context() as conn:
        # Total reports
        total_reports = conn.execute(
            "SELECT COUNT(*) FROM blood_test_reports WHERE user_id = ?",
            (user.user_id,)
        ).scalar(0)

        # Date range
        date_range = conn.execute("""
            SELECT MIN(test_date) as first_test, MAX(test_date) as last_test
            FROM blood_test_reports WHERE user_id = ?
        """, (user.user_id,)).fetchone()

        # Total unique biomarkers
        unique_biomarkers = conn.execute("""
            SELECT COUNT(DISTINCT b.biomarker_name)
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ?
        """, (user.user_id,)).scalar(0)

        # Flagged counts
        flagged = conn.execute("""
            SELECT b.flag, COUNT(*) as count
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ? AND b.flag IS NOT NULL
            GROUP BY b.flag
        """, (user.user_id,)).fetchall()

        flagged_counts = {r['flag']: r['count'] for r in flagged}

        # HUD-95: marked critical by the lab, any direction. Also counted in
        # high/low/abnormal above.
        critical_count = conn.execute("""
            SELECT COUNT(*)
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ? AND b.flag_critical IS TRUE
        """, (user.user_id,)).scalar(0)

        # Category breakdown
        categories = conn.execute("""
            SELECT b.biomarker_category, COUNT(DISTINCT b.biomarker_name) as count
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = ? AND b.biomarker_category IS NOT NULL
            GROUP BY b.biomarker_category
            ORDER BY count DESC
        """, (user.user_id,)).fetchall()

        return {
            "total_reports": total_reports,
            "first_test": date_range['first_test'] if date_range else None,
            "last_test": date_range['last_test'] if date_range else None,
            "unique_biomarkers": unique_biomarkers,
            "high_count": flagged_counts.get('H', 0),
            "low_count": flagged_counts.get('L', 0),
            "abnormal_count": flagged_counts.get('A', 0),
            "critical_count": critical_count,
            "categories": [dict(c) for c in categories]
        }


# Biomarker to category mapping for backfill
BIOMARKER_CATEGORIES = {
    'HDL Cholesterol': 'Lipids',
    'LDL Cholesterol': 'Lipids',
    'Total Cholesterol': 'Lipids',
    'Triglycerides': 'Lipids',
    'Non-HDL Cholesterol': 'Lipids',
    'Cholesterol:HDL Ratio': 'Lipids',
    'Apolipoprotein B': 'Lipids',
    'Apolipoprotein A': 'Lipids',
    'ApoB:ApoA Ratio': 'Lipids',
    'Lipoprotein(a)': 'Lipids',
    'ALT': 'Liver',
    'AST': 'Liver',
    'ALP': 'Liver',
    'GGT': 'Liver',
    'Bilirubin': 'Liver',
    'Albumin': 'Liver',
    'Globulin': 'Liver',
    'Total Protein': 'Liver',
    'Creatinine': 'Kidney',
    'Urea': 'Kidney',
    'eGFR': 'Kidney',
    'Uric Acid': 'Kidney',
    'Ferritin': 'Vitamins & Minerals',
    'Iron': 'Vitamins & Minerals',
    'TIBC': 'Vitamins & Minerals',
    'UIBC': 'Vitamins & Minerals',
    'Transferrin Saturation': 'Vitamins & Minerals',
    'TSH': 'Thyroid',
    'Free T4': 'Thyroid',
    'Free T3': 'Thyroid',
    'Vitamin D': 'Vitamins & Minerals',
    'Vitamin B12': 'Vitamins & Minerals',
    'Vitamin B12 (Active)': 'Vitamins & Minerals',
    'Folate': 'Vitamins & Minerals',
    'Red Cell Folate': 'Vitamins & Minerals',
    'Testosterone': 'Hormones',
    'Free Testosterone': 'Hormones',
    'SHBG': 'Hormones',
    'PSA': 'Hormones',
    'HbA1c': 'Metabolic',
    'Glucose (Random)': 'Metabolic',
    'hs-CRP': 'Inflammation',
    'CRP': 'Inflammation',
    'ESR': 'Inflammation',
    'Creatine Kinase': 'Muscle',
    'Lp-PLA2': 'Cardiac',
    'Magnesium': 'Vitamins & Minerals',
    'Copper': 'Vitamins & Minerals',
    'Zinc': 'Vitamins & Minerals',
    'Calcium': 'Vitamins & Minerals',
    'Calcium (Corrected)': 'Vitamins & Minerals',
    'Phosphate': 'Vitamins & Minerals',
    'Sodium': 'Electrolytes',
    'Potassium': 'Electrolytes',
    'Chloride': 'Electrolytes',
    'Bicarbonate': 'Electrolytes',
    'Haemoglobin': 'Haematology',
    'Haematocrit': 'Haematology',
    'Red Cell Count': 'Haematology',
    'MCV': 'Haematology',
    'MCH': 'Haematology',
    'MCHC': 'Haematology',
    'RDW': 'Haematology',
    'Platelets': 'Haematology',
    'MPV': 'Haematology',
    'White Cell Count': 'Haematology',
    'Neutrophils': 'Haematology',
    'Lymphocytes': 'Haematology',
    'Monocytes': 'Haematology',
    'Eosinophils': 'Haematology',
    'Basophils': 'Haematology',
}


@router.post("/backfill-categories")
def backfill_categories(user: User = Depends(require_auth)):
    """Backfill biomarker categories for existing results that have NULL category."""
    with get_db_context() as conn:
        # Get user's blood test report IDs
        report_ids = conn.execute("""
            SELECT id FROM blood_test_reports WHERE user_id = ?
        """, (user.user_id,)).fetchall()

        if not report_ids:
            return {"updated": 0, "message": "No reports found"}

        report_id_list = [r['id'] for r in report_ids]

        # Update categories based on biomarker name mapping
        updated = 0
        for biomarker_name, category in BIOMARKER_CATEGORIES.items():
            cursor = conn.execute("""
                UPDATE blood_test_results
                SET biomarker_category = ?
                WHERE biomarker_name = ? AND report_id IN ({}) AND (biomarker_category IS NULL OR biomarker_category = '')
            """.format(','.join('?' * len(report_id_list))), [category, biomarker_name] + report_id_list)
            updated += cursor._cursor.rowcount

        conn.commit()
        if updated:
            try:
                from ..services.dna_insights_cache import invalidate_dna_insights_cache
                invalidate_dna_insights_cache(user.user_id, include_gwas_tail=False)
            except Exception:
                pass

        return {"updated": updated, "message": f"Updated {updated} biomarker categories"}


@router.delete("/reports/{report_id}")
def delete_blood_test_report(report_id: int, user: User = Depends(require_auth)):
    """Delete a blood test report and all its results."""
    with get_db_context() as conn:
        # Verify the report exists and belongs to this user
        report = conn.execute("""
            SELECT id FROM blood_test_reports WHERE id = ? AND user_id = ?
        """, (report_id, user.user_id)).fetchone()

        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # The health actions its 'A' and critical results raised name the
        # result and the date, so they go with it (HUD-81, HUD-95).
        from ..services import blood_flag_actions
        blood_flag_actions.remove_for_report(conn, user.user_id, report_id)

        # Delete results first (foreign key constraint)
        conn.execute("DELETE FROM blood_test_results WHERE report_id = ?", (report_id,))

        # Delete the report
        conn.execute("DELETE FROM blood_test_reports WHERE id = ?", (report_id,))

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

        return {"success": True, "message": f"Report {report_id} deleted"}
