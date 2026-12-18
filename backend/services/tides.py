"""Tide predictions from NOAA CO-OPS.

Keyless and authoritative, which is why this and not a scraped source. Two
endpoints matter:

  /api/prod/datagetter  — the predictions. Note the /prod/ segment: the path
                          without it answers "Forbidden", which reads like an
                          auth problem and isn't one.
  /mdapi/prod/webapi/stations.json — the station list, for the picker.

Predictions are deterministic astronomy, not a forecast, so they can be cached
hard. A day's highs and lows for a station will not change.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

PREDICTIONS_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
STATIONS_URL = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json"
USER_AGENT = "Autome/1.0"
TIMEOUT = 15.0

# The station list is ~3,500 entries and changes about never.
_stations_cache: list[dict] = []
_stations_fetched_at: Optional[datetime] = None
_STATIONS_TTL = timedelta(days=7)

# (station, date) -> predictions. Astronomy doesn't revise itself.
_predictions_cache: dict[tuple[str, str, str], list[dict]] = {}


def stations() -> list[dict]:
    """Every tide-prediction station, cached for a week."""
    global _stations_cache, _stations_fetched_at
    fresh = (_stations_fetched_at is not None
             and datetime.utcnow() - _stations_fetched_at < _STATIONS_TTL)
    if _stations_cache and fresh:
        return _stations_cache
    try:
        r = httpx.get(STATIONS_URL, params={"type": "tidepredictions"},
                      headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        r.raise_for_status()
        _stations_cache = [
            {"id": s["id"], "name": s["name"], "state": s.get("state") or "",
             "lat": s.get("lat"), "lon": s.get("lng")}
            for s in r.json().get("stations", [])
        ]
        _stations_fetched_at = datetime.utcnow()
    except Exception:
        logger.exception("tides: station list fetch failed")
    return _stations_cache


def search_stations(query: str, limit: int = 20) -> list[dict]:
    """Case-insensitive name/state match. Exact-ish matches first."""
    q = (query or "").strip().lower()
    if not q:
        return []
    hits = [s for s in stations()
            if q in s["name"].lower() or q == s["state"].lower() or q == s["id"]]
    hits.sort(key=lambda s: (not s["name"].lower().startswith(q), s["name"]))
    return hits[:limit]


def nearest_stations(lat: float, lon: float, limit: int = 6) -> list[dict]:
    """The closest tide stations to a coordinate, nearest first.

    Used to seed the settings picker: an empty search box asking for a station
    name is a worse prompt than a short list of the ones nearby.
    """
    from math import asin, cos, radians, sin, sqrt

    def km(a_lat, a_lon, b_lat, b_lon):
        r = 6371.0
        dlat, dlon = radians(b_lat - a_lat), radians(b_lon - a_lon)
        h = (sin(dlat / 2) ** 2
             + cos(radians(a_lat)) * cos(radians(b_lat)) * sin(dlon / 2) ** 2)
        return 2 * r * asin(sqrt(h))

    scored = []
    for s in stations():
        try:
            scored.append((km(lat, lon, float(s["lat"]), float(s["lon"])), s))
        except (TypeError, ValueError):
            continue
    scored.sort(key=lambda x: x[0])
    return [{**s, "distance_km": round(d, 1)} for d, s in scored[:limit]]


def nearest_station(lat: float, lon: float) -> Optional[dict]:
    """The single closest station, or None if the list is unavailable."""
    found = nearest_stations(lat, lon, limit=1)
    return found[0] if found else None


def _fetch(station_id: str, day: str, interval: str) -> list[dict]:
    """Raw NOAA predictions. `interval` is 'hilo' for the extremes or 'h' for
    an hourly curve."""
    key = (station_id, day, interval)
    if key in _predictions_cache:
        return _predictions_cache[key]
    compact = day.replace("-", "")
    try:
        r = httpx.get(PREDICTIONS_URL, params={
            "product": "predictions", "datum": "MLLW", "interval": interval,
            "units": "english", "time_zone": "lst_ldt", "station": station_id,
            "begin_date": compact, "end_date": compact,
            "format": "json", "application": "FullDNA",
        }, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        if "predictions" not in data:
            logger.warning("tides: no predictions for %s %s (%s): %s",
                           station_id, day, interval, str(data)[:200])
            return []
        _predictions_cache[key] = data["predictions"]
        return data["predictions"]
    except Exception:
        logger.exception("tides: fetch failed for %s %s (%s)", station_id, day, interval)
        return []


def curve(station_id: str, day: str) -> list[dict]:
    """Hourly heights across the day — 24 points, enough to draw the shape of
    the tide without asking NOAA for 6-minute resolution nobody can see.

    `height`/`unit` rather than a bare `feet` field, so this reads the same
    shape as the UK Admiralty side (tides_admiralty.py) once the router
    merges the two — a station a few hundred km apart could otherwise be a
    unit bug waiting to happen."""
    return [{
        "time": p["t"],
        "height": round(float(p["v"]), 2),
        "unit": "ft",
    } for p in _fetch(station_id, day, "h")]


def predictions(station_id: str, day: str) -> list[dict]:
    """High and low tides for one local day at one station.

    Times come back in the station's own local time (`lst_ldt`), which is the
    only sensible frame for a tide: it is a fact about that shoreline, not
    about where the reader happens to be.
    """
    return [{
        "time": p["t"],
        "type": "high" if p["type"] == "H" else "low",
        "height": round(float(p["v"]), 1),
        "unit": "ft",
    } for p in _fetch(station_id, day, "hilo")]


def station_label(station_id: str) -> Optional[str]:
    """Qualify the station name with its state for display."""
    for s in stations():
        if s["id"] == station_id:
            return f"{s['name']}, {s['state']}" if s.get("state") else s["name"]
    return None
