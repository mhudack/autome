"""Tide predictions from the UK Hydrographic Office's ADMIRALTY API.

NOAA's CO-OPS API (tides.py) is keyless because the US publishes its tide
predictions in the open; the UK's equivalent authority, UKHO, does not. The
free "Discovery" tier — a year, renewable, 10,000 calls/month — needs a
subscription key from https://admiraltyapi.portal.azure-api.net/ (their
"UK Tidal API" product), sent as the `Ocp-Apim-Subscription-Key` header.
Without ADMIRALTY_API_KEY set, every function here degrades to an empty
result rather than raising, the same way the rest of this app treats an
absent third-party credential.

Two real differences from the NOAA side, both worth keeping rather than
papering over:

  - Heights are metres above Chart Datum, not feet above MLLW. The two
    numbers are not comparable, so predictions() and the station list both
    carry their own unit rather than a bare number that would silently be
    the wrong one once this and tides.py are read side by side.

  - Discovery gives the day's HighWater/LowWater events, 6 days out, and
    nothing between them — the continuous height curve NOAA provides for
    free is a paid Admiralty product this app doesn't have. Rather than
    interpolate a curve from the extremes (a cosine shape is a reasonable
    guess in open water and a wrong one in the places that make UK tides
    interesting — the Solent's double high water, the Severn's asymmetric
    ebb), there is no curve() here. The router shows none for a UK station
    instead of a smoothed line that isn't what the Admiralty actually said.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://admiraltyapi.azure-api.net/uktidalapi/api/V1/Stations"
USER_AGENT = "Autome/1.0"
TIMEOUT = 15.0
# The free tier's own ceiling on how far out TidalEvents will answer.
MAX_DURATION_DAYS = 6

_stations_cache: list[dict] = []
_stations_fetched_at: Optional[datetime] = None
_STATIONS_TTL = timedelta(days=7)

# (station_id, day) -> events for that calendar day. Astronomy doesn't
# revise itself, same as the NOAA side.
_events_cache: dict[tuple[str, str], list[dict]] = {}


def _api_key() -> Optional[str]:
    return os.environ.get("ADMIRALTY_API_KEY") or None


def _headers() -> dict:
    return {"Ocp-Apim-Subscription-Key": _api_key(), "User-Agent": USER_AGENT}


def _parse_station(feature: dict) -> Optional[dict]:
    """One GeoJSON Feature from the station endpoints into our shape. Pure,
    so the real fixture shape can be tested without a network call.

    `coordinates` is [lon, lat] — GeoJSON order, the opposite of what this
    function returns, because every other caller in this file and the
    router that merges it with NOAA's results wants (lat, lon).
    """
    try:
        props = feature["properties"]
        lon, lat = feature["geometry"]["coordinates"]
        return {
            "id": props["Id"],
            "name": props["Name"],
            "country": props.get("Country") or "",
            "lat": lat,
            "lon": lon,
            # A secondary port's prediction is derived from a nearby
            # standard port by a fixed offset, not measured at the port
            # itself — worth carrying as provenance, not worth hiding.
            "footnote": props.get("Footnote"),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _parse_event(event: dict) -> Optional[dict]:
    """One TidalEvents record into our shape. Pure, tested against the
    real fixture shape."""
    try:
        event_type = event["EventType"]
        if event_type not in ("HighWater", "LowWater"):
            return None
        row = {
            "time": event["DateTime"],
            "type": "high" if event_type == "HighWater" else "low",
            "height": round(float(event["Height"]), 2),
            "unit": "m",
        }
        # Secondary-port predictions are offset from a standard port and
        # sometimes flagged as approximate rather than measured; a filtered
        # event is one the Admiralty algorithm itself discarded as noise.
        # Surfacing these is the same "provenance earns its place" rule
        # this app applies everywhere else — not a caption explaining the
        # number, a fact the number can't carry on its own.
        notes = []
        if event.get("IsApproximateTime") or event.get("IsApproximateHeight"):
            notes.append("approximate")
        if event.get("Filtered"):
            notes.append("filtered")
        if notes:
            row["note"] = ", ".join(notes)
        return row
    except (KeyError, TypeError, ValueError):
        return None


def stations() -> list[dict]:
    """Every UK tide station, cached for a week. Empty, not raising, when
    no API key is configured — checked only once the cache can't answer,
    so a key that goes missing after the cache is warm doesn't blank out
    a list that's still good for days."""
    global _stations_cache, _stations_fetched_at
    fresh = (_stations_fetched_at is not None
             and datetime.utcnow() - _stations_fetched_at < _STATIONS_TTL)
    if _stations_cache and fresh:
        return _stations_cache
    if not _api_key():
        return []
    try:
        r = httpx.get(BASE_URL, headers=_headers(), timeout=TIMEOUT)
        r.raise_for_status()
        _stations_cache = [s for s in
                           (_parse_station(f) for f in r.json().get("features", []))
                           if s is not None]
        _stations_fetched_at = datetime.utcnow()
    except Exception:
        logger.exception("tides (UK): station list fetch failed")
    return _stations_cache


def search_stations(query: str, limit: int = 20) -> list[dict]:
    """Case-insensitive name/country match. Exact-ish matches first, same
    ordering rule as the NOAA side so a merged list sorts sensibly."""
    q = (query or "").strip().lower()
    if not q:
        return []
    hits = [s for s in stations()
            if q in s["name"].lower() or q == s["country"].lower() or q == s["id"]]
    hits.sort(key=lambda s: (not s["name"].lower().startswith(q), s["name"]))
    return hits[:limit]


def nearest_stations(lat: float, lon: float, limit: int = 6) -> list[dict]:
    """The closest UK stations to a coordinate, nearest first."""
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


def predictions(station_id: str, day: str) -> list[dict]:
    """High and low tides for one local day at one UK station.

    TidalEvents on the free tier returns the current day plus up to 6 more
    — not an arbitrary date range — so a `day` outside that window comes
    back empty rather than fetching the wrong thing silently.
    """
    if not _api_key():
        return []
    try:
        target = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        return []
    horizon = (target - datetime.utcnow().date()).days
    if horizon < 0 or horizon > MAX_DURATION_DAYS:
        return []

    key = (station_id, day)
    if key in _events_cache:
        return _events_cache[key]
    try:
        r = httpx.get(f"{BASE_URL}/{station_id}/TidalEvents",
                      params={"duration": MAX_DURATION_DAYS},
                      headers=_headers(), timeout=TIMEOUT)
        r.raise_for_status()
        events = [e for e in (_parse_event(ev) for ev in r.json()) if e is not None]
        by_day: dict[str, list[dict]] = {}
        for e in events:
            by_day.setdefault(e["time"][:10], []).append(e)
        for d, rows in by_day.items():
            _events_cache[(station_id, d)] = rows
        return _events_cache.get(key, [])
    except Exception:
        logger.exception("tides (UK): fetch failed for %s %s", station_id, day)
        return []


def station_label(station_id: str) -> Optional[str]:
    """Name plus country — "Dover, England"."""
    for s in stations():
        if s["id"] == station_id:
            return f"{s['name']}, {s['country']}" if s.get("country") else s["name"]
    return None
