"""A ceiling on request body size for routes that take JSON from the phone.

Caddy's request_body limit covers only the blood-test upload. The Apple
Health uploads (HUD-25) are JSON validated by pydantic, but FastAPI reads the
whole body before validating it, so a list cap does not stop a 2 GB body from
being read into memory. This refuses a declared Content-Length over the cap
before reading anything, and stops a chunked body once it passes the cap.

Raw ASGI, like TimeZoneMiddleware, so it wraps `receive` rather than
buffering the body itself.
"""

from __future__ import annotations

import json
from typing import Dict

# Path prefix -> max bytes. A 90-day backfill page is at most 2,000 samples,
# roughly 600 KB of JSON; 5 MB is ample and far short of harmful.
BODY_LIMITS: Dict[str, int] = {
    "/api/renpho/import": 6 * 1024 * 1024,
    "/api/renpho/connect": 8192,
    "/api/apple-health/": 5 * 1024 * 1024,
    # Support (HUD-68): a 5,000-character message, or one screenshot of at
    # most 10 MB in a multipart body.
    "/api/support/": 11 * 1024 * 1024,
    # HUD-135 (S6): 2,000 characters of workout text; the save is at most
    # 30 exercises and 200 sets, well under 64 KB of JSON.
    "/api/workouts/estimate": 16 * 1024,
    "/api/workouts/save": 64 * 1024,
    # Meds & Supplements quick-add: 1,000 chars of text, or a 5 MB label photo
    # + multipart framing / optional note.
    "/api/supplements/parse-text": 16 * 1024,
    "/api/supplements/scan-label": 6 * 1024 * 1024,
    # Progress photo uploads: up to 20 MB image + multipart framing; other
    # /api/progress-photos/* routes (e.g. /{id}/reanalyze) take no body.
    "/api/progress-photos/upload": 21 * 1024 * 1024,
    "/api/progress-photos/": 4 * 1024,
    # InBody / DEXA clinical scan PDF or sheet photo uploads (HUD-577):
    # /extract and exact POST /api/body-comp-scans accept up to 20 MB files;
    # parameterized /{scan_id} routes (PATCH/DELETE) are capped at 16 KB.
    "/api/body-comp-scans/extract": 21 * 1024 * 1024,
    "/api/body-comp-scans/": 16 * 1024,
    "/api/body-comp-scans": 21 * 1024 * 1024,
    # Gratitude journal (HUD-571): 1–3 entries of up to 2,000 Unicode chars (≤24 KB UTF-8).
    "/api/gratitude/": 32 * 1024,
}


class _TooLarge(Exception):
    pass


def limit_for(path: str):
    for prefix, n in BODY_LIMITS.items():
        if path.startswith(prefix):
            return n
    return None


async def _refuse(send) -> None:
    body = json.dumps({"detail": "Request body too large"}).encode()
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        cap = limit_for(scope.get("path", ""))
        if cap is None:
            return await self.app(scope, receive, send)

        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = cap + 1
                if declared > cap:
                    return await _refuse(send)

        seen = 0
        over = False
        replaced = False

        async def capped_receive():
            nonlocal seen, over
            message = await receive()
            if message.get("type") == "http.request":
                seen += len(message.get("body", b""))
                if seen > cap:
                    over = True
                    raise _TooLarge()
            return message

        # FastAPI turns an exception while reading the body into its own 400,
        # so the refusal is made here, on the way out: once the body went
        # over, whatever the app answers is replaced with the 413.
        async def capped_send(message):
            nonlocal replaced
            if over:
                if message.get("type") == "http.response.start" and not replaced:
                    replaced = True
                    await _refuse(send)
                return
            await send(message)

        try:
            await self.app(scope, capped_receive, capped_send)
        except _TooLarge:
            if not replaced:
                await _refuse(send)
