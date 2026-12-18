#!/usr/bin/env python3
"""Named places: the geometry, and the names that have to survive as wiki titles.

Two things here are worth pinning.

The distance function decides which visits belong to a place, and it is used
across a 45-degree spread of latitude — Sussex to New England. A shortcut
whose error grows with latitude would make the same 120 m radius mean
different things in different places, and that is invisible on a map.

`clean_name` decides what can become a wiki page title. A name carrying a
bracket produces a page that cannot be linked to, because `[[The [Old] Bell]]`
closes at the wrong bracket — and the failure appears later, in a note, nowhere
near where the name was typed.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.places import (  # noqa: E402
    DEFAULT_RADIUS_M, clean_name, distance_m, match,
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# ─── Distance ─────────────────────────────────────────────────────────────

def test_zero_distance():
    check("a point is nowhere from itself", distance_m(52.0, 0.5, 52.0, 0.5) == 0)


def test_known_distances():
    """London to Paris is ~344 km; a degree of latitude is ~111 km."""
    lon_paris = distance_m(51.5074, -0.1278, 48.8566, 2.3522)
    check("London→Paris ≈ 344 km", 330_000 < lon_paris < 350_000, f"{lon_paris:.0f} m")
    deg = distance_m(52.0, 0.0, 53.0, 0.0)
    check("1° latitude ≈ 111 km", 110_000 < deg < 112_000, f"{deg:.0f} m")


def test_symmetry():
    a = distance_m(51.375, -2.359, 50.822, -0.138)
    b = distance_m(50.822, -0.138, 51.375, -2.359)
    check("distance is symmetric", abs(a - b) < 1e-6)


def test_longitude_shrinks_with_latitude():
    """The reason for haversine over the flat-earth shortcut: a degree of
    longitude is ~111 km at the equator and ~68 km at 52°N. A function that
    missed this would quietly widen every radius in Sussex."""
    at_equator = distance_m(0.0, 0.0, 0.0, 1.0)
    at_52 = distance_m(52.0, 0.0, 52.0, 1.0)
    check("longitude degree shrinks northward", at_52 < at_equator * 0.7,
          f"{at_52:.0f} vs {at_equator:.0f}")


def test_small_distances_are_usable():
    """The radius that matters is ~120 m, so the function has to be accurate
    at a scale far below the ones usually used to sanity-check it."""
    # ~0.001° latitude ≈ 111 m
    d = distance_m(51.3750, -2.3590, 51.3760, -2.3590)
    check("0.001° latitude ≈ 111 m", 105 < d < 118, f"{d:.1f} m")


# ─── Matching ─────────────────────────────────────────────────────────────

PUB = {"name": "The Harbour Inn", "lat": 50.8220, "lon": -0.1380, "radius_m": 120}
VILLAGE = {"name": "Brighton", "lat": 50.8225, "lon": -0.1370, "radius_m": 2000}


def test_match_inside_radius():
    got = match(50.8221, -0.1379, [PUB])
    check("a coordinate in the radius matches", got is not None and got["name"] == PUB["name"])


def test_match_outside_radius():
    check("a coordinate well outside does not match",
          match(50.8400, -0.1800, [PUB]) is None)


def test_nearest_wins_not_first():
    """Radii overlap — a pub inside a village you have also named. Taking the
    first match would make the answer depend on row order, which is to say on
    nothing."""
    at_pub = (50.8220, -0.1380)
    check("nearest wins with village first",
          match(*at_pub, [VILLAGE, PUB])["name"] == PUB["name"])
    check("nearest wins with pub first",
          match(*at_pub, [PUB, VILLAGE])["name"] == PUB["name"])


def test_match_falls_back_to_the_wider_place():
    """Somewhere in the village but not at the pub is still the village."""
    got = match(50.8300, -0.1350, [PUB, VILLAGE])
    check("the village catches it", got is not None and got["name"] == VILLAGE["name"])


def test_match_survives_bad_rows():
    bad = [{"name": "broken"}, {"name": "nulls", "lat": None, "lon": None},
           {"name": "text", "lat": "north", "lon": "east"}]
    check("malformed places are skipped, not fatal",
          match(50.8220, -0.1380, bad + [PUB])["name"] == PUB["name"])


def test_missing_radius_uses_the_default():
    no_radius = {"name": "unset", "lat": 50.8220, "lon": -0.1380}
    check("a place with no radius still matches nearby",
          match(50.8221, -0.1379, [no_radius]) is not None)
    far = DEFAULT_RADIUS_M * 3 / 111_000.0
    check("and does not match far away",
          match(50.8220 + far, -0.1380, [no_radius]) is None)


def test_empty_place_list():
    check("no named places means no match", match(52.0, 0.5, []) is None)


# ─── Names as wiki titles ─────────────────────────────────────────────────

def test_clean_name_keeps_ordinary_names():
    for raw, want in [("The Harbour Inn", "The Harbour Inn"),
                      ("  Brighton  Staithe ", "Brighton Staithe"),
                      ("Café de Flore", "Café de Flore"),
                      ("21 Club", "21 Club")]:
        check(f"{raw!r} → {want!r}", clean_name(raw) == want, f"got {clean_name(raw)!r}")


def test_clean_name_rejects_wikilink_delimiters():
    """A bracket in a title makes a page that cannot be linked to, and the
    failure shows up in a note later, nowhere near where it was typed."""
    for bad in ("The [Old] Bell", "A|B", "[[Nested]]", "Pipe | Dream"):
        check(f"rejects {bad!r}", clean_name(bad) is None, f"got {clean_name(bad)!r}")


def test_clean_name_rejects_empty_and_oversized():
    for bad in (None, "", "   ", "\t\n", 42, ["a"], "x" * 201):
        check(f"rejects {bad!r:.24}", clean_name(bad) is None)
    check("200 characters is allowed", clean_name("x" * 200) == "x" * 200)


def test_clean_name_does_not_silently_alter():
    """Whitespace is collapsed, which is safe. Anything else is refused rather
    than fixed — a name that comes back different from what was typed is worse
    than one that is rejected out loud."""
    name = "The Anchor"
    check("no case folding", clean_name(name) == name)
    check("no punctuation stripping", clean_name("St. Mary's") == "St. Mary's")


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
