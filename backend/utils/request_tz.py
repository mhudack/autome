"""The zone of the device that made this request.

The server runs with `TZ = "Europe/London"` (fly.toml), so bare `date.today()`
returns London's date. That is right at home and wrong the moment he travels:
at 19:24 on the East Coast it is already 00:24 in London, and `/api/wiki/today`
handed back tomorrow's daily note while it was plainly still Thursday where he
was sitting.

`backend/utils/day.py` already answers "what day is it where he is" from phone
location fixes. That remains the answer for anything with no browser attached —
cron jobs, the MCP server, background rollups. But for a request that came from
a browser, the browser is the better witness: it knows its own zone exactly,
whereas the fixes are the phone's account, which on a laptop can be hours stale
and on the first evening of a trip has not been written yet.

So the frontend sends `X-Time-Zone` on every API call (see
`frontend/src/lib/timezone.ts`) and this module makes it readable from anywhere
in the request without threading a `Request` through every helper.

**This is a hint, not a credential.** It selects a calendar day and nothing
else. It authorizes nothing, scopes no query, and names no user, so a forged
value can only mislead the sender about their own dates. It is still validated,
because an unvalidated string that reaches `ZoneInfo` is a filesystem lookup.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

HEADER = "x-time-zone"

# IANA zone names are ASCII letters, digits, and `_ + - /`, and the longest
# real one is well under 64. The pattern has to exclude `.` specifically:
# ZoneInfo resolves its key against the tzdata directory, so `..` in a key is
# a path-traversal attempt rather than a zone. ZoneInfo rejects those itself,
# but the shape check means such a string never reaches it.
_SHAPE = re.compile(r"^[A-Za-z][A-Za-z0-9_+/-]{0,63}$")

_request_tz: ContextVar[Optional[str]] = ContextVar("request_tz", default=None)


def normalize(raw: Optional[str]) -> Optional[str]:
    """A header value as an IANA zone name, or None if it isn't one.

    `ZoneInfo` caches by key, so the repeated construction here costs a dict
    lookup after the first request naming a given zone.
    """
    if not isinstance(raw, str):
        return None
    name = raw.strip()
    if not _SHAPE.match(name):
        return None
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        # A browser can legitimately report a zone this machine's tzdata does
        # not carry — the two are updated on different cadences. Falling back
        # is correct; the request is not.
        return None
    return name


def request_tz() -> Optional[str]:
    """The validated zone name for the request in flight, if there is one."""
    return _request_tz.get()


def request_zone() -> Optional[ZoneInfo]:
    """`request_tz` as a ZoneInfo. Never raises."""
    name = _request_tz.get()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:  # pragma: no cover - normalize already proved this works
        logger.warning("request_tz: %r stopped resolving", name)
        return None


def set_request_tz(name: Optional[str]):
    """Set it directly. For tests, and for transports that aren't HTTP."""
    return _request_tz.set(normalize(name))


def reset_request_tz(token) -> None:
    _request_tz.reset(token)


class TimeZoneMiddleware:
    """Read `X-Time-Zone` into a ContextVar for the life of the request.

    Pure ASGI, deliberately — the two obvious alternatives both drop the
    value on the floor:

    * `BaseHTTPMiddleware` runs the rest of the app in a **child task**, so
      what it sets is visible downstream but what it resets is racing the
      response stream.
    * A FastAPI dependency would be cleaner to read, but a *sync* dependency
      runs in a threadpool, and a ContextVar set inside a worker thread never
      propagates back out to the endpoint. Most of this app's endpoints are
      sync, so the value would be missing exactly where it is needed.

    Setting it here, in the same task that then awaits the app, is the one
    arrangement where every downstream reader sees it — including sync
    endpoints, which inherit a *copy* of this context and only ever read.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        raw = None
        for key, value in scope.get("headers") or ():
            if key == b"x-time-zone":
                raw = value.decode("latin-1", "replace")
                break

        # Set unconditionally, including to None. Uvicorn reuses a task per
        # connection, so a keep-alive request with no header would otherwise
        # inherit the zone of the one before it on the same socket.
        token = _request_tz.set(normalize(raw))
        try:
            await self.app(scope, receive, send)
        finally:
            _request_tz.reset(token)
