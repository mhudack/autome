"""Supplements tracking and recommendation API router."""

import asyncio
import io
import logging
import re
from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, Query, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..database import get_db_context
from ..errors import CodedHTTPException
from ..services import supplement_images
from ..services import supplement_insights as SI
from ..services import supplement_label as SL
from ..auth.dependencies import require_auth, User
from ..services.supplement_engine import (
    generate_recommendations,
    get_recommendations,
    get_recommendation_by_id,
    get_summary,
    dismiss_recommendation,
    undismiss_recommendation,
    search_products,
    SUPPLEMENT_SIDE_EFFECTS,
    SUPPLEMENT_INTAKE_TIPS,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/supplements", tags=["supplements"])

MEDICAL_DISCLAIMER = (
    "These supplement recommendations are generated based on your genetic profile "
    "and blood work data for informational purposes only. They do not constitute "
    "medical advice. Always consult a qualified healthcare provider before starting "
    "any supplement regimen, especially if you are taking medications or have "
    "existing health conditions."
)


# =============================================================================
# PRODUCT IMAGE FETCHING & LOCAL CACHING
# =============================================================================

def _default_fetch_og_image(url: str) -> Optional[str]:
    """Extract the top product image URL from a page (JSON-LD, og:image, twitter:image)."""
    if not url:
        return None
    return supplement_images.fetch_page_image_url(url)


fetch_og_image = _default_fetch_og_image


def _fetch_and_cache_for_supplement(user_email: str, supplement_id: int, url: Optional[str]) -> Optional[str]:
    """Fetch a supplement's product image and cache it locally on disk.

    If tests have monkeypatched `fetch_og_image`, honor the stub directly
    without making outbound requests.
    """
    if not url:
        return None
    if fetch_og_image is not _default_fetch_og_image:
        return fetch_og_image(url)
    return supplement_images.fetch_and_cache_from_url(user_email, supplement_id, url)


# `update_supplement_image()` lived here: a background task that ran
# `UPDATE supplements SET image_url = %s WHERE id = %s` with no owner
# predicate. It had no callers — written and never wired up — so it was one
# `add_task` away from being a cross-tenant write, and it read as ordinary
# helper code (tenancy audit II, finding 7). Deleted rather than fixed: there
# is nothing to fix if nothing calls it. `fetch_og_image` above is what the
# supplement routes actually use.


# =============================================================================
# MODELS - TRACKING
# =============================================================================

class ActiveIngredient(BaseModel):
    name: str
    amount: Optional[float] = None
    unit: Optional[str] = None


class SupplementCreate(BaseModel):
    name: str
    kind: Optional[str] = None
    brand: Optional[str] = None
    morning_dose: Optional[str] = None
    evening_dose: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    category: Optional[str] = None
    info_url: Optional[str] = None
    notes: Optional[str] = None
    active_ingredients: Optional[List[ActiveIngredient]] = None
    target_biomarkers: Optional[List[str]] = None
    start_date: Optional[str] = None  # ISO format: YYYY-MM-DD
    end_date: Optional[str] = None


class SupplementUpdate(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    brand: Optional[str] = None
    morning_dose: Optional[str] = None
    evening_dose: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    end_reason: Optional[str] = None
    category: Optional[str] = None
    info_url: Optional[str] = None
    notes: Optional[str] = None
    active_ingredients: Optional[List[ActiveIngredient]] = None
    target_biomarkers: Optional[List[str]] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    position: Optional[int] = None


class SupplementResponse(BaseModel):
    id: int                          # supplement_definitions.id
    name: str
    kind: str = "supplement"         # supplement | prescription | otc
    brand: Optional[str]             # from latest period
    morning_dose: Optional[str]      # from latest period
    evening_dose: Optional[str]      # from latest period
    category: Optional[str]
    info_url: Optional[str]
    image_url: Optional[str]
    notes: Optional[str]             # definition-level notes
    active_ingredients: List[ActiveIngredient] = []
    target_biomarkers: List[str] = []
    start_date: Optional[str]        # latest period start
    end_date: Optional[str]          # latest period end (NULL = active)
    end_reason: Optional[str] = None
    position: int
    created_at: str
    archived_at: Optional[str]
    # New fields surfaced from the multi-period model. Optional so older
    # clients keep deserialising fine.
    current_period_id: Optional[int] = None
    period_count: int = 0
    # HUD-142: the latest period's structured dose (m199). Null when the dose
    # was typed by hand. Added, never renamed: older clients ignore them.
    morning_amount: Optional[float] = None
    evening_amount: Optional[float] = None
    dose_unit: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None


class SupplementPeriod(BaseModel):
    id: int
    brand: Optional[str]
    morning_dose: Optional[str]
    evening_dose: Optional[str]
    notes: Optional[str]
    start_date: Optional[str]
    end_date: Optional[str]
    created_at: Optional[str]
    # HUD-142 (m199), added with defaults so older clients keep decoding.
    morning_amount: Optional[float] = None
    evening_amount: Optional[float] = None
    dose_unit: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    end_reason: Optional[str] = None


def _period_model(p: dict, created_at=None) -> "SupplementPeriod":
    """A period as the service returns it (ISO dates already)."""
    return SupplementPeriod(
        id=p["id"], brand=p["brand"], morning_dose=p["morning_dose"], evening_dose=p["evening_dose"],
        notes=p["notes"], start_date=p["start_date"], end_date=p["end_date"],
        created_at=created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        morning_amount=p.get("morning_amount"), evening_amount=p.get("evening_amount"),
        dose_unit=p.get("dose_unit"), form=p.get("form"), frequency=p.get("frequency"),
        end_reason=p.get("end_reason"),
    )


# Single SQL fragment for "definition + its latest period" used in list,
# create, update, and the single-row reads in this file.
DEF_WITH_LATEST_PERIOD_SQL = """
    SELECT
        d.id, d.name, d.kind, d.category, d.info_url, d.image_url, d.notes,
        d.active_ingredients, d.target_biomarkers,
        d.position, d.created_at, d.archived_at,
        p.id           AS period_id,
        p.brand        AS brand,
        p.morning_dose AS morning_dose,
        p.evening_dose AS evening_dose,
        p.start_date   AS start_date,
        p.end_date     AS end_date,
        p.end_reason   AS end_reason,
        p.morning_amount AS morning_amount,
        p.evening_amount AS evening_amount,
        p.dose_unit    AS dose_unit,
        p.form         AS form,
        p.frequency    AS frequency,
        (SELECT COUNT(*) FROM supplement_periods sp WHERE sp.definition_id = d.id) AS period_count,
        (SELECT bool_or(end_date IS NULL) FROM supplement_periods sp WHERE sp.definition_id = d.id) AS has_active
    FROM supplement_definitions d
    LEFT JOIN LATERAL (
        SELECT *
        FROM supplement_periods sp
        WHERE sp.definition_id = d.id
        ORDER BY (CASE WHEN sp.end_date IS NULL THEN 0 ELSE 1 END),
                 COALESCE(sp.start_date, '1900-01-01') DESC,
                 sp.id DESC
        LIMIT 1
    ) p ON TRUE
"""


def _row_to_supplement(row) -> "SupplementResponse":
    raw_ings = SI.parse_json_list(row.get("active_ingredients"))
    ings = [
        ActiveIngredient(name=i["name"], amount=i.get("amount"), unit=i.get("unit"))
        for i in raw_ings
        if isinstance(i, dict) and isinstance(i.get("name"), str)
    ]
    targets = [
        str(t) for t in SI.parse_json_list(row.get("target_biomarkers"))
        if isinstance(t, str) and t.strip()
    ]
    return SupplementResponse(
        id=row["id"],
        name=row["name"],
        kind=row.get("kind") or "supplement",
        brand=row["brand"],
        morning_dose=row["morning_dose"],
        evening_dose=row["evening_dose"],
        category=row["category"],
        info_url=row["info_url"],
        image_url=row["image_url"],
        notes=row["notes"],
        active_ingredients=ings,
        target_biomarkers=targets,
        start_date=row["start_date"].isoformat() if row.get("start_date") else None,
        end_date=row["end_date"].isoformat() if row.get("end_date") else None,
        end_reason=row.get("end_reason"),
        position=row["position"] or 0,
        created_at=row["created_at"].isoformat() if row.get("created_at") else None,
        archived_at=row["archived_at"].isoformat() if row.get("archived_at") else None,
        current_period_id=row.get("period_id"),
        period_count=int(row.get("period_count") or 0),
        morning_amount=row.get("morning_amount"),
        evening_amount=row.get("evening_amount"),
        dose_unit=row.get("dose_unit"),
        form=row.get("form"),
        frequency=row.get("frequency"),
    )


# =============================================================================
# MODELS - RECOMMENDATIONS
# =============================================================================

class BiomarkerTrigger(BaseModel):
    biomarker: str
    value: Optional[float] = None
    unit: Optional[str] = None
    flag: Optional[str] = None
    reference_low: Optional[float] = None
    reference_high: Optional[float] = None
    test_date: Optional[str] = None


class GeneticTrigger(BaseModel):
    rsid: str
    gene: str
    genotype: Optional[str] = None
    risk_allele: Optional[str] = None


class Contraindication(BaseModel):
    type: str
    drug: Optional[str] = None
    severity: str
    message: str


class MatchingProduct(BaseModel):
    id: int
    name: str
    brand: Optional[str] = None
    source: Optional[str] = None
    serving_size: Optional[str] = None
    warnings: Optional[str] = None


class Reference(BaseModel):
    title: str
    url: str
    source: Optional[str] = None
    type: Optional[str] = None


class RecommendationResponse(BaseModel):
    id: int
    ingredient_key: str
    ingredient_name: str
    category: Optional[str] = None
    priority: int
    confidence: float
    reasoning: Optional[str] = None
    biomarker_triggers: list = []
    genetic_triggers: list = []
    suggested_dose: Optional[str] = None
    suggested_form: Optional[str] = None
    contraindications: list = []
    matching_products: list = []
    references: list = []
    side_effects: list = []
    intake_tip: Optional[str] = None
    dismissed_at: Optional[str] = None
    expires_at: Optional[str] = None
    created_at: Optional[str] = None


class RecommendationSummary(BaseModel):
    total_recommendations: int
    high_priority: int
    dismissed: int
    biomarker_driven: int
    genetic_driven: int
    categories: list
    data_sources: list


class ProductResult(BaseModel):
    id: int
    source: str
    source_id: Optional[str] = None
    name: str
    brand: Optional[str] = None
    ingredients: list = []
    serving_size: Optional[str] = None
    claims: Optional[str] = None
    warnings: Optional[str] = None
    label_url: Optional[str] = None


# =============================================================================
# TRACKING ENDPOINTS
# =============================================================================

@router.get("/list")
def list_supplements(
    filter: str = "current",  # current, past, all
    user: User = Depends(require_auth)
) -> List[SupplementResponse]:
    """List one row per supplement *definition*, with the current (or
    most recent) dosing period flattened on top.

    - current: definitions with at least one active period
    - past:    definitions with no active period
    - all:     every active definition
    """
    where_extra = ""
    if filter == "current":
        where_extra = " AND COALESCE((SELECT bool_or(end_date IS NULL) FROM supplement_periods sp WHERE sp.definition_id = d.id), FALSE)"
    elif filter == "past":
        where_extra = " AND NOT COALESCE((SELECT bool_or(end_date IS NULL) FROM supplement_periods sp WHERE sp.definition_id = d.id), FALSE)"

    with get_db_context() as conn:
        cursor = conn.execute(
            DEF_WITH_LATEST_PERIOD_SQL +
            " WHERE d.user_id = %s AND d.archived_at IS NULL" + where_extra +
            " ORDER BY d.position, d.created_at",
            (user.user_id,),
        )
        return [_row_to_supplement(r) for r in cursor.fetchall()]


def _fetch_supplement(conn, def_id: int, user_id: str):
    cursor = conn.execute(
        DEF_WITH_LATEST_PERIOD_SQL + " WHERE d.id = %s AND d.user_id = %s",
        (def_id, user_id),
    )
    return cursor.fetchone()


_SCAN_CAPPED = (
    "You've reached the daily quick-add limit on the shared connection. "
    "Connect your own Claude account in Settings to continue without a daily cap."
)


_SCAN_FORMATS = {"image/jpeg": ["JPEG", "MPO"], "image/png": ["PNG"],
                 "image/webp": ["WEBP"], "image/gif": ["GIF"]}
_SCAN_MAX_EDGE = 1600


def _resize_label_image(data: bytes, media_type: str) -> tuple[bytes, str]:
    """The label photo as it goes to the model: a JPEG of the pixels and
    nothing else. Every photo is re-encoded, whatever its size, because a
    phone photo carries where and when it was taken in its EXIF, and the
    model needs the label, not the kitchen's coordinates (HUD-492). Its
    orientation is applied first, since that lives in EXIF too.

    The declared size is checked from the header before anything is decoded
    (image_guard, HUD-491). Raises ValueError when the photo is refused."""
    from PIL import ImageOps
    from ..services import image_guard
    formats = _SCAN_FORMATS.get(media_type)
    if not formats:
        raise ValueError("unsupported image type")
    img = image_guard.open_bounded(data, formats)
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((_SCAN_MAX_EDGE, _SCAN_MAX_EDGE))
    buf = io.BytesIO()
    # convert, thumbnail and exif_transpose all keep the image's info dict,
    # and the JPEG writer falls back to it: a comment segment survived the
    # re-encode until this was cleared (security review, HUD-492).
    img.info.clear()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue(), "image/jpeg"


@router.get("/context")
def get_supplements_context(user: User = Depends(require_auth)):
    """Batched stack intelligence for the Supplements page:
    - DNA / CPIC badges per supplement
    - Absorption / intake tips per supplement
    - Duplicate / overlapping active nutrients across active items
    - Blood draw dates for timeline markers
    """
    with get_db_context() as conn:
        rows = [
            dict(r) for r in conn.execute(
                DEF_WITH_LATEST_PERIOD_SQL +
                " WHERE d.user_id = %s AND d.archived_at IS NULL "
                " ORDER BY d.position, d.created_at",
                (user.user_id,),
            ).fetchall()
        ]
        dna_matches = SI.match_dna_for_stack(conn, user.user_id, rows)
        blood_draw_dates = SI.load_blood_draw_dates(conn, user.user_id)

    active_rows = [r for r in rows if r.get("has_active")]
    overlaps = SI.detect_stack_overlaps(active_rows)
    intake_tips: dict[int, str] = {}
    for r in rows:
        tip = SI.intake_tip_for(r["name"], SI.parse_json_list(r.get("active_ingredients")))
        if tip:
            intake_tips[int(r["id"])] = tip

    return {
        "dna_matches": {str(k): v for k, v in dna_matches.items()},
        "intake_tips": {str(k): v for k, v in intake_tips.items()},
        "overlaps": overlaps,
        "blood_draw_dates": blood_draw_dates,
    }


class SupplementParseTextBody(BaseModel):
    text: str


@router.post("/parse-text")
async def parse_supplement_text(
    body: SupplementParseTextBody,
    user: User = Depends(require_auth),
):
    """Parse a short plain-text description of a medication or supplement into
    structured form-prefill fields. Tool-less single-turn extraction, fenced as
    data, strictly validated through `services/supplement_label.py`."""
    from ..middleware.rate_limit import hit_user
    from ..services.claude_channel import (
        ClaudeBusy,
        ClaudeChannelError,
        ClaudeChannelUnavailable,
        ClaudeNotConnected,
        cap_buffered_timeout,
    )
    from ..services.claude_extract import MODEL_HAIKU, extract_text

    uid = user.user_id
    text = (body.text or "").strip()
    if not text:
        raise CodedHTTPException(422, "empty", "Describe a medication or supplement first.")
    if len(text) > SL.MAX_TEXT:
        raise CodedHTTPException(422, "too_long", f"Keep it under {SL.MAX_TEXT:,} characters.")

    allowed, retry = hit_user(uid, "POST", "/api/supplements/parse-text")
    if not allowed:
        raise CodedHTTPException(
            429,
            "rate_limited",
            "Too many requests. Try again shortly.",
            headers={"Retry-After": str(retry)},
        )

    def _reserve() -> bool:
        if SL.on_shared_fallback(uid) is False:
            return True
        with get_db_context() as conn:
            return SL.reserve_fallback_call(conn, uid, feature=SL.TEXT_FEATURE)

    if not await asyncio.to_thread(_reserve):
        logger.info("supplement parse-text: fallback cap reached for user %s", uid)
        raise ClaudeBusy(_SCAN_CAPPED)

    try:
        result_text = await extract_text(
            SL.TEXT_PROMPT,
            text,
            user_id=uid,
            timeout_ms=cap_buffered_timeout(None),
            format_hint="one JSON object",
            feature=SL.TEXT_FEATURE,
            model=MODEL_HAIKU,
        )
    except (ClaudeBusy, ClaudeNotConnected):
        raise
    except ClaudeChannelUnavailable:
        logger.warning("supplement parse-text: runner unavailable for user %s", uid)
        raise CodedHTTPException(
            503, "claude_unavailable", "Claude isn't available right now. Try again shortly."
        )
    except ClaudeChannelError:
        logger.warning("supplement parse-text: run failed for user %s (%d chars in)", uid, len(text))
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't read that. Try again.")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("supplement parse-text: %s for user %s", type(e).__name__, uid)
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't read that. Try again.")

    try:
        return SL.parse_reply(result_text)
    except SL.Unreadable as e:
        logger.info(
            "supplement parse-text: unreadable reply for user %s (%d chars in, %d out; %s)",
            uid,
            len(text),
            len(result_text or ""),
            e,
        )
        raise CodedHTTPException(422, "unreadable", SL.TEXT_UNREADABLE)


@router.post("/scan-label")
async def scan_supplement_label(
    file: UploadFile = File(...),
    note: Optional[str] = Form(default=None),
    user: User = Depends(require_auth),
):
    """Extract supplement / medication details from a bottle or Supplement Facts photo.

    Uses the tool-less single-turn `extract_with_images` path (HUD-69) with no
    MCP tools and strict reply validation (`services/supplement_label.py`).
    """
    from ..middleware.rate_limit import hit_user
    from ..services.claude_channel import (
        ClaudeBusy,
        ClaudeChannelError,
        ClaudeChannelUnavailable,
        ClaudeNotConnected,
        cap_buffered_timeout,
    )
    from ..services.claude_extract import MODEL_HAIKU, extract_with_images

    uid = user.user_id
    cleaned_note = (note or "").strip()
    if len(cleaned_note) > SL.MAX_TEXT:
        raise CodedHTTPException(422, "too_long", f"Keep notes under {SL.MAX_TEXT:,} characters.")

    allowed, retry = hit_user(uid, "POST", "/api/supplements/scan-label")
    if not allowed:
        raise CodedHTTPException(
            429,
            "rate_limited",
            "Too many requests. Try again shortly.",
            headers={"Retry-After": str(retry)},
        )

    data = await file.read(supplement_images.MAX_IMAGE_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload")
    if len(data) > supplement_images.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image too large (max 5 MB)")

    sniffed = supplement_images.sniff_image_bytes(data)
    if not sniffed:
        raise HTTPException(status_code=415, detail="Unsupported image format (use JPEG, PNG, WebP, or GIF)")
    _ext, media_type = sniffed
    try:
        image_bytes, media_type = await asyncio.to_thread(_resize_label_image, data, media_type)
    except Exception:
        raise HTTPException(status_code=415, detail="Could not decode image")

    def _reserve() -> bool:
        if SL.on_shared_fallback(uid) is False:
            return True
        with get_db_context() as conn:
            return SL.reserve_fallback_call(conn, uid, feature=SL.FEATURE)

    if not await asyncio.to_thread(_reserve):
        logger.info("supplement scan: fallback cap reached for user %s", uid)
        raise ClaudeBusy(_SCAN_CAPPED)

    try:
        result_text = await extract_with_images(
            SL.photo_prompt(cleaned_note or None),
            [(image_bytes, media_type)],
            user_id=uid,
            timeout_ms=cap_buffered_timeout(None),
            format_hint="one JSON object",
            feature=SL.FEATURE,
            model=MODEL_HAIKU,
        )
    except (ClaudeBusy, ClaudeNotConnected):
        raise
    except ClaudeChannelUnavailable:
        logger.warning("supplement scan: runner unavailable for user %s", uid)
        raise CodedHTTPException(
            503, "claude_unavailable", "Claude isn't available right now. Try again shortly."
        )
    except ClaudeChannelError:
        logger.warning("supplement scan: run failed for user %s", uid)
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't read the label. Try again.")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("supplement scan: %s for user %s", type(e).__name__, uid)
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't read the label. Try again.")

    try:
        return SL.parse_reply(result_text)
    except SL.Unreadable as e:
        logger.info("supplement scan: unreadable reply for user %s (%d chars out; %s)",
                    uid, len(result_text or ""), e)
        raise CodedHTTPException(422, "unreadable", SL.UNREADABLE)


@router.get("/{supplement_id:int}/impact")
def get_supplement_impact(
    supplement_id: int,
    user: User = Depends(require_auth),
):
    """Before vs. on-supplement lab impact, DNA/CPIC context, and intake guidance."""
    from .blood_tests import load_trends
    from ..services import disclosure as DISC
    from ..services import lab_units
    from ..services.units import units_for

    with get_db_context() as conn:
        row = _fetch_supplement(conn, supplement_id, user.user_id)
        if not row:
            raise HTTPException(status_code=404, detail="Supplement not found")
        supp_dict = dict(row)
        periods = [
            dict(r) for r in conn.execute(
                """
                SELECT sp.id, sp.brand, sp.morning_dose, sp.evening_dose, sp.notes,
                       sp.start_date, sp.end_date, sp.morning_amount, sp.evening_amount,
                       sp.dose_unit, sp.form, sp.frequency, sp.end_reason
                FROM supplement_periods sp
                JOIN supplement_definitions d ON d.id = sp.definition_id
                WHERE sp.definition_id = %s AND d.user_id = %s
                ORDER BY COALESCE(sp.start_date, '1900-01-01') ASC, sp.id ASC
                """,
                (supplement_id, user.user_id),
            ).fetchall()
        ]
        trends = load_trends(conn, user.user_id)
        trends = lab_units.apply_to_trends(trends, units_for(conn, user.user_id)["units.labs"])
        apoe_hidden = DISC.apoe_hidden(conn, user.user_id)
        dna_map = SI.match_dna_for_stack(conn, user.user_id, [supp_dict])

    ings = SI.parse_json_list(supp_dict.get("active_ingredients"))
    targets = SI.parse_json_list(supp_dict.get("target_biomarkers"))
    biomarkers = SI.compute_lab_impact(
        supp_dict["name"],
        periods,
        trends,
        active_ingredients=ings,
        target_biomarkers=targets,
        apoe_hidden=apoe_hidden,
    )
    available_biomarkers = sorted(
        {
            t["biomarker_name"]
            for t in trends
            if t.get("biomarker_name") and not (apoe_hidden and DISC.mentions_apoe(t["biomarker_name"]))
        },
        key=str.lower,
    )
    keys = SI.infer_ingredient_keys(supp_dict["name"], ings)
    side_effects: list[str] = []
    for k in keys:
        for se in SUPPLEMENT_SIDE_EFFECTS.get(k, []):
            if se not in side_effects:
                side_effects.append(se)

    return {
        "biomarkers": biomarkers,
        "available_biomarkers": available_biomarkers,
        "dna_matches": dna_map.get(supplement_id, []),
        "intake_tip": SI.intake_tip_for(supp_dict["name"], ings),
        "side_effects": side_effects[:5],
    }


@router.get("/{supplement_id:int}", response_model=SupplementResponse)
def get_supplement(
    supplement_id: int,
    user: User = Depends(require_auth),
):
    """Single supplement (definition + latest period). Powers the permalink
    detail page at /supplements/<id>."""
    with get_db_context() as conn:
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    if not row:
        raise HTTPException(status_code=404, detail="Supplement not found")
    return _row_to_supplement(row)


# ─── Wiki-backed notes ────────────────────────────────────────────


def _notes_page_title(supplement_id: int) -> str:
    """Stable wiki page title for a supplement's notes. Prefixed so the
    wiki sidebar/search can filter these out — they're internal-only and
    accessed through the supplement detail page."""
    return f"__supp_notes__:{supplement_id}"


@router.get("/{supplement_id:int}/notes")
def get_supplement_notes_title(
    supplement_id: int,
    user: User = Depends(require_auth),
):
    """Return the wiki-page title backing this supplement's notes. Lazily
    creates the underlying wiki_pages row (in outline mode) if it doesn't
    exist yet, so the frontend can fetch it with the regular
    GET /api/wiki/page/{title} endpoint and share the same query cache."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT 1 FROM supplement_definitions WHERE id = %s AND user_id = %s",
            (supplement_id, user.user_id),
        )
        if not cursor.fetchone():
            raise HTTPException(404, "Supplement not found")

        title = _notes_page_title(supplement_id)
        cursor = conn.execute(
            "SELECT id, mode FROM wiki_pages WHERE user_id = %s AND title = %s",
            (user.user_id, title),
        )
        existing = cursor.fetchone()
        if not existing:
            conn.execute(
                """
                INSERT INTO wiki_pages (user_id, title, content, mode, is_daily)
                VALUES (%s, %s, '', 'outline', FALSE)
                """,
                (user.user_id, title),
            )
            conn.commit()
            from ..services import wiki_cache
            wiki_cache.invalidate_user_wiki_cache(user.user_id)
        # Existing pages keep whatever mode they're on — the user might have
        # converted to markdown via the regular wiki UI and we shouldn't
        # surprise them by switching it back.
    return {"title": title}


# ─── Wiki references (back-references via [[supp:<name>]]) ────────


def _escape_pg_regex(s: str) -> str:
    """Escape POSIX-regex metachars so a free-form name can be embedded
    safely in a `~*` pattern."""
    return re.sub(r"([\\.+*?()\[\]{}|^$])", r"\\\1", s)


def _snippet_around_token(content: str, token_re: str, span: int = 80) -> str:
    """Pick a chunk of content centred on the first regex match. Used to
    surface a readable preview of a markdown-mode wiki page that links to
    this supplement."""
    if not content:
        return ""
    m = re.search(token_re, content, re.IGNORECASE)
    if not m:
        return content[:200]
    start = max(0, m.start() - span)
    end = min(len(content), m.end() + span)
    snippet = content[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(content):
        snippet = snippet + "…"
    return snippet


@router.get("/{supplement_id:int}/wiki-references")
def get_wiki_references(
    supplement_id: int,
    user: User = Depends(require_auth),
):
    """Wiki blocks and markdown-mode pages that mention this supplement via
    `[[supp:<name>]]`. Grouped by source page, most-recently-updated first.
    Mirrors the shape of /api/wiki/backlinks so the frontend can reuse the
    same renderer."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT name FROM supplement_definitions "
            "WHERE id = %s AND user_id = %s",
            (supplement_id, user.user_id),
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(404, "Supplement not found")
        name = row["name"]

        # `[[supp:<name>]]` with optional whitespace, case-insensitive.
        token_re = r"\[\[\s*supp:\s*" + _escape_pg_regex(name) + r"\s*\]\]"
        # Bracket-pattern is a cheap pre-filter that lets the index help even
        # though the regex below is the real filter.
        bracket_pattern = f"%[[%{name}%]]%"

        block_rows = conn.execute(
            """
            SELECT b.id, b.page_id, b.parent_block_id, b.position, b.content,
                   p.title AS page_title, p.is_daily, p.updated_at
            FROM wiki_blocks b
            JOIN wiki_pages p ON p.id = b.page_id
            WHERE b.user_id = %s
              AND b.content ILIKE %s
              AND b.content ~* %s
            ORDER BY p.updated_at DESC, b.position
            """,
            (user.user_id, bracket_pattern, token_re),
        ).fetchall()

        # Pull each matched block's child blocks so a "tag chip + description"
        # pair renders together.
        block_ids = [r["id"] for r in block_rows]
        children_by_parent: dict[int, list[dict]] = {}
        if block_ids:
            crows = conn.execute(
                """
                SELECT id, parent_block_id, position, content
                FROM wiki_blocks
                WHERE parent_block_id = ANY(%s) AND user_id = %s
                ORDER BY parent_block_id, position
                """,
                (block_ids, user.user_id),
            ).fetchall()
            for c in crows:
                children_by_parent.setdefault(c["parent_block_id"], []).append({
                    "id": c["id"],
                    "content": c["content"] or "",
                    "position": c["position"],
                })

        markdown_rows = conn.execute(
            """
            SELECT p.id, p.title AS page_title, p.is_daily, p.updated_at, p.content
            FROM wiki_pages p
            WHERE p.user_id = %s AND p.mode = 'markdown' AND p.content ~* %s
            ORDER BY p.updated_at DESC
            """,
            (user.user_id, token_re),
        ).fetchall()

        by_page: dict[int, dict] = {}
        for r in block_rows:
            entry = by_page.setdefault(r["page_id"], {
                "page": {
                    "id": r["page_id"],
                    "title": r["page_title"],
                    "is_daily": bool(r["is_daily"]),
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                },
                "matches": [],
            })
            entry["matches"].append({
                "kind": "block",
                "id": r["id"],
                "content": r["content"] or "",
                "children": children_by_parent.get(r["id"], []),
            })
        for r in markdown_rows:
            entry = by_page.setdefault(r["id"], {
                "page": {
                    "id": r["id"],
                    "title": r["page_title"],
                    "is_daily": bool(r["is_daily"]),
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                },
                "matches": [],
            })
            entry["matches"].append({
                "kind": "markdown",
                "snippet": _snippet_around_token(r["content"] or "", token_re),
            })

        return sorted(by_page.values(), key=lambda e: e["page"]["updated_at"] or "", reverse=True)


def _stack_errors(fn, *args, **kwargs):
    """Run a supplement_stack write, turning its errors into HTTP ones. The
    messages are the service's own and never quote what was sent."""
    from ..errors import CodedHTTPException
    from ..services import supplement_stack as S
    try:
        return fn(*args, **kwargs)
    except S.SupplementInvalid as e:
        if e.field == "period" and e.message == "no fields to update":
            # What PUT .../periods/{id} has always answered for an empty body.
            raise HTTPException(400, "no fields to update")
        raise CodedHTTPException(422, "invalid", f"{e.field} {e.message}")
    except S.SupplementNotFound as e:
        raise HTTPException(status_code=404, detail="Period not found" if "period" in str(e) else "Supplement not found")
    except S.SupplementConflict as e:
        raise CodedHTTPException(409, "conflict", str(e))


def _invalidate_correlations(user_id) -> None:
    from ..services.correlations import invalidate_cache
    invalidate_cache(user_id)


@router.post("/")
def create_supplement(
    supplement: SupplementCreate,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_auth)
) -> SupplementResponse:
    """Create a definition + its first period in one shot.

    If a definition with the same name already exists for this user we
    add a new period to it instead of erroring — that matches the
    "started taking it again" workflow. The write is
    services/supplement_stack.add, shared with MCP add_supplement; a repeat
    of the same period returns the one stored."""
    from ..services import supplement_stack as S
    from ..utils.day import today_for

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)

        def write():
            raw = supplement.model_dump()
            period = S.text_dose(raw)
            if supplement.form is not None:
                period["form"] = S.normalize_form(supplement.form)
            if supplement.frequency is not None:
                period["frequency"] = S.normalize_frequency(supplement.frequency)
            period["start_date"] = S.parse_date(supplement.start_date, "start_date", today)
            period["end_date"] = S.parse_date(supplement.end_date, "end_date", today)
            ings = [i.model_dump() for i in supplement.active_ingredients] if supplement.active_ingredients is not None else None
            return S.add(conn, user.user_id, name=supplement.name, period=period, today=today,
                         kind=supplement.kind, category=supplement.category, info_url=supplement.info_url,
                         image_url=None, notes=supplement.notes, active_ingredients=ings,
                         target_biomarkers=supplement.target_biomarkers, allow_overlap=True)

        out = _stack_errors(write)
        def_id = out["id"]
        row = _fetch_supplement(conn, def_id, user.user_id)
    _invalidate_correlations(user.user_id)

    # Fetch and cache product image outside the DB transaction so slow vendor
    # responses never pin a pooled database connection.
    if supplement.info_url:
        cached = _fetch_and_cache_for_supplement(user.email, def_id, supplement.info_url)
        if cached:
            with get_db_context() as conn:
                S.update_details(conn, user.user_id, def_id, {"image_url": cached})
                row = _fetch_supplement(conn, def_id, user.user_id)

    return _row_to_supplement(row)


@router.put("/{supplement_id:int}")
def update_supplement(
    supplement_id: int,
    supplement: SupplementUpdate,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_auth)
) -> SupplementResponse:
    """Update fields on either the definition or its current period.

    Period fields apply to the current/most-recent period — the row in
    `supplement_periods` that the latest-period query would return.
    Definition fields apply to the definition itself. The write is
    services/supplement_stack.update_latest."""
    from ..services import supplement_stack as S
    from ..utils.day import today_for

    with get_db_context() as conn:
        existing = _fetch_supplement(conn, supplement_id, user.user_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Supplement not found")

    update_data = supplement.model_dump(exclude_unset=True)

    # Refresh product image when info_url changed, or when an uncached/missing
    # image can be fetched from a new info_url. Never overwrite or wipe a
    # locally cached/uploaded photo on an ordinary edit; users can explicitly
    # replace one via POST /{id}/refresh-image or POST /{id}/image.
    new_info_url = update_data.get("info_url")
    effective_url = new_info_url if new_info_url is not None else existing["info_url"]
    url_changed = new_info_url is not None and new_info_url != existing["info_url"]
    existing_img = existing["image_url"] or ""
    is_local_cached = existing_img.startswith(f"/api/supplements/{supplement_id}/image/")
    if url_changed and effective_url and not is_local_cached:
        fetched = _fetch_and_cache_for_supplement(user.email, supplement_id, effective_url)
        if fetched:
            update_data["image_url"] = fetched
    elif url_changed and not effective_url and not is_local_cached:
        update_data["image_url"] = None

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        _stack_errors(S.update_latest, conn, user.user_id, supplement_id, update_data, today=today)
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    _invalidate_correlations(user.user_id)

    return _row_to_supplement(row)


class RefreshImageRequest(BaseModel):
    url: Optional[str] = None


@router.get("/{supplement_id:int}/image/{filename}")
def get_supplement_image(
    supplement_id: int,
    filename: str,
    user: User = Depends(require_auth),
):
    """Serve a cached supplement product image (R2 or local), scoped to its owner."""
    if not supplement_images.FILENAME_RE.match(filename or ""):
        raise HTTPException(status_code=404, detail="Image not found")
    expected_url = f"/api/supplements/{supplement_id}/image/{filename}"
    with get_db_context() as conn:
        owns = conn.execute(
            "SELECT 1 FROM supplement_definitions WHERE id = %s AND user_id = %s AND image_url = %s",
            (supplement_id, user.user_id, expected_url),
        ).fetchone()
    if not owns:
        raise HTTPException(status_code=404, detail="Image not found")
    resp = supplement_images.http_response_for_cached_file(
        user.email,
        filename,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )
    if resp is None:
        raise HTTPException(status_code=404, detail="Image not found")
    return resp


@router.post("/{supplement_id:int}/image", response_model=SupplementResponse)
async def upload_supplement_image(
    supplement_id: int,
    file: UploadFile = File(...),
    user: User = Depends(require_auth),
):
    """Upload a custom product photo for a supplement."""
    from ..services import supplement_stack as S

    with get_db_context() as conn:
        existing = _fetch_supplement(conn, supplement_id, user.user_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Supplement not found")

    data = await file.read(supplement_images.MAX_IMAGE_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload")
    if len(data) > supplement_images.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image too large (max 5 MB)")

    try:
        api_url, _filename = supplement_images.save_image_bytes(user.email, supplement_id, data)
    except ValueError as e:
        raise HTTPException(status_code=415, detail=str(e))

    with get_db_context() as conn:
        _stack_errors(S.update_details, conn, user.user_id, supplement_id, {"image_url": api_url})
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    return _row_to_supplement(row)


@router.post("/{supplement_id:int}/refresh-image", response_model=SupplementResponse)
def refresh_supplement_image(
    supplement_id: int,
    body: Optional[RefreshImageRequest] = None,
    user: User = Depends(require_auth),
):
    """Re-fetch and locally cache the product image from the supplement's info_url (or provided URL)."""
    from ..services import supplement_stack as S

    with get_db_context() as conn:
        existing = _fetch_supplement(conn, supplement_id, user.user_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Supplement not found")

    source_url = (body.url.strip() if body and body.url else None) or existing["info_url"]
    if not source_url:
        raise HTTPException(status_code=422, detail="Add a product URL first or upload a photo")

    cached = _fetch_and_cache_for_supplement(user.email, supplement_id, source_url)
    if not cached:
        raise HTTPException(status_code=422, detail="Could not fetch a product image from that URL")

    with get_db_context() as conn:
        _stack_errors(S.update_details, conn, user.user_id, supplement_id, {"image_url": cached})
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    return _row_to_supplement(row)


@router.delete("/{supplement_id:int}")
def delete_supplement(
    supplement_id: int,
    user: User = Depends(require_auth)
):
    """Soft-delete a supplement definition: archived_at is set and its
    periods are kept as history (services/supplement_stack.archive, shared
    with MCP delete_supplement)."""
    from ..services import supplement_stack as S
    with get_db_context() as conn:
        _stack_errors(S.archive, conn, user.user_id, supplement_id)
    _invalidate_correlations(user.user_id)
    return {"status": "archived"}


@router.post("/reorder")
def reorder_supplements(
    supplement_ids: List[int],
    user: User = Depends(require_auth)
):
    """Reorder supplements (by definition id) in the user's list."""
    from ..services import supplement_stack as S
    with get_db_context() as conn:
        _stack_errors(S.reorder, conn, user.user_id, list(supplement_ids))
        return {"status": "ok"}


# ─── Period management ────────────────────────────────────────────


class TimelinePeriod(BaseModel):
    """One stint on one supplement, for the timeline."""
    definition_id: int
    name: str
    kind: str = "supplement"
    morning_dose: Optional[str] = None
    evening_dose: Optional[str] = None
    end_reason: Optional[str] = None
    start_date: Optional[str]
    end_date: Optional[str]


@router.get("/periods", response_model=List[TimelinePeriod])
def list_all_periods(user: User = Depends(require_auth)):
    """Every period across every supplement, in one request.

    The timeline needs all of them at once; per-definition fetches would be
    twenty round trips to draw one chart.
    """
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT p.definition_id, d.name, d.kind, p.morning_dose, p.evening_dose,
                   p.end_reason, p.start_date, p.end_date
            FROM supplement_periods p
            JOIN supplement_definitions d ON d.id = p.definition_id
            WHERE d.user_id = %s AND d.archived_at IS NULL
            ORDER BY d.name, COALESCE(p.start_date, '1900-01-01'), p.id
            """,
            (user.user_id,),
        )
        return [
            TimelinePeriod(
                definition_id=r["definition_id"],
                name=r["name"],
                kind=r.get("kind") or "supplement",
                morning_dose=r.get("morning_dose"),
                evening_dose=r.get("evening_dose"),
                end_reason=r.get("end_reason"),
                start_date=r["start_date"].isoformat() if r["start_date"] else None,
                end_date=r["end_date"].isoformat() if r["end_date"] else None,
            )
            for r in cursor.fetchall()
        ]


@router.get("/{supplement_id:int}/periods", response_model=List[SupplementPeriod])
def list_periods(
    supplement_id: int,
    user: User = Depends(require_auth),
):
    with get_db_context() as conn:
        # Ownership check.
        owner = conn.execute(
            "SELECT 1 FROM supplement_definitions WHERE id = %s AND user_id = %s",
            (supplement_id, user.user_id),
        ).fetchone()
        if not owner:
            raise HTTPException(404, "Supplement not found")
        cursor = conn.execute(
            """
            SELECT id, brand, morning_dose, evening_dose, notes, start_date, end_date, created_at,
                   morning_amount, evening_amount, dose_unit, form, frequency, end_reason
            FROM supplement_periods
            WHERE definition_id = %s
            ORDER BY (CASE WHEN end_date IS NULL THEN 0 ELSE 1 END),
                     COALESCE(start_date, '1900-01-01') DESC,
                     id DESC
            """,
            (supplement_id,),
        )
        return [
            SupplementPeriod(
                id=r["id"],
                brand=r["brand"],
                morning_dose=r["morning_dose"],
                evening_dose=r["evening_dose"],
                notes=r["notes"],
                start_date=r["start_date"].isoformat() if r["start_date"] else None,
                end_date=r["end_date"].isoformat() if r["end_date"] else None,
                created_at=r["created_at"].isoformat() if r["created_at"] else None,
                morning_amount=r["morning_amount"],
                evening_amount=r["evening_amount"],
                dose_unit=r["dose_unit"],
                form=r["form"],
                frequency=r["frequency"],
                end_reason=r["end_reason"],
            )
            for r in cursor.fetchall()
        ]


class PeriodCreate(BaseModel):
    brand: Optional[str] = None
    morning_dose: Optional[str] = None
    evening_dose: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    end_reason: Optional[str] = None
    notes: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class StopSupplementRequest(BaseModel):
    end_date: Optional[str] = None
    reason: str = "stopped"  # stopped | paused
    notes: Optional[str] = None


class ResumeSupplementRequest(BaseModel):
    start_date: Optional[str] = None
    brand: Optional[str] = None
    morning_dose: Optional[str] = None
    evening_dose: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    notes: Optional[str] = None


class MergeSupplementRequest(BaseModel):
    source_id: int


@router.post("/{supplement_id:int}/stop", response_model=SupplementResponse)
def stop_supplement_route(
    supplement_id: int,
    body: StopSupplementRequest,
    user: User = Depends(require_auth),
):
    """Stop or pause an active supplement, recording end_date and end_reason."""
    from ..services import supplement_stack as S
    from ..utils.day import today_for

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        _stack_errors(
            S.end_current, conn, user.user_id, supplement_id,
            reason=body.reason, today=today, end_date=body.end_date, notes=body.notes,
        )
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    _invalidate_correlations(user.user_id)
    return _row_to_supplement(row)


class ChangeDoseRequest(BaseModel):
    end_current: Optional[str] = None
    start_next: Optional[str] = None
    brand: Optional[str] = None
    morning_dose: Optional[str] = None
    evening_dose: Optional[str] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    notes: Optional[str] = None


@router.post("/{supplement_id:int}/change-dose", response_model=SupplementResponse)
def change_dose_route(
    supplement_id: int,
    body: ChangeDoseRequest,
    user: User = Depends(require_auth),
):
    """Atomically end the current dosing period and start a new one."""
    from ..services import supplement_stack as S
    from ..utils.day import today_for

    payload = body.model_dump(exclude_unset=True)
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        _stack_errors(
            S.change_dose_period,
            conn,
            user.user_id,
            supplement_id,
            payload,
            today=today,
            end_current=body.end_current,
            start_next=body.start_next,
        )
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    _invalidate_correlations(user.user_id)
    return _row_to_supplement(row)


@router.post("/{supplement_id:int}/resume", response_model=SupplementResponse)
def resume_supplement_route(
    supplement_id: int,
    body: Optional[ResumeSupplementRequest] = None,
    user: User = Depends(require_auth),
):
    """Resume a stopped/paused supplement with a new open period."""
    from ..services import supplement_stack as S
    from ..utils.day import today_for

    payload = body.model_dump(exclude_unset=True) if body else {}
    raw_fields = {
        k: v
        for k, v in payload.items()
        if k in ("brand", "morning_dose", "evening_dose", "form", "frequency")
    }
    notes_arg = payload["notes"] if "notes" in payload else S._MISSING
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        _stack_errors(
            S.resume, conn, user.user_id, supplement_id, raw_fields,
            today=today, start_date=payload.get("start_date"), notes=notes_arg,
        )
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    _invalidate_correlations(user.user_id)
    return _row_to_supplement(row)


@router.post("/{supplement_id:int}/merge", response_model=SupplementResponse)
def merge_supplement_route(
    supplement_id: int,
    body: MergeSupplementRequest,
    user: User = Depends(require_auth),
):
    """Merge duplicate `source_id` into `supplement_id` (moves all periods and archives source)."""
    from ..services import supplement_stack as S

    with get_db_context() as conn:
        _stack_errors(S.merge_definitions, conn, user.user_id, body.source_id, supplement_id)
        row = _fetch_supplement(conn, supplement_id, user.user_id)
    _invalidate_correlations(user.user_id)
    return _row_to_supplement(row)


@router.post("/{supplement_id:int}/periods", response_model=SupplementPeriod)
def add_period(
    supplement_id: int,
    body: PeriodCreate,
    user: User = Depends(require_auth),
):
    """Start a new dosing period — for the "I'm taking it again" flow."""
    from ..services import supplement_stack as S
    from ..utils.day import today_for
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        p = _stack_errors(S.add_period, conn, user.user_id, supplement_id,
                          body.model_dump(), today=today)
        created = _period_created_at(conn, user.user_id, supplement_id, p["id"])
    _invalidate_correlations(user.user_id)
    return _period_model(p, created)


@router.put("/{supplement_id:int}/periods/{period_id:int}", response_model=SupplementPeriod)
def update_period(
    supplement_id: int,
    period_id: int,
    body: PeriodCreate,
    user: User = Depends(require_auth),
):
    from ..services import supplement_stack as S
    from ..utils.day import today_for
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        p = _stack_errors(S.edit_period, conn, user.user_id, supplement_id, period_id,
                          body.model_dump(exclude_unset=True), today=today)
        created = _period_created_at(conn, user.user_id, supplement_id, p["id"])
    _invalidate_correlations(user.user_id)
    return _period_model(p, created)


@router.delete("/{supplement_id:int}/periods/{period_id:int}")
def delete_period(
    supplement_id: int,
    period_id: int,
    user: User = Depends(require_auth),
):
    from ..services import supplement_stack as S
    with get_db_context() as conn:
        _stack_errors(S.delete_period, conn, user.user_id, supplement_id, period_id)
    _invalidate_correlations(user.user_id)
    return {"status": "deleted"}


def _period_created_at(conn, user_id, supplement_id: int, period_id: int):
    row = conn.execute(
        "SELECT p.created_at FROM supplement_periods p "
        "JOIN supplement_definitions d ON d.id = p.definition_id "
        "WHERE p.id = %s AND p.definition_id = %s AND d.user_id = %s",
        (period_id, supplement_id, user_id),
    ).fetchone()
    return row["created_at"] if row else None


# =============================================================================
# RECOMMENDATION ENDPOINTS
# =============================================================================

def _serialize_recommendation(rec: dict) -> dict:
    """Serialize a recommendation record with enriched data."""
    import json

    result = {
        "id": rec["id"],
        "ingredient_key": rec["ingredient_key"],
        "ingredient_name": rec["ingredient_name"],
        "category": rec.get("category"),
        "priority": rec.get("priority", 50),
        "confidence": rec.get("confidence", 0.5),
        "reasoning": rec.get("reasoning"),
        "suggested_dose": rec.get("suggested_dose"),
        "suggested_form": rec.get("suggested_form"),
        "dismissed_at": rec.get("dismissed_at").isoformat() if rec.get("dismissed_at") else None,
        "expires_at": rec.get("expires_at").isoformat() if rec.get("expires_at") else None,
        "created_at": rec.get("created_at").isoformat() if rec.get("created_at") else None,
    }

    # Parse JSON fields
    for field in ["biomarker_triggers", "genetic_triggers", "contraindications", "matching_products", "references"]:
        raw = rec.get(field)
        if isinstance(raw, str):
            try:
                result[field] = json.loads(raw)
            except:
                result[field] = []
        else:
            result[field] = raw or []

    # Add side effects and intake tips
    key = rec["ingredient_key"]
    result["side_effects"] = SUPPLEMENT_SIDE_EFFECTS.get(key, [])
    result["intake_tip"] = SUPPLEMENT_INTAKE_TIPS.get(key)

    return result


@router.get("/recommendations")
def get_supplement_recommendations(
    category: Optional[str] = Query(None, description="Filter by category"),
    min_priority: Optional[int] = Query(None, description="Minimum priority threshold"),
    include_dismissed: bool = Query(False, description="Include dismissed recommendations"),
    user: User = Depends(require_auth),
):
    """Get personalized supplement recommendations based on genetic profile and blood work."""
    recs = get_recommendations(
        user_id=user.user_id,
        category=category,
        min_priority=min_priority,
        include_dismissed=include_dismissed,
    )

    return {
        "recommendations": [_serialize_recommendation(r) for r in recs],
        "total": len(recs),
        "disclaimer": MEDICAL_DISCLAIMER,
    }


@router.get("/recommendations/summary")
def get_recommendation_summary(user: User = Depends(require_auth)):
    """Get summary statistics for the supplement recommendations dashboard card."""
    summary = get_summary(user.user_id)

    return {
        **summary,
        "disclaimer": MEDICAL_DISCLAIMER,
    }


@router.get("/recommendations/{rec_id:int}")
def get_supplement_recommendation_detail(
    rec_id: int,
    user: User = Depends(require_auth),
):
    """Get a single recommendation with full detail and matching products."""
    rec = get_recommendation_by_id(user.user_id, rec_id)

    if not rec:
        raise HTTPException(status_code=404, detail="Recommendation not found")

    return {
        "recommendation": _serialize_recommendation(rec),
        "disclaimer": MEDICAL_DISCLAIMER,
    }


@router.post("/recommendations/{rec_id:int}/dismiss")
def dismiss_supplement_recommendation(
    rec_id: int,
    user: User = Depends(require_auth),
):
    """Dismiss a supplement recommendation."""
    rec = get_recommendation_by_id(user.user_id, rec_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recommendation not found")

    dismiss_recommendation(user.user_id, rec_id)

    return {"success": True, "message": f"Recommendation {rec_id} dismissed"}


@router.post("/recommendations/{rec_id:int}/undismiss")
def undismiss_supplement_recommendation(
    rec_id: int,
    user: User = Depends(require_auth),
):
    """Restore a dismissed supplement recommendation."""
    rec = get_recommendation_by_id(user.user_id, rec_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recommendation not found")

    undismiss_recommendation(user.user_id, rec_id)

    return {"success": True, "message": f"Recommendation {rec_id} restored"}


@router.post("/recommendations/regenerate")
def regenerate_recommendations(user: User = Depends(require_auth)):
    """Force regenerate recommendations based on current data."""
    count = generate_recommendations(user.user_id)

    return {
        "success": True,
        "message": f"Generated {count} recommendations",
        "count": count,
    }


@router.get("/products/search")
def search_supplement_products(
    ingredient: str = Query(..., description="Ingredient key to search"),
    limit: int = Query(10, ge=1, le=50),
    user: User = Depends(require_auth),
):
    """Search for supplement products containing a specific ingredient."""
    products = search_products(ingredient, limit)

    return {
        "products": products,
        "total": len(products),
    }
