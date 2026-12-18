#!/usr/bin/env python3
"""Tests for MCP Streamable HTTP GET 405 handling vs. legacy SSE & 401 auth.

`python backend/routers/test_mcp_streamable_get.py`
"""

import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request  # noqa: E402

from backend.auth.dependencies import User, get_mcp_user  # noqa: E402
from backend.routers import mcp as M  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}: {detail}" if detail else name)
        print(f"  FAIL {name} {detail}")


def _app(user):
    app = FastAPI()
    app.include_router(M.router)
    app.dependency_overrides[get_mcp_user] = lambda: user
    return app


def test_unauthenticated_get_returns_401_before_405():
    client = TestClient(_app(None))
    r_sess = client.get("/api/mcp", headers={"Mcp-Session-Id": "sess-1"})
    check("unauth GET with session returns 401", r_sess.status_code == 401, str(r_sess.status_code))
    check("WWW-Authenticate present with session", "resource_metadata=" in r_sess.headers.get("www-authenticate", ""))

    r_bare = client.get("/api/mcp")
    check("unauth bare GET returns 401", r_bare.status_code == 401, str(r_bare.status_code))
    check("WWW-Authenticate present bare", "resource_metadata=" in r_bare.headers.get("www-authenticate", ""))


def test_streamable_http_get_with_session_returns_405():
    alice = User(email="alice@example.com", name="Alice", picture="", user_id=1)
    client = TestClient(_app(alice))
    r = client.get("/api/mcp", headers={"Mcp-Session-Id": "sess-1"})
    check("GET with Mcp-Session-Id returns 405", r.status_code == 405, str(r.status_code))
    check("Allow header lists POST, DELETE", r.headers.get("allow") == "POST, DELETE", repr(r.headers.get("allow")))
    check("Mcp-Session-Id not echoed", "mcp-session-id" not in {k.lower() for k in r.headers})


def test_streamable_http_get_with_protocol_version_returns_405():
    alice = User(email="alice@example.com", name="Alice", picture="", user_id=1)
    client = TestClient(_app(alice))
    r = client.get("/api/mcp", headers={"MCP-Protocol-Version": "2025-06-18"})
    check("GET with MCP-Protocol-Version returns 405", r.status_code == 405, str(r.status_code))
    check("Allow header lists POST, DELETE", r.headers.get("allow") == "POST, DELETE", repr(r.headers.get("allow")))


def test_legacy_sse_get_without_streamable_headers_still_streams_and_cleans_up():
    alice = User(email="alice@example.com", name="Alice", picture="", user_id=1)
    M._sse_sessions.clear()

    async def exercise():
        req = Request({"type": "http", "method": "GET", "path": "/api/mcp", "headers": []})
        resp = await M.mcp_sse_stream(req, user=alice)
        check("legacy SSE returns StreamingResponse", isinstance(resp, StreamingResponse), str(type(resp)))
        check("legacy SSE media_type is text/event-stream", resp.media_type == "text/event-stream", str(resp.media_type))
        gen = resp.body_iterator
        first_chunk = await gen.__anext__()
        text = first_chunk.decode() if isinstance(first_chunk, bytes) else first_chunk
        check("legacy SSE emits endpoint event", "event: endpoint\ndata: /api/mcp?sessionId=" in text, repr(text))
        check("legacy SSE registered session", len(M._sse_sessions) == 1, str(len(M._sse_sessions)))
        await gen.aclose()
        check("legacy SSE cleaned up session on close", len(M._sse_sessions) == 0, str(len(M._sse_sessions)))

    asyncio.run(exercise())


def _run() -> int:
    for fn in (
        test_unauthenticated_get_returns_401_before_405,
        test_streamable_http_get_with_session_returns_405,
        test_streamable_http_get_with_protocol_version_returns_405,
        test_legacy_sse_get_without_streamable_headers_still_streams_and_cleans_up,
    ):
        print(fn.__name__)
        fn()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
