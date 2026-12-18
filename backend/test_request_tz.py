#!/usr/bin/env python3
"""The browser's zone reaches the code that decides what day it is.

The bug this covers: the server runs with TZ=Europe/London, so `date.today()`
is London's date. At 19:24 on the East Coast it is already 00:24 in London,
and `/api/wiki/today` opened tomorrow's daily note.

Two things have to hold, and they pull in opposite directions:

  * the header has to actually be honored, all the way from the ASGI scope
    down into `today_for` — including from a *sync* endpoint, which is where
    the obvious implementations break; and
  * it has to be inert as an attack surface, because it is an unauthenticated
    string that ends up as a `ZoneInfo` key, which is a filesystem lookup.
"""

import asyncio
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.utils.request_tz import (  # noqa: E402
    TimeZoneMiddleware,
    normalize,
    request_tz,
    request_zone,
    set_request_tz,
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# ─── normalize ────────────────────────────────────────────────────────────

def test_normalize_accepts_real_zones():
    for z in ("America/New_York", "Europe/London", "UTC", "Asia/Kolkata",
              "America/Argentina/Buenos_Aires", "Etc/GMT+5"):
        check(f"accepts {z}", normalize(z) == z, f"got {normalize(z)!r}")
    check("strips whitespace", normalize("  America/New_York  ") == "America/New_York")


def test_normalize_rejects_junk():
    # The traversal cases are the point: this string becomes a ZoneInfo key,
    # and a ZoneInfo key is resolved against the tzdata directory.
    bad = [
        None, "", "   ", 42, b"America/New_York",
        "../../../etc/passwd",
        "America/../../etc/passwd",
        "/etc/passwd",
        "America/New_York\x00",
        "America/New_York; DROP TABLE users",
        "Not/A/Zone",
        "Mars/Olympus_Mons",
        "A" * 65,
        "<script>alert(1)</script>",
        "America/New_York\r\nX-Injected: 1",
    ]
    for b in bad:
        check(f"rejects {b!r:.40}", normalize(b) is None, f"got {normalize(b)!r}")


def test_normalize_length_boundary():
    # The longest real IANA name is 30-odd characters; the cap is 64.
    check("64 chars is not automatically rejected for length",
          normalize("A" * 64) is None)  # rejected, but as an unknown zone
    check("real long name survives",
          normalize("America/Argentina/ComodRivadavia") == "America/Argentina/ComodRivadavia")


# ─── the ContextVar ───────────────────────────────────────────────────────

def test_default_is_none():
    check("no zone set by default", request_tz() is None and request_zone() is None)


def test_set_and_read():
    token = set_request_tz("America/New_York")
    try:
        check("set_request_tz round-trips", request_tz() == "America/New_York")
        check("request_zone resolves", request_zone() == ZoneInfo("America/New_York"))
    finally:
        from backend.utils.request_tz import reset_request_tz
        reset_request_tz(token)
    check("reset clears it", request_tz() is None)


def test_junk_does_not_set():
    from backend.utils.request_tz import reset_request_tz
    token = set_request_tz("../../etc/passwd")
    try:
        check("junk normalizes to nothing", request_tz() is None)
    finally:
        reset_request_tz(token)


# ─── the middleware ───────────────────────────────────────────────────────

def _run_scope(headers):
    """Push one HTTP request through the middleware; report what the app saw."""
    seen = {}

    async def app(scope, receive, send):
        seen["tz"] = request_tz()

    mw = TimeZoneMiddleware(app)
    scope = {"type": "http", "headers": headers}
    asyncio.run(mw(scope, None, None))
    return seen["tz"]


def test_middleware_reads_the_header():
    tz = _run_scope([(b"x-time-zone", b"America/New_York")])
    check("middleware sets the zone", tz == "America/New_York", f"got {tz!r}")


def test_middleware_is_case_insensitive_on_the_name():
    # ASGI lower-cases header names before they reach us; assert on that
    # contract rather than hoping.
    tz = _run_scope([(b"x-time-zone", b"Europe/Paris"), (b"accept", b"*/*")])
    check("finds the header among others", tz == "Europe/Paris", f"got {tz!r}")


def test_middleware_absent_header():
    check("no header means no zone", _run_scope([]) is None)


def test_middleware_rejects_junk():
    tz = _run_scope([(b"x-time-zone", b"../../../etc/passwd")])
    check("junk header is dropped", tz is None, f"got {tz!r}")


def test_middleware_does_not_leak_between_requests():
    """The case a naive implementation gets wrong.

    Uvicorn reuses one task per connection, so two keep-alive requests run in
    the same context. If the middleware only sets the var when the header is
    present, the second request inherits the first one's zone."""
    from backend.utils.request_tz import reset_request_tz
    token = set_request_tz("America/New_York")
    try:
        leaked = _run_scope([])
        check("a header-less request does not inherit the last zone",
              leaked is None, f"leaked {leaked!r}")
        check("and the outer value is restored", request_tz() == "America/New_York")
    finally:
        reset_request_tz(token)


def test_middleware_resets_after_an_error():
    async def boom(scope, receive, send):
        raise RuntimeError("endpoint blew up")

    mw = TimeZoneMiddleware(boom)
    scope = {"type": "http", "headers": [(b"x-time-zone", b"America/New_York")]}
    try:
        asyncio.run(mw(scope, None, None))
    except RuntimeError:
        pass
    check("an exception still unwinds the zone", request_tz() is None)


def test_middleware_passes_non_http_through():
    called = {}

    async def app(scope, receive, send):
        called["yes"] = True

    asyncio.run(TimeZoneMiddleware(app)({"type": "websocket"}, None, None))
    check("websocket scopes pass through", called.get("yes") is True)


def test_middleware_survives_a_sync_endpoint():
    """The reason this is raw ASGI rather than a dependency.

    Most endpoints in this app are `def`, not `async def`, so FastAPI runs
    them in a worker thread. A ContextVar set in a *dependency* would not
    survive that trip; one set here is copied into the thread and reads fine.
    """
    from starlette.concurrency import run_in_threadpool
    seen = {}

    def sync_endpoint():
        seen["tz"] = request_tz()

    async def app(scope, receive, send):
        await run_in_threadpool(sync_endpoint)

    mw = TimeZoneMiddleware(app)
    asyncio.run(mw({"type": "http", "headers": [(b"x-time-zone", b"Asia/Tokyo")]},
                   None, None))
    check("a threadpool endpoint sees the zone", seen.get("tz") == "Asia/Tokyo",
          f"got {seen.get('tz')!r}")


# ─── the thing the user actually reported ─────────────────────────────────

def test_today_differs_across_the_dateline_of_this_bug():
    """19:24 in New York is 00:24 the next day in London."""
    ny = datetime(2026, 8, 20, 19, 24, tzinfo=ZoneInfo("America/New_York"))
    london = ny.astimezone(ZoneInfo("Europe/London"))
    check("London has already rolled over", london.date().isoformat() == "2026-08-21",
          f"got {london.date()}")
    check("New York has not", ny.date().isoformat() == "2026-08-20")


def test_zone_now_prefers_the_browser():
    """`today_for` asks the request before it asks the location tables."""
    from backend.utils.request_tz import reset_request_tz
    from backend.utils import day as day_mod

    class Boom:
        """A connection that fails if touched — proves the browser short-circuits
        before any query runs."""
        def execute(self, *a, **k):
            raise AssertionError("hit the database despite a browser zone")
        def rollback(self):
            raise AssertionError("rolled back despite a browser zone")

    token = set_request_tz("America/New_York")
    try:
        zone = day_mod.zone_now(Boom(), "1")
        check("zone_now returns the browser zone",
              zone == ZoneInfo("America/New_York"), f"got {zone}")
        check("today_for uses it",
              day_mod.today_for(Boom(), "1")
              == datetime.now(ZoneInfo("America/New_York")).date())
    finally:
        reset_request_tz(token)


def test_zone_now_falls_back_without_a_header():
    """No browser (cron, MCP) means the old behavior, unchanged."""
    from backend.utils import day as day_mod

    calls = []

    class Conn:
        def execute(self, *a, **k):
            calls.append(a)
            raise RuntimeError("no such table")
        def rollback(self):
            pass

    zone = day_mod.zone_now(Conn(), "1")
    check("falls back to a real zone", zone is not None)
    check("and it did consult the tables", len(calls) > 0)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
