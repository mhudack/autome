"""Daily-note location overrides.

Per-(user, date) tag that tells the rest of the app "the user was at this
place on this date". The wiki WeatherLine uses it to swap the weather
chip to the right postcode; future widgets (e.g. sunset times for a
walk) can read from the same table.

Resolution lives in `weather_sync.resolve_location` — anything we
recognise gets stored with real lat/lon/timezone *and* nudges
`sync_recent` for that location so weather lands on screen quickly.
Unknown labels are stored with NULL coords; the API response flags
`resolved: false` so the UI can warn instead of silently dropping the
chip.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..database import get_db_context
from ..services.weather_sync import resolve_location, sync_recent

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/daily-location", tags=["daily-location"])


class DailyLocation(BaseModel):
    date: str
    label: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    timezone: Optional[str] = None
    resolved: bool = False


class DailyLocationUpdate(BaseModel):
    label: str = Field(..., min_length=1, max_length=200)


def _row_to_model(row) -> DailyLocation:
    return DailyLocation(
        date=row["date"].isoformat(),
        label=row["label"],
        latitude=row["latitude"],
        longitude=row["longitude"],
        timezone=row["timezone"],
        resolved=row["latitude"] is not None and row["longitude"] is not None,
    )


@router.get("/{day}", response_model=Optional[DailyLocation])
def get_daily_location(day: date, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT date, label, latitude, longitude, timezone
            FROM daily_locations
            WHERE user_id = %s AND date = %s
            """,
            (user.user_id, day),
        )
        row = cursor.fetchone()
        return _row_to_model(row) if row else None


@router.put("/{day}", response_model=DailyLocation)
def set_daily_location(
    day: date,
    body: DailyLocationUpdate,
    background: BackgroundTasks,
    user: User = Depends(require_auth),
):
    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="label is required")

    loc = resolve_location(label, user.user_id)
    # Store the canonical label when we recognised the place — that
    # keeps weather_daily.location in sync with whatever sync_recent
    # writes. Otherwise keep the user's string so they can see why it
    # didn't resolve.
    stored_label = loc.label if loc else label
    lat = loc.latitude if loc else None
    lon = loc.longitude if loc else None
    tz = loc.timezone if loc else None

    # A place the hardcoded table has never heard of is still a place. Without
    # this, an unlisted place name stored no coordinates, so the weather line
    # and every other reader fell back to the primary address — a diary written
    # while traveling came out labelled with a saved home postcode. Geocode the miss.
    if lat is None:
        try:
            from ..services.location import forward_geocode, timezone_at
            hit = forward_geocode(label, user_id=user.user_id)
            if hit:
                lat, lon, _display = hit
                tz = timezone_at(lat, lon)
                logger.info("daily-location: geocoded %r -> %s,%s (%s)",
                            label, lat, lon, tz)
        except Exception:
            logger.exception("daily-location: forward geocode failed for %r", label)

    with get_db_context() as conn:
        cursor = conn.execute(
            """
            INSERT INTO daily_locations
                (user_id, date, label, latitude, longitude, timezone, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (user_id, date) DO UPDATE SET
                label      = EXCLUDED.label,
                latitude   = EXCLUDED.latitude,
                longitude  = EXCLUDED.longitude,
                timezone   = EXCLUDED.timezone,
                updated_at = NOW()
            RETURNING date, label, latitude, longitude, timezone
            """,
            (user.user_id, day, stored_label, lat, lon, tz),
        )
        row = cursor.fetchone()
        conn.commit()

    # Kick off a single-location sync so weather appears without waiting
    # for the 04:00 cron. Only useful when we resolved the label.
    if loc is not None:
        background.add_task(_safe_sync, user.user_id, loc)

    return _row_to_model(row)


@router.delete("/{day}")
def delete_daily_location(day: date, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            DELETE FROM daily_locations
            WHERE user_id = %s AND date = %s
            RETURNING id
            """,
            (user.user_id, day),
        )
        deleted = cursor.fetchone()
        conn.commit()
    return {"deleted": bool(deleted)}


def _safe_sync(user_id: str, loc) -> None:
    try:
        n = sync_recent(user_id, location=loc)
        logger.info(
            "daily-location: refreshed %d weather rows for %s @ %s",
            n, user_id, loc.label,
        )
    except Exception:
        logger.exception(
            "daily-location: sync_recent failed for %s @ %s", user_id, loc.label
        )
