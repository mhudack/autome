"""Open-Meteo weather sync — pulls daily aggregates and upserts them
into `weather_daily`.

We deliberately split into two endpoints:
  * forecast (free, no key, returns recent days incl. yesterday) — used
    by the daily refresh loop
  * archive  (free, no key, lags ~3 days but goes back to 1940)       — used
    by the 365-day backfill

Each row is keyed by (user_id, location, date). Re-running is safe;
the upsert just overwrites with the latest values.

`summarize_day` is the entry point the location rollup uses: it asks about
one day at wherever he actually was, rather than at a fixed address, and
returns a small summary for `location_days.weather_summary` while filling
`weather_daily` from the same fetch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

import httpx

from . import usage

from ..database import get_db_context

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

DAILY_FIELDS = [
    "sunshine_duration",
    "daylight_duration",
    "cloud_cover_mean",
    "precipitation_sum",
    "precipitation_hours",
]

# What a day-at-a-place summary needs on top of the columns weather_daily
# already has. Fetched in the same request, stored in location_days.
SUMMARY_FIELDS = [
    "temperature_2m_max",
    "temperature_2m_min",
    "apparent_temperature_max",
    "apparent_temperature_min",
    "weather_code",
    "wind_speed_10m_max",
]

AQI_HOURLY_FIELDS = ["us_aqi", "european_aqi", "pm2_5"]

# WMO 4677 present-weather codes as Open-Meteo reports them, in the words the
# app shows. American English, and no adjectives the number doesn't support.
WMO_CONDITIONS: dict[int, str] = {
    0: "Clear",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Freezing fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Light freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Rain showers",
    82: "Heavy rain showers",
    85: "Snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}

# The forecast endpoint serves roughly the last 92 days; the archive lags a
# few days but goes back to 1940. Sixty days is comfortably inside both
# margins, so neither boundary is being tested.
FORECAST_WINDOW_DAYS = 60

# How close a fix has to be to a place we already have a label for before we
# reuse that label instead of minting a new weather_daily key. A mile covers
# a house and its village without reaching the next one.
KNOWN_LOCATION_RADIUS_KM = 1.6


@dataclass(frozen=True)
class Location:
    label: str        # what we store in weather_daily.location
    latitude: float
    longitude: float
    timezone: str     # IANA, e.g. "Europe/London"


# No addresses live here. Saved locations are per-user rows in user_addresses
# so no account inherits another user's coordinates or aliases.
# them too: the default location for anyone without an address was the user's
# street, the nightly sync fetched weather there for every user, and a label
# like a saved place alias could resolve across accounts (tenancy
# audit, Oct 2026). A person's places are their user_addresses rows, edited
# in Settings → Addresses; someone with none simply has no default.


def _addresses_for(user_id: Optional[str]) -> list[Location]:
    """Stored addresses as Locations, primary first. Returns [] on any failure
    so weather never breaks because the address table is unavailable."""
    if not user_id:
        return []
    try:
        from ..database import get_db_context
        with get_db_context() as conn:
            rows = conn.execute("""
                SELECT label, latitude, longitude, timezone, is_primary
                FROM user_addresses
                WHERE user_id = %s AND latitude IS NOT NULL AND longitude IS NOT NULL
                ORDER BY is_primary DESC, id
            """, (user_id,)).fetchall()
        return [
            Location(label=r["label"], latitude=r["latitude"],
                     longitude=r["longitude"], timezone=r["timezone"] or "Europe/London")
            for r in rows
        ]
    except Exception:
        return []


def default_location(user_id: Optional[str] = None) -> Optional[Location]:
    """The fallback location for a day with no override: the person's
    primary address, or None if they have stored none."""
    stored = _addresses_for(user_id)
    return stored[0] if stored else None


def resolve_location(label: str, user_id: Optional[str] = None) -> Optional[Location]:
    """Best-effort case-insensitive match of a free-form label against the
    person's own stored addresses (label, postcode or alias). Returns None if
    nothing matches — callers should store the label anyway so the user can
    be told it didn't resolve."""
    if not label:
        return None
    key = label.strip().lower()
    if not key:
        return None

    # Match the label, the postcode, or any alias.
    if user_id:
        try:
            from ..database import get_db_context
            with get_db_context() as conn:
                rows = conn.execute("""
                    SELECT label, postcode, aliases, latitude, longitude, timezone
                    FROM user_addresses
                    WHERE user_id = %s AND latitude IS NOT NULL AND longitude IS NOT NULL
                """, (user_id,)).fetchall()
            for r in rows:
                candidates = {(r["label"] or "").lower(), (r["postcode"] or "").lower()}
                candidates |= {a.strip().lower() for a in (r["aliases"] or "").split(",") if a.strip()}
                candidates.discard("")
                if key in candidates or any(key.endswith(c) for c in candidates if len(c) > 3):
                    return Location(label=r["label"], latitude=r["latitude"],
                                    longitude=r["longitude"],
                                    timezone=r["timezone"] or "Europe/London")
        except Exception:
            pass
    return None


_ENDPOINTS = {FORECAST_URL: "forecast", ARCHIVE_URL: "archive", AIR_QUALITY_URL: "air_quality"}


def _fetch(url: str, params: dict) -> dict:
    with httpx.Client(timeout=30.0) as client:
        r = client.get(url, params=params)
        usage.record_external("open_meteo", _ENDPOINTS.get(url, "other"))
        r.raise_for_status()
        return r.json()


def _row_iter(payload: dict, fields: Optional[list[str]] = None) -> Iterable[dict]:
    """Open-Meteo returns parallel arrays under `daily`; zip them up
    into per-day dicts so the upsert loop is straightforward."""
    daily = payload.get("daily") or {}
    times = daily.get("time") or []
    wanted = fields or DAILY_FIELDS
    cols = {f: daily.get(f) or [None] * len(times) for f in wanted}
    for i, day_str in enumerate(times):
        yield {
            "date": date.fromisoformat(day_str),
            **{f: cols[f][i] for f in wanted},
        }


def _upsert(conn, user_id: str, loc: Location, rows: Iterable[dict]) -> int:
    n = 0
    for r in rows:
        conn.execute(
            """
            INSERT INTO weather_daily
                (user_id, location, date,
                 sunshine_duration, daylight_duration, cloud_cover_mean,
                 precipitation_sum, precipitation_hours,
                 latitude, longitude, timezone, updated_at)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (user_id, location, date) DO UPDATE SET
                sunshine_duration   = EXCLUDED.sunshine_duration,
                daylight_duration   = EXCLUDED.daylight_duration,
                cloud_cover_mean    = EXCLUDED.cloud_cover_mean,
                precipitation_sum   = EXCLUDED.precipitation_sum,
                precipitation_hours = EXCLUDED.precipitation_hours,
                latitude            = EXCLUDED.latitude,
                longitude           = EXCLUDED.longitude,
                timezone            = EXCLUDED.timezone,
                updated_at          = NOW()
            """,
            (
                user_id, loc.label, r["date"],
                r["sunshine_duration"], r["daylight_duration"], r["cloud_cover_mean"],
                r["precipitation_sum"], r["precipitation_hours"],
                loc.latitude, loc.longitude, loc.timezone,
            ),
        )
        n += 1
    return n


@usage.attributes_to("user_id")
def sync_recent(user_id: str, location: Optional[Location] = None, past_days: int = 3) -> int:
    """Refresh the last `past_days` days from the forecast endpoint.
    Default of 3 covers yesterday plus a day of slack in case the
    previous run was missed. No location and no stored address: nothing."""
    loc = location or default_location(user_id)
    if loc is None:
        return 0
    payload = _fetch(FORECAST_URL, {
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "past_days": past_days,
        "forecast_days": 1,
        "daily": ",".join(DAILY_FIELDS),
    })
    with get_db_context() as conn:
        n = _upsert(conn, user_id, loc, _row_iter(payload))
        conn.commit()
    return n


@usage.attributes_to("user_id")
def backfill(user_id: str, start: date, end: date,
             location: Optional[Location] = None) -> int:
    """Pull a closed [start, end] range from the archive endpoint."""
    loc = location or default_location(user_id)
    if loc is None:
        return 0
    payload = _fetch(ARCHIVE_URL, {
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": ",".join(DAILY_FIELDS),
    })
    with get_db_context() as conn:
        n = _upsert(conn, user_id, loc, _row_iter(payload))
        conn.commit()
    return n


def backfill_year(user_id: str, end: Optional[date] = None,
                  location: Optional[Location] = None) -> int:
    """Backfill 365 days ending on `end` (defaults to today)."""
    e = end or date.today()
    s = e - timedelta(days=365)
    return backfill(user_id, s, e, location=location)


# --------------------------------------------------------------------------
# Weather for wherever he actually was
#
# The background sync above asks about a fixed address. The location rollup
# knows the real answer, so these functions take a coordinate instead.
# --------------------------------------------------------------------------


def _describe_day(code, cloud_pct):
    """What the day was actually like.

    Open-Meteo's daily weather_code is the day's MOST SIGNIFICANT weather, not
    its character: a sunny day with one overcast hour comes back as code 3,
    "Overcast".

    So for the plain cloud codes (0-3) describe the day from its mean cloud
    cover instead. Anything above that — rain, fog, snow, thunder — really is
    the significant event and keeps the code's own word.
    """
    if code is not None and code > 3:
        return WMO_CONDITIONS.get(code)
    if cloud_pct is None:
        return WMO_CONDITIONS.get(code) if code is not None else None
    if cloud_pct < 12:
        return "Clear"
    if cloud_pct < 25:
        return "Mainly clear"
    if cloud_pct < 60:
        return "Partly cloudy"
    return "Overcast"


def _c_to_f(c: Optional[float]) -> Optional[float]:
    return None if c is None else round(c * 9 / 5 + 32, 1)


def location_for_coords(lat: float, lon: float, user_id: Optional[str] = None,
                        place: Optional[str] = None) -> Location:
    """The Location to file a day's weather under.

    Prefers a label we already use — one of the person's stored addresses —
    when the coordinate is within a mile of it. Without that, a night at a
    second home would land in weather_daily under a *second* label (the
    geocoder's town name alongside the address's postcode from the
    background sync) and the same day would appear to have two weathers.
    """
    from .location import haversine_km

    candidates = _addresses_for(user_id)

    nearest, best = None, KNOWN_LOCATION_RADIUS_KM
    for c in candidates:
        d = haversine_km(lat, lon, c.latitude, c.longitude)
        if d <= best:
            nearest, best = c, d
    if nearest:
        return nearest

    # Somewhere new. Key it on the place name if we have one; otherwise the
    # rounded cell, which is stable across the jitter of a single stay and
    # matches the geocode cache's key.
    label = place or f"{round(lat, 2)},{round(lon, 2)}"
    from .location import timezone_at
    return Location(label=label, latitude=lat, longitude=lon,
                    timezone=timezone_at(lat, lon) or "UTC")


def _fetch_day(loc: Location, day: str) -> tuple[Optional[dict], Optional[str]]:
    """One day's daily aggregates at one place, as (row, endpoint).

    Tries the endpoint that should have the day and falls back to the other,
    because the two overlap by a few days and the seam moves.
    """
    fields = DAILY_FIELDS + SUMMARY_FIELDS
    params = {
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "start_date": day,
        "end_date": day,
        "daily": ",".join(fields),
    }
    recent = date.fromisoformat(day) >= date.today() - timedelta(days=FORECAST_WINDOW_DAYS)
    order = [("forecast", FORECAST_URL), ("archive", ARCHIVE_URL)]
    if not recent:
        order.reverse()

    for name, url in order:
        try:
            rows = list(_row_iter(_fetch(url, params), fields))
        except Exception:
            logger.warning("weather: %s endpoint failed for %s at %s",
                           name, day, loc.label, exc_info=True)
            continue
        if rows:
            return rows[0], name
    return None, None


def _fetch_aqi(loc: Location, day: str) -> Optional[dict]:
    """Air quality for one day, or None.

    Open-Meteo's air-quality API is hourly-only and reaches back about three
    months, so this is the first thing to come back empty on an old day. AQI
    is conventionally the day's peak, not its mean, so that is what we keep;
    PM2.5 is averaged because that is how exposure is quoted.
    """
    try:
        payload = _fetch(AIR_QUALITY_URL, {
            "latitude": loc.latitude,
            "longitude": loc.longitude,
            "timezone": loc.timezone,
            "start_date": day,
            "end_date": day,
            "hourly": ",".join(AQI_HOURLY_FIELDS),
        })
    except Exception:
        logger.warning("weather: air quality unavailable for %s at %s",
                       day, loc.label, exc_info=True)
        return None

    hourly = payload.get("hourly") or {}

    def series(name: str) -> list[float]:
        return [v for v in (hourly.get(name) or []) if v is not None]

    us, eu, pm = series("us_aqi"), series("european_aqi"), series("pm2_5")
    if not (us or eu or pm):
        return None
    return {
        "us_aqi_max": round(max(us)) if us else None,
        "european_aqi_max": round(max(eu)) if eu else None,
        "pm2_5_mean": round(sum(pm) / len(pm), 1) if pm else None,
        "hours": len(us or eu or pm),
    }


@usage.attributes_to("user_id")
def summarize_day(conn, user_id: str, day: str, lat: float, lon: float,
                  place: Optional[str] = None) -> Optional[dict]:
    """Weather and air quality for one day at one coordinate.

    Returns the blob for `location_days.weather_summary`, or None if nothing
    could be fetched — never raises, because a rollup that loses its weather
    still has a timezone to be right about.

    It also writes the five columns `weather_daily` already has, from the same
    fetch. Two stores for one fact is usually a mistake, but here the day-note
    and insight code already reads weather_daily keyed by (user, location,
    date), and if travel weather only landed in location_days those readers
    would keep quietly showing London's sunshine for a day spent in Norfolk.
    The location_days blob carries what weather_daily has no columns for —
    temperature, conditions, AQI — rather than duplicating the schema.
    """
    try:
        loc = location_for_coords(lat, lon, user_id, place)
        row, endpoint = _fetch_day(loc, day)
        if row is None:
            return None

        aqi = _fetch_aqi(loc, day)
        code = row.get("weather_code")
        code = int(code) if code is not None else None

        summary = {
            "location": loc.label,
            "latitude": loc.latitude,
            "longitude": loc.longitude,
            "timezone": loc.timezone,
            # Both scales, because the one bug this blob can cause is a
            # Celsius number rendered with an F after it.
            "temp_max_c": row.get("temperature_2m_max"),
            "temp_min_c": row.get("temperature_2m_min"),
            "temp_max_f": _c_to_f(row.get("temperature_2m_max")),
            "temp_min_f": _c_to_f(row.get("temperature_2m_min")),
            "feels_max_c": row.get("apparent_temperature_max"),
            "feels_min_c": row.get("apparent_temperature_min"),
            "weather_code": code,
            "conditions": _describe_day(code, row.get("cloud_cover_mean")),
            "precipitation_mm": row.get("precipitation_sum"),
            "sunshine_seconds": row.get("sunshine_duration"),
            "cloud_cover_pct": row.get("cloud_cover_mean"),
            "wind_max_kmh": row.get("wind_speed_10m_max"),
            "aqi": aqi,
            "source": "open-meteo",
            "endpoint": endpoint,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

        try:
            _upsert(conn, user_id, loc, [row])
        except Exception:
            # psycopg2 leaves the transaction ABORTED after a failed
            # statement: every later query on this connection raises
            # "current transaction is aborted" until someone rolls back. The
            # caller is looping over days, so swallowing this without a
            # rollback doesn't lose one day's weather — it silently kills
            # every day after it.
            try:
                conn.rollback()
            except Exception:
                pass
            # weather_daily is the secondary store here; failing to fill it
            # must not cost the day its summary.
            logger.warning("weather: weather_daily upsert failed for %s at %s",
                           day, loc.label, exc_info=True)

        return summary
    except Exception:
        logger.exception("weather: summary failed for %s at %s,%s", day, lat, lon)
        return None
