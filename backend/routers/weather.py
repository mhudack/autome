"""Weather API — daily Open-Meteo records keyed by (user, location, date)."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel

from ..auth.dependencies import require_auth, User
from ..database import get_db_context
from ..services.weather_sync import (
    default_location,
    backfill_year,
    sync_recent,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/weather", tags=["weather"])


class WeatherDay(BaseModel):
    date: str
    location: str
    sunshine_duration: Optional[float] = None     # seconds
    daylight_duration: Optional[float] = None     # seconds
    cloud_cover_mean: Optional[float] = None      # percent
    precipitation_sum: Optional[float] = None     # mm
    precipitation_hours: Optional[float] = None   # hours


def _row(r) -> WeatherDay:
    return WeatherDay(
        date=r["date"].isoformat(),
        location=r["location"],
        sunshine_duration=r["sunshine_duration"],
        daylight_duration=r["daylight_duration"],
        cloud_cover_mean=r["cloud_cover_mean"],
        precipitation_sum=r["precipitation_sum"],
        precipitation_hours=r["precipitation_hours"],
    )


@router.get("/daily", response_model=List[WeatherDay])
def list_daily(
    days: int = Query(30, ge=1, le=730),
    location: Optional[str] = Query(None),
    user: User = Depends(require_auth),
):
    end = date.today()
    start = end - timedelta(days=days)
    with get_db_context() as conn:
        if location:
            cursor = conn.execute(
                """
                SELECT date, location, sunshine_duration, daylight_duration,
                       cloud_cover_mean, precipitation_sum, precipitation_hours
                FROM weather_daily
                WHERE user_id = %s AND location = %s AND date BETWEEN %s AND %s
                ORDER BY date
                """,
                (user.user_id, location, start, end),
            )
        else:
            cursor = conn.execute(
                """
                SELECT date, location, sunshine_duration, daylight_duration,
                       cloud_cover_mean, precipitation_sum, precipitation_hours
                FROM weather_daily
                WHERE user_id = %s AND date BETWEEN %s AND %s
                ORDER BY date
                """,
                (user.user_id, start, end),
            )
        return [_row(r) for r in cursor.fetchall()]


@router.get("/by-date/{day}", response_model=Optional[WeatherDay])
def get_by_date(
    day: date,
    location: Optional[str] = Query(None),
    user: User = Depends(require_auth),
):
    # Resolution order:
    #   1. Explicit ?location= query param (caller knows what it wants).
    #   2. The daily_locations override for this day, if it resolved to
    #      a known place (i.e. we have weather rows for it).
    #   3. The default home location.
    loc = location
    if not loc:
        with get_db_context() as conn:
            cursor = conn.execute(
                """
                SELECT label, latitude
                FROM daily_locations
                WHERE user_id = %s AND date = %s
                """,
                (user.user_id, day),
            )
            override = cursor.fetchone()
        # Only honour the override if it resolved — otherwise we'd
        # silently hide weather. An unresolved label keeps the default
        # location's weather visible.
        if override and override["latitude"] is not None:
            loc = override["label"]
    if not loc:
        home = default_location(user.user_id)
        if home is None:
            return None
        loc = home.label

    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT date, location, sunshine_duration, daylight_duration,
                   cloud_cover_mean, precipitation_sum, precipitation_hours
            FROM weather_daily
            WHERE user_id = %s AND location = %s AND date = %s
            """,
            (user.user_id, loc, day),
        )
        row = cursor.fetchone()
        return _row(row) if row else None


@router.post("/sync")
def trigger_sync(
    background: BackgroundTasks,
    user: User = Depends(require_auth),
):
    """Refresh the last few days from the Open-Meteo forecast endpoint."""
    background.add_task(_safe_sync, user.user_id)
    return {"status": "queued"}


@router.post("/backfill")
def trigger_backfill(
    background: BackgroundTasks,
    days: int = Query(365, ge=1, le=730),
    user: User = Depends(require_auth),
):
    """Pull a year (or a custom window) from the Open-Meteo archive."""
    background.add_task(_safe_backfill, user.user_id, days)
    return {"status": "queued"}


def _safe_sync(user_id: int) -> None:
    try:
        n = sync_recent(user_id)
        logger.info("weather sync_recent for %s: %d rows upserted", user_id, n)
    except Exception:
        logger.exception("weather sync_recent failed for %s", user_id)


def _safe_backfill(user_id: int, days: int) -> None:
    try:
        end = date.today()
        start = end - timedelta(days=days)
        from ..services.weather_sync import backfill
        n = backfill(user_id, start, end)
        logger.info("weather backfill (%d days) for %s: %d rows upserted",
                    days, user_id, n)
    except Exception:
        logger.exception("weather backfill failed for %s", user_id)
