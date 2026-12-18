"""MCP Streamable HTTP endpoint with bearer token authentication.

Implements the MCP Streamable HTTP transport:
- POST: JSON-RPC messages, responds with SSE (text/event-stream) or JSON
- GET: SSE stream for server-initiated notifications
- DELETE: Session cleanup

All tool definitions, schemas, MCP 2025 annotations, feature/privacy gates,
and validation live in `backend.mcp_tools` as a single source of truth.
"""

import asyncio
import contextvars as _contextvars
import functools as _functools
import json
import logging
import secrets
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor as _ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

logger = logging.getLogger(__name__)

from ..auth.dependencies import User, get_mcp_user  # noqa: E402

# Add mcp_server to path so dna_server caller-context helpers and underlying
# tool implementations can be imported cleanly.
mcp_server_path = Path(__file__).parent.parent.parent / "mcp_server"
if str(mcp_server_path) not in sys.path:
    sys.path.insert(0, str(mcp_server_path))

from dna_server import (  # noqa: E402
    reset_caller_client,
    reset_caller_email,
    set_caller_client,
    set_caller_email,
)

from ..mcp_tools import (  # noqa: E402
    GLP1_TOOLS,
    GRATITUDE_TOOLS,
    HABITS_TOOLS,
    MCP_INSTRUCTIONS,
    MIKE_ONLY_TOOLS,
    PRIVATE_TOOLS,
    RECOMMENDATION_TOOLS,
    SET_EDIT_TOOLS,
    TOOL_DESCRIPTIONS,
    TOOL_SPECS,
    TOOLS,
    WIKI_WRITE_TOOLS,
)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


class MCPRequest(BaseModel):
    """JSON-RPC 2.0 request."""
    jsonrpc: str = "2.0"
    id: Optional[int | str] = None
    method: str
    params: Optional[dict] = None


def create_response(id: Any, result: Any) -> dict:
    """Create a JSON-RPC success response."""
    return {
        "jsonrpc": "2.0",
        "id": id,
        "result": result,
    }


def _www_authenticate(request: Request) -> str:
    """WWW-Authenticate value per MCP auth spec (2025-06-18): a bare 401
    must point at the protected-resource metadata so clients can discover
    the authorization server without guessing."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.url.netloc)
    return (
        f'Bearer resource_metadata='
        f'"{proto}://{host}/.well-known/oauth-protected-resource/api/mcp"'
    )


def create_error(id: Any, code: int, message: str) -> dict:
    """Create a JSON-RPC error response."""
    return {
        "jsonrpc": "2.0",
        "id": id,
        "error": {
            "code": code,
            "message": message,
        },
    }


# Active SSE sessions for old-style SSE transport (session_id -> (owner email, asyncio.Queue)).
# The owner is half of the key so an authenticated caller who learns another
# session's id cannot post into that stream (tenancy audit, finding 12).
_sse_sessions: dict[str, tuple[str, asyncio.Queue]] = {}


# MCP SSE clients (e.g. Claude Code / Anthropic SDK) reject single SSE events
# above 16 MiB (16,777,216 bytes) and drop the transport. Keep a hard 12 MiB
# server-side ceiling so no oversized tool response can wedge a connection.
_SSE_MAX_BYTES = 12 * 1024 * 1024


def _format_sse(data: dict, event: str = "message") -> str:
    """Format a dict as an SSE event, shedding trailing images (and truncating
    text only as a last resort) so no single event can exceed _SSE_MAX_BYTES."""
    raw = f"event: {event}\ndata: {json.dumps(data)}\n\n"
    if len(raw.encode("utf-8")) <= _SSE_MAX_BYTES:
        return raw

    res = data.get("result")
    content = res.get("content") if isinstance(res, dict) else None
    if isinstance(content, list):
        trimmed = [dict(c) if isinstance(c, dict) else c for c in content]
        omitted_images = 0
        # 1. Drop trailing inline image blocks first until under the ceiling.
        while len(raw.encode("utf-8")) > _SSE_MAX_BYTES:
            img_idx = next(
                (i for i in range(len(trimmed) - 1, -1, -1)
                 if isinstance(trimmed[i], dict) and trimmed[i].get("type") == "image"),
                None,
            )
            if img_idx is None:
                break
            trimmed.pop(img_idx)
            omitted_images += 1
            candidate = {**data, "result": {**res, "content": trimmed}}
            raw = f"event: {event}\ndata: {json.dumps(candidate)}\n\n"

        if omitted_images:
            note = (
                f"\n\n[Note: {omitted_images} inline image(s) omitted to stay under the "
                "MCP SSE event size limit; fetch a single date or specific photo IDs to view them.]"
            )
            for item in trimmed:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    item["text"] = item["text"] + note
                    break
            else:
                trimmed.insert(0, {"type": "text", "text": note.strip()})
            candidate = {**data, "result": {**res, "content": trimmed}}
            raw = f"event: {event}\ndata: {json.dumps(candidate)}\n\n"

        # 2. Last resort: truncate oversized text blocks so SSE never disconnects.
        if len(raw.encode("utf-8")) > _SSE_MAX_BYTES:
            suffix = "\n\n[truncated: response exceeded MCP SSE size limit]"
            budget = max(1024, _SSE_MAX_BYTES - 4096)
            for item in trimmed:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    text_bytes = item["text"].encode("utf-8")
                    if len(text_bytes) > budget:
                        item["text"] = text_bytes[:budget].decode("utf-8", errors="ignore") + suffix
                    budget = max(256, budget // 2)
            candidate = {**data, "result": {**res, "content": trimmed}}
            raw = f"event: {event}\ndata: {json.dumps(candidate)}\n\n"

        logger.warning(
            "MCP SSE payload trimmed to %d bytes (omitted_images=%d)",
            len(raw.encode("utf-8")), omitted_images,
        )
    return raw


def _is_notification(body: dict) -> bool:
    """Check if a JSON-RPC message is a notification (no id field)."""
    return "id" not in body


# ─── MCP analytics ────────────────────────────────────────────────────
#
# PostHog's MCP analytics events ($mcp_initialize, $mcp_tools_list,
# $mcp_tool_call) sent without parameter values or response contents (which
# are health records). Keyed by analytics id (HUD-125).

_mcp_client: dict[str, tuple[str, str]] = {}


def _mcp_event(email: str, user_id: Optional[int], event: str, props: dict) -> None:
    from ..services import analytics
    name, version = _mcp_client.get((email or "").lower(), ("unknown", ""))
    analytics.capture_user(user_id, event, {
        "$mcp_client_name": name, "$mcp_client_version": version, **props,
    })


async def _gratitude_on(caller_user_id: Optional[int]) -> bool:
    """The caller's own gratitude.enabled. Any failure is off."""
    if not caller_user_id:
        return False
    from starlette.concurrency import run_in_threadpool

    def read():
        from ..database import get_db_context
        from ..services.gratitude import enabled
        with get_db_context() as conn:
            return enabled(conn, caller_user_id)

    try:
        return bool(await run_in_threadpool(read))
    except Exception:  # noqa: BLE001
        return False


async def _habits_off(caller_user_id: Optional[int]) -> bool:
    """True only when the caller's habits.enabled is JSON false."""
    if not caller_user_id:
        return False
    from starlette.concurrency import run_in_threadpool

    def read():
        from ..database import get_db_context
        from ..services.habits_pref import habits_off
        with get_db_context() as conn:
            return habits_off(conn, caller_user_id)

    try:
        return bool(await run_in_threadpool(read))
    except Exception:  # noqa: BLE001
        return False


async def _glp1_on(caller_user_id: Optional[int]) -> bool:
    """The caller's own glp1.enabled. Any failure is off."""
    if not caller_user_id:
        return False
    from starlette.concurrency import run_in_threadpool

    def read():
        from ..database import get_db_context
        from ..services.glp1.store import enabled
        with get_db_context() as conn:
            return enabled(conn, caller_user_id)

    try:
        return bool(await run_in_threadpool(read))
    except Exception:  # noqa: BLE001
        return False


_DEFAULT_GRATITUDE_ON = _gratitude_on
_DEFAULT_HABITS_OFF = _habits_off
_DEFAULT_GLP1_ON = _glp1_on


def _decode_pref_val(raw):
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    return raw


async def _user_tool_prefs(user_id: Optional[int]) -> tuple[bool, bool, bool]:
    """Read (glp1_on, gratitude_on, habits_off) in ONE DB query (HUD-536).
    Fail-closed on error: glp1_on=False, gratitude_on=False, habits_off=False."""
    if not user_id:
        return False, False, False
    from starlette.concurrency import run_in_threadpool

    def read():
        from ..database import get_db_context
        with get_db_context() as conn:
            rows = conn.execute(
                "SELECT key, value FROM user_preferences "
                "WHERE user_id = %s AND key IN ('glp1.enabled', 'gratitude.enabled', 'habits.enabled')",
                (user_id,),
            ).fetchall()
        vals = {r["key"]: _decode_pref_val(r["value"]) for r in rows}
        return (
            vals.get("glp1.enabled") is True,
            vals.get("gratitude.enabled") is True,
            vals.get("habits.enabled") is False,
        )

    try:
        return await run_in_threadpool(read)
    except Exception:  # noqa: BLE001
        return False, False, False


# ─── Off the event loop (HUD-56) ──────────────────────────────────────
#
# Tools and post-call bookkeeping are blocking database work. They run on ONE
# dedicated worker thread so dna_server's shared Postgres connection never
# interleaves transactions while freeing FastAPI's event loop.

_TOOL_WORKER = _ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-tool")
# HUD-536: run_sql_query never touches dna_server's shared `_pg_conn` — it runs
# on its own per-user `hh_reader_<uid>` connection (up to 30s timeout). Give it
# a dedicated bounded pool so slow ad-hoc SQL queries never head-of-line block
# other MCP tools or users.
_SQL_WORKER = _ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-sql")
# HUD-505: R2 download + ffmpeg keyframe extraction run on a separate small
# bounded pool so large clips never block other tenants' DB-backed MCP tools
# while bounding concurrent /tmp clip storage (<= 2 * 250 MB).
_VIDEO_WORKER = _ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp-video")


async def _on_tool_worker(fn, *args, **kwargs):
    """Run `fn` on the single tool thread, in a copy of this context."""
    ctx = _contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(
        _TOOL_WORKER, _functools.partial(ctx.run, fn, *args, **kwargs),
    )


async def _on_sql_worker(fn, *args, **kwargs):
    """Run `run_sql_query` on the dedicated SQL reader pool, preserving contextvars."""
    ctx = _contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(
        _SQL_WORKER, _functools.partial(ctx.run, fn, *args, **kwargs),
    )


async def _on_video_worker(fn, *args, **kwargs):
    """Run R2 download / ffmpeg frame extraction off `_TOOL_WORKER`."""
    ctx = _contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(
        _VIDEO_WORKER, _functools.partial(ctx.run, fn, *args, **kwargs),
    )


def _note_ai_client(caller_user_id: Optional[int], jti: Optional[str], name) -> None:
    """ai_connected bookkeeping for an initialize. Never raises."""
    try:
        from ..services import activation, funnel
        funnel.ai_client_seen(caller_user_id, activation.client_for(jti, name))
    except Exception:
        logger.debug("ai client not recorded", exc_info=True)


async def _mike_only_on(caller_email: Optional[str], caller_user_id: Optional[int]) -> bool:
    if not caller_email:
        return False
    from starlette.concurrency import run_in_threadpool
    from ..auth.config import auth_config
    from ..services.analytics import MIKE_ONLY, feature_enabled
    try:
        return bool(await run_in_threadpool(
            feature_enabled, caller_user_id, MIKE_ONLY,
            is_operator=auth_config.is_operator(caller_email),
        ))
    except Exception:  # noqa: BLE001 — a flag lookup failure hides the tools
        return False


async def handle_request(
    body: dict,
    caller_email: str,
    caller_user_id: Optional[int] = None,
    ctx: Optional[dict] = None,
) -> Optional[dict]:
    """Handle a single JSON-RPC request on behalf of `caller_email`.

    `caller_email` is required so a dispatch with no caller is a TypeError
    rather than silently falling back to an operator identity.
    """
    # Tools removed in v2 whose names still reveal private features if called by a stale client.
    _LEGACY_PRIVATE_TOOLS = frozenset({
        "get_glp1_log",
        "log_glp1_dose",
        "log_glp1_symptom",
        "get_gratitude_entries",
    })

    ctx = ctx or {}
    request_id = body.get("id")
    method = body.get("method")
    raw_params = body.get("params")
    if raw_params is None:
        params = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return create_error(request_id, -32602, "Invalid params: expected object")

    if not method:
        return create_error(request_id, -32600, "Invalid request: method required")

    if method == "initialize":
        SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[-1]
        info = params.get("clientInfo") or {}
        _mcp_client[(caller_email or "").lower()] = (
            str(info.get("name") or "unknown")[:80], str(info.get("version") or "")[:40],
        )
        _mcp_event(caller_email, caller_user_id, "$mcp_initialize", {"$mcp_protocol_version": version})
        await asyncio.to_thread(_note_ai_client, caller_user_id, ctx.get("jti"), info.get("name"))
        return create_response(request_id, {
            "protocolVersion": version,
            "serverInfo": {
                "name": "Autome",
                "version": "2.0.0",
            },
            "capabilities": {
                "tools": {},
            },
            "instructions": MCP_INSTRUCTIONS,
        })

    elif method == "notifications/initialized":
        return None

    elif method == "ping":
        return create_response(request_id, {})

    elif method == "tools/list":
        tools = []
        if (
            _glp1_on is _DEFAULT_GLP1_ON
            and _gratitude_on is _DEFAULT_GRATITUDE_ON
            and _habits_off is _DEFAULT_HABITS_OFF
        ):
            mike_only, (glp1_on, gratitude_on, habits_off) = await asyncio.gather(
                _mike_only_on(caller_email, caller_user_id),
                _user_tool_prefs(caller_user_id),
            )
        else:
            mike_only, glp1_on, gratitude_on, habits_off = await asyncio.gather(
                _mike_only_on(caller_email, caller_user_id),
                _glp1_on(caller_user_id),
                _gratitude_on(caller_user_id),
                _habits_off(caller_user_id),
            )
        for name, desc in TOOL_DESCRIPTIONS.items():
            if name in MIKE_ONLY_TOOLS and not mike_only:
                continue
            if name in GLP1_TOOLS and not glp1_on:
                continue
            if name in GRATITUDE_TOOLS and not gratitude_on:
                continue
            if name in HABITS_TOOLS and habits_off:
                continue
            entry = {
                "name": name,
                "description": desc["description"],
                "inputSchema": desc["inputSchema"],
            }
            if "annotations" in desc:
                entry["annotations"] = desc["annotations"]
            tools.append(entry)
        _mcp_event(caller_email, caller_user_id, "$mcp_tools_list",
                   {"$mcp_tool_count": sum(1 for t in tools if t["name"] not in PRIVATE_TOOLS)})
        return create_response(request_id, {"tools": tools})

    elif method == "tools/call":
        tool_name = params.get("name")
        raw_args = params.get("arguments")
        if raw_args is None:
            tool_args = {}
        elif isinstance(raw_args, dict):
            tool_args = raw_args
        else:
            return create_error(request_id, -32602, "Invalid params: arguments must be an object")

        if tool_name not in TOOLS or (
            tool_name in MIKE_ONLY_TOOLS and not await _mike_only_on(caller_email, caller_user_id)
        ) or (
            tool_name in GLP1_TOOLS and not await _glp1_on(caller_user_id)
        ) or (
            tool_name in GRATITUDE_TOOLS and not await _gratitude_on(caller_user_id)
        ) or (
            tool_name in HABITS_TOOLS and await _habits_off(caller_user_id)
        ):
            if tool_name not in PRIVATE_TOOLS and tool_name not in _LEGACY_PRIVATE_TOOLS:
                _mcp_event(caller_email, caller_user_id, "$mcp_unknown_tool",
                           {"$mcp_tool_name": str(tool_name)[:100]})
            return create_error(request_id, -32601, f"Unknown tool: {tool_name}")

        started = time.monotonic()

        def after(result):
            from ..services import activation
            return activation.record_call(
                caller_user_id, tool_name, tool_args, result,
                jti=ctx.get("jti"), session_id=ctx.get("session_id"),
                initialize_name=_mcp_client.get((caller_email or "").lower(), ("", ""))[0],
            )

        if tool_name == "get_workout_video":
            response = await _handle_workout_video_tool(
                request_id, tool_args, caller_email, caller_user_id,
                after=after,
            )
        elif tool_name == "run_sql_query":
            response = await _on_sql_worker(
                _call_tool, request_id, tool_name, tool_args, caller_email, caller_user_id,
                after=None if tool_name in PRIVATE_TOOLS else after,
            )
        else:
            response = await _on_tool_worker(
                _call_tool, request_id, tool_name, tool_args, caller_email, caller_user_id,
                after=None if tool_name in PRIVATE_TOOLS else after,
            )
        is_error = "error" in response or bool((response.get("result") or {}).get("isError"))
        try:
            size = len(json.dumps(response.get("result") or {}))
        except Exception:
            size = None
        if tool_name in PRIVATE_TOOLS:
            return response
        _mcp_event(caller_email, caller_user_id, "$mcp_tool_call", {
            "$mcp_tool_name": tool_name,
            "$mcp_duration_ms": round((time.monotonic() - started) * 1000),
            "$mcp_is_error": is_error,
            "$mcp_parameter_names": sorted(tool_args) if isinstance(tool_args, dict) else [],
            "$mcp_response_bytes": size,
        })
        return response

    else:
        return create_error(request_id, -32601, f"Unknown method: {method}")


async def _handle_workout_video_tool(
    request_id,
    tool_args: dict,
    caller_email: str,
    caller_user_id: Optional[int],
    after=None,
) -> dict:
    """Rate-limited, two-phase execution for get_workout_video (HUD-505).

    Phase 1 validates via Pydantic and fetches the DB row on `_TOOL_WORKER`
    (~5 ms, then closes the DB connection). Phase 2 downloads from R2 and runs
    `ffmpeg` on `_VIDEO_WORKER` so heavy clips never starve `_TOOL_WORKER`.
    """
    from pydantic import ValidationError
    from ..mcp_tools import TOOL_SPECS
    from ..mcp_tools.registry import _format_validation_error
    from ..middleware.rate_limit import hit_user
    import dna_server as _ds

    if caller_user_id is not None:
        allowed, retry_after = hit_user(caller_user_id, "MCP", "get_workout_video")
        if not allowed:
            return create_response(request_id, {
                "content": [{
                    "type": "text",
                    "text": f"Error: rate limit exceeded for get_workout_video; retry in {retry_after}s.",
                }],
                "isError": True,
            })

    spec = TOOL_SPECS["get_workout_video"]
    try:
        validated = spec.args_model.model_validate(tool_args or {})
    except ValidationError as exc:
        return create_response(request_id, {
            "content": [{"type": "text", "text": _format_validation_error(exc)}],
            "isError": True,
        })

    def _phase1_lookup():
        token = set_caller_email(caller_email, caller_user_id)
        client_token = set_caller_client(_mcp_client.get((caller_email or "").lower(), ("", ""))[0] or None)
        try:
            lookup_res = _ds.lookup_workout_video(
                video_id=validated.video_id,
                frames=validated.frames,
                start_seconds=validated.start_seconds,
                end_seconds=validated.end_seconds,
            )
            dv = _ds._data_version() if not isinstance(lookup_res, str) else None
            return lookup_res, dv
        finally:
            reset_caller_client(client_token)
            reset_caller_email(token)

    try:
        lookup, dv = await _on_tool_worker(_phase1_lookup)
        if isinstance(lookup, str):
            return create_response(request_id, {
                "content": [{"type": "text", "text": lookup}],
                "isError": lookup.startswith("Error:"),
            })

        result = await _on_video_worker(_ds.render_workout_video, lookup)

        if isinstance(result, list) and result and hasattr(result[0], "model_dump"):
            content = [
                c.model_dump(mode="json", by_alias=True, exclude_none=True)
                for c in result
            ]
            meta_obj: dict[str, Any] = {}
            if content and content[0].get("type") == "text":
                try:
                    parsed_meta = json.loads(content[0].get("text", "{}"))
                    if isinstance(parsed_meta, dict):
                        if dv:
                            parsed_meta.update(dv)
                        content[0]["text"] = json.dumps(parsed_meta, indent=2, default=str)
                        meta_obj = parsed_meta
                except Exception:
                    meta_obj = {}
            if after is not None:
                try:
                    await _on_tool_worker(after, meta_obj)
                except Exception:
                    pass
            return create_response(request_id, {"content": content})

        if isinstance(result, str):
            try:
                parsed = json.loads(result)
            except json.JSONDecodeError:
                parsed = result
        else:
            parsed = result

        is_tool_error = isinstance(parsed, str) and parsed.startswith("Error:")
        if not is_tool_error and isinstance(parsed, dict) and dv:
            parsed.update(dv)
        note = None
        if after is not None and not is_tool_error:
            try:
                note = await _on_tool_worker(after, parsed)
            except Exception:
                note = None

        content = [{
            "type": "text",
            "text": json.dumps(parsed, indent=2) if isinstance(parsed, (dict, list)) else str(parsed),
        }]
        if isinstance(note, str):
            content.append({"type": "text", "text": note})
        payload: dict[str, Any] = {"content": content}
        if is_tool_error:
            payload["isError"] = True
        return create_response(request_id, payload)
    except Exception as e:
        logger.error("MCP tool error for get_workout_video: %s\n%s", e, traceback.format_exc())
        from ..services.secret_scrub import scrub_text
        return create_error(request_id, -32603, f"Tool error: {scrub_text(str(e))}")


def _call_tool(
    request_id,
    tool_name: str,
    tool_args: dict,
    caller_email: str,
    caller_user_id: Optional[int],
    after=None,
) -> dict:
    """Run one tool as the caller and wrap its result as a JSON-RPC response."""
    try:
        token = set_caller_email(caller_email, caller_user_id)
        client_token = set_caller_client(_mcp_client.get((caller_email or "").lower(), ("", ""))[0] or None)
        try:
            result = TOOLS[tool_name](**(tool_args or {}))
        finally:
            reset_caller_client(client_token)
            reset_caller_email(token)

        # Preserve direct MCP content lists (e.g. inline images from diary/wiki/photos).
        if isinstance(result, list) and result and hasattr(result[0], "model_dump"):
            content = [
                c.model_dump(mode="json", by_alias=True, exclude_none=True)
                for c in result
            ]
            return create_response(request_id, {"content": content})

        if isinstance(result, str):
            try:
                result = json.loads(result)
            except json.JSONDecodeError:
                pass

        is_tool_error = isinstance(result, str) and result.startswith("Error:")

        note = None
        if after is not None and not is_tool_error:
            try:
                note = after(result)
            except Exception:
                note = None

        content = [{
            "type": "text",
            "text": json.dumps(result, indent=2) if isinstance(result, (dict, list)) else str(result),
        }]
        if isinstance(note, str):
            content.append({"type": "text", "text": note})
        payload: dict[str, Any] = {"content": content}
        if is_tool_error:
            payload["isError"] = True
        return create_response(request_id, payload)
    except Exception as e:
        if tool_name in GRATITUDE_TOOLS:
            logger.error("MCP tool error for %s: %s", tool_name, type(e).__name__)
            return create_error(request_id, -32603, "Tool error: the gratitude journal could not be read.")
        if tool_name in RECOMMENDATION_TOOLS:
            logger.error("MCP tool error for %s: %s", tool_name, type(e).__name__)
            return create_error(request_id, -32603, "Tool error: the recommendations list could not be read or written.")
        if tool_name in GLP1_TOOLS:
            logger.error("MCP tool error for %s: %s", tool_name, type(e).__name__)
            return create_error(request_id, -32603, "Tool error: the GLP-1 log could not be read or written.")
        if tool_name in SET_EDIT_TOOLS:
            logger.error("MCP tool error for %s: %s", tool_name, type(e).__name__)
            return create_error(request_id, -32603, "Tool error: the workout could not be changed.")
        if tool_name in WIKI_WRITE_TOOLS:
            logger.error("MCP tool error for %s: %s", tool_name, type(e).__name__)
            return create_error(request_id, -32603, "Tool error: the wiki could not be written.")
        logger.error(f"MCP tool error for {tool_name}: {e}\n{traceback.format_exc()}")
        from ..services.secret_scrub import scrub_text
        return create_error(request_id, -32603, f"Tool error: {scrub_text(str(e))}")


def _answer_ctx(request: Request, sse_session_id: Optional[str] = None) -> dict:
    """The token's jti and the MCP session id for activation grouping."""
    jti = None
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        try:
            from ..auth.token_manager import token_manager
            payload = token_manager.decode_token(auth.split(" ", 1)[1].strip())
            jti = getattr(payload, "jti", None) if payload else None
        except Exception:
            jti = None
    return {"jti": jti, "session_id": request.headers.get("mcp-session-id") or sse_session_id}


@router.post("")
async def mcp_post(
    request: Request,
    user: User = Depends(get_mcp_user),
):
    """MCP POST endpoint (SSE transport with ?sessionId= or Streamable HTTP)."""
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Bearer token required",
            headers={"WWW-Authenticate": _www_authenticate(request)},
        )

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            content=create_error(None, -32700, "Parse error"),
            status_code=400,
        )

    sse_session_id = request.query_params.get("sessionId")
    ctx = _answer_ctx(request, sse_session_id)
    if sse_session_id and sse_session_id in _sse_sessions:
        owner, queue = _sse_sessions[sse_session_id]
        if owner != user.email:
            logger.warning("MCP: user %s posted to another person's SSE session", user.user_id)
            raise HTTPException(status_code=404, detail="Unknown session")
        if isinstance(body, list):
            for req in body:
                response = await handle_request(req, user.email, user.user_id, ctx=ctx)
                if response:
                    await queue.put(response)
        else:
            response = await handle_request(body, user.email, user.user_id, ctx=ctx)
            if response:
                await queue.put(response)
        return Response(status_code=202)

    accept = request.headers.get("accept", "")
    wants_sse = "text/event-stream" in accept
    session_id = request.headers.get("mcp-session-id")

    if isinstance(body, list):
        all_notifications = all(_is_notification(req) for req in body)
        if all_notifications:
            for req in body:
                await handle_request(req, user.email, user.user_id, ctx=ctx)
            return Response(status_code=202)

        responses = []
        for req in body:
            response = await handle_request(req, user.email, user.user_id, ctx=ctx)
            if response:
                responses.append(response)

        for req in body:
            if req.get("method") == "initialize":
                session_id = secrets.token_hex(16)
                break

        result = responses
    else:
        if _is_notification(body):
            await handle_request(body, user.email, user.user_id, ctx=ctx)
            return Response(status_code=202)

        result = await handle_request(body, user.email, user.user_id, ctx=ctx)

        if body.get("method") == "initialize":
            session_id = secrets.token_hex(16)

    headers = {}
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    if wants_sse:
        async def generate():
            if isinstance(result, list):
                for item in result:
                    yield _format_sse(item)
            else:
                yield _format_sse(result)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={**headers, "Cache-Control": "no-cache"},
        )
    else:
        return JSONResponse(content=result, headers=headers)


@router.get("")
async def mcp_sse_stream(
    request: Request,
    user: User = Depends(get_mcp_user),
):
    """MCP GET endpoint (old SSE transport or Streamable HTTP notification stream)."""
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Bearer token required",
            headers={"WWW-Authenticate": _www_authenticate(request)},
        )

    session_id = request.headers.get("mcp-session-id")
    protocol_version = request.headers.get("mcp-protocol-version")

    if session_id or protocol_version:
        # Per MCP Streamable HTTP spec (2025-03-26 / 2025-06-18), a server that
        # does not push server-initiated notifications over GET returns 405
        # Method Not Allowed instead of holding an idle keepalive stream open
        # that breaks on deploys/reloads.
        return Response(status_code=405, headers={"Allow": "POST, DELETE"})

    session_id = secrets.token_hex(16)
    queue: asyncio.Queue = asyncio.Queue()
    _sse_sessions[session_id] = (user.email, queue)

    async def generate_sse():
        try:
            endpoint_url = f"/api/mcp?sessionId={session_id}"
            yield f"event: endpoint\ndata: {endpoint_url}\n\n"

            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=30)
                    yield _format_sse(msg)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            _sse_sessions.pop(session_id, None)

    return StreamingResponse(
        generate_sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


@router.delete("")
async def mcp_delete_session(
    request: Request,
    user: User = Depends(get_mcp_user),
):
    """MCP DELETE endpoint. Closes a session."""
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Bearer token required",
            headers={"WWW-Authenticate": _www_authenticate(request)},
        )

    session_id = request.headers.get("mcp-session-id")
    if session_id:
        entry = _sse_sessions.get(session_id)
        if entry and entry[0] == user.email:
            _sse_sessions.pop(session_id, None)

    return Response(status_code=200)
