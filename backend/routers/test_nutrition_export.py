#!/usr/bin/env python3
"""Exporting the food log to Apple Health: revisions, and the delete gate.

Two things here are worth a test, for opposite reasons.

`_export_revision` decides whether an edited entry gets rewritten in Health.
Get it too sensitive and every sync rewrites the whole log; too insensitive
and a corrected portion never reaches Health at all — which is the bug this
was written to fix.

`_export_is_complete` decides whether the phone may DELETE things. A wrong
True erases nutrition history from someone's Apple Health, which is the most
destructive outcome anything in this file can produce, and it is not
recoverable from our side. It is pinned down accordingly.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers.food import _export_is_complete, _export_revision  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def entry(**over):
    base = {
        "export_id": "food-1",
        "name": "Porridge",
        "meal": "breakfast",
        "eaten_at": "2026-08-21T07:30:00+00:00",
        "calories": 320.0, "protein_g": 12.0, "carbs_g": 54.0, "fat_g": 6.0,
        "fiber_g": 5.0, "sugar_g": 8.0, "sodium_mg": 120.0,
        "caffeine_mg": None, "alcohol_drinks": None,
    }
    base.update(over)
    return base


# ─── The delete gate ──────────────────────────────────────────────────────

def test_complete_only_without_a_window():
    """A windowed request says nothing about what lies outside it. Treating
    one as complete would delete every entry outside the window."""
    check("no since, room to spare -> complete", _export_is_complete(None, 10, 2000))
    check("with since -> never complete", not _export_is_complete("2026-08-01", 10, 2000))
    check("with since, even when tiny", not _export_is_complete("2026-08-01", 0, 2000))


def test_complete_never_when_the_limit_was_reached():
    """A response that filled its limit was probably truncated, and the rows
    that didn't fit would be read as deletions."""
    check("count == limit -> not complete", not _export_is_complete(None, 2000, 2000))
    check("count > limit -> not complete", not _export_is_complete(None, 2001, 2000))
    check("count just under -> complete", _export_is_complete(None, 1999, 2000))


def test_complete_on_an_empty_log():
    """An empty log IS complete — a person who deleted everything should see
    Health emptied too, not left holding the lot."""
    check("empty and unwindowed -> complete", _export_is_complete(None, 0, 2000))


def test_the_ambiguous_case_resolves_to_safe():
    """A log exactly `limit` long is indistinguishable from a truncated one.
    Both readings are available; only one of them is non-destructive."""
    check("exactly at the limit is treated as truncated",
          not _export_is_complete(None, 500, 500))


# ─── Revisions ────────────────────────────────────────────────────────────

def test_revision_is_stable():
    check("same input, same hash", _export_revision(entry()) == _export_revision(entry()))
    check("hash is short and hex",
          len(_export_revision(entry())) == 16
          and all(c in "0123456789abcdef" for c in _export_revision(entry())))


def test_revision_ignores_identity():
    """The revision answers "have the values changed". Mixing the id in would
    make every row's hash unique by construction and defeat the comparison."""
    check("export_id excluded",
          _export_revision(entry(export_id="food-1"))
          == _export_revision(entry(export_id="food-99999")))


def test_revision_changes_when_any_nutrient_changes():
    base = _export_revision(entry())
    for field, value in [("calories", 321.0), ("protein_g", 12.5), ("carbs_g", 55.0),
                         ("fat_g", 6.5), ("fiber_g", 6.0), ("sugar_g", 9.0),
                         ("sodium_mg", 130.0), ("caffeine_mg", 40.0),
                         ("alcohol_drinks", 1.0)]:
        check(f"{field} moves the revision", _export_revision(entry(**{field: value})) != base)


def test_revision_changes_when_the_time_or_name_changes():
    """Both reach HealthKit — the name as HKMetadataKeyFoodType, the time as
    the sample's instant — so both have to trigger a rewrite."""
    base = _export_revision(entry())
    check("name moves it", _export_revision(entry(name="Oatmeal")) != base)
    check("eaten_at moves it",
          _export_revision(entry(eaten_at="2026-08-21T08:30:00+00:00")) != base)


def test_revision_distinguishes_none_from_zero():
    """A nutrient that is absent and one measured at zero are different facts,
    and the device writes a sample for neither — but conflating them would
    hide a real edit between the two states."""
    check("None != 0", _export_revision(entry(fiber_g=None)) != _export_revision(entry(fiber_g=0.0)))


def test_revision_survives_unorderable_input():
    """json.dumps(sort_keys=True) over mixed types would raise on comparison
    if the values were the keys; they are not, but pin it anyway."""
    try:
        _export_revision(entry(name=None, meal=None))
        check("None-valued fields hash fine", True)
    except Exception as e:
        check("None-valued fields hash fine", False, str(e))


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
