"""Turning a nutrition export into `food_log` records (spec §2–§3). PURE.

  1. read       read.read: container, encoding ladder, record caps
  2. layout     formats: which vendor and layout, by header; one vendor a file
  3. per file   date order (M/D vs D/M), decimal mark, energy unit — decided
                once from every cell, never per cell
  4. rows       dates 2000-01-01..today+1; numbers whitelisted before
                float() (N-P3); ranges; blank is NULL, never 0
  5. levels     Cronometer `Total` rows dropped (label, or last row = sum of
                the others ±1%); per day the finest granularity wins, the
                coarser rows are `superseded`
  6. keys       sha256(granularity, date, group, time, name, amount) plus an
                occurrence ordinal, so two identical coffees are two rows

Every record carries `servings = 1` and the row's totals. Times are the
row's local wall time as "HH:MM" (`local_time`); `load` turns that into
`created_at` through the person's timezone history, because a parse may not
read the database.

Skip reasons (closed): invalid_row, out_of_range, total_row, superseded,
empty. `conflict_skipped` is added by `load`.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Optional

from ..contract import ImportContext, ImportSummary, ParseResult, Record
from ....utils.text import clean_label
from . import formats as F
from .errors import fail
from .read import read

SKIP_REASONS = frozenset({"invalid_row", "out_of_range", "total_row", "superseded", "conflict_skipped",
                          "empty"})
MAX_INVALID_FRACTION = 0.01
MIN_DATE = date(2000, 1, 1)
KJ_PER_KCAL = 4.184
MAX_PLAUSIBLE_KCAL_DAY = 5000.0      # median day, when the unit couldn't be told (W3)
GRAMS_PER_DRINK = 14.0
NAME_CAP = 200

RANK = {"entry": 0, "meal": 1, "day": 2}
MEAL_HOUR = {"breakfast": "08:00", "lunch": "12:30", "dinner": "19:00", "snacks": "15:00"}
DAY_TIME = "12:00"

# Per-row ceilings (N-P3). Calories may be negative (MFP quick-add
# corrections) but not below -5,000; every other nutrient is ≥ 0.
CEILING = {"calories": (-5000.0, 20000.0), "protein": (0.0, 1000.0), "carbs": (0.0, 2000.0),
           "fat": (0.0, 1000.0), "fiber": (0.0, 500.0), "sugar": (0.0, 2000.0),
           "sodium": (0.0, 100000.0), "caffeine": (0.0, 5000.0), "alcohol": (0.0, 1400.0)}

_MEALS = {"breakfast": "breakfast", "lunch": "lunch", "dinner": "dinner", "snack": "snacks",
          "snacks": "snacks"}
_TOTAL_LABELS = {"total", "totals", "daily total", "day total"}

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MONTHS.update({"sept": 9, "january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7,
                "august": 8, "september": 9, "october": 10, "november": 11, "december": 12})

_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$")
_NUMERIC_DATE_RE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?$")
_MON_D_Y_RE = re.compile(r"^([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})$")
_D_MON_Y_RE = re.compile(r"^(\d{1,2}) ([A-Za-z]{3,9})\.?,? (\d{4})$")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*([AaPp]\.?[Mm]\.?)?$")

_NUM_DOT = re.compile(r"^-?[0-9]{1,7}(\.[0-9]{1,4})?$")
_NUM_DOT_THOUSANDS = re.compile(r"^-?[0-9]{1,3}(,[0-9]{3}){1,2}(\.[0-9]{1,4})?$")
_NUM_COMMA = re.compile(r"^-?[0-9]{1,7}(,[0-9]{1,4})?$")
_NUM_COMMA_THOUSANDS = re.compile(r"^-?[0-9]{1,3}(\.[0-9]{3}){1,2}(,[0-9]{1,4})?$")
_EVIDENCE_DOT = re.compile(r"^-?[0-9]+\.([0-9]{1,2}|[0-9]{4})$|[0-9],[0-9]{3}\.[0-9]")
_EVIDENCE_COMMA = re.compile(r"^-?[0-9]+,([0-9]{1,2}|[0-9]{4})$|[0-9]\.[0-9]{3},[0-9]")


class _Bad(Exception):
    """A cell that makes its row invalid. Carries a reason, never the value."""

    def __init__(self, reason: str = "invalid_row"):
        self.reason = reason


# ------------------------------------------------------------ per file --

def _date_order(cells) -> Optional[str]:
    """'mdy', 'dmy', or None (no numeric dates). Refuses a file whose
    numeric dates can't be told apart, or that uses both orders."""
    first_big = second_big = ambiguous = False
    seen = False
    for s in cells:
        if not isinstance(s, str):
            continue
        m = _NUMERIC_DATE_RE.match(s.strip())
        if not m:
            continue
        seen = True
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12:
            first_big = True
        elif b > 12:
            second_big = True
        elif a != b:
            ambiguous = True
    if not seen:
        return None
    if first_big and second_big:
        return "mixed"
    if first_big:
        return "dmy"
    if second_big:
        return "mdy"
    if ambiguous:
        raise fail("ambiguous_dates")
    return "mdy"                     # every date has day == month: either reads the same


def _decimal_mark(cells) -> str:
    dot = comma = False
    for s in cells:
        if not isinstance(s, str) or not s:
            continue
        s = s.strip()
        if _EVIDENCE_DOT.search(s):
            dot = True
        elif _EVIDENCE_COMMA.search(s):
            comma = True
        if dot:
            break
    return "," if comma and not dot else "."


def parse_date(v, order: Optional[str]) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if not isinstance(v, str):
        raise _Bad()
    s = " ".join(v.split())
    try:
        m = _ISO_RE.match(s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _NUMERIC_DATE_RE.match(s)
        if m:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if order == "dmy":
                return date(y, b, a)
            if order == "mixed":
                raise _Bad()
            return date(y, a, b)
        m = _MON_D_Y_RE.match(s)
        if m and m.group(1).lower() in _MONTHS:
            return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
        m = _D_MON_Y_RE.match(s)
        if m and m.group(2).lower() in _MONTHS:
            return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    except ValueError:
        raise _Bad() from None
    raise _Bad()


def parse_time(v) -> Optional[str]:
    """"HH:MM" local, or None when the cell is blank or unreadable."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, time):
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        f = float(v)
        if math.isfinite(f) and 0 <= f < 1:            # an Excel day fraction
            minutes = int(round(f * 1440)) % 1440
            return f"{minutes // 60:02d}:{minutes % 60:02d}"
        return None
    s = str(v).strip()
    if not s:
        return None
    m = _TIME_RE.match(s)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    ampm = (m.group(4) or "").lower().replace(".", "")
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = (h % 12) + (12 if ampm == "pm" else 0)
    if not (0 <= h < 24 and 0 <= mi < 60):
        return None
    return f"{h:02d}:{mi:02d}"


def parse_number(v, mark: str) -> Optional[float]:
    """A finite number, or None for a blank cell. Strings are matched
    against a whitelist before float() (N-P3): no nan, inf, exponents,
    underscores or non-ASCII digits."""
    if v is None:
        return None
    if isinstance(v, bool):
        raise _Bad()
    if isinstance(v, (int, float)):
        f = float(v)
        if not math.isfinite(f) or abs(f) >= 1e7:
            raise _Bad()
        return f
    if isinstance(v, (datetime, date, time)):
        raise _Bad()
    s = str(v).strip()
    if not s:
        return None
    if mark == ",":
        if _NUM_COMMA.match(s):
            return float(s.replace(",", "."))
        if _NUM_COMMA_THOUSANDS.match(s):
            return float(s.replace(".", "").replace(",", "."))
    else:
        if _NUM_DOT.match(s):
            return float(s)
        if _NUM_DOT_THOUSANDS.match(s):
            return float(s.replace(",", ""))
    raise _Bad()


def _scale(fieldname: str, unit: Optional[str]) -> float:
    """Multiplier from the header's unit to ours (g, mg for sodium and
    caffeine). Calories are handled separately (kJ)."""
    if fieldname in ("sodium", "caffeine"):
        return {"g": 1000.0, "µg": 0.001}.get(unit or "mg", 1.0)
    return {"mg": 0.001, "µg": 0.000001}.get(unit or "g", 1.0)


def _meal_of(label: Optional[str]) -> tuple[str, Optional[str]]:
    """(meal, source_meal). Breakfast/Lunch/Dinner/Snack(s) map; anything
    else is snacks, with the cleaned label kept."""
    clean = clean_label(label, 60) if label is not None else None
    if not clean:
        return "snacks", None
    return _MEALS.get(clean.lower(), "snacks"), clean


def _truthy(v) -> Optional[bool]:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "yes", "y", "1", "x"):
        return True
    if s in ("false", "no", "n", "0"):
        return False
    return None


# ------------------------------------------------------------- parse --

def _vendor_tables(r):
    vendors = {F.LAYOUTS[t.layout].vendor for t in r.tables}
    if len(vendors) > 1:
        raise fail("unsupported_format")
    return vendors.pop()


def _refuse_unknown(r):
    if r.container == "zip":
        raise fail("no_nutrition" if r.other_members else "unsupported_format")
    if r.container == "xlsx":
        raise fail("unsupported_format")
    t = r.tables[0] if r.tables else None
    candidates = (t.preamble if t is not None and t.preamble else []) + ([t.header] if t else [])
    if any(F.looks_like_nutrition_header(h) for h in candidates if h):
        raise fail("not_english")
    raise fail("unsupported_format")


def parse(path: Path, ctx: ImportContext) -> ParseResult:
    path = Path(path)
    r = read(path)
    tables = [t for t in r.tables if t.layout]
    if not tables:
        _refuse_unknown(r)
    r.tables = tables
    vendor = _vendor_tables(r)
    today = ctx.now.date() if isinstance(ctx.now, datetime) else date.today()
    max_date = today + timedelta(days=1)

    cols = [F.map_columns(t.header) for t in tables]
    for t, c in zip(tables, cols):
        if t.layout == "cronometer_servings" and not c.nutrient_fields():
            raise fail("no_nutrients")
        if not c.nutrient_fields():
            raise fail("unsupported_format")

    # Per file: date order and decimal mark, from every cell at once.
    date_cells, num_cells = [], []
    for t, c in zip(tables, cols):
        di = c.index["date"]
        nis = [c.index[f] for f in c.nutrient_fields()]
        for _line, cells in t.rows:
            if cells is None:
                continue
            if di < len(cells):
                date_cells.append(cells[di])
            for i in nis:
                if i < len(cells) and isinstance(cells[i], str):
                    num_cells.append(cells[i])
    order = _date_order(date_cells)
    mark = _decimal_mark(num_cells)

    # HUD-78: the person's answer to "kcal or kJ?", asked in the preview when
    # the unit was a guess. Applied only to a table whose unit was the
    # default; a labeled or ratio-detected unit is never overridden.
    chosen = str((ctx.options or {}).get("energy_unit") or "").strip().lower() or None
    if chosen not in ("kcal", "kj"):
        chosen = None
    # The preview's read: a guessed unit is never refused there, so the
    # person can be asked (a typical kJ file's days read 8,000-10,000 as
    # kcal). The confirm's re-parse, and any other caller, refuses an
    # implausible kcal day as before.
    preview = bool((ctx.options or {}).get("preview"))

    summary = ImportSummary()
    candidates = []        # dicts, in file order
    invalid = out_of_range = 0
    energy_units = set()
    day_completed: dict = {}
    window = set()

    for ti, (t, c) in enumerate(zip(tables, cols)):
        layout = F.LAYOUTS[t.layout]
        gran = layout.granularity
        has_group = "meal" in c.index
        if t.layout == "cronometer_daily":
            gran = "meal" if has_group else "day"
        e_unit = c.units.get("calories")
        rows = []
        for line, cells in t.rows:
            summary.parsed += 1
            if cells is None:
                invalid += 1
                summary.skip("invalid_row")
                continue

            def cell(f):
                i = c.index.get(f)
                if i is None or i >= len(cells):
                    return None
                v = cells[i]
                return None if isinstance(v, str) and not v.strip() else v

            try:
                d = parse_date(cell("date"), order)
            except _Bad:
                invalid += 1
                summary.skip("invalid_row")
                continue
            if not (MIN_DATE <= d <= max_date):
                out_of_range += 1
                summary.skip("out_of_range")
                continue
            try:
                vals = {f: parse_number(cell(f), mark) for f in c.nutrient_fields()}
            except _Bad:
                invalid += 1
                summary.skip("invalid_row")
                continue
            if gran == "entry" and not clean_label(cell("name"), NAME_CAP):
                # A food row with no name: blank, or (xlsx) a formula with no
                # cached value, which `data_only` reads as None (N-X4).
                invalid += 1
                summary.skip("invalid_row")
                continue
            rows.append({"line": line, "date": d, "vals": vals, "group": cell("meal"),
                         "time": cell("time"), "name": cell("name"),
                         "amount": cell("amount"), "amount_qty": cell("amount_qty"),
                         "completed": cell("completed"), "table": ti, "gran": gran})
            window.add(d)

        # Energy unit: the header's, else a ratio near 4.2 against the
        # macros means kJ (NUT §1). Calories are never otherwise recomputed.
        unit = e_unit if e_unit in ("kcal", "kj") else None
        unit_source = "header" if unit else None
        if unit is None:
            ratios = []
            for row in rows:
                v = row["vals"]
                kcal = v.get("calories")
                macro = (4 * (v.get("protein") or 0) + 4 * (v.get("carbs") or 0) + 9 * (v.get("fat") or 0)
                         + 7 * (v.get("alcohol") or 0))
                if kcal and kcal > 0 and macro >= 20:
                    ratios.append(kcal / macro)
            if len(ratios) >= 3:
                ratios.sort()
                med = ratios[len(ratios) // 2]
                unit = "kj" if 3.6 <= med <= 4.8 else "kcal"
                unit_source = "ratio"
            else:
                unit, unit_source = chosen or "kcal", "default"
        energy_units.add((unit, unit_source))
        if unit_source == "default":
            # Too few rows with macros to test the ratio (W3). Day totals
            # that a person couldn't eat in kcal mean an unlabeled kJ file:
            # refuse rather than store a 9,000 kcal day, unless the person
            # said the file is in kJ.
            per_day: dict = defaultdict(float)
            for row in rows:
                k = row["vals"].get("calories")
                if k is not None:
                    per_day[row["date"]] += k
            if per_day:
                totals = sorted(per_day.values())
                median = totals[len(totals) // 2]
                if (not preview and (median / KJ_PER_KCAL if unit == "kj" else median)
                        > MAX_PLAUSIBLE_KCAL_DAY):
                    raise fail("energy_unit")

        for row in rows:
            v = row["vals"]
            try:
                out = {}
                for f, x in v.items():
                    if x is None:
                        out[f] = None
                        continue
                    if f == "calories":
                        x = x / KJ_PER_KCAL if unit == "kj" else x
                    else:
                        x = x * _scale(f, c.units.get(f))
                    lo, hi = CEILING[f]
                    if not (lo <= x <= hi):
                        raise _Bad("out_of_range")
                    out[f] = round(x, 4)
            except _Bad as b:
                if b.reason == "out_of_range":
                    out_of_range += 1
                else:
                    invalid += 1
                summary.skip(b.reason)
                row["dead"] = True
                continue
            row["vals"] = out
        rows = [x for x in rows if not x.get("dead")]

        if t.layout == "cronometer_daily":
            rows = _drop_totals(rows, has_group, summary)
            for row in rows:
                comp = _truthy(row["completed"])
                if comp is not None:
                    day_completed[row["date"]] = day_completed.get(row["date"], True) and comp
        candidates.extend(rows)

    bad = invalid + out_of_range
    if summary.parsed and bad > MAX_INVALID_FRACTION * summary.parsed:
        raise fail("invalid_rows", n=f"{bad:,}", m=f"{summary.parsed:,}")

    # Empty rows: nothing recorded (all nutrients blank, or a summary row of
    # all zeros). An entry with an honest 0 kcal stays.
    kept = []
    for row in candidates:
        vals = row["vals"]
        if row["gran"] == "entry":
            # A named food with every nutrient we read blank (a supplement
            # with only micronutrients) is kept, calories NULL (NUT §5.4).
            kept.append(row)
            continue
        if all(x is None for x in vals.values()) or all((x or 0) == 0 for x in vals.values()):
            summary.skip("empty")
            continue
        kept.append(row)

    # Finest level per day wins (NUT §2).
    finest: dict = {}
    for row in kept:
        finest[row["date"]] = min(finest.get(row["date"], 9), RANK[row["gran"]])
    stored_rows = []
    for row in kept:
        if RANK[row["gran"]] > finest[row["date"]]:
            summary.skip("superseded")
            continue
        stored_rows.append(row)

    records = _records(stored_rows, vendor, ctx.user_id)
    summary.stored = len(records)

    units = sorted(energy_units)
    # The median day's energy as stored, in kcal (HUD-78): the preview asks
    # "kcal or kJ?" when the unit was the default and this looks too high.
    day_kcal: dict = defaultdict(float)
    for row in stored_rows:
        k = row["vals"].get("calories")
        if k is not None:
            day_kcal[row["date"]] += k
    day_totals = sorted(day_kcal.values())
    summary.detected = {
        "vendor": vendor,
        "layouts": sorted({t.layout for t in tables}),
        "container": r.container,
        "encoding": sorted({t.encoding for t in tables})[0],
        "date_order": order or "iso",
        "decimal_mark": "comma" if mark == "," else "dot",
        "energy_unit": units[0][0] if len(units) == 1 else "mixed",
        "energy_unit_source": units[0][1] if len(units) == 1 else "mixed",
        "energy_unit_sources": sorted({src for _, src in units}),
        "energy_unit_chosen": chosen if any(src == "default" for _, src in units) else None,
        "median_day_kcal": round(day_totals[len(day_totals) // 2], 1) if day_totals else None,
        "granularity": sorted({rec.values["granularity"] for rec in records}, key=RANK.get),
        "date_from": min(window).isoformat() if window else None,
        "date_to": max(window).isoformat() if window else None,
        "days": len({rec.values["log_date"] for rec in records}),
        "unknown_columns": sum(c.unknown for c in cols),
        "verified": all(F.LAYOUTS[t.layout].verified for t in tables),
        "day_completed": {d.isoformat(): v for d, v in sorted(day_completed.items())},
        "file_sha256": _sha256(path),
        "recorded": {"caffeine": any("caffeine" in c.index for c in cols),
                     "alcohol": any("alcohol" in c.index for c in cols)},
    }
    # Unread cells over the 1 KB field cap, blanked by read (HUD-117). A
    # count only, never what they held; present only when some were, and
    # sent to analytics only as a bucket.
    blanked = sum(t.blanked_fields for t in tables)
    if blanked:
        summary.detected["blanked_fields"] = blanked
    return ParseResult(records=records, summary=summary)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1.0, 0.01 * abs(b))


_SUM_FIELDS = ("calories", "protein", "carbs", "fat")


def _is_sum(last: dict, rest: list) -> bool:
    """`last` equals the sum of `rest` in kcal, protein, carbs and fat (±1%,
    at least 1). A field blank in every row is no evidence either way; one
    blank in only some rows fails the check."""
    seen = False
    for f in _SUM_FIELDS:
        vals = [x["vals"].get(f) for x in rest]
        lv = last["vals"].get(f)
        if lv is None and all(v is None for v in vals):
            continue
        if lv is None or any(v is None for v in vals):
            return False
        if not _close(sum(vals), lv):
            return False
        seen = True
    return seen and (last["vals"].get("calories") or 0) != 0


def _label(row) -> str:
    return (clean_label(row["group"], 60) or "").lower()


def _drop_totals(rows, has_group, summary):
    """Cronometer daily with groups: one row per group per day plus a Total
    row. Which label is the Total is decided once per file (NUT §2, W1/W2):

    - an English Total label (`Total`, `Daily Total`, …) anywhere: that is
      the Total, dropped wherever it appears, and the sum heuristic never runs;
    - otherwise a translated one: the label that ends the day and equals the
      sum of the day's other rows in kcal, protein, carbs AND fat on most
      multi-row days. It is then dropped on every day it appears on with
      other rows, two-row days included. A day whose last meal happens to
      equal the others in kcal alone is not a Total.

    A row with the Total label that is a day's only row is kept: dropping it
    would leave the day with nothing."""
    if not has_group:
        return rows
    by_day = defaultdict(list)
    for row in rows:
        by_day[row["date"]].append(row)
    total_labels = {_label(x) for x in rows if _label(x) in _TOTAL_LABELS}
    if not total_labels:
        votes: Counter = Counter()
        multi = 0
        for day in by_day.values():
            if len(day) < 2:
                continue
            multi += 1
            if _is_sum(day[-1], day[:-1]):
                votes[_label(day[-1])] += 1
        if votes:
            label, n = votes.most_common(1)[0]
            if label and label not in _MEALS and n * 2 > multi:
                total_labels = {label}
    if not total_labels:
        return rows
    out = []
    for day in by_day.values():
        if len(day) == 1:
            out.extend(day)
            continue
        for x in day:
            if _label(x) in total_labels:
                summary.skip("total_row")
            else:
                out.append(x)
    out.sort(key=lambda x: (x["table"], x["line"]))
    return out


def _amount_text(row) -> str:
    parts = [row.get("amount"), row.get("amount_qty")]
    return " ".join(str(p).strip() for p in parts if p is not None and str(p).strip())


def _records(rows, vendor: str, user_id: int) -> list:
    rows = sorted(rows, key=lambda x: (x["date"], x["table"], x["line"]))
    seen: Counter = Counter()
    out = []
    for row in rows:
        gran = row["gran"]
        meal, source_meal = _meal_of(row["group"] if gran != "day" else None)
        if gran == "entry":
            name = clean_label(row["name"], NAME_CAP)
            when = parse_time(row["time"]) or MEAL_HOUR[meal]
        elif gran == "meal":
            name = f"{source_meal or 'Meal'} total"
            when = parse_time(row["time"]) or MEAL_HOUR[meal]
        else:
            name, when = "Day total", DAY_TIME
            meal, source_meal = "snacks", None
        t_raw = parse_time(row["time"]) or ""
        ident = "\x1f".join([gran, row["date"].isoformat(), source_meal or "", t_raw,
                             (clean_label(row["name"], NAME_CAP) or "") if gran == "entry" else name,
                             clean_label(_amount_text(row), NAME_CAP) or ""])
        h = hashlib.sha256(ident.encode("utf-8")).hexdigest()
        seen[h] += 1
        source_key = f"{h[:40]}:{seen[h]}"
        v = row["vals"]
        alcohol = v.get("alcohol")
        values = {
            "user_id": user_id,
            "source": vendor,
            "log_date": row["date"].isoformat(),
            "meal": meal,
            "source_meal": source_meal,
            "food_name": name,
            "servings": 1.0,
            "calories": v.get("calories"),
            "protein": v.get("protein"),
            "carbs": v.get("carbs"),
            "fat": v.get("fat"),
            "fiber": v.get("fiber"),
            "sugar": v.get("sugar"),
            "sodium": v.get("sodium"),
            "caffeine": v.get("caffeine"),
            "alcohol_drinks": round(alcohol / GRAMS_PER_DRINK, 4) if alcohol is not None else None,
            "granularity": gran,
            "source_key": source_key,
            "local_time": when,
        }
        out.append(Record(table="food_log", key=(user_id, vendor, values["log_date"], source_key),
                          values=values, source_line=int(row["line"])))
    return out
