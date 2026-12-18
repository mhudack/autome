"""/api/demo/profile carries the demo person's display units (HUD-425),
resolved the way GET /api/preferences resolves anyone's.

Run: python backend/routers/test_demo_units.py
"""

import json
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import demo_fixtures as fx  # noqa: E402
from backend.services import units as U  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


def _persona_address_row():
    """The persona's address as a user_addresses row, or None."""
    a = fx.FIXTURES["persona"]["persona"].get("address")
    if not a:
        return None
    if isinstance(a, str):
        return {"address": a, "postcode": None, "timezone": None}
    return {"address": a.get("address"), "postcode": a.get("postcode"), "timezone": a.get("timezone")}


def test_profile_units():
    profile = fx.build_profile(date(2026, 10, 30))
    got = profile.get("units")
    check("profile has a units map with exactly the five keys",
          isinstance(got, dict) and set(got) == set(U.KEYS), got)
    check("each value is one of its key's values", all(got[k] in U.ENUMS[k] for k in U.KEYS), got)
    want = U.resolve({}, _persona_address_row())
    check("the same as units.resolve() for the persona's address", got == want, (got, want))
    check("the other profile fields are still there",
          {"display_name", "first_name", "sex", "age_years", "height_cm", "first_day", "last_day",
           "synthetic"} <= set(profile), sorted(profile))


def test_served_bytes():
    body, _ = fx.payload("profile", date(2026, 10, 30), fx.DEFAULT_DAYS)
    served = json.loads(body)
    check("the served profile carries the units", served.get("units") == fx.demo_units(), served.get("units"))


def _run():
    for name in [n for n in list(globals()) if n.startswith("test_")]:
        print(f"\n{name}")
        try:
            globals()[name]()
        except Exception as e:  # noqa: BLE001 - a crash is a failure
            import traceback
            traceback.print_exc()
            check(f"{name} raised", False, repr(e))
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
