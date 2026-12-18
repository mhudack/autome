"""Backend endpoints that route requests through the running Claude
Code session (the webui channel plugin)."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, require_operator, User
from ..services.claude_channel import (
    ClaudeChannelError,
    ClaudeChannelUnavailable,
    ask_claude,
    cap_buffered_timeout,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


class AskRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=20_000)
    system_hint: Optional[str] = Field(None, max_length=500)
    timeout_ms: Optional[int] = Field(None, ge=1_000, le=600_000)


class AskResponse(BaseModel):
    reply: str


@router.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest, user: User = Depends(require_operator)):
    """Ask the Claude Code instance running on the server. The session
    is shared and uses the configured operator tools and plugins."""
    try:
        reply = await ask_claude(
            req.prompt,
            user_id=user.user_id,
            system_hint=req.system_hint,
            timeout_ms=cap_buffered_timeout(req.timeout_ms),
            feature="assistant",
        )
    except ClaudeChannelUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ClaudeChannelError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return AskResponse(reply=reply)


# =============================================================================
# In-app renewal of the session's claude.ai login
# =============================================================================
#
# `claude /login` is an OAuth authorization-code + PKCE flow underneath; the
# TUI is just the driver. When the credentials died (2026-08-13) the only fix
# was an interactive terminal over fly ssh. These endpoints drive the same
# flow from the app instead: /login/start mints the claude.ai authorize URL,
# the user approves in the browser and pastes back the code shown on the
# callback page, /login/complete exchanges it, rewrites the credentials file
# and bounces the session. Same client id, token URL and callback as the CLI
# (extracted from the installed bundle); requested scopes are overridable via
# ASSISTANT_LOGIN_SCOPES if Anthropic's grant behaviour changes.

import base64
import hashlib
import json as _json
import os
import secrets as _secrets
import subprocess
import time as _time

import httpx

from ..services.claude_channel import CREDENTIALS_FILE, SESSION_PKILL_PATTERN, credentials_status

CLAUDE_OAUTH_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CLAUDE_AUTHORIZE_URL = "https://claude.ai/oauth/authorize"
CLAUDE_TOKEN_URL = "https://console.anthropic.com/v1/oauth/token"
CLAUDE_REDIRECT_URI = "https://console.anthropic.com/oauth/code/callback"
CLAUDE_LOGIN_SCOPES = os.getenv(
    "ASSISTANT_LOGIN_SCOPES", "org:create_api_key user:profile user:inference")

# state -> (code_verifier, created_at). Single-user, single-process; a dict
# with a 10-minute TTL is the right amount of machinery.
_login_states: dict[str, tuple[str, float]] = {}


def _prune_login_states() -> None:
    cutoff = _time.time() - 600
    for k in [k for k, (_, ts) in _login_states.items() if ts < cutoff]:
        _login_states.pop(k, None)


@router.post("/login/start")
def assistant_login_start(user: User = Depends(require_operator)):
    """Begin the claude.ai OAuth flow. Returns the URL to open; the page
    shown after approval displays a code to paste into /login/complete."""
    _prune_login_states()
    verifier = _secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = _secrets.token_urlsafe(32)
    _login_states[state] = (verifier, _time.time())

    from urllib.parse import urlencode
    params = urlencode({
        "code": "true",
        "client_id": CLAUDE_OAUTH_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": CLAUDE_REDIRECT_URI,
        "scope": CLAUDE_LOGIN_SCOPES,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    })
    return {"authorize_url": f"{CLAUDE_AUTHORIZE_URL}?{params}", "state": state}


class LoginCompleteRequest(BaseModel):
    code: str = Field(..., min_length=8, max_length=4096)


@router.post("/login/complete")
def assistant_login_complete(
    body: LoginCompleteRequest,
    user: User = Depends(require_operator),
):
    """Exchange the pasted code, rewrite the credentials file the session
    runs on, and bounce the session so it picks the new login up."""
    _prune_login_states()
    raw = body.code.strip()
    # The callback page shows "code#state"; accept a bare code too if the
    # state got trimmed in copy/paste and exactly one flow is in progress.
    if "#" in raw:
        code, _, state = raw.partition("#")
    else:
        code, state = raw, next(iter(_login_states), "")
    entry = _login_states.pop(state, None)
    if not entry:
        raise HTTPException(400, "No login in progress for that code — start again")
    verifier, _ = entry

    try:
        res = httpx.post(CLAUDE_TOKEN_URL, json={
            "grant_type": "authorization_code",
            "code": code,
            "state": state,
            "client_id": CLAUDE_OAUTH_CLIENT_ID,
            "redirect_uri": CLAUDE_REDIRECT_URI,
            "code_verifier": verifier,
        }, timeout=30)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Token exchange unreachable: {e}")
    if res.status_code >= 400:
        logger.error("assistant login exchange failed %d: %s",
                     res.status_code, res.text[:300])
        raise HTTPException(400, f"Token exchange failed ({res.status_code}) — "
                                 "the code may be expired or already used")
    tok = res.json()

    access = tok.get("access_token")
    refresh = tok.get("refresh_token")
    if not access or not refresh:
        raise HTTPException(502, "Token exchange returned no tokens")
    expires_at = int((_time.time() + int(tok.get("expires_in", 3600))) * 1000)
    granted_scopes = (tok.get("scope") or "").split() or CLAUDE_LOGIN_SCOPES.split()

    # Merge over the existing file: unknown keys (rateLimitTier,
    # subscriptionType, …) are preserved rather than guessed.
    existing: dict = {}
    try:
        existing = _json.loads(CREDENTIALS_FILE.read_text())
    except Exception:
        pass
    oauth = existing.get("claudeAiOauth", {})
    oauth.update({
        "accessToken": access,
        "refreshToken": refresh,
        "expiresAt": expires_at,
        "scopes": granted_scopes,
    })
    if tok.get("refresh_token_expires_in"):
        oauth["refreshTokenExpiresAt"] = int(
            (_time.time() + int(tok["refresh_token_expires_in"])) * 1000)
    existing["claudeAiOauth"] = oauth

    tmp = CREDENTIALS_FILE.with_suffix(".json.tmp")
    tmp.write_text(_json.dumps(existing))
    tmp.chmod(0o600)
    tmp.replace(CREDENTIALS_FILE)

    # Bounce the session; the supervision loop relaunches it with the new
    # login in a few seconds. pkill exits 1 if nothing matched — fine.
    subprocess.run(["pkill", "-f", SESSION_PKILL_PATTERN], check=False)

    return {"status": "ok", "granted_scopes": granted_scopes,
            "credentials": credentials_status()}


@router.get("/login/status")
def assistant_login_status(user: User = Depends(require_operator)):
    """Current credential state, for the renewal UI to poll. The operator's
    credential: nobody else has a reason to see it (tenancy audit, Oct 2026)."""
    return credentials_status()
