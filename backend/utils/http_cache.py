"""Private HTTP caching and weak ETag / 304 helpers (HUD-536).

Every helper here enforces `Cache-Control: private, ...` so shared caches
(Cloudflare edge) NEVER store authenticated per-user responses or images.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from fastapi import Request
from fastapi.responses import Response

# Content-addressed / UUID-immutable user-owned media (wiki images, food photos,
# progress photos). Matches backend/routers/supplements.py's image header:
# cached privately in the user's browser, never at Cloudflare's edge.
PRIVATE_IMMUTABLE_HEADERS: dict[str, str] = {
    "Cache-Control": "private, max-age=31536000, immutable",
    "X-Content-Type-Options": "nosniff",
}

# Revalidating private JSON cache: browser / WKWebView may store privately and
# send `If-None-Match` to get a 0-byte `304 Not Modified`, while shared proxies
# must never cache it.
PRIVATE_REVALIDATE_CACHE_CONTROL = "private, no-cache"


def _normalize_etag(tag: str) -> str:
    t = tag.strip()
    if t.startswith("W/") or t.startswith("w/"):
        t = t[2:].strip()
    return t


def if_none_match_hits(header_value: Optional[str], etag: str) -> bool:
    """RFC 9110 §13.1.2 weak comparison for `If-None-Match`."""
    if not header_value:
        return False
    target = _normalize_etag(etag)
    for raw_part in header_value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if part == "*":
            return True
        if _normalize_etag(part) == target:
            return True
    return False


def make_weak_etag(body_bytes: bytes, *, scope: tuple[Any, ...] = ()) -> str:
    """Deterministic weak ETag incorporating both caller/preference `scope`
    (user_id, APOE disclosure state, units, query params) and response bytes."""
    h = hashlib.sha256()
    if scope:
        h.update(json.dumps(scope, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8"))
        h.update(b"\x00")
    h.update(body_bytes)
    return f'W/"{h.hexdigest()[:24]}"'


def private_etag_response(
    request: Optional[Request],
    payload: Any,
    *,
    scope: tuple[Any, ...] = (),
    ignore_keys: tuple[str, ...] = (),
) -> Any:
    """Return a `private, no-cache` JSON `Response` with weak `ETag` (or `304
    Not Modified` when `If-None-Match` matches).

    When `request is None` (direct Python unit-test invocation of a route
    function), returns `payload` unchanged so existing callers keep working.
    """
    if request is None:
        return payload

    body_bytes = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    if ignore_keys and isinstance(payload, dict):
        hash_payload = {k: v for k, v in payload.items() if k not in ignore_keys}
        hash_bytes = json.dumps(hash_payload, separators=(",", ":"), default=str).encode("utf-8")
    else:
        hash_bytes = body_bytes

    etag = make_weak_etag(hash_bytes, scope=scope)
    headers = {
        "Cache-Control": PRIVATE_REVALIDATE_CACHE_CONTROL,
        "ETag": etag,
        "Vary": "Cookie, Authorization",
    }
    if if_none_match_hits(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body_bytes, media_type="application/json", headers=headers)
