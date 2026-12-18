"""Connecting a person's own Claude.

Everyone but the operator runs AI features through their own Claude
(services/claude_tenants.py): their own claude.ai login, or an API key. This
is the setup step that gives them one, and the status the app checks.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..services import claude_tenants as ct
from ..services.claude_channel import credentials_status, is_operator_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/claude", tags=["claude"])


def _not_for_operator(user: User) -> None:
    # The operator's AI runs in the server session, renewed from
    # /api/assistant/login; a second login here would sit unused.
    if is_operator_user(user.user_id):
        raise HTTPException(400, "This account uses the server's assistant session.")


def _broker_down(e: Exception) -> HTTPException:
    logger.error("claude account: broker unavailable: %s", e)
    return HTTPException(503, "Claude isn't available on the server right now.")


def _broker_busy(e: Exception) -> HTTPException:
    return HTTPException(503, str(e), headers={"Retry-After": "30"})


@router.get("/status")
def claude_status(user: User = Depends(require_auth)):
    if is_operator_user(user.user_id):
        cred = credentials_status()
        return {"connected": cred["state"] in ("ok", "stale"), "method": "server",
                "state": cred["state"]}
    try:
        st = ct.status(user.user_id)
    except ct.TenantBrokerUnavailable as e:
        raise _broker_down(e)
    except ct.TenantBusy as e:
        raise _broker_busy(e)
    return {"connected": bool(st.get("connected")), "method": st.get("method"),
            "state": st.get("state")}


@router.post("/login/start")
def claude_login_start(user: User = Depends(require_auth)):
    _not_for_operator(user)
    return ct.login_start(user.user_id)


class LoginComplete(BaseModel):
    code: str = Field(..., min_length=8, max_length=4096)


@router.post("/login/complete")
def claude_login_complete(body: LoginComplete, user: User = Depends(require_auth)):
    _not_for_operator(user)
    try:
        st = ct.login_complete(user.user_id, body.code)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ct.TenantBrokerUnavailable as e:
        raise _broker_down(e)
    except ct.TenantBusy as e:
        raise _broker_busy(e)
    except ct.TenantRunError as e:
        raise HTTPException(502, str(e))
    return {"connected": bool(st.get("connected")), "method": st.get("method"),
            "state": st.get("state")}


class ApiKey(BaseModel):
    key: str = Field(..., min_length=20, max_length=400)


@router.post("/api-key")
def claude_api_key(body: ApiKey, user: User = Depends(require_auth)):
    _not_for_operator(user)
    try:
        st = ct.set_api_key(user.user_id, body.key)
    except ct.TenantBrokerUnavailable as e:
        raise _broker_down(e)
    except ct.TenantBusy as e:
        raise _broker_busy(e)
    except ct.TenantRunError:
        raise HTTPException(400, "That doesn't look like an Anthropic API key.")
    return {"connected": bool(st.get("connected")), "method": st.get("method"),
            "state": st.get("state")}


@router.post("/disconnect")
def claude_disconnect(user: User = Depends(require_auth)):
    _not_for_operator(user)
    try:
        ct.disconnect(user.user_id)
    except ct.TenantBrokerUnavailable as e:
        raise _broker_down(e)
    except ct.TenantBusy as e:
        raise _broker_busy(e)
    return {"connected": False, "method": None, "state": "missing"}


@router.post("/test")
async def claude_test(user: User = Depends(require_auth)):
    """One tiny prompt through the person's own Claude, so the setup step can
    say "working" rather than "a file exists"."""
    from ..services.claude_channel import (
        ask_claude, ClaudeBusy, ClaudeNotConnected, ClaudeChannelError, ClaudeChannelUnavailable)
    try:
        reply = await ask_claude("Reply with the single word: ready",
                                 user_id=user.user_id, timeout_ms=60_000,
                                 feature="claude_check")
    except ClaudeNotConnected as e:
        raise HTTPException(409, str(e))
    except ClaudeBusy as e:
        raise HTTPException(429, str(e))
    except (ClaudeChannelError, ClaudeChannelUnavailable) as e:
        raise HTTPException(502, str(e))
    return {"ok": True, "reply": reply.strip()[:200]}
