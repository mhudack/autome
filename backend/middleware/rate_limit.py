"""A ceiling on how often one caller can reach the expensive routes.

There was no rate limiting anywhere (security audit III, finding 4).
Cloudflare absorbs volumetric traffic, but nothing bounded a single caller
against the routes that each do real work per request:

  POST /api/auth/mobile/token     unauthenticated (retired in HUD-105: it now
                                  only refuses, but stays limited)
  POST /api/auth/oauth/register   unauthenticated by design (RFC 7591), and
                                  writes a row every time
  POST /api/auth/oauth/token      unauthenticated, hashes and looks up grants
  POST /api/oura/webhook          unauthenticated, queues a background sync
  POST /api/books/lookup          authenticated, spawns a curl with a 15s
                                  timeout

A fixed window per caller, held in memory. In memory is the right size for
this: one machine serves the whole service, so there is no second process to
share state with, and a limiter that needs Redis to protect a household app
is a limiter that will be switched off. If this ever runs on two machines the
counts halve in effect, which is a weaker limit rather than a broken one.

The limits are set where a person will never notice and a script will.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class Limit:
    requests: int
    window_seconds: int

    def __str__(self) -> str:
        return f"{self.requests}/{self.window_seconds}s"


# (method, path) -> limit. Exact paths, so a new route is unlimited until
# somebody decides what its limit should be rather than inheriting one.
LIMITS: Dict[Tuple[str, str], Limit] = {
    ("POST", "/api/auth/mobile/token"):     Limit(10, 60),
    # Public, no account: a person needs it once or twice.
    ("POST", "/api/waitlist"):              Limit(30, 3600),
    ("POST", "/api/waitlist/token"):        Limit(60, 3600),
    # Invite codes (HUD-18): both answer about a code to anyone who asks.
    ("POST", "/api/invites/lookup"):        Limit(20, 3600),
    ("POST", "/api/invites/redeem"):        Limit(20, 3600),
    # A full Claude run each (also capped per person in routers/onboarding.py).
    ("POST", "/api/onboarding/first-question"): Limit(20, 3600),
    # HUD-56: sign-in starts. Each writes a state row; a person needs a
    # handful, a script that wants to fill oauth_states needs thousands.
    ("POST", "/api/auth/login/start"):        Limit(30, 60),
    ("POST", "/api/auth/mobile/login/start"): Limit(30, 60),
    # The redirect forms write the same row (security review, HUD-56).
    ("GET", "/api/auth/login"):               Limit(30, 60),
    ("GET", "/api/auth/mobile/login"):        Limit(30, 60),
    # HUD-103: the app trades its deep-link code for a token here. Each
    # attempt spends a code, so a person needs one.
    ("POST", "/api/auth/mobile/redeem"):      Limit(30, 60),
    # HUD-448: single-user mode's secret check; a guess per try.
    ("POST", "/api/auth/local/login"):        Limit(10, 60),
    ("POST", "/api/auth/oauth/register"):   Limit(5, 3600),
    ("POST", "/api/auth/oauth/token"):      Limit(30, 60),
    ("POST", "/api/oura/webhook"):          Limit(60, 60),
    ("POST", "/api/books/lookup"):          Limit(20, 60),
    # HUD-320: each subscribe writes a row (capped at 10 per person). A
    # browser subscribes once and again on a key change; a script that wants
    # to churn rows needs thousands.
    ("POST", "/api/push/web/subscribe"):    Limit(60, 3600),
    # HUD-27: each upload is up to 32 MB held on the volume and a parse.
    ("POST", "/api/food/import"):           Limit(10, 3600),
    # HUD-28: each upload parses and renders an untrusted PDF in a child
    # process of up to 1.5 GB, and may run a Claude read. Per address here
    # (a household shares one), and 10 per hour per person in the route
    # itself via USER_LIMITS.
    ("POST", "/api/upload/blood-test"):     Limit(20, 3600),
    # Genome / SNP array uploads: large files on disk + multi-minute CPU and
    # AI insight runs. Per address here, and 10/hr per person in USER_LIMITS.
    ("POST", "/api/upload/dna"):            Limit(20, 3600),
    ("POST", "/api/upload/dna/chunked"):    Limit(20, 3600),
    # HUD-514: shared chunked upload session creation across all 7 import domains.
    ("POST", "/api/imports/chunked"):       Limit(40, 3600),
    # HUD-34: each export reads every row the person has into an archive;
    # deletion is once per account, and a typed confirmation.
    ("POST", "/api/account/export"):        Limit(10, 3600),
    ("POST", "/api/account/delete"):        Limit(10, 3600),
    # HUD-135: each estimate is a Claude run (extract path). Per address
    # here, and per person in the route via USER_LIMITS; a person on the
    # shared fallback is also held to 10 a day there (finance, C2).
    ("POST", "/api/workouts/estimate"):     Limit(30, 3600),
    # The save is cheap, but writes rows; a person saves a few a day.
    ("POST", "/api/workouts/save"):         Limit(120, 3600),
    # HUD-136: each food estimate (text or photo) is a Claude run on the
    # extract path. Per address here, per person in the route; text on the
    # shared fallback is also held to 20 a day (services/food_estimate.py).
    ("POST", "/api/food/estimate"):         Limit(90, 3600),
    # Meds & Supplements quick-add (plain text or bottle/Rx photo): tool-less
    # Claude extract runs + up to 5 MB image decode on scan-label.
    ("POST", "/api/supplements/parse-text"): Limit(60, 3600),
    ("POST", "/api/supplements/scan-label"): Limit(60, 3600),
    # Progress photo uploads: up to 20 MB R2 write + Claude Vision estimate.
    ("POST", "/api/progress-photos/upload"): Limit(30, 3600),
    # InBody / DEXA clinical body composition scan upload & extraction (HUD-577).
    ("POST", "/api/renpho/import"): Limit(60, 3600),
    ("POST", "/api/renpho/connect"): Limit(6, 900),
    ("POST", "/api/renpho/sync"): Limit(12, 3600),
    ("POST", "/api/body-comp-scans/extract"): Limit(20, 3600),
    ("POST", "/api/body-comp-scans"): Limit(30, 3600),
    ("PATCH", "/api/body-comp-scans/{scan_id}"): Limit(60, 3600),
    ("DELETE", "/api/body-comp-scans/{scan_id}"): Limit(60, 3600),
    # Genome & Labs Brief generation (agy --print / LLM synthesis).
    ("POST", "/api/genome/brief/generate"): Limit(12, 3600),
    # Fitness Brief generation (workouts, body comp & nutrition LLM synthesis).
    ("POST", "/api/workouts/insights-brief/generate"): Limit(12, 3600),
    # Server Antigravity CLI (`agy`) operator login & verification routes:
    # each starts a PTY/subprocess or hits Google's key verification API.
    ("POST", "/api/agy/login/start"):       Limit(20, 3600),
    ("POST", "/api/agy/login/complete"):    Limit(30, 3600),
    ("POST", "/api/agy/login/api-key"):     Limit(20, 3600),
    ("DELETE", "/api/agy/login"):           Limit(20, 3600),
    ("POST", "/api/agy/login/test"):        Limit(20, 3600),
    # Peloton API connect / sync (HUD-572): outbound Auth0/API requests.
    ("POST", "/api/peloton/auth/connect"):  Limit(15, 3600),
    ("POST", "/api/peloton/sync"):          Limit(20, 3600),
}

# (method, path) -> limit across ALL callers, checked by the route with
# hit_global(): for unauthenticated routes where an address is cheap to
# change and what the route spends (here, the operator's attention) is
# shared.
GLOBAL_LIMITS: Dict[Tuple[str, str], Limit] = {}

# path prefix -> limit, per caller, for every method under the prefix and
# counted as one bucket for the whole prefix. Checked only when no exact
# entry above matched, so an exact limit is never loosened by a prefix.
#
# The demo (HUD-30, D-13) is static JSON and cheap per request, but public,
# so a scraper has nothing to stop it but this. A person clicking through
# the demo makes a few dozen requests; 600 a minute is a script.
PREFIX_LIMITS: Tuple[Tuple[str, Limit], ...] = (
    ("/api/demo/", Limit(600, 60)),
    # HUD-41: a shared card's public page, JSON and image, by token. A person
    # opening a link makes a handful of requests; the image render is the
    # CPU cost (cached per token), and the bucket also stops token guessing.
    ("/s/", Limit(60, 60)),
    ("/api/share/bio-age/", Limit(60, 60)),
)


# (method, compiled regex, bucket name, limit) for parameterized paths that
# need IP-level throttling without catching sibling GET routes under a prefix.
PATTERN_LIMITS: Tuple[Tuple[str, re.Pattern, str, Limit], ...] = (
    (
        "POST",
        re.compile(r"^/api/progress-photos/\d+/reanalyze$"),
        "/api/progress-photos/{photo_id}/reanalyze",
        Limit(30, 3600),
    ),
    (
        "PATCH",
        re.compile(r"^/api/body-comp-scans/\d+$"),
        "/api/body-comp-scans/{scan_id}",
        Limit(60, 3600),
    ),
    (
        "DELETE",
        re.compile(r"^/api/body-comp-scans/\d+$"),
        "/api/body-comp-scans/{scan_id}",
        Limit(60, 3600),
    ),
)


def limit_for(method: str, path: str) -> Tuple[Optional[Limit], str]:
    """The limit that applies to a request, and the bucket it counts in.
    Exact (method, path) first; then method-scoped patterns; then prefix."""
    exact = LIMITS.get((method, path))
    if exact is not None:
        return exact, path
    for m, pat, bucket, limit in PATTERN_LIMITS:
        if method == m and pat.match(path):
            return limit, bucket
    for prefix, limit in PREFIX_LIMITS:
        if path.startswith(prefix):
            return limit, prefix
    return None, path


# (method, path) -> limit per signed-in person. The middleware runs before
# authentication, so these are checked by the route with hit_user() once it
# knows who is asking.
USER_LIMITS: Dict[Tuple[str, str], Limit] = {
    ("POST", "/api/upload/blood-test"):     Limit(10, 3600),
    ("POST", "/api/peloton/auth/connect"):  Limit(10, 3600),
    ("POST", "/api/peloton/sync"):          Limit(12, 3600),
    ("POST", "/api/upload/dna"):            Limit(10, 3600),
    ("POST", "/api/upload/dna/chunked"):    Limit(10, 3600),
    ("POST", "/api/upload/jobs/retry"):     Limit(10, 3600),
    # HUD-514/515: unified Imports v2 chunked sessions, confirms, retries, and cancellations.
    ("POST", "/api/imports/chunked"):       Limit(30, 3600),
    ("POST", "/api/imports/confirm"):       Limit(30, 3600),
    ("POST", "/api/imports/retry"):         Limit(20, 3600),
    ("POST", "/api/imports/cancel"):        Limit(30, 3600),
    # HUD-75: an imaging upload with a report PDF parses it in the same
    # sandbox. Counted only when a report PDF is attached.
    ("POST", "/api/upload/imaging"):        Limit(10, 3600),
    ("POST", "/api/account/export"):        Limit(3, 3600),
    # HUD-135: a Claude run per estimate (S7).
    ("POST", "/api/workouts/estimate"):     Limit(20, 3600),
    # HUD-504: presigned R2 upload prepare/complete (bounds R2 API op churn).
    ("POST", "/api/workouts/videos/prepare"):  Limit(60, 3600),
    ("POST", "/api/workouts/videos/complete"): Limit(60, 3600),
    # HUD-505: MCP workout video download + ffmpeg keyframe extraction.
    ("MCP", "get_workout_video"):              Limit(30, 3600),
    # HUD-136: a Claude run per food estimate, text or photo.
    ("POST", "/api/food/estimate"):         Limit(60, 3600),
    # Meds & Supplements quick-add (text parse or label photo scan).
    ("POST", "/api/supplements/parse-text"): Limit(30, 3600),
    ("POST", "/api/supplements/scan-label"): Limit(30, 3600),
    # Progress photo uploads & re-analysis: up to 20 MB image + Claude Vision estimate.
    ("POST", "/api/progress-photos/upload"): Limit(30, 3600),
    ("POST", "/api/progress-photos/reanalyze"): Limit(30, 3600),
    # InBody / DEXA clinical body composition scan upload & extraction (HUD-577).
    ("POST", "/api/body-comp-scans/extract"): Limit(20, 3600),
    ("POST", "/api/body-comp-scans"): Limit(30, 3600),
    ("PATCH", "/api/body-comp-scans/{scan_id}"): Limit(60, 3600),
    ("DELETE", "/api/body-comp-scans/{scan_id}"): Limit(60, 3600),
    # Genome & Labs Brief generation (agy --print / LLM synthesis).
    ("POST", "/api/genome/brief/generate"):  Limit(6, 3600),
    # Fitness Brief generation (workouts, body comp & nutrition LLM synthesis).
    ("POST", "/api/workouts/insights-brief/generate"): Limit(6, 3600),
    # HUD-569: workout-triggered automatic Fitness Brief refresh.
    ("AUTO", "/api/workouts/insights-brief/auto-refresh"): Limit(4, 3600),
    # Apple Health (HUD-25). A routine sync is under ten requests; the 90-day
    # first read pages through each type, and /samples carries four types.
    # A refused upload is retried on the next sync (the phone's anchor does
    # not move), so a ceiling here delays data rather than losing it.
    ("POST", "/api/apple-health/samples"):      Limit(600, 3600),
    ("POST", "/api/apple-health/sleep"):        Limit(300, 3600),
    ("POST", "/api/apple-health/daily-totals"): Limit(300, 3600),
    ("POST", "/api/apple-health/heart-rate"):   Limit(300, 3600),
}


class _Counter:
    """Fixed-window counts, swept as it goes so it cannot grow forever."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: Dict[Tuple[str, str], Tuple[int, float]] = {}
        self._last_sweep = time.monotonic()

    def hit(self, key: Tuple[str, str], limit: Limit) -> Tuple[bool, int]:
        """Record a request. Returns (allowed, seconds until the window ends)."""
        now = time.monotonic()
        with self._lock:
            if now - self._last_sweep > 300:
                self._sweep(now)
            count, started = self._hits.get(key, (0, now))
            if now - started >= limit.window_seconds:
                count, started = 0, now
            count += 1
            self._hits[key] = (count, started)
            if count > limit.requests:
                return False, max(1, int(limit.window_seconds - (now - started)))
            return True, 0

    def _sweep(self, now: float) -> None:
        # Windows are at most an hour; anything older cannot deny anything.
        self._hits = {k: v for k, v in self._hits.items() if now - v[1] < 3600}
        self._last_sweep = now


_counter = _Counter()


def hit_user(user_id, method: str, path: str) -> Tuple[bool, int]:
    """Count one request by a signed-in person against USER_LIMITS.
    Returns (allowed, seconds until the window ends)."""
    limit = USER_LIMITS.get((method, path))
    if limit is None:
        return True, 0
    return _counter.hit((f"user:{user_id}", path), limit)


def hit_global(method: str, path: str) -> Tuple[bool, int]:
    """Count one request against GLOBAL_LIMITS, whoever made it.
    Returns (allowed, seconds until the window ends)."""
    limit = GLOBAL_LIMITS.get((method, path))
    if limit is None:
        return True, 0
    return _counter.hit(("global", path), limit)


def caller_key(request) -> str:
    """Who to count against.

    uvicorn runs with `--proxy-headers --forwarded-allow-ips '*'`, so it has
    already resolved the client address out of X-Forwarded-For by the time
    this sees it. Caddy sets X-Forwarded-For to Cloudflare's CF-Connecting-IP
    (one address, overwriting anything the caller sent), so the first entry
    of that header is the visitor; it's preferred in case a uvicorn version
    resolves the chain from the other end. Without it, every request looked
    like fly-proxy's address and each limit was global.
    """
    xff = ""
    headers = getattr(request, "headers", None)
    if headers is not None:
        xff = (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    client = getattr(request, "client", None)
    return (client.host if client and client.host else "unknown")


def _caller_key_from_scope(scope) -> str:
    """Fast raw-ASGI equivalent of `caller_key(request)`."""
    for name, value in scope.get("headers") or ():
        if name == b"x-forwarded-for":
            xff = value.decode("latin-1").split(",", 1)[0].strip()
            if xff:
                return xff
            break
    client = scope.get("client")
    return client[0] if client and client[0] else "unknown"


class RateLimitMiddleware:
    """Pure ASGI rate limiter (avoids BaseHTTPMiddleware task-group overhead, HUD-524)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        limit, bucket = limit_for(scope.get("method", ""), scope.get("path", ""))
        if limit is None:
            return await self.app(scope, receive, send)

        allowed, retry_after = _counter.hit((_caller_key_from_scope(scope), bucket), limit)
        if not allowed:
            body = json.dumps({
                "detail": "Too many requests. Try again shortly.",
                "code": "rate_limited",
            }).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"retry-after", str(retry_after).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return
        return await self.app(scope, receive, send)
