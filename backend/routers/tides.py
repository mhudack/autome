"""Tide times for the dashboard and the widget.

Two data sources — NOAA CO-OPS for US waters, the UK Admiralty API for UK
waters (services/tides.py and services/tides_admiralty.py) — merged here so
neither a caller nor a stored preference has to know which one answers a
given station. A station id leaving this router is always `<source>:<id>`
(e.g. "noaa:8447930", "uk:0001"); `_split_key` reads that prefix back, and
treats an id with no prefix as NOAA, because that is what every id already
stored before the UK side existed actually is.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query

from ..auth.dependencies import User
from .features import require_feature
from ..services.analytics import MIKE_ONLY

# Behind the "Operator-Personal-Modules" PostHog flag.
_mike_only = require_feature(MIKE_ONLY)
from ..database import get_db_context
from ..services import tides as noaa
from ..services import tides_admiralty as uk
from .preferences import get_preference

router = APIRouter(prefix="/api/tides", tags=["tides"])

# How far a suggested station may be from wherever he is. Existed already
# for NOAA alone — a London address' nearest NOAA station is 4,800 km away,
# and offering it looked like an answer rather than nothing. The same
# number does the same job the other way: a US address' nearest UK station
# is further still.
MAX_USEFUL_KM = 300


def _split_key(raw: str) -> tuple[str, str]:
    """"noaa:8447930" -> ("noaa", "8447930"); a bare id (everything stored
    before the UK source existed) -> ("noaa", id)."""
    if ":" in raw:
        source, native = raw.split(":", 1)
        if source in ("noaa", "uk"):
            return source, native
    return "noaa", raw


_FT_PER_M = 3.28084


def _with_feet(rows: list[dict]) -> list[dict]:
    """Add `feet` beside `height`/`unit` on every row, from either source.

    The two sources moved to `height` + `unit` on Sep 30 2026, but every
    reader was written against `feet`: the web widget, and the iOS
    home-screen and lock-screen widgets, which decode it as a required
    field. Dropping it crashed the dashboard, and shipped phone builds
    cannot be updated from here. So `feet` stays, always in feet, converted
    from metres for a UK station. `height` and `unit` remain the native
    values."""
    out = []
    for r in rows:
        h, unit = r.get("height"), r.get("unit")
        if h is None:
            out.append(r)
            continue
        feet = float(h) * _FT_PER_M if unit == "m" else float(h)
        out.append({**r, "feet": round(feet, 2)})
    return out


def _tag(rows: list[dict], source: str) -> list[dict]:
    """Prefix each result's id with its source and record which one it is,
    so the two lists can be merged and the frontend never has to ask."""
    return [{**r, "id": f"{source}:{r['id']}", "source": source} for r in rows]


@router.get("/stations")
def search(q: str = Query(..., min_length=2), user: User = Depends(_mike_only)):
    """Search NOAA and UK Admiralty tide stations by name, for the settings
    picker. Whichever source the UK API key isn't set for just returns
    nothing — not an error, the same way an absent third-party credential
    degrades everywhere else in this app."""
    hits = _tag(noaa.search_stations(q), "noaa") + _tag(uk.search_stations(q), "uk")
    hits.sort(key=lambda s: (not s["name"].lower().startswith(q.strip().lower()), s["name"]))
    return {"stations": hits[:20]}


@router.get("/stations/suggest")
def suggest(user: User = Depends(_mike_only)):
    """Stations near wherever he is, for a search box that would otherwise be
    an empty prompt asking for a name nobody has memorised.

    Prefers the latest location fix; falls back to the primary stored address,
    which exists long before the phone has ever reported.
    """
    lat = lon = None
    origin = None
    with get_db_context() as conn:
        try:
            from ..services.location import tz_at  # noqa: F401  (import guard)
            row = conn.execute(
                "SELECT lat, lon FROM location_fixes WHERE user_id = %s "
                "ORDER BY ts_utc DESC LIMIT 1", (user.user_id,)).fetchone()
            if row:
                lat, lon, origin = float(row["lat"]), float(row["lon"]), "last fix"
        except Exception:
            conn.rollback()
        if lat is None:
            try:
                from ..services.weather_sync import default_location
                loc = default_location(user.user_id)
                if loc is not None:
                    lat, lon, origin = loc.latitude, loc.longitude, "home address"
            except Exception:
                conn.rollback()

    if lat is None:
        return {"stations": [], "origin": None}

    found = (_tag(noaa.nearest_stations(lat, lon, limit=6), "noaa")
             + _tag(uk.nearest_stations(lat, lon, limit=6), "uk"))
    found = [s for s in found if (s.get("distance_km") or 0) <= MAX_USEFUL_KM]
    found.sort(key=lambda s: s["distance_km"])
    return {
        "origin": origin if found else None,
        "stations": found[:6],
        # So the UI can say why the list is empty rather than just showing
        # nothing: "no tide station near you" is a real answer.
        "out_of_range": bool(not found),
    }


@router.get("")
def today(
    day: Optional[str] = Query(None, description="YYYY-MM-DD; defaults to today"),
    station: Optional[str] = Query(None, description="Override the saved station"),
    user: User = Depends(_mike_only),
):
    """The day's highs and lows for the configured station.

    `enabled` is returned rather than 404ing when tides are switched off, so
    the dashboard can decide without a failed request, and the widget can say
    something honest instead of showing an error.
    """
    # Coerce the query params. FastAPI fills these in when the endpoint is
    # reached over HTTP, but this function is also called directly — by tests
    # and by anything server-side that wants the same answer — and then the
    # defaults arrive as Query objects rather than None.
    day = day if isinstance(day, str) else None
    station = station if isinstance(station, str) else None

    with get_db_context() as conn:
        enabled = bool(get_preference(conn, user.user_id, "tides.enabled"))
        station_id = station or get_preference(conn, user.user_id, "tides.station_id")
        station_label = get_preference(conn, user.user_id, "tides.station_name")

        # The day is a local question, so answer it where he is.
        if day is None:
            from ..utils.day import today_iso
            day = today_iso(conn, user.user_id)

    if not station_id:
        return {"enabled": enabled, "station_id": None, "station_name": None,
                "day": day, "tides": []}

    source, native_id = _split_key(str(station_id))
    module = uk if source == "uk" else noaa

    # Qualify ambiguous town names even for older saved preferences.
    label = module.station_label(native_id) or station_label
    result = {
        "enabled": enabled,
        "station_id": f"{source}:{native_id}",
        "station_name": label,
        "day": day,
        "tides": _with_feet(module.predictions(native_id, day)),
    }
    if source == "uk":
        # Discovery has no continuous-height product; see
        # tides_admiralty.py for why this isn't approximated instead.
        result["curve"] = []
        result["curve_available"] = False
    else:
        result["curve"] = _with_feet(noaa.curve(native_id, day))
        result["curve_available"] = True
    return result
