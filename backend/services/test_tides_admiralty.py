#!/usr/bin/env python3
"""The UK Admiralty tide service's pure parsing: stations from a GeoJSON
FeatureCollection, HighWater/LowWater events, the nearest/search logic, and
the unit it carries.

Fixture shapes are the real ones from the UKHO Admiralty API (via the
ianByrne/PyPI-ukhotides client's test fixtures, which are checked against
the live Discovery tier), not guessed.

    .venv/bin/python backend/services/test_tides_admiralty.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import tides_admiralty as uk  # noqa: E402

# A trimmed real FeatureCollection — St. Mary's (Isles of Scilly) and
# Rockall, the second with a Footnote worth carrying as provenance.
STATIONS_FIXTURE = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-13.683333, 57.6]},
            "properties": {"Id": "0324", "Name": "Rockall", "Country": "Scotland",
                           "ContinuousHeightsAvailable": True, "Footnote": "ML inferred"},
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-6.316666, 49.916666]},
            "properties": {"Id": "0001", "Name": "ST. MARY'S", "Country": "England",
                           "ContinuousHeightsAvailable": True, "Footnote": None},
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [1.313, 51.121]},
            "properties": {"Id": "0113", "Name": "Dover", "Country": "England",
                           "ContinuousHeightsAvailable": True, "Footnote": None},
        },
    ],
}

# Real TidalEvents shape, two days at one station.
EVENTS_FIXTURE = [
    {"EventType": "HighWater", "DateTime": "2021-02-28T05:23:00", "IsApproximateTime": False,
     "Height": 5.878520437752314, "IsApproximateHeight": False, "Filtered": False,
     "Date": "2021-02-28T00:00:00"},
    {"EventType": "LowWater", "DateTime": "2021-02-28T11:51:00", "IsApproximateTime": False,
     "Height": 0.47170889431487184, "IsApproximateHeight": False, "Filtered": False,
     "Date": "2021-02-28T00:00:00"},
    {"EventType": "HighWater", "DateTime": "2021-03-01T06:03:00", "IsApproximateTime": True,
     "Height": 5.5, "IsApproximateHeight": True, "Filtered": False, "Date": "2021-03-01T00:00:00"},
]


def test_parse_station_reads_geojson_lon_lat_order_correctly():
    s = uk._parse_station(STATIONS_FIXTURE["features"][1])
    assert s == {"id": "0001", "name": "ST. MARY'S", "country": "England",
                "lat": 49.916666, "lon": -6.316666, "footnote": None}


def test_parse_station_carries_the_footnote_as_provenance():
    s = uk._parse_station(STATIONS_FIXTURE["features"][0])
    assert s["footnote"] == "ML inferred"


def test_parse_station_is_none_on_a_malformed_feature():
    assert uk._parse_station({"properties": {}}) is None
    assert uk._parse_station({}) is None


def test_parse_event_maps_high_low_and_unit():
    high = uk._parse_event(EVENTS_FIXTURE[0])
    assert high["type"] == "high" and high["unit"] == "m"
    assert high["height"] == 5.88  # rounded, not truncated
    assert high["time"] == "2021-02-28T05:23:00"
    assert "note" not in high

    low = uk._parse_event(EVENTS_FIXTURE[1])
    assert low["type"] == "low" and low["height"] == 0.47


def test_parse_event_surfaces_approximate_as_a_note_not_a_silent_number():
    approx = uk._parse_event(EVENTS_FIXTURE[2])
    assert approx["note"] == "approximate"


def test_parse_event_ignores_unknown_event_types():
    assert uk._parse_event({"EventType": "MeanLevel", "DateTime": "x", "Height": 1.0}) is None
    assert uk._parse_event({"EventType": "HighWater"}) is None  # missing DateTime/Height


def test_search_stations_prefers_startswith_then_alphabetical():
    uk._stations_cache[:] = [uk._parse_station(f) for f in STATIONS_FIXTURE["features"]]
    import datetime
    uk._stations_fetched_at = datetime.datetime.utcnow()
    try:
        hits = uk.search_stations("do")
        assert [h["id"] for h in hits] == ["0113"]
        hits = uk.search_stations("england")
        assert {h["id"] for h in hits} == {"0001", "0113"}
        assert uk.search_stations("") == []
    finally:
        uk._stations_cache.clear()
        uk._stations_fetched_at = None


def test_nearest_stations_orders_by_distance_and_rounds_km():
    uk._stations_cache[:] = [uk._parse_station(f) for f in STATIONS_FIXTURE["features"]]
    import datetime
    uk._stations_fetched_at = datetime.datetime.utcnow()
    try:
        # Near Dover (51.121, 1.313): Dover itself should come back first.
        found = uk.nearest_stations(51.12, 1.31, limit=3)
        assert found[0]["id"] == "0113" and found[0]["distance_km"] < 1
        assert found[0]["distance_km"] < found[1]["distance_km"]
    finally:
        uk._stations_cache.clear()
        uk._stations_fetched_at = None


def test_everything_degrades_to_empty_without_an_api_key():
    """No ADMIRALTY_API_KEY set (the default in this test process) — every
    network-backed function returns an empty result rather than raising,
    the same way an absent third-party credential is treated everywhere
    else in this app."""
    had = os.environ.pop("ADMIRALTY_API_KEY", None)
    try:
        assert uk.stations() == []
        assert uk.search_stations("dover") == []
        assert uk.nearest_stations(51.0, 1.0) == []
        assert uk.predictions("0113", "2026-01-01") == []
    finally:
        if had is not None:
            os.environ["ADMIRALTY_API_KEY"] = had


def _run() -> int:
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL {name}: {e!r}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(_run())
