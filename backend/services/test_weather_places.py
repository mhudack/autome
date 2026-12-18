#!/usr/bin/env python3
"""Weather places are each person's own addresses, and nobody else's.

Weather lookups must use only the requesting account’s saved places.

`python backend/services/test_weather_places.py`.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import weather_sync as W  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def test_no_places_in_the_code():
    src = open(W.__file__).read()
    check("no hardcoded location tables", not hasattr(W, "KNOWN_LOCATIONS") and not hasattr(W, "DEFAULT_LOCATIONS"))
    check("no UK postcodes in the code outside comments",
          not re.search(r'["\'][A-Z]{1,2}\d{1,2}[A-Z]? \d[A-Z]{2}["\']', src))


def test_someone_without_addresses_gets_nothing():
    W._addresses_for = lambda uid: []
    check("no default location", W.default_location(2) is None)
    check("a label resolves to nothing", W.resolve_location("sample town", 2) is None)
    check("no sync without a place", W.sync_recent(2) == 0)
    loc = W.location_for_coords(40.0, -100.0, 2, place="Somewhere")
    check("a fix is filed under its own place name", loc.label == "Somewhere", loc.label)


def test_ones_own_address_still_wins():
    home = W.Location(label="HOME 1AA", latitude=51.5, longitude=-0.2, timezone="Europe/London")
    W._addresses_for = lambda uid: [home] if uid == 1 else []
    check("the person's primary address is their default", W.default_location(1) == home)
    check("and a fix within a mile files under it", W.location_for_coords(51.501, -0.2, 1).label == "HOME 1AA")
    check("but not for someone else", W.location_for_coords(51.501, -0.2, 2).label != "HOME 1AA")


def _run():
    for t in (test_no_places_in_the_code, test_someone_without_addresses_gets_nothing, test_ones_own_address_still_wins):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
