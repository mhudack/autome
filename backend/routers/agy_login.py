"""Operator-only endpoints for configuring the server's Antigravity CLI (`agy`).

Mirrors `/api/assistant/login/*` in `backend/routers/assistant.py`:
  - `GET  /api/agy/login/status`   — installation, plugins, and connection state (no secrets)
  - `POST /api/agy/login/start`    — start PTY Remote SSH Google OAuth flow
  - `POST /api/agy/login/complete` — submit pasted OAuth authorization code + session_id
  - `POST /api/agy/login/api-key`  — validate, verify, and store Gemini API key (`0600`)
  - `DELETE /api/agy/login`        — disconnect stored key / revert modelProvider / logout OAuth
  - `POST /api/agy/login/test`     — run a quick non-destructive `agy --print` check

Security controls:
  - Every endpoint is gated with `Depends(require_operator)` because `agy` runs
    on the server under `daniel` with `/data/agy-config` persistence.
  - Bearer tokens (MCP / OAuth connector tokens) are refused on all routes —
    only the operator's own browser cookie session is accepted.
  - All mutating/action endpoints enforce same-origin `Origin` + `Sec-Fetch-Site`
    CSRF validation (mirroring `backend/routers/support.py`).
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth.dependencies import User, require_operator
from ..services import agy_auth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/agy/login", tags=["agy"])


def _allowed_origins(request: Request) -> set[str]:
    from ..auth.config import auth_config

    out: set[str] = set()
    for u in (auth_config.frontend_url, str(request.base_url)):
        parts = urlsplit(u or "")
        if parts.scheme in ("https", "http") and parts.netloc:
            out.add(f"{parts.scheme}://{parts.netloc}".lower())
    return out


def _require_browser_session(request: Request) -> None:
    """Refuse MCP / OAuth bearer tokens; require operator cookie session."""
    if request.headers.get("authorization"):
        raise HTTPException(
            status_code=403,
            detail="Antigravity server sign-in requires an operator browser session.",
        )


def _check_csrf(request: Request) -> None:
    """Same-origin Origin + Sec-Fetch-Site check on cookie-authenticated mutations."""
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if not origin or origin not in _allowed_origins(request):
        raise HTTPException(status_code=403, detail="Cross-origin request blocked.")
    site = (request.headers.get("sec-fetch-site") or "").lower()
    if site and site not in ("same-origin", "same-site"):
        raise HTTPException(status_code=403, detail="Cross-site request blocked.")


class AgyOAuthCompleteRequest(BaseModel):
    code: str = Field(..., min_length=8, max_length=4096)
    session_id: str = Field(..., min_length=8, max_length=256)


class AgyApiKeyRequest(BaseModel):
    key: str = Field(..., min_length=20, max_length=256)


@router.get("/status")
def agy_login_status(request: Request, user: User = Depends(require_operator)):
    """Report server `agy` installation, version, installed plugins, and auth state."""
    _require_browser_session(request)
    return agy_auth.get_status()


@router.post("/start")
def agy_login_start(request: Request, user: User = Depends(require_operator)):
    """Start a Remote SSH Google OAuth sign-in flow via a bounded `agy` PTY."""
    _require_browser_session(request)
    _check_csrf(request)
    try:
        return agy_auth.start_oauth_login()
    except agy_auth.AgyAlreadyConnectedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except agy_auth.AgyAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except agy_auth.AgyUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.post("/complete")
def agy_login_complete(
    request: Request,
    body: AgyOAuthCompleteRequest,
    user: User = Depends(require_operator),
):
    """Complete the active `agy` OAuth flow with the pasted authorization code."""
    _require_browser_session(request)
    _check_csrf(request)
    try:
        return agy_auth.complete_oauth_login(body.code, session_id=body.session_id)
    except agy_auth.AgyAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except agy_auth.AgyUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.post("/api-key")
def agy_login_api_key(
    request: Request,
    body: AgyApiKeyRequest,
    user: User = Depends(require_operator),
):
    """Validate, verify, and persist a Gemini API key for headless `agy` runs."""
    _require_browser_session(request)
    _check_csrf(request)
    try:
        return agy_auth.save_gemini_api_key(body.key)
    except agy_auth.AgyAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except agy_auth.AgyUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.delete("")
def agy_login_disconnect(request: Request, user: User = Depends(require_operator)):
    """Disconnect Antigravity: remove stored API key, revert modelProvider, and clear OAuth."""
    _require_browser_session(request)
    _check_csrf(request)
    return agy_auth.disconnect()


@router.post("/test")
def agy_login_test(request: Request, user: User = Depends(require_operator)):
    """Run a quick non-destructive `agy --print` verification prompt."""
    _require_browser_session(request)
    _check_csrf(request)
    return agy_auth.test_connection()
