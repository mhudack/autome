"""Reading Google's Takeout export of saved places.

Google publishes no API for a person's saved lists, so Takeout is the only
route in — and it produces two different shapes depending on which box was
ticked. Both are parsed here, and the traps are in the differences between
them.

`python backend/services/test_saved_places.py`.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import saved_places as sp  # noqa: E402


SAVED_JSON = json.dumps({
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            # GeoJSON is [longitude, latitude].
            "geometry": {"type": "Point", "coordinates": [-0.1278, 51.5074]},
            "properties": {
                "location": {"name": "The Fat Badger",
                             "address": "310 Portobello Rd, London"},
                "google_maps_url": "https://maps.google.com/?cid=123",
                "comment": "Sunday roast",
            },
        },
        {   # a pin with no name — still a place
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-0.138, 50.822]},
            "properties": {"location": {"address": "Brighton, Sussex"}},
        },
    ],
}).encode()


def test_geojson_reads_lon_lat_in_that_order():
    """The trap: GeoJSON is [lon, lat] and every other coordinate here is the
    other way round. Reversed, London lands in the Atlantic rather than
    failing, which is the kind of wrong that gets shipped."""
    out = sp.parse_saved_places_json(SAVED_JSON)
    first = out[0]
    assert first["lat"] == 51.5074, first["lat"]
    assert first["lon"] == -0.1278, first["lon"]
    assert first["title"] == "The Fat Badger"
    assert first["note"] == "Sunday roast"
    assert first["list_name"] == "Saved"


def test_a_pin_with_no_name_is_called_by_its_address():
    out = sp.parse_saved_places_json(SAVED_JSON)
    assert out[1]["title"] == "Brighton, Sussex"


def test_json_that_is_not_the_export_says_so():
    for bad in (b"{}", b'{"features": "nope"}', b"not json at all"):
        try:
            sp.parse_saved_places_json(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


# ── the per-list CSVs ───────────────────────────────────────────────────────

# The URL is quoted, because a Maps link is full of commas and CSV says a
# field containing one has to be. Unquoted, the row splits mid-coordinate —
# which is how this fixture was written the first time, and the parser was
# blamed for it.
CSV = (b"Title,Note,URL,Comment\n"
       b"Example Bistro,,\"https://www.google.com/maps/place/x/@51.5000,-0.1200,17z\",dinner\n"
       b"Somewhere Unmapped,,https://maps.app.goo.gl/abc,\n")


def test_csv_takes_the_list_name_from_the_file_name():
    out = sp.parse_list_csv(CSV, "Want to go")
    assert all(p["list_name"] == "Want to go" for p in out), out


def test_a_coordinate_in_the_url_beats_geocoding():
    """Some Maps URLs carry the pin. Free and exact; use it."""
    out = sp.parse_list_csv(CSV, "Want to go")
    assert out[0]["lat"] == 51.5000 and out[0]["lon"] == -0.1200


def test_a_row_with_no_coordinate_survives_for_geocoding():
    out = sp.parse_list_csv(CSV, "Want to go")
    assert out[1]["lat"] is None, "should be left for the geocoder"
    assert out[1]["title"] == "Somewhere Unmapped"


def test_headers_are_matched_whatever_their_case():
    """Takeout's capitalisation has moved around. A header check that fails
    silently produces an empty import that looks like an empty list."""
    out = sp.parse_list_csv(b"title,url\nX,https://maps.google.com/\n", "Starred")
    assert len(out) == 1 and out[0]["title"] == "X"


def test_the_bang_form_of_a_maps_url_is_read_too():
    got = sp.coords_from_url("https://www.google.com/maps/place/a/data=!3d0.1213!4d-0.7572")
    assert got == (0.1213, -0.7572), got


def test_a_url_with_no_coordinate_yields_none():
    for url in (None, "", "https://maps.app.goo.gl/abc", "https://example.com"):
        assert sp.coords_from_url(url) is None, url


def test_nonsense_coordinates_are_refused():
    assert sp.coords_from_url("https://x/@999.0,-0.1278") is None


def test_the_dispatcher_picks_the_parser_by_extension():
    assert sp.parse_upload("Saved Places.json", SAVED_JSON)[0]["list_name"] == "Saved"
    assert sp.parse_upload("Want to go.csv", CSV)[0]["list_name"] == "Want to go"
    try:
        sp.parse_upload("holiday.kml", b"<kml/>")
    except ValueError:
        return
    raise AssertionError("accepted a format it cannot read")


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
