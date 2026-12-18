"""Alcohol inference from a logged drink's name.

Pure name → US standard drinks, so it runs without a database. The false
positives matter as much as the hits: a name that merely borrows a drink word
("wine gums", "a pint of milk", "cocktail sauce") must not land alcohol in the
diary.

Two things were wrong with this file until they were noticed while fixing the
cocktail-sauce case. It imported pytest, which is installed in neither the
venv nor the image, so it had never run here — every other test in this repo
carries its own runner for exactly that reason, and this one now does too. And
its expectations were in UK units, which m094 stopped using when it rescaled
every stored figure to US standard drinks: a pint of lager was 2.8 and is 1.6.
The numbers below were re-derived from ml x ABV x 0.789 / 1400 rather than
read back out of the code, and the code agrees with all of them.

`python backend/routers/test_food_alcohol.py`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers.food import estimate_alcohol_drinks as units  # noqa: E402


RECOGNISED = [
    # Beer — a pint unless the name says otherwise
    ("pint of lager", 1.6),
    ("beer", 1.6),
    ("pint", 1.6),                     # bare measure: UK usage means beer
    ("half pint", 0.8),
    ("half pint of bitter", 0.6),      # 284 ml x 4.0%
    ("bottle of beer", 0.9),
    ("can of beer", 1.2),
    ("Guinness", 1.3),                 # 568 ml x 4.2% — a stout, not a lager
    ("pint of Guinness", 1.3),         # the style keeps its ABV
    ("IPA", 1.8),                      # 568 ml x 5.5%
    ("session IPA", 1.3),              # 568 ml x 4.0%, beats plain IPA
    ("cider", 1.4),                    # 568 ml x 4.5%
    ("pint of cider", 1.4),            # measure and style combine, not collide
    # Wine
    ("glass of wine", 1.2),
    ("large glass of wine", 1.7),
    ("small glass of wine", 0.8),
    ("bottle of wine", 5.1),
    ("half bottle of wine", 2.5),
    ("red wine", 1.2),
    ("prosecco", 0.8),
    ("champagne", 0.8),
    ("port", 0.8),
    # Spirits, and the pub measures that scale them
    ("gin and tonic", 0.6),
    ("double gin and tonic", 1.1),
    ("triple whisky", 1.7),            # 75 ml x 40%
    ("vodka soda", 0.6),
    ("double vodka", 1.1),
    ("Baileys", 0.6),                  # 50 ml x 20%
    # Cocktails carry their own measures
    ("negroni", 1.3),
    ("mojito", 0.9),
    ("aperol spritz", 0.7),
    # Varietal names should work without an explicit wine category.
    ("Pinot noir (glass, ~150ml)", 1.3),
    ("Merlot (small glass)", 1.0),
    ("Chardonnay", 1.2),
    ("Malbec", 1.3),
    ("Rioja", 1.3),
    ("Rosé (dry)", 1.2),
    # Named by brand, likewise. Bottles and cans by default, not pints.
    ("Coors Light", 0.8),
    ("Corona Extra", 0.9),
    ("Corona with lime", 0.9),
    ("pint of Modelo", 1.4),          # a named measure still wins
    ("half pint of Heineken", 0.8),
    # A brand's zero-alcohol line has to beat the brand
    ("Heineken 0.0", 0.0),
    ("Guinness 0.0", 0.0),
    ("alcohol-free Peroni", 0.0),
    # Explicitly alcohol-free is 0, not unknown
    ("non-alcoholic beer", 0.0),
    ("alcohol-free lager", 0.0),
    ("mocktail", 0.0),
    ("virgin mojito", 0.0),
]


def test_recognised_drinks():
    for name, expected in RECOGNISED:
        got = units(name)
        assert got == expected, f"{name}: expected {expected}, got {got}"


NOT_ALCOHOL = [
    # Foods that merely borrow a drink word
    "wine gums",
    "beer battered cod",
    "beer bread",
    "red wine vinegar",
    "tiramisu",
    "root beer",
    "ginger beer",
    "penne alla vodka",
    "rum truffle",
    "brandy butter",
    "port salut",
    "pint of milk",
    "bourbon biscuit",
    # Substrings that must not trip a whole-word match
    "gingerbread",          # contains "gin"
    "a large portion",      # contains "port"
    "portobello mushroom",  # contains "port"
    "sales report",         # contains "ale"
    "kale salad",           # contains "ale"
    "rump steak",           # contains "rum"
    "grumpy cake",          # contains "rum"
    # Food that borrows the word "cocktail". A bare "cocktail" is a catch-all
    # in the table, so any unrecognised named drink still counts as one — and
    # it read "jumbo shrimp with cocktail sauce" as a drink and put a unit
    # against a plate of shrimp.
    "Jumbo shrimp with cocktail sauce and flank steak",
    "shrimp cocktail",
    "prawn cocktail crisps",
    "fruit cocktail",
    "cocktail sausages",
    "cocktail onions",
    # Food that borrows a varietal or a brand. Naming grapes turned
    # "chardonnay vinegar" into a glass of wine until every vinegar was
    # excluded rather than just the two that had been listed.
    "chardonnay vinegar",
    "sherry vinegar",
    "champagne vinegar",
    "coronation chicken",   # word boundaries keep "corona" out of it
    "coronavirus bread",
    "rose water",           # only the accented "rosé" counts as wine
    "rosemary focaccia",
    "rose harissa",
    # Ordinary food with no drink word at all
    "chicken salad",
    "porridge with berries",
    None,
    "",
]


def test_not_alcohol():
    for name in NOT_ALCOHOL:
        assert units(name) is None, f"{name}: read as a drink"


def test_caffeine_and_alcohol_do_not_cross_contaminate():
    """The two inference tables run over the same name; a coffee must not pick
    up alcohol, and a drink must not pick up caffeine. 'Double espresso' is the
    trap — "double" scales spirits, not coffee."""
    from backend.routers.food import estimate_caffeine_mg

    assert units("double espresso") is None
    assert estimate_caffeine_mg("double espresso") == 126
    assert units("Irish coffee") is None      # not in the rules; stays unknown
    assert estimate_caffeine_mg("pint of lager") is None


def test_servings_are_per_single_serving():
    """Values are per serving; the caller multiplies by `servings`, so two
    pints is 3.2 drinks rather than anything the estimator does itself."""
    assert units("pint") == 1.6


# ─── The week the alcohol card charts ─────────────────────────────────────

from datetime import date as _date  # noqa: E402

from backend.routers.food import _alcohol_week_by_day as week_by_day  # noqa: E402

END = _date(2026, 8, 19)


def _row(day, drinks, logged):
    return {"log_date": day, "drinks": drinks, "logged": logged}


def test_week_is_seven_days_oldest_first():
    out = week_by_day([], END)
    assert len(out) == 7
    assert out[0].date == "2026-08-13"
    assert out[-1].date == "2026-08-19"


def test_a_day_with_nothing_logged_is_untracked_not_dry():
    """The distinction the chart is built on: an empty bar for a day he
    didn't log would claim he drank nothing, which nobody knows."""
    out = week_by_day([_row("2026-08-19", 2.0, 13)], END)
    missing = [d for d in out if d.date != "2026-08-19"]
    assert all(d.drinks == 0.0 for d in missing)
    assert all(d.tracked is False for d in missing)


def test_a_logged_day_with_no_drinks_is_tracked_and_zero():
    out = week_by_day([_row("2026-08-14", 0.0, 15)], END)
    day = next(d for d in out if d.date == "2026-08-14")
    assert day.drinks == 0.0 and day.tracked is True


def test_real_week_reads_back_in_order():
    rows = [
        _row("2026-08-13", 0.0, 4), _row("2026-08-14", 0.0, 15),
        _row("2026-08-15", 0.0, 9), _row("2026-08-16", 7.0, 15),
        _row("2026-08-17", 6.0, 16), _row("2026-08-18", 5.5, 7),
        _row("2026-08-19", 2.0, 13),
    ]
    out = week_by_day(rows, END)
    assert [d.drinks for d in out] == [0.0, 0.0, 0.0, 7.0, 6.0, 5.5, 2.0]
    assert all(d.tracked for d in out)
    # The card's own weekly figure has to agree with the bars beside it.
    assert round(sum(d.drinks for d in out), 1) == 20.5


def test_dates_come_back_as_strings_whatever_the_driver_returns():
    """psycopg hands back `date` objects; a plain string is also possible.
    Both have to match the ISO keys the fill loop builds."""
    out = week_by_day([_row(_date(2026, 8, 18), 5.5, 7)], END)
    day = next(d for d in out if d.date == "2026-08-18")
    assert day.drinks == 5.5 and day.tracked is True


def test_null_drinks_sum_is_zero_not_a_crash():
    out = week_by_day([_row("2026-08-19", None, 3)], END)
    day = next(d for d in out if d.date == "2026-08-19")
    assert day.drinks == 0.0 and day.tracked is True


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
