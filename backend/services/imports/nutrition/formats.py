"""Which app wrote a table, decided from its header row (spec §2, R1).

Columns are matched by header, never position. A header cell is reduced to
a base name and a unit ("Energy (kcal)" → ("energy", "kcal")); each base we
read maps to one field. Anything else is an unknown column: counted, never
stored or echoed (N-P4).

The column lists come from third-party parsers (NUT §1), not the vendors,
and none has been checked against a real export yet: every layout here is
`verified = False` until one is.

Layouts, finest first within a vendor:

  mfp_food_diary         MyFitnessPal, one row per food (the 2026 Premium
                         export's `food_diary.csv`, and the legacy "Meal
                         Level Nutrition Details" file with a `Food` column)
  mfp_nutrition_summary  MyFitnessPal, one row per meal per day
  cronometer_servings    Cronometer Food & Recipe Entries, one row per food
  cronometer_daily       Cronometer Daily Nutrition, one row per day, or per
                         group per day plus a Total row
  macrofactor_food_log   MacroFactor Food Log sheet, one row per food
  macrofactor_quick      MacroFactor Quick Export, one row per day
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

VENDORS = ("myfitnesspal", "cronometer", "macrofactor")
VENDOR_LABEL = {"myfitnesspal": "MyFitnessPal", "cronometer": "Cronometer", "macrofactor": "MacroFactor"}

# Fields a column can feed. Nutrients are row totals (servings = 1).
NUTRIENTS = ("calories", "protein", "carbs", "fat", "fiber", "sugar", "sodium", "caffeine", "alcohol")

# base name → field. Several spellings per field, because the parsers
# disagree on the unit suffix and on singular/plural.
_BASES = {
    "date": "date", "day": "date",
    "time": "time",
    "meal": "meal", "group": "meal", "meal name": "meal",
    "food": "name", "food name": "name", "name": "name", "food item": "name",
    "amount": "amount", "serving": "amount", "serving size": "amount", "servings": "amount",
    "serving qty": "amount_qty", "serving quantity": "amount_qty",
    "serving weight": "amount_weight",
    "calories": "calories", "energy": "calories",
    "protein": "protein",
    "carbohydrates": "carbs", "carbs": "carbs", "carbohydrate": "carbs", "total carbohydrates": "carbs",
    "fat": "fat", "total fat": "fat",
    "fiber": "fiber", "fibre": "fiber", "dietary fiber": "fiber",
    "sugar": "sugar", "sugars": "sugar",
    "sodium": "sodium",
    "caffeine": "caffeine",
    "alcohol": "alcohol",
    "completed": "completed",
}

# Columns known to belong to a layout but not read. Recognizing them keeps
# the schema check for cp1252 exact; they are not "unknown".
_KNOWN_IGNORED = {
    "net carbs", "saturated", "saturated fat", "polyunsaturated fat", "monounsaturated fat",
    "trans fat", "trans-fats", "cholesterol", "potassium", "vitamin a", "vitamin c", "calcium",
    "iron", "category", "note", "notes", "expenditure", "trend weight", "weight", "steps",
    "target calories", "target protein", "target fat", "target carbs", "sugar alcohols",
}

_UNIT_RE = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")
_ASCII_LETTERS = re.compile(r"[A-Za-z]")


def norm_unit(u: Optional[str]) -> Optional[str]:
    if u is None:
        return None
    u = u.strip().lower().replace("μ", "µ")
    return {"mcg": "µg", "ug": "µg", "µg": "µg", "kcal": "kcal", "cal": "kcal", "kj": "kj",
            "g": "g", "mg": "mg"}.get(u, u)


def split_header(cell: str) -> tuple[str, Optional[str]]:
    """("energy", "kcal") from "Energy (kcal)"; base lowercased and
    whitespace-collapsed; unit normalized (µ/μ/mcg are one unit)."""
    s = " ".join(str(cell or "").replace("﻿", "").split()).strip()
    m = _UNIT_RE.match(s)
    if m:
        return m.group(1).strip().lower(), norm_unit(m.group(2))
    return s.lower(), None


@dataclass
class Columns:
    """Where each field is, for one header row."""
    index: dict = field(default_factory=dict)      # field → column index
    units: dict = field(default_factory=dict)      # field → unit or None
    unknown: int = 0
    raw_bases: tuple = ()

    def has(self, *fields) -> bool:
        return all(f in self.index for f in fields)

    def nutrient_fields(self) -> list:
        return [f for f in NUTRIENTS if f in self.index]


# Units a stored field may be given in. A column whose unit is anything
# else ("Alcohol (drinks)", "Protein (oz)") is not read at all (W4): it is
# counted as unknown rather than stored as if it were the base unit.
_UNITS = {
    "calories": {None, "kcal", "kj"},
    "protein": {None, "g", "mg"}, "carbs": {None, "g", "mg"}, "fat": {None, "g", "mg"},
    "fiber": {None, "g", "mg"}, "sugar": {None, "g", "mg"},
    "sodium": {None, "mg", "g", "µg"}, "caffeine": {None, "mg", "g", "µg"},
    "alcohol": {None, "g"},
}


def map_columns(header: list) -> Columns:
    c = Columns()
    bases = []
    for i, cell in enumerate(header):
        base, unit = split_header(cell)
        bases.append(base)
        f = _BASES.get(base)
        if f in _UNITS and unit not in _UNITS[f]:
            c.unknown += 1
            continue
        if f is None or f in c.index:
            if f is None and base not in _KNOWN_IGNORED and base:
                c.unknown += 1
            continue
        c.index[f] = i
        c.units[f] = unit
    c.raw_bases = tuple(bases)
    return c


@dataclass(frozen=True)
class Layout:
    id: str
    vendor: str
    granularity: str          # entry | meal | day  (day may be meal when groups exist)
    verified: bool = False


LAYOUTS = {
    "mfp_food_diary": Layout("mfp_food_diary", "myfitnesspal", "entry"),
    "mfp_nutrition_summary": Layout("mfp_nutrition_summary", "myfitnesspal", "meal"),
    "cronometer_servings": Layout("cronometer_servings", "cronometer", "entry"),
    "cronometer_daily": Layout("cronometer_daily", "cronometer", "day"),
    "macrofactor_food_log": Layout("macrofactor_food_log", "macrofactor", "entry"),
    "macrofactor_quick": Layout("macrofactor_quick", "macrofactor", "day"),
}


def classify_csv(header: list) -> Optional[str]:
    """The layout of a CSV header row, or None. Cronometer names its date
    column `Day` (servings) or `Date` (daily) and its meal column `Group`;
    MyFitnessPal names them `Date` and `Meal`; MacroFactor ships no CSV."""
    c = map_columns(header)
    bases = set(c.raw_bases)
    if not c.has("date"):
        return None
    if "meal" in bases and "calories" in bases and c.has("calories"):
        return "mfp_food_diary" if c.has("name") else "mfp_nutrition_summary"
    if "food name" in bases and ("group" in bases or "day" in bases):
        return "cronometer_servings"
    if "energy" in bases or "completed" in bases:
        if "food name" not in bases:
            return "cronometer_daily"
    return None


def classify_sheet(header: list) -> Optional[str]:
    """The layout of a MacroFactor workbook sheet's header row, or None."""
    c = map_columns(header)
    bases = set(c.raw_bases)
    if not c.has("date", "calories"):
        return None
    if "food name" in bases and ("serving size" in bases or "serving qty" in bases):
        return "macrofactor_food_log"
    if "expenditure" in bases or "trend weight" in bases:
        return "macrofactor_quick"
    return None


def looks_like_nutrition_header(header: list) -> bool:
    """A header that looks like one of our layouts translated: several
    unit-suffixed columns (g, mg, kcal, kJ) and not one of them an English
    macro name (protein, fat, carbs). Another app's English CSV has those
    and is refused as unsupported, not as non-English. Used only to choose
    between two refusals."""
    units = 0
    for cell in header:
        base, unit = split_header(cell)
        if unit in ("g", "mg", "kcal", "kj", "µg"):
            units += 1
            if _BASES.get(base) in ("protein", "fat", "carbs"):
                return False
    return units >= 3


_SCHEMA_CELL = re.compile(r"^[A-Za-z0-9 ()%,./+\-µ]{1,64}$")


def exact_known_header(header: list) -> bool:
    """The cp1252 rung of the encoding ladder (N-P1) accepts a file only
    when its header is a layout we know and every header cell is plain
    schema text (ASCII letters, digits, units, µ). A mis-decoded UTF-8
    header (`Âµg`) or another language fails this."""
    if not header or classify_csv(header) is None:
        return False
    return all(_SCHEMA_CELL.match(str(c).strip() or "") for c in header)
