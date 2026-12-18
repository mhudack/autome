"""Gratitude journal (HUD-320): /api/gratitude.

Per person and off by default. While the caller's `gratitude.enabled` isn't
true, every route here answers 404 with FastAPI's own "Not Found" body, the
same as a route that doesn't exist (as /api/glp1 does). Off keeps the data.

One entry per person per day. Logs carry ids only, never
item text, and nothing here sends an analytics event.
"""

from __future__ import annotations

import logging
from typing import Optional

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import gratitude as G
from ..services.time_zones import remember_request_zone
from ..utils.day import today_for

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/gratitude", tags=["gratitude"])

SAVE_FAILED = "Couldn't save. Try again."


def require_gratitude(user: User = Depends(require_auth)) -> User:
    """The caller, when the gratitude journal is on for them; 404 otherwise."""
    try:
        with get_db_context() as conn:
            on = G.enabled(conn, user.user_id)
    except Exception as e:  # noqa: BLE001 — closed
        logger.error("gratitude: toggle read failed for user %s: %s", user.user_id, type(e).__name__)
        on = False
    if not on:
        raise HTTPException(404, "Not Found")
    return user


def _bad(e: G.Invalid) -> HTTPException:
    return HTTPException(400, e.detail)


@router.get("/today")
def get_today(user: User = Depends(require_gratitude)):
    # The prompt is sent from cron, which has no browser: keep the zone this
    # page's "today" comes from (services/time_zones.py).
    remember_request_zone(user.user_id)
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        return {"date": today.isoformat(), "entry": G.entry_for(conn, user.user_id, today),
                "time": G.reminder_time(conn, user.user_id)}


@router.get("/history")
def get_history(limit: int = Query(60, ge=1, le=G.MAX_HISTORY), before: Optional[str] = None,
                user: User = Depends(require_gratitude)):
    try:
        before_day = G.parse_date(before) if before else None
    except G.Invalid as e:
        raise _bad(e) from None
    with get_db_context() as conn:
        return {"entries": G.history(conn, user.user_id, limit, before_day)}


@router.get("/{day}")
def get_day(day: str, user: User = Depends(require_gratitude)):
    try:
        d = G.parse_date(day)
    except G.Invalid as e:
        raise _bad(e) from None
    with get_db_context() as conn:
        return G.entry_for(conn, user.user_id, d)


class PutBody(BaseModel):
    # Validated by services/gratitude.clean_items, so every refusal is the
    # same 400 and message as before; the model only fixes the body's shape.
    items: Any = None


MAX_BODY_BYTES = 32 * 1024


@router.put("/{day}")
def put_day(day: str, request: Request, body: PutBody, user: User = Depends(require_gratitude)):
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = MAX_BODY_BYTES + 1
    if declared > MAX_BODY_BYTES:
        raise HTTPException(413, "Request body too large")
    try:
        d = G.parse_date(day)
        items = G.clean_items(body.items)
        with get_db_context() as conn:
            G.check_date(d, today_for(conn, user.user_id))
            out = G.upsert(conn, user.user_id, d, items)
            conn.commit()
            return out
    except G.Invalid as e:
        raise _bad(e) from None
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — a database error's text can carry the row
        logger.error("gratitude: save failed for user %s: %s", user.user_id, type(e).__name__)
        raise HTTPException(500, SAVE_FAILED) from None
