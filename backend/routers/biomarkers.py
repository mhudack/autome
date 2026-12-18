"""Biomarker canonicalization review queue (#71).

Unrecognized reported names land in a review queue; approving one writes an
authoritative `manual` alias so it auto-resolves forever after.

The queue and the aliases are shared by everyone: the queue is built from
whoever's lab reports (it says which tests somebody's lab ran), and an alias
decides how every future import is stored. So both are operator-only — any
signed-in person could read the queue and remap "ldl cholesterol" to the
wrong analyte for every account (tenancy audit, Oct 2026).
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..database import get_db_context
from ..services import db_context
from ..auth.dependencies import require_auth, require_operator_hidden, User
from ..services import biomarker_registry as breg

router = APIRouter(prefix="/api/biomarkers", tags=["biomarkers"])


class ApproveRequest(BaseModel):
    raw_name: str
    canonical_id: str


@router.get("/registry")
def get_registry(user: User = Depends(require_auth)) -> dict:
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT canonical_id, display_name, loinc_code, canonical_unit, category "
            "FROM biomarker_registry ORDER BY display_name"
        ).fetchall()
        return {"analytes": [dict(r) for r in rows]}


@router.get("/review-queue")
def review_queue(user: User = Depends(require_operator_hidden)) -> dict:
    with db_context.cross_user("op.biomarkers"), get_db_context() as conn:
        rows = conn.execute(
            "SELECT raw_name, seen_count, suggested_canonical_id, status "
            "FROM biomarker_review_queue WHERE status = 'pending' ORDER BY seen_count DESC"
        ).fetchall()
        return {"pending": [dict(r) for r in rows]}


@router.post("/review-queue/approve")
def approve_alias(req: ApproveRequest, user: User = Depends(require_operator_hidden)) -> dict:
    with db_context.cross_user("op.biomarkers"), get_db_context() as conn:
        # Validate the target analyte exists.
        exists = conn.execute(
            "SELECT 1 FROM biomarker_registry WHERE canonical_id = %s", (req.canonical_id,)
        ).fetchone()
        if not exists:
            return {"success": False, "error": f"unknown canonical_id {req.canonical_id}"}
    # Two transactions, because the operator's own results and the registry are
    # two principals. Results first: the queue row is what prompts a retry, so
    # it stays pending until this has happened. Both steps are idempotent.
    with get_db_context() as conn:
        # Apply the new alias to existing rows for this name.
        # Only the approver's own results. blood_test_results has no
        # user_email of its own, so ownership comes through the report. This
        # is normalization rather than disclosure, but writing across every
        # user's rows crosses the line anyway (tenancy audit, finding 12).
        conn.execute(
            "UPDATE blood_test_results SET canonical_id = %s "
            "WHERE lower(biomarker_name) = %s AND canonical_id IS NULL "
            # A row stored as printed (HUD-28) has no canonical id on
            # purpose: its unit doesn't say its scale. An alias doesn't fix that.
            "AND unresolved IS NULL "
            "AND report_id IN (SELECT id FROM blood_test_reports WHERE user_id = %s)",
            (req.canonical_id, req.raw_name.lower().strip(), user.user_id),
        )
        conn.commit()
    with db_context.cross_user("op.biomarkers"), get_db_context() as conn:
        breg.approve(conn, req.raw_name, req.canonical_id)
        conn.commit()
    try:
        from ..services.dna_insights_cache import invalidate_dna_insights_cache
        # Global biomarker_aliases affects all users' live lab overlays.
        invalidate_dna_insights_cache(None, include_gwas_tail=False)
    except Exception:
        pass
    return {"success": True}
