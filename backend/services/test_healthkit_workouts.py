#!/usr/bin/env python3
"""Which Apple Health workouts get imported.

Two sources must never come back in, for different reasons.

**Oura** already reaches FullDNA through its own API, in more detail than
HealthKit carries. A Peloton ride typically lands twice — once in
`oura_workouts` via that API and once in Health from Peloton — so importing
both puts every cardio session in the history twice.

**FullDNA itself** is the sharper one. The app PUSHES its manual workouts into
Apple Health. Reading them back would re-import our own writes as new, and the
result would look like a workout that reproduces every time the app opens.

Both filters are matched loosely on purpose — bundle ids first, display names
as a fallback — so the tests here are mostly about the loose matching not being
too loose. `\\boura\\b` and not `oura`, or "Pomodouro" gets silently dropped and
nobody ever finds out why.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.healthkit_workouts import clean_name, skip_reason  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# ─── What must not come back ──────────────────────────────────────────────

def test_oura_is_skipped():
    for bundle in ("com.ouraring.oura", "com.ouraring.oura.watchapp", "COM.OURARING.OURA"):
        check(f"skips bundle {bundle}", skip_reason(bundle, "Oura") is not None)
    check("skips on the name when the bundle is missing",
          skip_reason(None, "Oura") is not None)
    check("skips on the name when the bundle is empty",
          skip_reason("", "Oura Ring") is not None)


def test_our_own_writes_are_skipped():
    """The app pushes manual workouts INTO Health. Reading them back would
    re-import our own writes as though they were new."""
    check("skips our bundle", skip_reason("com.example.autome", "FullDNA") is not None)
    check("skips the widget's bundle too",
          skip_reason("com.example.autome.FoodWidget", "FullDNA") is not None)
    check("skips on our name alone", skip_reason(None, "FullDNA") is not None)


# ─── What must come back ──────────────────────────────────────────────────

def test_other_apps_are_kept():
    for bundle, name in [
        ("com.onepeloton.ios", "Peloton"),
        ("com.strava.stravaride", "Strava"),
        ("com.apple.Fitness", "Fitness"),
        ("com.nike.nikeplus-gps", "Nike Run Club"),
        ("com.garmin.connect.mobile", "Garmin Connect"),
        ("com.apple.health", "Apple Watch"),
    ]:
        check(f"keeps {name}", skip_reason(bundle, name) is None,
              f"skipped: {skip_reason(bundle, name)}")


def test_the_name_match_is_anchored():
    """`oura` unanchored would eat these. The bug would be silent — a workout
    that simply never appears, with nothing anywhere saying why."""
    for name in ("Pomodouro", "Journal", "Aurora Run", "Thesaurus",
                 "Velouria", "Oural Fitness"):
        check(f"keeps {name!r}", skip_reason("com.example.app", name) is None,
              f"skipped: {skip_reason('com.example.app', name)}")


def test_unknown_sources_are_kept():
    """The default is to import. A source nobody has heard of is far more
    likely to be a new fitness app than a second copy of Oura."""
    check("no bundle, no name", skip_reason(None, None) is None)
    check("empty strings", skip_reason("", "") is None)
    check("unrecognised bundle", skip_reason("com.brand.new.app", "Brand New") is None)


def test_skip_reason_is_legible():
    """It goes back to the client and into a response body, so it has to read
    as an explanation rather than a code."""
    reason = skip_reason("com.ouraring.oura", "Oura")
    check("reason names the source", reason is not None and "ouraring" in reason,
          f"got {reason!r}")


# ─── Naming ───────────────────────────────────────────────────────────────

def test_name_combines_activity_and_app():
    """HealthKit gives an activity type, not a title — every Peloton ride is
    "Cycling". In a list, that is indistinguishable from every other one."""
    check("Cycling (Peloton)", clean_name("Cycling", "Peloton") == "Cycling (Peloton)")
    check("Running (Strava)", clean_name("Running", "Strava") == "Running (Strava)")


def test_name_avoids_saying_it_twice():
    check("no doubling", clean_name("Yoga", "Yoga") == "Yoga")
    check("case-insensitive doubling", clean_name("Yoga", "yoga") == "Yoga")
    check("substring doubling",
          clean_name("Strength Training", "Strength") == "Strength Training")


def test_name_survives_missing_parts():
    check("no source", clean_name("Cycling", None) == "Cycling")
    check("no source, empty string", clean_name("Cycling", "  ") == "Cycling")
    check("no activity falls back", clean_name(None, "Peloton") == "Workout (Peloton)")
    check("neither", clean_name(None, None) == "Workout")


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
