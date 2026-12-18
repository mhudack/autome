"""Backend client for the webui Claude-Code channel plugin.

Sends a prompt to the running Claude Code session on the same machine
(via the plugin's localhost HTTP listener) and returns Claude's reply.
The plugin holds the HTTP response open until Claude calls its `reply`
tool, so this is a synchronous-from-the-caller's-POV RPC even though
the session itself is interactive.

Throughput is bounded by the session — one prompt at a time. Suitable
for "ask the assistant" features, not high-frequency endpoints. Every
model-backed feature that needs the person's tools (onboarding's first
question, DNA insights) goes through here; untrusted input goes through
claude_extract instead. Nothing calls the Anthropic API directly.
"""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

DEFAULT_URL = os.getenv("WEBUI_CHANNEL_URL", "http://127.0.0.1:9877/ask")
DEFAULT_TOKEN_FILE = Path(os.getenv("WEBUI_CHANNEL_TOKEN_FILE", "/data/webui/channel-token"))
DEFAULT_TIMEOUT_S = float(os.getenv("WEBUI_CHANNEL_TIMEOUT_S", "120"))

# Cloudflare drops an origin connection that has produced no response within
# ~100s (error 524), and its error page carries no CORS headers — so the
# browser reports a dead connection ("Load failed" in WebKit) rather than
# whatever we were about to say. Endpoints that buffer their whole reply must
# therefore give up *inside* that window, or their real error (session offline,
# session never replied) can never reach the client. Streaming callers are
# exempt: they emit bytes immediately, which holds the connection open.
BUFFERED_TIMEOUT_CAP_MS = int(os.getenv("WEBUI_CHANNEL_BUFFERED_CAP_MS", "85000"))


def cap_buffered_timeout(timeout_ms: Optional[int]) -> int:
    """Clamp a buffered (non-streaming) caller's budget to what can still
    surface an error through Cloudflare. See BUFFERED_TIMEOUT_CAP_MS."""
    if not timeout_ms:
        return BUFFERED_TIMEOUT_CAP_MS
    return min(int(timeout_ms), BUFFERED_TIMEOUT_CAP_MS)

# Temp directory for handing images off to the Claude Code session. The
# session reads files with its Read tool, which needs a real path, so
# we drop the bytes on disk and pass the path in the prompt. /data is
# the Fly volume — claude (running as daniel) has read access there.


class ClaudeChannelError(RuntimeError):
    """Raised when the channel plugin returns a non-2xx response."""


class ClaudeChannelUnavailable(ClaudeChannelError):
    """The plugin isn't listening — Claude Code probably hasn't booted yet
    or has crashed. Caller decides whether to retry or fall back."""


class ClaudeLoginExpired(ClaudeChannelUnavailable):
    """The session's claude.ai credentials are dead. Every prompt times out
    with the session answering 'Login expired · Please run /login' instead
    of calling the reply tool — which used to surface as an opaque 504.
    (2026-08-13: the food estimator 'failed' for hours this way.)"""


CREDENTIALS_FILE = Path(os.getenv("CLAUDE_CONFIG_DIR", "/data/claude-config")) / ".credentials.json"

# The pkill -f pattern for the persistent session that scripts/claude-launch.exp
# spawns. Anchored on a bare "claude" so it can't match the expect wrapper, a
# shell or the headless `claude -p` runs, which never take this flag. The old
# 'claude --dangerously-skip' stopped matching once --model went first (HUD-550).
# scripts/life-insights-daily.sh uses the same string; devbox/test_devbox.py
# pins the two together.
SESSION_PKILL_PATTERN = "^claude .*--dangerously-skip-permissions"

LOGIN_FIX_HINT = (
    "Claude's login on the server has expired — AI features (food estimation, "
    "insights) cannot run until it is renewed. Fix: in a terminal run "
    "claude /login, choose \"Claude "
    "account with subscription\", complete the browser flow, then restart the "
    f"session with: pkill -f '{SESSION_PKILL_PATTERN}'."
)


def credentials_status() -> dict:
    """State of the claude.ai credentials the session runs on.

    states:
      ok      — token valid.
      stale   — past expiry; the runtime may still refresh it on next use,
                so not proof of death by itself.
      expired — definitively dead (expiresAt 0/absent — the observed
                broken state; refresh has failed and stopped writing).
      missing — no credentials file at all.
      unknown — file unreadable.
    """
    import json as _json
    import time as _time
    from datetime import datetime, timezone

    try:
        data = _json.loads(CREDENTIALS_FILE.read_text())
    except FileNotFoundError:
        return {"state": "missing", "expires_at": None}
    except Exception:
        return {"state": "unknown", "expires_at": None}

    exp = (data.get("claudeAiOauth") or {}).get("expiresAt") or 0
    if exp <= 0:
        return {"state": "expired", "expires_at": None}
    iso = datetime.fromtimestamp(exp / 1000, tz=timezone.utc).isoformat()
    if exp / 1000 < _time.time():
        return {"state": "stale", "expires_at": iso}
    return {"state": "ok", "expires_at": iso}
def channel_status() -> dict:
    """Whether the webui channel is actually reachable, not just whether the
    credentials look valid.

    These are different questions and `/health` was only asking the first.
    On 2026-09-01 the channel plugin had failed to start, so every AI feature
    in the app was dead — and `/health` reported `assistant: ok`, because the
    credentials file was fine. The one thing a health check exists to tell you
    was the one thing it could not see.

    A connect probe, not a prompt: opening the socket proves the plugin is
    listening, and costs nothing. Sending a prompt would tie up the session's
    single conversation slot on every health poll.
    """
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(DEFAULT_URL)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    try:
        with socket.create_connection((host, port), timeout=2):
            return {"state": "up", "url": DEFAULT_URL}
    except OSError as e:
        return {"state": "down", "url": DEFAULT_URL, "error": str(e)}


def _read_token() -> str:
    try:
        return DEFAULT_TOKEN_FILE.read_text().strip()
    except FileNotFoundError as e:
        raise ClaudeChannelUnavailable(
            f"webui channel token not found at {DEFAULT_TOKEN_FILE}; "
            "is the plugin bootstrapped (scripts/start.sh)?"
        ) from e


class ClaudeNotConnected(RuntimeError):
    """The person hasn't connected their own Claude, or its login died.
    Deliberately not a ClaudeChannelError: callers' "assistant offline"
    handling would bury it, and main.py turns it into a 409 the app shows as
    "Connect Claude in Settings"."""


class ClaudeBusy(ClaudeChannelError):
    """The person's Claude is already running a request (or every runner slot
    is taken), so this one was refused at once rather than queued. A
    ClaudeChannelError, so routes that only know that keep their existing
    mapping; routes that can say more answer 429, and main.py turns an
    uncaught one into a 429 too. Never a ClaudeChannelUnavailable: nothing is
    down."""


_operator_cache: dict[int, tuple[bool, float]] = {}


def is_operator_user(user_id: int) -> bool:
    """Whether this account is served by the operator's own session."""
    import time as _time
    hit = _operator_cache.get(user_id)
    if hit and hit[1] > _time.time():
        return hit[0]
    from ..auth.config import auth_config
    from ..database import get_db_context
    with get_db_context() as conn:
        row = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone()
    ok = bool(row) and auth_config.is_operator(row["email"])
    _operator_cache[user_id] = (ok, _time.time() + 300)
    return ok


async def _ask_tenant(user_id: int, content: list, system_hint: Optional[str],
                      timeout_ms: Optional[int], feature: Optional[str] = None) -> str:
    from . import claude_tenants as ct
    try:
        return await ct.run(user_id, content, system_hint=system_hint,
                            timeout_s=(timeout_ms / 1000.0) if timeout_ms else DEFAULT_TIMEOUT_S,
                            feature=feature)
    except ct.ClaudeNotConnected as e:
        raise ClaudeNotConnected(str(e)) from e
    except ct.TenantBrokerUnavailable as e:
        raise ClaudeChannelUnavailable(str(e)) from e
    except ct.TenantBusy as e:
        raise ClaudeBusy(str(e)) from e
    except ct.TenantRunError as e:
        raise ClaudeChannelError(str(e)) from e


async def ask_claude(
    prompt: str,
    *,
    user_id: int,
    system_hint: Optional[str] = None,
    timeout_ms: Optional[int] = None,
    request_id: Optional[str] = None,
    feature: Optional[str] = None,
) -> str:
    """Ask `user_id`'s Claude. The operator's goes to the server session
    (Daniel); everyone else's to their own Claude (services/claude_tenants).

    `user_id` is required and has no default on purpose: a call that forgot
    to say whose request it was used to land in the operator's session, with
    his tools and his data, whoever had asked.

    `feature` names the caller for cost accounting (HUD-38): a short
    lowercase identifier such as "onboarding" or "dna_insights"."""
    if user_id is None:
        raise ValueError("ask_claude needs the user_id of the person asking")
    if not is_operator_user(int(user_id)):
        return await _ask_tenant(int(user_id), [{"type": "text", "text": prompt}],
                                 system_hint, timeout_ms, feature=feature)
    import time as _time
    started, ok = _time.monotonic(), False
    try:
        reply = await _ask_session(prompt, system_hint=system_hint,
                                   timeout_ms=timeout_ms, request_id=request_id)
        ok = True
        return reply
    except (ClaudeLoginExpired, ClaudeChannelUnavailable):
        started = None   # refused before the session did anything
        raise
    finally:
        if started is not None:
            _record_session(int(user_id), feature, ok, _time.monotonic() - started)


def _record_session(user_id: int, feature: Optional[str], ok: bool, elapsed_s: float) -> None:
    """The operator's session runs on the server's subscription; the channel
    reports no token counts, so the record is the call and its wall time."""
    try:
        from . import usage
        meta = {"path": "operator_session", "billing": "server", "ok": ok,
                "wall_ms": int(max(0.0, elapsed_s) * 1000)}
        if feature:
            meta["feature"] = feature
        usage.record(user_id, "ai", 1, meta=meta)
    except Exception:  # noqa: BLE001
        pass


async def _ask_session(
    prompt: str,
    *,
    system_hint: Optional[str] = None,
    timeout_ms: Optional[int] = None,
    request_id: Optional[str] = None,
) -> str:
    """Send `prompt` into the running Claude Code session and return the
    reply text Claude posted via its `reply` tool.

    `system_hint` is a short instruction the plugin slots into the
    inbound meta block — e.g. "respond with one JSON object only". Use
    it instead of stuffing format constraints into `prompt`, so the
    main prompt reads naturally to Claude.

    Raises:
        ClaudeChannelUnavailable: token file missing / plugin not up.
        ClaudeChannelError: non-2xx from the plugin (504 on timeout,
            502 on delivery failure, 409 on duplicate request_id).
    """
    # Refuse fast on definitively-dead credentials rather than burning the
    # caller's whole timeout on a prompt the session can only answer with
    # "Login expired". Merely-stale creds still get an attempt — the
    # runtime refreshes on use.
    cred = credentials_status()
    if cred["state"] in ("expired", "missing"):
        logger.error("webui channel refused: credentials %s", cred["state"])
        raise ClaudeLoginExpired(LOGIN_FIX_HINT)

    token = _read_token()
    rid = request_id or str(uuid.uuid4())
    body: dict = {"prompt": prompt, "request_id": rid}
    if system_hint:
        body["system_hint"] = system_hint
    if timeout_ms is not None:
        body["timeout_ms"] = int(timeout_ms)
    http_timeout = (timeout_ms / 1000.0 + 5.0) if timeout_ms else DEFAULT_TIMEOUT_S

    try:
        async with httpx.AsyncClient(timeout=http_timeout) as client:
            res = await client.post(
                DEFAULT_URL,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.ConnectError as e:
        raise ClaudeChannelUnavailable(f"webui channel not reachable at {DEFAULT_URL}: {e}") from e

    if res.status_code >= 400:
        # Plugin returns JSON {ok, error, request_id} for its own errors;
        # surface the message rather than the raw status.
        try:
            payload = res.json()
            msg = payload.get("error") or res.text
        except Exception:
            msg = res.text
        logger.warning("webui channel %d: %s (request_id=%s)", res.status_code, msg, rid)
        # A timeout with stale credentials is almost certainly the login-
        # expired state mid-decay: the pre-check only refuses on the
        # definitive signature, so name the real cause here.
        if res.status_code == 504 and credentials_status()["state"] != "ok":
            raise ClaudeLoginExpired(LOGIN_FIX_HINT)
        raise ClaudeChannelError(f"channel {res.status_code}: {msg}")

    payload = res.json()
    if not payload.get("ok"):
        raise ClaudeChannelError(f"channel returned ok=false: {payload}")
    return str(payload.get("reply", ""))




# ask_claude_with_image was removed in HUD-69. A user-supplied image is
# untrusted input: it is read by claude_extract.extract_with_images (no MCP
# token, no tools, one turn, never the operator session), not by a Claude
# that has tools. backend/routers/test_image_reads_tool_less.py guards it.
