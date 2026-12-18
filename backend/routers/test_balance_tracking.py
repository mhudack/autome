#!/usr/bin/env python3
"""When a day counts as "tracked" on the energy-balance chart.

Two gates decide whether a day's macros and nets are reported or nulled:

  a floor      under MIN_BALANCE_CALORIES logged, the day is noise
  a fraction   under MIN_BALANCE_BURN_FRACTION of the day's burn, it almost
               certainly was not fully logged

The second is a judgment about a day that is OVER, and applying it to today
produced the bug this file exists to stop. At 9am, 185 calories is honestly
under a quarter of the day's burn — so protein, fiber and the macro stack were
blanked while the calorie bar, which is not gated, went on showing the same
food. One chart with intake, three below it empty, from one day's data.

The rule is small enough that its edges are the whole risk, so they are all
pinned here.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers.food import (  # noqa: E402
    MIN_BALANCE_CALORIES,
    MIN_BALANCE_BURN_FRACTION,
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def is_logged(consumed, burned, is_today):
    """The rule as implemented in get_calorie_balance."""
    logged = consumed >= MIN_BALANCE_CALORIES
    if not is_today:
        if burned and consumed < MIN_BALANCE_BURN_FRACTION * burned:
            logged = False
    return logged


# ─── The reported bug ─────────────────────────────────────────────────────

def test_this_mornings_breakfast_counts():
    """185 kcal against a 2348 burn: 8% of it, and every bit of it real."""
    check("today with breakfast is tracked", is_logged(185, 2348, is_today=True))
    check("the same numbers on a finished day are not",
          not is_logged(185, 2348, is_today=False))


def test_the_floor_still_applies_today():
    """A stray 20-calorie item is noise whenever it was logged. The exemption
    is for the fraction test only — otherwise a mis-tap would put a day on the
    chart with a protein bar reading 1 g."""
    check("20 kcal today is still untracked", not is_logged(20, 2348, is_today=True))
    check("20 kcal on a past day too", not is_logged(20, 2348, is_today=False))


def test_a_fully_logged_past_day_is_unaffected():
    """The change must not quietly admit days the fraction test was written to
    exclude."""
    check("3157 against 2900 burn", is_logged(3157, 2900, is_today=False))
    # 700/2900 is 24%. 800 would be 27.6% and legitimately tracked — the first
    # version of this test asserted otherwise and was simply wrong about the
    # arithmetic, which is the argument for testing the boundary explicitly
    # rather than by eye.
    check("700 against 2900 burn is still excluded",
          not is_logged(700, 2900, is_today=False))
    check("800 against 2900 burn is over the line and counts",
          is_logged(800, 2900, is_today=False))


# ─── Edges ────────────────────────────────────────────────────────────────

def test_the_floor_boundary():
    check("exactly the floor passes", is_logged(MIN_BALANCE_CALORIES, None, False))
    check("one under the floor fails", not is_logged(MIN_BALANCE_CALORIES - 1, None, False))


def test_the_fraction_boundary():
    burn = 2000
    exactly = MIN_BALANCE_BURN_FRACTION * burn          # 500
    check("exactly the fraction passes", is_logged(exactly, burn, False))
    check("just under the fraction fails", not is_logged(exactly - 1, burn, False))


def test_unknown_burn_skips_the_fraction_test():
    """Oura has not reported yet, or never will for that day. With no burn
    there is nothing to take a fraction of, and the floor is the only gate."""
    for burned in (None, 0):
        check(f"burn={burned!r} leaves the floor in charge",
              is_logged(200, burned, False))
        check(f"burn={burned!r} still respects the floor",
              not is_logged(50, burned, False))


def test_the_constants_are_sane():
    check("floor is a small positive number", 0 < MIN_BALANCE_CALORIES <= 500)
    check("fraction is a fraction", 0 < MIN_BALANCE_BURN_FRACTION < 1)


def test_the_exemption_is_actually_in_the_source():
    """The helper above mirrors the endpoint. If the endpoint stops exempting
    today, this file would keep passing while the bug returned."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "food_reports.py")
    with open(path) as fh:
        src = fh.read()
    start = src.index("def get_calorie_balance")
    body = src[start:start + 6000]
    check("get_calorie_balance exempts today from the fraction test",
          "if key != today.isoformat():" in body,
          "the fraction test must not apply to a day that is not over")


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
