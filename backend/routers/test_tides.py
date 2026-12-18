#!/usr/bin/env python3
"""The tides router's merge of NOAA and UK Admiralty results: the source
prefix round-trips through a station id, a bare (pre-UK) id still reads as
NOAA, and search() returns both sources sorted together.

    .venv/bin/python backend/routers/test_tides.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import tides as router  # noqa: E402
from backend.services import tides as noaa  # noqa: E402
from backend.services import tides_admiralty as uk  # noqa: E402


def test_split_key_reads_the_source_prefix():
    assert router._split_key("noaa:8447930") == ("noaa", "8447930")
    assert router._split_key("uk:0113") == ("uk", "0113")


def test_split_key_treats_a_bare_id_as_noaa():
    """Every station_id stored before the UK source existed has no prefix
    at all — it must keep resolving to NOAA, not silently stop working."""
    assert router._split_key("8447930") == ("noaa", "8447930")
    assert router._split_key("0113") == ("noaa", "0113")  # even one that looks like a UK id


def test_split_key_ignores_an_unknown_prefix_rather_than_trusting_it():
    # A colon that isn't one of the two real sources (a town called
    # "St. Mary's:something", however unlikely) falls back to the whole
    # string as a NOAA id rather than inventing a third source.
    assert router._split_key("Foo:Bar") == ("noaa", "Foo:Bar")


def test_tag_prefixes_the_id_and_records_the_source():
    tagged = router._tag([{"id": "0113", "name": "Dover"}], "uk")
    assert tagged == [{"id": "uk:0113", "name": "Dover", "source": "uk"}]
    # The input list itself is untouched — search()/suggest() call _tag on
    # both sources' raw results and must not corrupt one while tagging it.
    original = [{"id": "0113", "name": "Dover"}]
    router._tag(original, "uk")
    assert original == [{"id": "0113", "name": "Dover"}]


def test_search_merges_both_sources_and_sorts_startswith_first():
    noaa_hit = [{"id": "8447930", "name": "Dorchester", "state": "MA"}]
    uk_hit = [{"id": "0113", "name": "Dover", "country": "England"}]
    orig_noaa, orig_uk = noaa.search_stations, uk.search_stations
    noaa.search_stations = lambda q, limit=20: noaa_hit
    uk.search_stations = lambda q, limit=20: uk_hit
    try:
        out = router.search(q="do", user=None)
        ids = [s["id"] for s in out["stations"]]
        sources = {s["id"]: s["source"] for s in out["stations"]}
        assert set(ids) == {"noaa:8447930", "uk:0113"}
        assert sources == {"noaa:8447930": "noaa", "uk:0113": "uk"}
        # Both "Dorchester" and "Dover" start with "do", so the tie goes to
        # plain alphabetical order regardless of source — "Dorchester"
        # before "Dover".
        assert ids[0] == "noaa:8447930"
    finally:
        noaa.search_stations, uk.search_stations = orig_noaa, orig_uk


def test_search_returns_nothing_from_a_source_with_no_hits_without_erroring():
    orig_noaa, orig_uk = noaa.search_stations, uk.search_stations
    noaa.search_stations = lambda q, limit=20: [{"id": "1", "name": "Xyz", "state": "ME"}]
    uk.search_stations = lambda q, limit=20: []  # no API key configured, say
    try:
        out = router.search(q="xyz", user=None)
        assert [s["id"] for s in out["stations"]] == ["noaa:1"]
    finally:
        noaa.search_stations, uk.search_stations = orig_noaa, orig_uk


def test_every_row_keeps_feet_for_readers_written_against_it():
    """The web widget and shipped iOS widgets decode `feet` as required."""
    us = router._with_feet([{"time": "t", "type": "high", "height": 4.2, "unit": "ft"}])
    assert us[0]["feet"] == 4.2 and us[0]["height"] == 4.2 and us[0]["unit"] == "ft"
    gb = router._with_feet([{"time": "t", "type": "high", "height": 5.88, "unit": "m"}])
    assert gb[0]["feet"] == 19.29 and gb[0]["height"] == 5.88 and gb[0]["unit"] == "m"


def test_today_sends_feet_on_tides_and_curve():
    from contextlib import contextmanager
    calls = {}

    @contextmanager
    def fake_db():
        yield object()

    orig = (router.get_db_context, router.get_preference, noaa.predictions, noaa.curve, noaa.station_label)
    prefs = {"tides.enabled": True, "tides.station_id": "noaa:8447930", "tides.station_name": "Woods Hole"}
    try:
        router.get_db_context = fake_db
        router.get_preference = lambda conn, uid, key: prefs.get(key)
        noaa.predictions = lambda sid, day: [{"time": "2026-10-01 05:53", "type": "high", "height": 3.1, "unit": "ft"}]
        noaa.curve = lambda sid, day: [{"time": f"2026-10-01 {h:02d}:00", "height": 1.0 + h / 10, "unit": "ft"} for h in range(24)]
        noaa.station_label = lambda sid: "Woods Hole, MA"

        class U:
            user_id = 1
        out = router.today(day="2026-10-01", station=None, user=U())
    finally:
        (router.get_db_context, router.get_preference, noaa.predictions, noaa.curve, noaa.station_label) = orig
    assert all("feet" in t for t in out["tides"]), out["tides"]
    assert all("feet" in c for c in out["curve"]) and len(out["curve"]) == 24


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
