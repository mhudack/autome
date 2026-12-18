"""Food tracking API router. Vision estimation runs through the webui
channel into Claude Code rather than calling an LLM API directly."""

import io
import os
import json
import logging
import re
import uuid
from datetime import date, datetime, time, timedelta
from typing import Optional, Literal
from pathlib import Path
from fastapi import APIRouter, HTTPException, Depends, Query, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel
from PIL import Image
import httpx

from ..database import get_db_context
from ..auth.dependencies import require_auth, User
from ..utils.day import today_for, today_iso, wall_time_to_utc, zone_now
from ..services import nutrition_imported as NI
from ..services import planned_burn
from ..services.claude_channel import (
    ClaudeBusy,
    ClaudeChannelError,
    ClaudeChannelUnavailable,
    ClaudeNotConnected,
    cap_buffered_timeout,
)
from ..services.claude_extract import MODEL_HAIKU, extract_text, extract_with_images
from ..services import food_estimate as FE
from ..services import image_guard
from ..services.protein_goal import (
    MAX_PROTEIN_G_PER_KG,
    cap_protein_goal,
    latest_weight_sql,
    protein_cap_g,
    weight_from_row,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/food", tags=["food"])

UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "/data/uploads"))


def _food_photo_dir(user_email: str) -> Path:
    """Permanent home for estimation photos — same layout as progress
    photos and medical documents: /data/uploads/<user-hash>/food_photos."""
    user_hash = str(uuid.uuid5(uuid.NAMESPACE_DNS, user_email))[:8]
    d = UPLOAD_DIR / user_hash / "food_photos"
    from ..services import r2_storage
    if not r2_storage.is_uploads_configured():
        d.mkdir(parents=True, exist_ok=True)
    return d

# =============================================================================
# BARCODE LOOKUP (Open Food Facts)
# =============================================================================

OPENFOODFACTS_API = "https://world.openfoodfacts.org/api/v2/product"


@router.get("/barcode/{barcode}")
async def lookup_barcode(barcode: str, user: User = Depends(require_auth)):
    """Look up food nutrition by barcode using Open Food Facts."""
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{OPENFOODFACTS_API}/{barcode}.json",
                params={"fields": "product_name,brands,nutriments,serving_size,caffeine"},
                headers={"User-Agent": "FullDNA/1.0"},
            )
            resp.raise_for_status()
            data = resp.json()

            if data.get("status") != 1 or not data.get("product"):
                raise HTTPException(status_code=404, detail="Barcode not found in database")

            product = data["product"]
            n = product.get("nutriments", {})

            # Prefer per-serving values, fall back to per-100g
            def _val(key: str):
                val = n.get(f"{key}_serving") or n.get(f"{key}_100g")
                return round(float(val), 1) if val else None

            return {
                "food_name": product.get("product_name", "Unknown"),
                "brand": product.get("brands", None),
                "serving_description": product.get("serving_size", "1 serving"),
                "calories": _val("energy-kcal"),
                "protein": _val("proteins"),
                "carbs": _val("carbohydrates"),
                "fat": _val("fat"),
                "fiber": _val("fiber"),
                "sugar": _val("sugars"),
                "sodium": round(float(n.get("sodium_serving") or n.get("sodium_100g") or 0) * 1000, 0) if (n.get("sodium_serving") or n.get("sodium_100g")) else None,
                # Open Food Facts stores caffeine in grams; convert to mg.
                # Fall back to a name-based estimate for coffee/tea.
                "caffeine": (
                    round(float(n.get("caffeine_serving") or n.get("caffeine_100g")) * 1000, 0)
                    if (n.get("caffeine_serving") or n.get("caffeine_100g"))
                    else estimate_caffeine_mg(product.get("product_name"))
                ),
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Barcode lookup error: {e}")
        raise HTTPException(status_code=502, detail=f"Barcode lookup failed: {str(e)}")


# =============================================================================
# MODELS
# =============================================================================

from .food_models import (
    MealType,
    FoodLogCreate,
    FoodLogUpdate,
    FoodLogResponse,
    DailyNutrition,
    CaffeineEntry,
    CaffeineReport,
    DEFAULT_WEEKLY_ALCOHOL_GOAL,
    AlcoholEntry,
    AlcoholDay,
    AlcoholReport,
    _logged_at,
    _DRINKS_PER_ML_PERCENT,
    estimate_caffeine_mg,
    estimate_alcohol_drinks,
)

# =============================================================================
# FOOD ESTIMATION (via the webui channel into Claude Code)
# =============================================================================
#
# Hands the image + text to the running Claude Code session through the
# webui channel plugin (backend/services/claude_channel.py). That way
# every AI feature in the app runs on the user's Claude Code subscription
# instead of metered Anthropic API tokens, and benefits from the
# session's MCP tool context.

MAX_API_IMAGE_BYTES = 3_750_000  # ~5MB — keeps the on-disk handoff snappy


def _resize_for_api(image_bytes: bytes) -> tuple[bytes, str]:
    """Resize image to fit within API size limit. Returns (jpeg_bytes, media_type).
    Raises image_guard.ImageRefused for a photo that declares too many pixels
    or can't be read; nothing is decoded before that check (HUD-492)."""
    img = image_guard.open_bounded(image_bytes)
    img = img.convert("RGB")

    quality = 85
    for max_dim in [2048, 1536, 1024, 768]:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        if buf.tell() <= MAX_API_IMAGE_BYTES:
            return buf.getvalue(), "image/jpeg"
        quality = max(60, quality - 10)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=50)
    return buf.getvalue(), "image/jpeg"


# The prompts live with the parser (services/food_estimate.py, HUD-136).
# Kept under these names for the tests and anything that imported them.
ESTIMATE_PROMPT_EXTRACT = FE.PHOTO_PROMPT
ESTIMATE_PROMPT_TEXT = FE.TEXT_PROMPT

_ESTIMATE_CAPPED = ("Food estimates on the shared Claude are limited to 20 a day. "
                    "Connect your own Claude in Settings for more.")


def _store_meal_photos(user: User, photos: list[tuple[bytes, str]]) -> list[int]:
    """Store only successful estimates. Save the IDs in one transaction
    and remove this batch's uploads if storage or the database fails."""
    from ..services import blob_store

    directory = _food_photo_dir(user.email)
    paths = []
    ids = []
    try:
        for data, media_type in photos:
            path = directory / f"{uuid.uuid4().hex}.{media_types_to_ext(media_type)}"
            paths.append(path)
            blob_store.put_upload_bytes(path, data, content_type=media_type, root=UPLOAD_DIR)
        with get_db_context() as conn:
            try:
                for path, (_, media_type) in zip(paths, photos):
                    row = conn.execute(
                        "INSERT INTO food_photos (user_id, file_path, media_type) "
                        "VALUES (%s, %s, %s) RETURNING id",
                        (user.user_id, str(path), media_type)).fetchone()
                    ids.append(row["id"])
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    except Exception:
        for path in paths:
            try:
                blob_store.delete_upload(path, root=UPLOAD_DIR)
            except Exception:
                logger.warning("food photo cleanup failed")
        raise
    return ids


@router.post("/estimate")
async def estimate_food(
    description: str = Form(None),
    images: list[UploadFile] = File([]),
    user: User = Depends(require_auth),
):
    """Estimate calories/macros from a text description and/or food photos.

    Both go to the person's tool-less, single-turn extract call: a photo
    through extract_with_images (HUD-69), text through extract_text with the
    description fenced as data (HUD-136). Nothing here runs a Claude that
    holds tools. The reply is parsed strictly (food_estimate.parse_reply);
    out of bounds is 422 `unreadable`. No Claude is 409, busy or over the
    daily fallback cap for text is 429, the runner down is 503. Errors and
    logs carry fixed wording, lengths and the user id, never the text or the
    reply."""
    import asyncio
    from ..errors import CodedHTTPException
    from ..middleware.rate_limit import hit_user

    uid = user.user_id
    description = (description or "").strip() or None
    # FastAPI may send an empty list or a list with a single empty file when no files are provided
    has_images = bool(images and any(img.filename for img in images))
    if not description and not has_images:
        raise HTTPException(status_code=400, detail="Provide a description and/or an image")
    if description and len(description) > FE.MAX_TEXT:
        raise CodedHTTPException(422, "too_long", "Keep it under 2,000 characters.")
    allowed, retry = hit_user(uid, "POST", "/api/food/estimate")
    if not allowed:
        raise CodedHTTPException(429, "rate_limited", "Too many requests. Try again shortly.",
                                 headers={"Retry-After": str(retry)})

    result_text: str = ""
    photos: list[tuple[bytes, str]] = []
    references: list[dict] = []
    if description and not has_images:
        # The person's own earlier entries that look like this one, so a
        # repeat comes back with the numbers they saved (HUD-417). Before the
        # fallback reservation, and never fatal: without them it is an
        # ordinary estimate.
        try:
            references = await asyncio.to_thread(_estimate_references, uid, description)
        except Exception as e:
            logger.warning("food estimate: reference lookup failed for user %s (%s)",
                           uid, type(e).__name__)
            references = []
    try:
        if has_images:
            for image in images:
                image_bytes = await image.read()
                if not image_bytes:
                    raise HTTPException(status_code=400, detail="One of the selected photos is empty.")
                ext = (image.filename or "").rsplit(".", 1)[-1].lower()
                media_types = {
                    "jpg": "image/jpeg", "jpeg": "image/jpeg",
                    "png": "image/png", "webp": "image/webp",
                }
                media_type = media_types.get(ext, "image/jpeg")

                if len(image_bytes) > MAX_API_IMAGE_BYTES:
                    image_bytes, media_type = await asyncio.to_thread(_resize_for_api, image_bytes)
                photos.append((image_bytes, media_type))

            # Tool-less and single-turn, for everyone including operators:
            # the photo is untrusted input, so the model reading it gets no
            # MCP tools and never reaches the operator's session (HUD-69).
            result_text = await extract_with_images(
                FE.photo_prompt(description),
                photos,
                user_id=uid,
                timeout_ms=cap_buffered_timeout(None),
                format_hint="one JSON object",
                feature="food_photo",
                model=MODEL_HAIKU,
            )
        else:
            def _reserve():
                # Only a confirmed own login is uncapped: unknown counts as
                # the fallback. The count and the note are one locked step.
                if FE.on_shared_fallback(uid) is False:
                    return True
                with get_db_context() as conn:
                    return FE.reserve_fallback_call(conn, uid)

            if not await asyncio.to_thread(_reserve):
                logger.info("food estimate: fallback cap reached for user %s", uid)
                raise ClaudeBusy(_ESTIMATE_CAPPED)
            # Tool-less and single-turn, the description fenced as data
            # (HUD-136): never ask_claude, which holds the person's tools.
            result_text = await extract_text(
                FE.TEXT_PROMPT, description + FE.references_block(references),
                user_id=uid,
                timeout_ms=cap_buffered_timeout(None),
                format_hint="one JSON object",
                feature="food_estimate",
                model=MODEL_HAIKU,
            )
    except (ClaudeBusy, ClaudeNotConnected):
        raise   # main.py answers these: 429 claude_busy, 409 claude_not_connected
    except ClaudeChannelUnavailable:
        logger.warning("food estimate: runner unavailable for user %s", uid)
        raise CodedHTTPException(503, "claude_unavailable",
                                 "Claude isn't available right now. Try again shortly.")
    except ClaudeChannelError:
        logger.warning("food estimate: run failed for user %s (%d chars in)",
                       uid, len(description or ""))
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't answer. Try again.")
    except HTTPException:
        raise
    except image_guard.ImageRefused as e:
        logger.info("food estimate: photo refused for user %s (%s)", uid, e)
        raise CodedHTTPException(413 if "pixels" in str(e) else 415, "image_refused",
                                 "That photo couldn't be read. Try a smaller one, or a JPEG or PNG.")
    except Exception as e:
        # The type only: an exception's text can quote the reply.
        logger.error("food estimate: %s for user %s", type(e).__name__, uid)
        raise CodedHTTPException(502, "claude_failed", "Claude couldn't answer. Try again.")

    try:
        est = FE.parse_reply(result_text, len(references))
    except FE.Unreadable as e:
        # The reason is our own wording (a field name at most), never the reply.
        logger.info("food estimate: unreadable reply for user %s (%d chars in, %d out; %s)",
                    uid, len(description or ""), len(result_text or ""), e)
        raise CodedHTTPException(422, "unreadable", FE.UNREADABLE)

    photo_ids = []
    if photos:
        try:
            photo_ids = await asyncio.to_thread(_store_meal_photos, user, photos)
        except Exception as e:
            logger.error("food photo storage failed (%s)", type(e).__name__)
            raise CodedHTTPException(503, "photo_storage", "Couldn't save the photos. Try again.") from None

    same_as = None
    if est["same_as"]:
        ref = references[est["same_as"] - 1]
        # A saved entry far from the fresh estimate is shown, not reused: it
        # may be a mis-edit.
        reused = FE.should_reuse(est, ref)
        if reused:
            est = FE.reuse(est, ref)
        same_as = {"log_date": str(ref["log_date"]), "food_name": ref["food_name"],
                   "calories": round(float(ref["calories"])) if ref.get("calories") is not None else None,
                   "reused": reused}

    name_for_guess = est["food_name"] or description
    per_unit = {k: est[k] for k in FE.PER_UNIT_KEYS}
    if per_unit["caffeine"] is None:
        per_unit["caffeine"] = estimate_caffeine_mg(name_for_guess)
    if per_unit["alcohol_drinks"] is None:
        per_unit["alcohol_drinks"] = estimate_alcohol_drinks(name_for_guess)
    # The top-level numbers stay the whole quantity, as before, because the
    # iOS app saves them as one serving until its next build. New clients
    # save `per_unit` x `quantity` as servings (HUD-417).
    whole = FE.totals(per_unit, est["quantity"])
    return {
        "photo_ids": photo_ids,
        "quantity": est["quantity"],
        "per_unit": per_unit,
        # The earlier entry for the same item, or None.
        "same_as": same_as,
        "food_name": est["food_name"],
        "serving_description": est["serving_description"],
        **whole,
        # The prompt asks for this and the model returns it, but it was
        # missing from the response dict — so "decaf americano at 9am"
        # extracted 09:00 and then had it dropped here, and the entry got
        # stamped with the moment it was logged instead.
        "log_time": est["log_time"],
        "confidence": est["confidence"],
    }


def _estimate_references(uid: int, description: str) -> list[dict]:
    """The person's own entries most like `description`: the latest per food
    name, saved since FE.REUSE_SINCE (food_estimate.py says why)."""
    since = max(FE.REUSE_SINCE, (date.today() - timedelta(days=FE.REFERENCE_DAYS)).isoformat())
    with get_db_context() as conn:
        # The latest row per name, then the most recently used 2000 names.
        rows = conn.execute("""
            SELECT * FROM (
                SELECT DISTINCT ON (lower(food_name))
                       food_name, log_date, calories, protein, carbs, fat, fiber,
                       caffeine, alcohol_drinks, created_at
                FROM food_log
                WHERE user_id = %s AND log_date >= %s AND created_at >= %s
                  AND food_name IS NOT NULL AND calories IS NOT NULL
                ORDER BY lower(food_name), created_at DESC, id DESC
            ) latest
            ORDER BY created_at DESC
            LIMIT 2000
        """, (uid, since, FE.REUSE_SINCE)).fetchall()
    return FE.pick_references(description, [dict(r) for r in rows])


def media_types_to_ext(mt: str) -> str:
    return {
        "image/jpeg": "jpg", "image/jpg": "jpg",
        "image/png": "png", "image/webp": "webp", "image/gif": "gif",
    }.get(mt, "jpg")


# =============================================================================
# FOOD LOG ENDPOINTS
# =============================================================================

@router.get("/log")
def get_food_log(
    log_date: str = Query(None, description="Date in YYYY-MM-DD format (defaults to today)"),
    user: User = Depends(require_auth)
) -> dict:
    """Get food log for a specific date, grouped by meal."""
    with get_db_context() as conn:
        # "Today" is where he is, not where the server is. date.today() is UTC
        # here, so an evening in New York already showed tomorrow's (empty)
        # log while he was still eating dinner.
        if not log_date:
            log_date = today_iso(conn, user.user_id)

        cursor = conn.execute("""
            SELECT id, log_date, meal, food_id, food_name, servings,
                   calories, protein, carbs, fat, fiber, sugar, sodium, caffeine,
                   alcohol_drinks, created_at, source, source_meal, granularity
            FROM food_log
            WHERE user_id = %s AND log_date = %s
            ORDER BY meal, created_at, id
        """, (user.user_id, log_date))

        entries = cursor.fetchall()

        # Photos linked to today's entries, one query for the lot.
        photos_by_log: dict[int, list[int]] = {}
        entry_ids = [r['id'] for r in entries]
        if entry_ids:
            for p in conn.execute(
                "SELECT id, log_id FROM food_photos "
                "WHERE user_id = %s AND log_id = ANY(%s) ORDER BY id",
                (user.user_id, entry_ids)
            ).fetchall():
                photos_by_log.setdefault(p['log_id'], []).append(p['id'])

        # Group by meal
        meals = {
            'breakfast': [],
            'lunch': [],
            'dinner': [],
            'snacks': []
        }
        # HUD-27: an imported day total has no meal; it goes here, never
        # inside one, so entries + day_totals sum to /summary.
        day_totals = []

        for row in entries:
            entry = FoodLogResponse(
                id=row['id'],
                log_date=row['log_date'].isoformat() if row['log_date'] else log_date,
                meal=row['meal'],
                food_id=row['food_id'],
                food_name=row['food_name'],
                servings=row['servings'],
                calories=row['calories'],
                protein=row['protein'],
                carbs=row['carbs'],
                fat=row['fat'],
                fiber=row['fiber'],
                sugar=row['sugar'],
                sodium=row['sodium'],
                caffeine=row['caffeine'],
            alcohol_drinks=row['alcohol_drinks'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
                photo_ids=photos_by_log.get(row['id'], []),
                source=row.get('source') or 'fulldna',
                source_meal=row.get('source_meal'),
                granularity=row.get('granularity'),
            )
            if row.get('granularity') == 'day':
                day_totals.append(entry.model_dump())
            elif row['meal'] in meals:
                meals[row['meal']].append(entry.model_dump())
            else:
                # Every row is shown somewhere: /summary counts it either way.
                meals['snacks'].append(entry.model_dump())

        return {
            'date': log_date,
            'meals': meals,
            'day_totals': day_totals,
            # HUD-26: read-only, by source app; not in meals, not editable.
            'imported': NI.imported_by_day(conn, user.user_id, log_date, log_date).get(log_date, []),
        }


@router.post("/log")
def add_food_log(
    entry: FoodLogCreate,
    user: User = Depends(require_auth)
) -> FoodLogResponse:
    """Add a food entry to the log."""
    # Negative food_id means "not cached" from search results - treat as NULL
    food_id = entry.food_id if entry.food_id and entry.food_id > 0 else None
    # When no caffeine was supplied, infer it from the food name so logging a
    # coffee or tea automatically records its caffeine content (per serving).
    caffeine = entry.caffeine if entry.caffeine is not None else estimate_caffeine_mg(entry.food_name)
    # Likewise for alcohol, so "log a pint" records its units without being told.
    alcohol_drinks = (entry.alcohol_drinks if entry.alcohol_drinks is not None
                     else estimate_alcohol_drinks(entry.food_name))
    with get_db_context() as conn:
        cursor = conn.execute("""
            INSERT INTO food_log (user_id, log_date, meal, food_id, food_name, servings,
                                 calories, protein, carbs, fat, fiber, sugar, sodium, caffeine,
                                 alcohol_drinks, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    COALESCE(%s, CURRENT_TIMESTAMP))
            RETURNING id, created_at
        """, (
            user.user_id, entry.log_date, entry.meal, food_id, entry.food_name,
            entry.servings, entry.calories, entry.protein, entry.carbs, entry.fat,
            entry.fiber, entry.sugar, entry.sodium, caffeine, alcohol_drinks,
            _logged_at(conn, user.user_id, entry.log_date, entry.log_time),
        ))
        row = cursor.fetchone()
        # Link estimation photos to the entry they produced. Scoped to the
        # user's own unlinked photos so ids can't be hijacked across users
        # or re-pointed away from an existing entry.
        if entry.photo_ids:
            conn.execute("""
                UPDATE food_photos SET log_id = %s
                WHERE id = ANY(%s) AND user_id = %s AND log_id IS NULL
            """, (row['id'], entry.photo_ids, user.user_id))
        conn.commit()

        # HUD-24: the first food log is a way in; any log counts toward
        # weekly activity. How it was logged, never what.
        from ..services import funnel
        funnel.food_logged(user.user_id, "photo" if entry.photo_ids else ("database" if food_id else "text"))

        return FoodLogResponse(
            id=row['id'],
            log_date=entry.log_date,
            meal=entry.meal,
            food_id=entry.food_id,
            food_name=entry.food_name,
            servings=entry.servings,
            calories=entry.calories,
            protein=entry.protein,
            carbs=entry.carbs,
            fat=entry.fat,
            fiber=entry.fiber,
            sugar=entry.sugar,
            sodium=entry.sodium,
            caffeine=caffeine,
            alcohol_drinks=alcohol_drinks,
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            photo_ids=entry.photo_ids or [],
        )


@router.put("/log/{entry_id}")
def update_food_log(
    entry_id: int,
    update: FoodLogUpdate,
    user: User = Depends(require_auth)
) -> FoodLogResponse:
    """Update a food log entry."""
    with get_db_context() as conn:
        # Verify ownership, and keep the existing date — a time-only edit
        # still needs one to resolve against.
        cursor = conn.execute(
            "SELECT id, log_date FROM food_log WHERE id = %s AND user_id = %s",
            (entry_id, user.user_id)
        )
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Entry not found")

        # Build update query
        updates = []
        params = []
        update_data = update.model_dump(exclude_unset=True)

        # log_time isn't a column: it combines with the entry's date into
        # created_at. Pull it out before the generic loop, which would
        # otherwise emit `log_time = %s` and fail on an unknown column.
        log_time = update_data.pop("log_time", None)
        if log_time is not None:
            on_date = update_data.get("log_date") or str(existing["log_date"])
            stamped = _logged_at(conn, user.user_id, on_date, log_time)
            if stamped is not None:
                updates.append("created_at = %s")
                params.append(stamped)

        for field, value in update_data.items():
            updates.append(f"{field} = %s")
            params.append(value)

        if updates:
            params.append(entry_id)
            conn.execute(
                f"UPDATE food_log SET {', '.join(updates)} WHERE id = %s",
                params
            )
            conn.commit()

        # Return updated entry
        cursor = conn.execute("""
            SELECT id, log_date, meal, food_id, food_name, servings,
                   calories, protein, carbs, fat, fiber, sugar, sodium, caffeine,
                   alcohol_drinks, created_at, source, source_meal, granularity
            FROM food_log WHERE id = %s AND user_id = %s
        """, (entry_id, user.user_id))
        row = cursor.fetchone()

        return FoodLogResponse(
            id=row['id'],
            log_date=row['log_date'].isoformat() if row['log_date'] else None,
            meal=row['meal'],
            food_id=row['food_id'],
            food_name=row['food_name'],
            servings=row['servings'],
            calories=row['calories'],
            protein=row['protein'],
            carbs=row['carbs'],
            fat=row['fat'],
            fiber=row['fiber'],
            sugar=row['sugar'],
            sodium=row['sodium'],
            caffeine=row['caffeine'],
            alcohol_drinks=row['alcohol_drinks'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            source=row.get('source') or 'fulldna',
            source_meal=row.get('source_meal'),
            granularity=row.get('granularity'),
        )


@router.delete("/log/{entry_id}")
def delete_food_log(
    entry_id: int,
    user: User = Depends(require_auth)
):
    """Delete a food log entry, along with its estimation photos."""
    with get_db_context() as conn:
        photos = conn.execute(
            "DELETE FROM food_photos WHERE log_id = %s AND user_id = %s "
            "RETURNING file_path",
            (entry_id, user.user_id)
        ).fetchall()
        cursor = conn.execute(
            "DELETE FROM food_log WHERE id = %s AND user_id = %s RETURNING id, source",
            (entry_id, user.user_id)
        )
        gone = cursor.fetchone()
        if not gone:
            conn.rollback()
            raise HTTPException(status_code=404, detail="Entry not found")
        # A tombstone, in the same transaction as the delete.
        #
        # Apple Health was already handed this entry, and a push has no way to
        # express an absence — the phone cannot tell "deleted" from "outside
        # the window it asked for". Without this the meal stays in Health and
        # the day's totals there stay wrong. Same transaction, because a
        # deletion recorded nowhere is exactly the bug being fixed.
        #
        # An imported row (HUD-27) was never exported — the app that wrote it
        # put it in Health itself — so there is nothing there to remove.
        if (gone.get('source') or 'fulldna') == 'fulldna':
            conn.execute(
                "INSERT INTO food_log_deletions (user_id, food_log_id) VALUES (%s, %s) "
                "ON CONFLICT (user_id, food_log_id) DO NOTHING",
                (user.user_id, entry_id)
            )
        conn.commit()
        from ..services import blob_store
        for p in photos:
            try:
                blob_store.delete_upload(p['file_path'], root=UPLOAD_DIR)
            except Exception:  # noqa: BLE001
                pass

        return {"status": "deleted"}


# =============================================================================
# NUTRITION SUMMARY ENDPOINTS
# =============================================================================

@router.get("/photos/{photo_id}")
def get_food_photo(
    photo_id: int,
    user: User = Depends(require_auth),
):
    """Serve a stored estimation photo. Auth-scoped to the owner."""
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT file_path, media_type FROM food_photos "
            "WHERE id = %s AND user_id = %s",
            (photo_id, user.user_id)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Photo not found")
    from ..services import blob_store
    from ..utils.http_cache import PRIVATE_IMMUTABLE_HEADERS
    resp = blob_store.upload_http_response(
        row['file_path'],
        media_type=row['media_type'],
        headers=PRIVATE_IMMUTABLE_HEADERS,
        root=UPLOAD_DIR,
    )
    if resp is None:
        raise HTTPException(status_code=404, detail="Photo file missing from storage")
    return resp




# Mount summaries, reports, balance, export, and goals on /api/food and
# re-export helpers/constants imported directly by tests.
from .food_reports import (  # noqa: E402, F401
    router as _reports_router,
    MIN_BALANCE_CALORIES,
    MIN_BALANCE_BURN_FRACTION,
    FoodGoals,
    _alcohol_week_by_day,
    _day_goal,
    _end_of_day_estimates,
    _export_is_complete,
    _export_revision,
    _katch_mcardle_bmr,
    _normalize_goal_mode,
    _now_in,
    get_daily_summary,
    get_caffeine_report,
    get_alcohol_report,
    get_weekly_summary,
    get_calorie_balance,
    nutrition_for_export,
    get_energy_balance,
    get_food_goals,
    update_food_goals,
)

router.include_router(_reports_router)
