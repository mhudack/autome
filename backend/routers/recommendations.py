"""Books, movies and TV recommendations (HUD-392): /api/recommendations.

A list Claude fills through the MCP tools and the person works through here.
Everything is the caller's own: another person's id is a 404, the same as an
id that doesn't exist. The rules live in services/recommendations.py, shared
with the MCP tools. Logs carry ids only, never titles or notes, and nothing
here sends an analytics event.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..services import recommendations as R

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])

SAVE_FAILED = "Couldn't save. Try again."


def _bad(e: R.Invalid) -> HTTPException:
    return HTTPException(400, e.detail)


def _not_found() -> HTTPException:
    return HTTPException(404, "Not Found")


class AddBody(BaseModel):
    # Validated by services/recommendations, so every refusal is the same 400
    # and message the MCP tools give; the model only fixes the body's shape.
    media_type: Any = None
    title: Any = None
    creator: Any = None
    year: Any = None
    why: Any = None
    where_to_watch: Any = None
    recommended_by: Any = None


class PatchBody(BaseModel):
    media_type: Any = None
    title: Any = None
    creator: Any = None
    year: Any = None
    status: Any = None
    rating: Any = None
    why: Any = None
    where_to_watch: Any = None
    recommended_by: Any = None
    notes: Any = None


@router.get("")
def list_recommendations(media_type: Optional[str] = None, status: Optional[str] = None,
                         include_dropped: bool = True,
                         limit: int = Query(R.MAX_LIMIT, ge=1, le=R.MAX_LIMIT),
                         user: User = Depends(require_auth)):
    try:
        with get_db_context() as conn:
            items = R.list_for(conn, user.user_id, media_type, status, include_dropped, limit)
    except R.Invalid as e:
        raise _bad(e) from None
    return {"recommendations": items, "count": len(items)}


@router.post("")
def add_recommendation(body: AddBody, user: User = Depends(require_auth)):
    try:
        with get_db_context() as conn:
            out = R.add(conn, user.user_id, **body.model_dump())
            conn.commit()
            return out
    except R.Invalid as e:
        raise _bad(e) from None
    except Exception as e:  # noqa: BLE001 — a database error's text can carry the row
        logger.error("recommendations: add failed for user %s: %s", user.user_id, type(e).__name__)
        raise HTTPException(500, SAVE_FAILED) from None


@router.patch("/{rec_id}")
def patch_recommendation(rec_id: int, body: PatchBody, user: User = Depends(require_auth)):
    try:
        with get_db_context() as conn:
            out = R.update(conn, user.user_id, rec_id, body.model_dump(exclude_unset=True))
            conn.commit()
            return out
    except R.Invalid as e:
        raise _bad(e) from None
    except R.NotFound:
        raise _not_found() from None
    except R.Conflict as e:
        raise HTTPException(409, str(e)) from None
    except Exception as e:  # noqa: BLE001
        logger.error("recommendations: update failed for user %s: %s", user.user_id, type(e).__name__)
        raise HTTPException(500, SAVE_FAILED) from None


@router.delete("/{rec_id}")
def delete_recommendation(rec_id: int, user: User = Depends(require_auth)):
    try:
        with get_db_context() as conn:
            out = R.delete(conn, user.user_id, rec_id)
            conn.commit()
            return out
    except R.Invalid as e:
        raise _bad(e) from None
    except R.NotFound:
        raise _not_found() from None
    except Exception as e:  # noqa: BLE001
        logger.error("recommendations: delete failed for user %s: %s", user.user_id, type(e).__name__)
        raise HTTPException(500, SAVE_FAILED) from None
