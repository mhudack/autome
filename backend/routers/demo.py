"""The public demo (HUD-30): a made-up person's data, for anyone, no sign-in.

Architecture (b) of docs/hud-30-security-checklist.md: static fixtures and
nothing else. There is no demo user in any database, no demo session, no
cookie and no Claude. What keeps it that way:

  * Every route here is a GET that serves bytes built from the committed
    fixtures by services/demo_fixtures.py, which imports only the standard
    library (D-01; test_demo_isolation.py scans both files' imports).
  * No handler takes a Request, a Cookie, a Header or any auth dependency,
    so a demo response cannot depend on who is asking (D-02). The same
    request with a real session, a bearer token or nothing returns the same
    bytes.
  * Responses are public and cacheable for five minutes with an ETag, and
    carry `X-Robots-Tag: noindex` (D-03, D-15). main.py keeps the session
    refresh off this prefix and strips any Set-Cookie from it, so a shared
    cache can never hold someone's session.
  * `days` is parsed by hand and clamped to 1..365: FastAPI's own validation
    would answer a bad value with a 422 that echoes it (D-07).
  * Anything else under /api/demo/ is a fixed 404 (D-07).

Each route is listed by name in backend/test_route_auth.py's PUBLIC set
(D-08). The prefix is rate limited per address in middleware/rate_limit.py
(D-13).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import Response

from ..services import demo_fixtures as fx

router = APIRouter(prefix="/api/demo", tags=["demo"])

PREFIX = "/api/demo/"

# Public, short-lived. An edge cache may hold it; nothing in it is anyone's.
CACHE_CONTROL = "public, max-age=300"
_PUBLIC_META = {"Cache-Control": CACHE_CONTROL, "X-Robots-Tag": "noindex"}

NOT_FOUND_BODY = b'{"detail":"Not Found"}'


def _today() -> date:
    """The demo's last day: yesterday in UTC, so its latest day is never in
    any visitor's future, wherever they are (PM review)."""
    return datetime.now(timezone.utc).date() - timedelta(days=1)


def _serve(resource: str, days: int = fx.DEFAULT_DAYS) -> Response:
    body, etag = fx.payload(resource, _today(), days)
    return Response(content=body, media_type="application/json",
                    headers={**_PUBLIC_META, "ETag": etag})


@router.get("/profile")
def demo_profile():
    return _serve("profile")


@router.get("/daily")
def demo_daily(days: Optional[str] = None):
    return _serve("daily", fx.clamp_days(days))


@router.get("/workouts")
def demo_workouts(days: Optional[str] = None):
    return _serve("workouts", fx.clamp_days(days))


@router.get("/blood/trends")
def demo_blood_trends():
    return _serve("blood_trends")


@router.get("/blood/reports")
def demo_blood_reports():
    return _serve("blood_reports")


@router.get("/pgx")
def demo_pgx():
    return _serve("pgx")


@router.get("/journal")
def demo_journal():
    return _serve("journal")


@router.get("/answers")
def demo_answers():
    return _serve("answers")


# Last, so it only sees what nothing above matched. Without it an unknown
# /api/demo/x fell through to the SPA catch-all, which answers 200.
@router.get("/{rest:path}")
def demo_not_found(rest: str):
    return Response(content=NOT_FOUND_BODY, status_code=404, media_type="application/json",
                    headers=_PUBLIC_META)
