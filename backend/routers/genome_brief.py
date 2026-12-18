"""API endpoints for the persisted ~1-page Genome & Labs Brief.

Mounted at `/api/genome/brief` (kept separate from `backend/routers/genome.py`).
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..auth.config import auth_config
from ..auth.dependencies import User, require_auth
from ..database import get_db
from ..middleware.rate_limit import hit_user
from ..services import disclosure as DISC
from ..services.genome_brief import (
    BriefAlreadyGeneratingError,
    BriefError,
    BriefUnavailableError,
    can_generate_brief,
    collect_brief_context,
    generate_and_store_brief,
    get_cached_inputs_hash,
    get_stored_brief,
    is_agy_available,
    start_brief_generation,
)

router = APIRouter(prefix="/api/genome/brief", tags=["genome-brief"])


def _allowed_origins(request: Request) -> set[str]:
    origins: set[str] = {"capacitor://localhost", "https://localhost"}
    cors_env = os.getenv("CORS_ORIGINS", "")
    candidates = [auth_config.frontend_url, str(request.base_url)] + [
        o.strip() for o in cors_env.split(",") if o.strip()
    ]
    for u in candidates:
        parts = urlsplit(u or "")
        if parts.scheme in ("https", "http", "capacitor") and parts.netloc:
            origins.add(f"{parts.scheme}://{parts.netloc}".lower())
    return origins


def _check_csrf(request: Request) -> None:
    """Protect POST /generate from cross-site CSRF on cookie sessions."""
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if site and site not in ("same-origin", "same-site", "none"):
        raise HTTPException(status_code=403, detail="Cross-site request refused")

    origin = (request.headers.get("origin") or "").strip().rstrip("/").lower()
    allowed = _allowed_origins(request)
    if origin and origin not in allowed:
        raise HTTPException(status_code=403, detail="Origin not allowed")

    has_cookie = bool(request.cookies.get(auth_config.cookie_name))
    has_bearer = bool((request.headers.get("authorization") or "").strip())
    if has_cookie and not has_bearer:
        has_custom = bool((request.headers.get("x-requested-with") or "").strip())
        if not origin and not has_custom:
            raise HTTPException(status_code=403, detail="Missing same-origin header")


@router.get("")
def get_genome_brief(
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Return the stored Genome & Labs Brief matching the user's current APOE
    disclosure preference, plus staleness and engine availability."""
    include_apoe = not DISC.apoe_hidden(conn, user.user_id)
    brief = get_stored_brief(conn, user.user_id, include_apoe=include_apoe)

    has_ready_brief = bool(brief and brief.get("status") == "ready" and (brief.get("summary_md") or "").strip())
    if has_ready_brief:
        current_hash = get_cached_inputs_hash(conn, user.user_id, include_apoe=include_apoe)
        stale = bool(brief.get("inputs_hash") != current_hash)
    else:
        stale = False
    status = brief["status"] if brief else "none"

    return {
        "brief": brief if (brief and (brief.get("summary_md") or "").strip()) else None,
        "status": status,
        "error": brief.get("error") if brief else None,
        "stale": stale,
        "apoe_included": include_apoe,
        "agy_available": is_agy_available(),
        "can_generate": can_generate_brief(),
    }


@router.post("/generate")
def generate_genome_brief(
    request: Request,
    sync: bool = Query(False, description="Wait for synthesis to finish before returning"),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Trigger generation or refresh of the Genome & Labs Brief for the
    authenticated user's current APOE disclosure setting."""
    _check_csrf(request)

    allowed, retry_after = hit_user(user.user_id, "POST", "/api/genome/brief/generate")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many brief generation requests. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )

    include_apoe = not DISC.apoe_hidden(conn, user.user_id)

    ctx = collect_brief_context(conn, user.user_id, include_apoe=include_apoe)
    if not ctx["genome_source"].get("present") and ctx["labs"].get("total_markers", 0) == 0:
        raise HTTPException(status_code=422, detail="no_data")

    try:
        if sync:
            brief = generate_and_store_brief(conn, user.user_id, include_apoe=include_apoe)
            return {
                "brief": brief,
                "status": brief.get("status", "ready"),
                "error": brief.get("error"),
                "stale": False,
                "apoe_included": include_apoe,
                "agy_available": is_agy_available(),
                "can_generate": can_generate_brief(),
            }
        existing = get_stored_brief(conn, user.user_id, include_apoe=include_apoe)
        result = start_brief_generation(conn, user.user_id, include_apoe=include_apoe)
        return {
            "brief": existing if (existing and (existing.get("summary_md") or "").strip()) else None,
            "status": result["status"],
            "error": None,
            "stale": False,
            "apoe_included": include_apoe,
            "agy_available": result["agy_available"],
            "can_generate": can_generate_brief(),
        }
    except BriefAlreadyGeneratingError:
        raise HTTPException(status_code=409, detail="Brief generation is already in progress")
    except BriefUnavailableError as exc:
        raise HTTPException(status_code=503, detail=exc.code)
    except BriefError as exc:
        raise HTTPException(status_code=502, detail=exc.code)
