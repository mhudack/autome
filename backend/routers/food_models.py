"""Shared Pydantic models and caffeine/alcohol estimators for food routers."""

import re
from datetime import datetime, time
from typing import Literal, Optional
from pydantic import BaseModel

from ..utils.day import wall_time_to_utc

MealType = Literal['breakfast', 'lunch', 'dinner', 'snacks']


class FoodLogCreate(BaseModel):
    log_date: str  # YYYY-MM-DD
    # Optional wall-clock time, "HH:MM". When absent the row keeps the
    # created_at default, which is what every existing entry has — this is
    # additive, so nothing needs backfilling.
    log_time: Optional[str] = None
    meal: MealType
    food_id: Optional[int] = None
    food_name: str
    servings: float = 1
    calories: Optional[float] = None
    protein: Optional[float] = None
    carbs: Optional[float] = None
    fat: Optional[float] = None
    fiber: Optional[float] = None
    sugar: Optional[float] = None
    sodium: Optional[float] = None
    caffeine: Optional[float] = None  # mg per serving; auto-inferred for coffee/tea if omitted
    alcohol_drinks: Optional[float] = None  # US standard drinks per serving; auto-inferred if omitted
    photo_ids: Optional[list[int]] = None  # estimation photos to link to this entry


class FoodLogUpdate(BaseModel):
    # "HH:MM" local. Maps to created_at, not to a column of its own — see the
    # translation in update_food_log, which is why it can't go through the
    # generic field loop.
    log_time: Optional[str] = None
    log_date: Optional[str] = None
    meal: Optional[MealType] = None
    food_name: Optional[str] = None
    servings: Optional[float] = None
    calories: Optional[float] = None
    protein: Optional[float] = None
    carbs: Optional[float] = None
    fat: Optional[float] = None
    fiber: Optional[float] = None
    sugar: Optional[float] = None
    sodium: Optional[float] = None
    caffeine: Optional[float] = None
    alcohol_drinks: Optional[float] = None


class FoodLogResponse(BaseModel):
    id: int
    log_date: str
    meal: str
    food_id: Optional[int] = None
    food_name: str
    servings: float
    calories: Optional[float] = None
    protein: Optional[float] = None
    carbs: Optional[float] = None
    fat: Optional[float] = None
    fiber: Optional[float] = None
    sugar: Optional[float] = None
    sodium: Optional[float] = None
    caffeine: Optional[float] = None
    alcohol_drinks: Optional[float] = None
    created_at: str
    photo_ids: list[int] = []
    # HUD-27 provenance, additive. `source` is 'fulldna' for anything logged
    # here, else the app a file import came from; `granularity` is 'entry',
    # 'meal' or 'day' for imported rows (None for fulldna); `source_meal` is
    # the app's own meal label. For an imported row, NULL caffeine or
    # alcohol means the app didn't record it, not zero.
    source: str = 'fulldna'
    source_meal: Optional[str] = None
    granularity: Optional[str] = None


class DailyNutrition(BaseModel):
    date: str
    total_calories: float
    total_protein: float
    total_carbs: float
    total_fat: float
    total_fiber: float
    total_sugar: float
    total_sodium: float
    total_caffeine: float
    total_alcohol_drinks: float
    meals: dict
    # HUD-27: False when every row that day came from an import that has no
    # such column (MyFitnessPal), so the 0 above means "not recorded".
    caffeine_recorded: bool = True
    alcohol_recorded: bool = True
    sources: list[str] = []
    # HUD-26: what other apps wrote to Apple Health that day, by app. The
    # totals above already include it; `both_sources` is true when the day
    # also has food logged here.
    imported: list[dict] = []
    both_sources: bool = False
    # Calorie goal for THIS day, derived under the configured goal mode
    # (fixed / activity / deficit). `adjusted_calorie_goal` is the value to
    # show against intake; the Oura figures it came from are exposed too.
    calorie_goal: int = 2000
    goal_mode: str = 'activity'
    adjusted_calorie_goal: int = 2000
    active_calories: int = 0   # Oura active calories for the day
    burned_calories: int = 0   # Oura total calorie expenditure for the day
    # HUD-538: additive macro/calorie goals matching /api/food/goals so
    # FoodWidget can render from a single /api/food/summary request.
    goals: Optional[dict] = None


class CaffeineEntry(BaseModel):
    id: int
    food_name: str
    caffeine: float          # mg for this entry (already × servings)
    logged_at: str           # ISO timestamp (food_log.created_at)
    meal: str
    # HUD-27: 'meal' and 'day' rows are imported totals with no real time
    # (`timed` False): they count in the total, and timing views skip them.
    granularity: Optional[str] = None
    source: str = 'fulldna'
    timed: bool = True


class CaffeineReport(BaseModel):
    date: str
    total_caffeine: float    # mg; includes `imported`
    entries: list[CaffeineEntry]
    # HUD-26: caffeine other apps wrote to Apple Health that day, one read-only
    # line per app: {source_bundle, source_name, caffeine_mg}.
    imported: list[dict] = []


# US Dietary Guidelines for Americans: men, at most 2 drinks a day. Used when
# no personal limit is set — the point of m095 is that this is a fallback
# rather than the answer.
DEFAULT_WEEKLY_ALCOHOL_GOAL = 14.0


class AlcoholEntry(BaseModel):
    id: int
    food_name: str
    alcohol_drinks: float     # US standard drinks for this entry (already × servings)
    logged_at: str           # ISO timestamp (food_log.created_at)
    meal: str
    granularity: Optional[str] = None
    source: str = 'fulldna'
    timed: bool = True


class AlcoholDay(BaseModel):
    date: str
    drinks: float
    # Whether anything at all was logged that day. A day with no food_log rows
    # is untracked, not dry, and a zero bar would claim otherwise — the chart
    # draws those as an empty slot instead.
    tracked: bool


class AlcoholReport(BaseModel):
    date: str
    total_alcohol_drinks: float   # US standard drinks for the day
    # Rolling 7 days ending on `date`. The UK Chief Medical Officers' guideline
    # (14 drinks/week) is a weekly number, so a day in isolation can't answer the
    # question the diary is being asked.
    week_drinks: float
    # The user's own weekly limit, or the US guideline when they haven't set
    # one. Named "guideline" for the consumers that already read it.
    weekly_guideline: float = DEFAULT_WEEKLY_ALCOHOL_GOAL
    entries: list[AlcoholEntry]
    # The same 7 days `week_drinks` sums, day by day and oldest first, so the
    # week can be read as a shape rather than one number.
    week_by_day: list[AlcoholDay] = []
    # HUD-26: alcohol other apps wrote to Apple Health that day, one read-only
    # line per app: {source_bundle, source_name, alcohol_drinks}. Counted in
    # the totals and in `week_by_day`.
    imported: list[dict] = []



def _logged_at(conn, user_id: int, log_date: str,
               log_time: Optional[str]) -> Optional[str]:
    """Combine a log date and an "HH:MM" into the naive-UTC timestamp the
    created_at column holds. Returns None when no time was given, so the
    INSERT falls back to CURRENT_TIMESTAMP and behaves exactly as before.

    The time the user types is wall-clock time wherever he was, but created_at
    is naive UTC — everything reading it appends a Z. Converting here keeps
    "09:45" displaying as 09:45 rather than drifting by the offset.

    This used to read every typed time as Europe/London, which put a 20:00
    New York dinner at 19:00 UTC — an hour before it happened, and on days
    around midnight on the wrong date entirely. `wall_time_to_utc` reads it in
    the zone he was actually in at that hour.
    """
    if not log_time:
        return None
    try:
        hh, mm = (int(x) for x in log_time.split(":")[:2])
    except (ValueError, TypeError):
        return None
    if not (0 <= hh < 24 and 0 <= mm < 60):
        return None
    try:
        utc = wall_time_to_utc(conn, user_id, log_date, time(hour=hh, minute=mm))
    except ValueError:
        # A malformed log_date. Same contract as before: no timestamp, so the
        # INSERT falls back to CURRENT_TIMESTAMP.
        return None
    return utc.isoformat(sep=" ")


_CAFFEINE_RULES: list[tuple[tuple[str, ...], float]] = [
    # Decaf first — must beat the generic coffee/tea/espresso matches.
    (("decaf", "decaffeinated"), 3),
    # Teas
    (("herbal tea", "rooibos", "chamomile", "peppermint tea", "mint tea", "ginger tea"), 0),
    (("matcha",), 70),
    (("green tea",), 28),
    (("white tea",), 30),
    (("oolong",), 38),
    (("chai",), 50),
    (("iced tea", "ice tea"), 25),
    (("black tea", "english breakfast", "earl grey", "breakfast tea"), 47),
    (("tea",), 47),
    # Coffees
    (("v60",), 175),  # the user's standard 25g-bean pour-over (checked before generic coffee)
    (("cold brew", "nitro"), 200),
    (("double espresso", "doppio", "two shot", "double shot"), 126),
    (("espresso", "ristretto"), 63),
    (("americano", "long black"), 95),
    (("flat white",), 130),
    (("latte", "cappuccino", "macchiato", "cortado", "mocha", "cafe au lait", "café au lait"), 75),
    (("instant coffee",), 62),
    (("drip", "filter coffee", "brewed", "pour over", "pour-over", "black coffee", "americano"), 95),
    (("coffee", "espresso"), 95),
]

_CAFFEINE_EXCLUSIONS: tuple[str, ...] = (
    "coffee cake", "coffee walnut cake", "tea cake", "teacake", "tea egg",
    "tea-smoked", "tea smoked", "coffee rub", "coffee-rubbed", "espresso rub",
    "coffee scrub",
)


def estimate_caffeine_mg(food_name: Optional[str]) -> Optional[float]:
    """Best-effort caffeine (mg) per serving inferred from a drink's name.
    Returns None when the name isn't a recognised coffee/tea drink.

    Matches on whole words so substrings don't false-positive — e.g. "steak"
    must not match "tea", nor "platter" match "latte" — and skips foods that
    merely borrow a coffee/tea word (e.g. "coffee cake")."""
    if not food_name:
        return None
    name = food_name.lower()
    if any(ex in name for ex in _CAFFEINE_EXCLUSIONS):
        return None
    for needles, mg in _CAFFEINE_RULES:
        if any(re.search(r"\b" + re.escape(n) + r"\b", name) for n in needles):
            return float(mg)
    return None


# UK alcohol units for a logged drink. 1 unit = 10 ml of pure ethanol, so
# units = volume_ml × ABV% / 1000. Modelling it that way — rather than hardcoding
# a total per drink name — keeps the measure and the style independent, which is
# how drinks are actually described: "a pint of Guinness" is a stout's 4.2% in a
# 568 ml glass (2.4 units), not a lager's 5% (2.8).
#
# Each style carries its typical ABV and the measure it's served in by default;
# a measure named in the text overrides that default.

# A US standard drink is 14 g of pure ethanol. Ethanol's density is
# 0.789 g/ml, so:  drinks = ml x (ABV/100) x 0.789 / 14
# The UK unit this replaced was 8 g (10 ml) of ethanol, which is why every
# stored figure had to be scaled by 8/14 in m094 — a US drink is 1.75 UK
# units, so the same beer is a smaller number now.
_ETHANOL_G_PER_ML = 0.789
_GRAMS_PER_US_DRINK = 14.0
_DRINKS_PER_ML_PERCENT = _ETHANOL_G_PER_ML / (100.0 * _GRAMS_PER_US_DRINK)

# (needles, abv_pct, default_ml). Checked in order, most specific first.
_BEER_STYLES: list[tuple[tuple[str, ...], float, int]] = [
    # Brands, because that is how a beer gets written down. "Bud Light",
    # "Corona Extra" and "Modelo Especial with lime" all returned nothing,
    # which under-counts — the worse direction for a number being watched.
    # Bottles and cans by default, not pints; a measure in the text still wins.
    (("bud light", "coors light", "miller lite", "michelob ultra"), 4.2, 355),
    (("corona", "modelo", "pacifico", "dos equis", "sol cerveza"), 4.5, 355),
    (("heineken", "stella artois", "peroni", "birra moretti", "san miguel",
      "amstel", "carlsberg", "asahi", "sapporo", "tsingtao", "estrella",
      "mahou", "budweiser", "coors", "kronenbourg"), 5.0, 330),
    (("session ipa", "session ale"), 4.0, 568),
    (("ipa", "pale ale", "craft beer"), 5.5, 568),
    (("stout", "porter", "guinness"), 4.2, 568),
    (("cider",), 4.5, 568),
    (("bitter", "mild"), 4.0, 568),
    (("lager", "pilsner", "ale", "beer"), 5.0, 568),
]

_WINE_STYLES: list[tuple[tuple[str, ...], float, int]] = [
    (("port", "sherry", "madeira", "vermouth", "fortified wine"), 19.0, 75),
    (("champagne", "prosecco", "cava", "sparkling wine", "crémant"), 12.0, 125),
    (("dessert wine", "sauternes"), 14.0, 100),
    # A wine is named by its grape or its region far more often than by the
    # word "wine". These sit after the sparkling and fortified entries so
    # "rosé champagne" is still champagne, and before the generic one so
    # "Pinot noir (glass)" stops being nothing at all.
    (("pinot noir", "cabernet sauvignon", "cabernet", "merlot", "malbec",
      "shiraz", "syrah", "tempranillo", "sangiovese", "grenache", "zinfandel",
      "nebbiolo", "barolo", "chianti", "rioja", "bordeaux", "burgundy",
      "beaujolais", "côtes du rhône", "cotes du rhone", "pinotage",
      "carmenère", "carmenere"), 13.5, 175),
    (("sauvignon blanc", "chardonnay", "pinot grigio", "pinot gris",
      "riesling", "albariño", "albarino", "chenin blanc", "viognier",
      "gewürztraminer", "gewurztraminer", "muscadet", "sancerre", "chablis",
      "verdejo", "grüner veltliner", "gruner veltliner", "vinho verde",
      "picpoul"), 12.5, 175),
    # Accented only: bare "rose" is rose water and rose harissa.
    (("rosé", "white zinfandel"), 12.0, 175),
    (("red wine", "white wine", "rosé wine", "rose wine", "wine"), 12.0, 175),
]

# Spirits are 40% unless stated; a UK pub single is 25 ml (1.0 unit).
_SPIRIT_STYLES: list[tuple[tuple[str, ...], float, int]] = [
    (("liqueur", "baileys", "amaretto", "limoncello"), 20.0, 50),
    (("gin", "vodka", "whisky", "whiskey", "rum", "tequila", "brandy",
      "cognac", "bourbon", "scotch", "mezcal"), 40.0, 25),
    (("absinthe",), 60.0, 25),
    (("sake",), 15.0, 100),
]

# Measures. Most specific first so "half pint" beats "pint" and "half bottle"
# beats "bottle". Applied to whichever category matched.
_BEER_MEASURES: list[tuple[tuple[str, ...], int]] = [
    (("half pint", "half-pint"), 284),
    (("bottle", "330ml"), 330),
    (("can", "440ml"), 440),
    (("pint",), 568),
]
_WINE_MEASURES: list[tuple[tuple[str, ...], int]] = [
    (("half bottle",), 375),
    (("bottle", "750ml"), 750),
    (("large glass", "250ml"), 250),
    (("small glass", "125ml"), 125),
    (("glass", "175ml"), 175),
]
_SPIRIT_MEASURES: list[tuple[tuple[str, ...], int]] = [
    (("quadruple",), 100),
    (("triple",), 75),
    (("double",), 50),
    (("single", "shot"), 25),
]

# Cocktails already imply their measures, so they carry a flat unit figure.
# US standard drinks. These were UK units (2.2 / 1.6 / 1.3 / 1.1 / 1.8) and
# are the same quantities of alcohol restated: x 8/14.
_COCKTAILS: list[tuple[tuple[str, ...], float]] = [
    (("negroni", "old fashioned", "manhattan", "martini"), 1.3),
    (("margarita", "daiquiri", "mojito", "cosmopolitan"), 0.9),
    (("aperol spritz", "spritz"), 0.7),
    (("alcopop", "hard seltzer"), 0.6),
    (("cocktail",), 1.0),
]

# Names that declare no alcohol. Checked before the styles so "non-alcoholic
# beer" doesn't come back as a pint. Recorded as 0.0 rather than None — that a
# drink was alcohol-free is a fact worth keeping, not missing data.
_ALCOHOL_FREE: tuple[str, ...] = (
    "non-alcoholic", "non alcoholic", "alcohol-free", "alcohol free",
    "zero alcohol", "no alcohol", "0% abv", "0.0% abv", "mocktail",
    # Brands sell a 0.0, and now that the brand itself is recognised the
    # zero has to be checked first or "Heineken 0.0" reads as a Heineken.
    "0.0%", "0.0 abv", "non-alc", "zero-alcohol",
    # Brands write the zero as a bare "0.0" — Heineken 0.0, Guinness 0.0.
    # Space-prefixed so it cannot match inside a longer figure.
    " 0.0", " 0%",
    "virgin mojito", "nosecco",
)

# Foods that contain a drink word but aren't an alcoholic drink (or have had
# the alcohol cooked off). Checked before everything so "wine gums" isn't read
# as a glass of wine, nor "a pint of milk" as a beer.
_ALCOHOL_EXCLUSIONS: tuple[str, ...] = (
    "wine gum", "beer bread", "beer batter", "beer-battered", "beer can chicken",
    "beer nuts", "beer cheese", "wine vinegar", "cider vinegar", "cooking wine",
    "wine sauce", "red wine jus", "rum truffle", "rum ball", "brandy butter",
    # Any vinegar, not just the two that happened to be listed — naming
    # varietals turned "chardonnay vinegar" into a glass of wine.
    "vinegar",
    "vodka sauce", "vodka pasta", "penne alla vodka", "tiramisu",
    "sherry trifle", "root beer", "ginger beer", "whisky sauce", "bourbon glaze",
    "port salut", "pint of milk", "pint of water", "pint of juice",
    "rum raisin", "rum and raisin", "bourbon biscuit", "port wine cheese",
    # "cocktail" on its own is a catch-all below, so any unrecognised named
    # drink still counts as one. The word is also a food word, and the
    # catch-all read "jumbo shrimp with cocktail sauce" as a drink and put a
    # unit against a plate of shrimp.
    "cocktail sauce", "prawn cocktail", "shrimp cocktail", "seafood cocktail",
    "crayfish cocktail", "crab cocktail", "lobster cocktail", "fruit cocktail",
    "cocktail onion", "cocktail sausage", "cocktail stick",
    "coronavirus", "corona virus",
)


def _matches(name: str, needles: tuple[str, ...]) -> bool:
    """Whole-word match, so "portion" doesn't match "port" nor "gingerbread"
    match "gin"."""
    return any(re.search(r"\b" + re.escape(n) + r"\b", name) for n in needles)


def _units_for(name: str, styles, measures) -> Optional[float]:
    """Volume × ABV for the first style that matches, using a measure named in
    the text if there is one, else that style's default serving."""
    for needles, abv, default_ml in styles:
        if _matches(name, needles):
            ml = default_ml
            for m_needles, volume in measures:
                if _matches(name, m_needles):
                    ml = volume
                    break
            return round(ml * abv * _DRINKS_PER_ML_PERCENT, 1)
    return None


def estimate_alcohol_drinks(food_name: Optional[str]) -> Optional[float]:
    """Best-effort US standard drinks per serving inferred from a drink's name.
    Returns None when the name isn't a recognised alcoholic drink, and 0.0 when
    it's explicitly alcohol-free.

    Matches on whole words so substrings don't false-positive — e.g. "portion"
    must not match "port", nor "rump" match "rum" — and skips foods that merely
    borrow a drink word (e.g. "wine gums", "beer batter")."""
    if not food_name:
        return None
    name = food_name.lower()
    if any(ex in name for ex in _ALCOHOL_EXCLUSIONS):
        return None
    if any(free in name for free in _ALCOHOL_FREE):
        return 0.0
    # Cocktails first: a named cocktail shouldn't be reduced to its base spirit.
    for needles, units in _COCKTAILS:
        if _matches(name, needles):
            return float(units)
    for styles, measures in (
        (_WINE_STYLES, _WINE_MEASURES),
        (_BEER_STYLES, _BEER_MEASURES),
        (_SPIRIT_STYLES, _SPIRIT_MEASURES),
    ):
        units = _units_for(name, styles, measures)
        if units is not None:
            return units
    # A bare "pint" names no style, but in UK usage it's beer — assume a 5%
    # lager rather than lose the entry. Only the pint measures are unambiguous
    # enough for this; a bare "bottle" or "can" could be anything.
    for needles, volume in ((("half pint", "half-pint"), 284), (("pint",), 568)):
        if _matches(name, needles):
            return round(volume * 5.0 * _DRINKS_PER_ML_PERCENT, 1)
    return None

