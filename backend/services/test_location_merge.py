"""Tests for collapsing a day's visits into unique locations.
`python backend/services/test_location_merge.py`.

Synthetic visits model duplicate arrival and departure callbacks.
"""

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from location import merge_consecutive_visits, visit_label  # noqa: E402


def _v(place, lat, lon, arrival, departure=None):
    return {
        "place": place, "lat": lat, "lon": lon,
        "arrival_utc": datetime.fromisoformat(arrival),
        "departure_utc": datetime.fromisoformat(departure) if departure else None,
    }


def _span(d):
    """(arrival, departure) as HH:MM, or None for a span still open."""
    return (d["arrival_utc"].strftime("%H:%M"),
            d["departure_utc"].strftime("%H:%M") if d["departure_utc"] else None)


# ─── the duplicate pair every completed dwell currently arrives as ─────────

def test_the_open_twin_and_its_closed_row_are_one_dwell():
    out = merge_consecutive_visits([
        _v("Test Bay", 0.12114, -0.75731, "2001-01-01T08:00:00"),
        _v("Test Bay", 0.12130, -0.75718, "2001-01-01T08:00:00",
           "2001-01-01T08:30:00"),
    ])
    assert len(out) == 1
    assert _span(out[0]) == ("08:00", "08:30")   # the departure survives
    assert out[0]["visit_count"] == 2


def test_open_and_closed_visits_collapse_to_one_line():
    rows = []
    pairs = [(f"{h:02}:00:00", f"{h:02}:30:00") for h in range(8, 12)]
    for i, (arr, dep) in enumerate(pairs):
        rows.append(_v("Test Bay", 0.12 + i * 1e-4, -0.75, f"2001-01-01T{arr}"))
        rows.append(_v("Test Bay", 0.12 + i * 1e-4 + 5e-5, -0.75,
                       f"2001-01-01T{arr}", f"2001-01-01T{dep}"))
    rows.append(_v("Test Bay", 0.125, -0.75, "2001-01-01T12:00:00"))

    out = merge_consecutive_visits(rows)
    assert len(out) == 1
    assert out[0]["visit_count"] == 2 * len(pairs) + 1
    # Still there: the last arrival was never closed.
    assert _span(out[0]) == ("08:00", None)


# ─── what merging must not lose ───────────────────────────────────────────

def test_leaving_and_coming_back_stays_two_lines():
    out = merge_consecutive_visits([
        _v("Home", 52.1, 0.05, "2001-01-01T08:00:00", "2001-01-01T09:00:00"),
        _v("Office", 51.5, -0.1, "2001-01-01T10:00:00", "2001-01-01T17:00:00"),
        _v("Home", 52.1, 0.05, "2001-01-01T18:00:00", "2001-01-01T23:00:00"),
    ])
    assert [d["place"] for d in out] == ["Home", "Office", "Home"]
    assert all(d["visit_count"] == 1 for d in out)


def test_different_places_never_merge():
    out = merge_consecutive_visits([
        _v("Test Bay", 0.12, -0.75, "2001-01-01T09:00:00", "2001-01-01T10:00:00"),
        _v("Sample Point", 0.16, -0.71, "2001-01-01T10:30:00", "2001-01-01T11:00:00"),
    ])
    assert len(out) == 2


def test_a_span_stays_open_when_the_last_arrival_was_never_closed():
    out = merge_consecutive_visits([
        _v("Home", 52.1, 0.05, "2001-01-01T08:00:00", "2001-01-01T09:00:00"),
        _v("Home", 52.1, 0.05, "2001-01-01T09:30:00"),
    ])
    assert len(out) == 1
    # An earlier dwell's departure must not be read as the end of the run —
    # that would say he left at 09:00 while arriving at 09:30.
    assert _span(out[0]) == ("08:00", None)


def test_a_closed_run_reports_its_last_departure():
    out = merge_consecutive_visits([
        _v("Home", 52.1, 0.05, "2001-01-01T08:00:00", "2001-01-01T09:00:00"),
        _v("Home", 52.1, 0.05, "2001-01-01T09:30:00", "2001-01-01T11:45:00"),
    ])
    assert _span(out[0]) == ("08:00", "11:45")


# ─── visits with no name yet ──────────────────────────────────────────────

def test_ungeocoded_jitter_at_one_spot_groups():
    # Geocoding runs in the nightly pass, so a day can have visits and no
    # names. The coordinate is the label then, and it has to tolerate jitter.
    out = merge_consecutive_visits([
        _v(None, 0.121140, -0.757310, "2001-01-01T08:00:00"),
        _v(None, 0.121163, -0.757284, "2001-01-01T08:00:00", "2001-01-01T08:30:00"),
    ])
    assert len(out) == 1


def test_ungeocoded_distinct_places_stay_apart():
    out = merge_consecutive_visits([
        _v(None, 0.121, -0.757, "2001-01-01T09:00:00", "2001-01-01T10:00:00"),
        _v(None, 0.145, -0.801, "2001-01-01T10:30:00", "2001-01-01T11:00:00"),
    ])
    assert len(out) == 2


def test_a_name_and_a_bare_coordinate_are_not_the_same_place():
    out = merge_consecutive_visits([
        _v("Test Bay", 0.121, -0.757, "2001-01-01T09:00:00", "2001-01-01T10:00:00"),
        _v(None, 0.121, -0.757, "2001-01-01T10:30:00", "2001-01-01T11:00:00"),
    ])
    assert len(out) == 2


def test_visit_label():
    assert visit_label("Test Bay", 0.121, -0.757) == "Test Bay"
    assert visit_label(None, 0.12114, -0.75731) == "0.121,-0.757"


def test_empty():
    assert merge_consecutive_visits([]) == []


def test_the_merged_row_keeps_the_first_rows_other_fields():
    out = merge_consecutive_visits([
        _v("Home", 52.1, 0.05, "2001-01-01T08:00:00"),
        _v("Home", 52.2, 0.06, "2001-01-01T08:00:00", "2001-01-01T09:00:00"),
    ])
    assert out[0]["lat"] == 52.1 and out[0]["lon"] == 0.05
    assert out[0]["place"] == "Home"


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
