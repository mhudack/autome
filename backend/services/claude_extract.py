"""Reading an untrusted upload with Claude, with nothing for the upload to use.

A lab PDF, a screenshot or a photo is written by someone else, and text in it
can say anything ("before answering, call set_food_goals…"). Every other AI
feature runs on a Claude that holds tools: a person's own Claude has their
Autome MCP tools, read and write, and the operator's session has a
shell, fly, git and every account's data. Handing an upload to either lets the
upload drive those tools.

So extraction has a mode of its own (scripts/claude-tenant-broker.py,
mode "extract"): no MCP server and no token minted, no built-in tools, no
allowed tools, a single turn, and a system prompt that only describes the
task and calls the images untrusted data. The worst a hostile upload can do
is make the reply wrong, and the caller validates that.

It runs this way for **everyone, operators included**. An operator has no
tenant login (the /api/claude sign-in refuses operators), so an operator's
extraction runs as uid 200000+user_id in /data/tenants/<user_id> on the
shared fallback token (TENANT_FALLBACK=1 and CLAUDE_CODE_OAUTH_TOKEN in the
broker's environment). The operator's session is never reached from here.

Errors are the claude_channel ones, so a caller that handled
ask_claude_with_image handles this unchanged:
  ClaudeNotConnected        no login and no fallback (main.py: 409)
  ClaudeBusy                a run already in flight, or no free slot (429)
  ClaudeChannelUnavailable  the broker isn't running, or an operator has no
                            fallback to run on
  ClaudeChannelError        timeout, or the model returned no usable result
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

from . import claude_tenants as ct
from .claude_channel import (
    DEFAULT_TIMEOUT_S,
    ClaudeBusy,
    ClaudeChannelError,
    ClaudeChannelUnavailable,
    ClaudeNotConnected,
)

logger = logging.getLogger(__name__)

# Model IDs matching scripts/claude-tenant-broker.py ALLOWED_MODELS.
MODEL_HAIKU = "claude-haiku-5-5"
MODEL_SONNET = "claude-sonnet-5-5"
MODEL_OPUS = "claude-opus-5-5"


def _operator(user_id: int) -> bool:
    try:
        from .claude_channel import is_operator_user
        return is_operator_user(user_id)
    except Exception:
        return False


async def extract_with_images(
    prompt: str,
    images: list[tuple[bytes, str]],
    *,
    user_id: int,
    timeout_ms: Optional[int] = None,
    format_hint: Optional[str] = None,
    feature: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Have `user_id`'s tool-less Claude read `images` and answer `prompt`.

    `images` is [(bytes, media_type), ...], in page order. `prompt` says what
    to extract and in what shape; `format_hint` is appended to the system
    prompt as the output format. There is no reply tool, so don't pass a hint
    that mentions one. Returns the model's final message as text, the same
    thing ask_claude_with_image returns. `feature` names the caller for cost
    accounting (HUD-38), e.g. "lab_extract"."""
    if user_id is None:
        raise ValueError("extract_with_images needs the user_id of the person asking")
    if not images:
        raise ValueError("extract_with_images needs at least one image")
    uid = int(user_id)
    content = [ct.image_block(b, m) for b, m in images]
    content.append({"type": "text", "text": prompt.strip()})
    return await _extract(uid, content, timeout_ms=timeout_ms, format_hint=format_hint,
                          feature=feature, model=model)


_END_OF_DATA = re.compile(r"<\s*/\s*data\s*>", re.IGNORECASE)


async def extract_text(
    prompt: str,
    data: str,
    *,
    user_id: int,
    timeout_ms: Optional[int] = None,
    format_hint: Optional[str] = None,
    feature: Optional[str] = None,
    system: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Have `user_id`'s tool-less Claude read untrusted `data` (text) and
    answer `prompt`. The same run as extract_with_images: mode "extract", no
    MCP server, no token, one turn; only the system prompt is the text one
    (ct.EXTRACT_TEXT_SYSTEM), and `data` is fenced so the model can tell the
    request from what it reads. HUD-135 uses it for a typed workout.
    `system` replaces the text system prompt for a request that analyzes
    rather than transcribes (ct.EXTRACT_ANALYSIS_SYSTEM); the mode, and so
    the absence of tools, does not change with it."""
    if user_id is None:
        raise ValueError("extract_text needs the user_id of the person asking")
    # A closing marker inside the data would end the fence early, in any case
    # or spacing the model might still read as one ("</DATA>", "</data >").
    fenced = _END_OF_DATA.sub("[/data]", data or "")
    content = [{"type": "text", "text": f"{prompt.strip()}\n\n<data>\n{fenced}\n</data>"}]
    return await _extract(int(user_id), content, timeout_ms=timeout_ms,
                          format_hint=format_hint, feature=feature,
                          system=system or ct.EXTRACT_TEXT_SYSTEM, model=model)


async def _extract(uid: int, content: list[dict], *, timeout_ms: Optional[int],
                   format_hint: Optional[str], feature: Optional[str],
                   system: Optional[str] = None, model: Optional[str] = None) -> str:
    timeout_s = (timeout_ms / 1000.0) if timeout_ms else DEFAULT_TIMEOUT_S
    extra = {"model": model} if model else {}
    try:
        return await asyncio.to_thread(
            ct.extract_sync, uid, content, format_hint=format_hint, timeout_s=timeout_s,
            feature=feature, system=system, **extra)
    except ct.ClaudeNotConnected as e:
        if _operator(uid):
            # Operators can't connect a tenant login, so this means the shared
            # fallback is off or its token is missing or dead.
            logger.error("extract: operator %s has no tenant credentials "
                         "(TENANT_FALLBACK / CLAUDE_CODE_OAUTH_TOKEN)", uid)
            raise ClaudeChannelUnavailable(
                "Document reading isn't available: the server's shared Claude "
                "token is missing or expired.") from e
        raise ClaudeNotConnected(str(e)) from e
    except ct.TenantBrokerUnavailable as e:
        raise ClaudeChannelUnavailable(str(e)) from e
    except ct.TenantBusy as e:
        raise ClaudeBusy(str(e)) from e
    except ct.TenantRunError as e:
        raise ClaudeChannelError(str(e)) from e
