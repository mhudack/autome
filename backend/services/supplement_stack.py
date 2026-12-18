"""Writing a person's supplement stack: the one path for the app and for MCP.

The stack is `supplement_definitions` (one row per supplement a person
takes, by name) and `supplement_periods` (one row per stretch of taking it at
one dose; a period with no `end_date` is current, the rule get_supplements
and the app's list both read by). Before HUD-142 every write was SQL inside
routers/supplements.py. Now the routes and the MCP tools (add_supplement,
update_supplement_dose, update_supplement_details, pause_supplement,
resume_supplement, stop_supplement, delete_supplement) all come through here,
so a bound that holds for one holds for the other.

The rules this file keeps:

  * History is never overwritten. A dose change ends the current period the
    day before it takes effect and opens a new one. The single exception is a
    correction dated the day the current period started, which means the dose
    was recorded wrong from the start; that period is corrected in place.
  * Untrusted input is refused, never clamped: names at most 120 characters,
    notes 500, a dose above zero and below a per-unit ceiling, dates from
    2000-01-01 to tomorrow, enums from their lists. The error names the field
    and never quotes the value.
  * Adds are idempotent by content: the same supplement, the same start date,
    the same dose and the same end returns the period already stored
    (`created: False`) instead of writing a second one. Every other write is
    idempotent by state (a retried dose change finds the dose already set).
  * Delete is archive: `archived_at` is set, the definition and its periods
    leave every read, and nothing is destroyed. It is for an entry made by
    mistake; a supplement someone stopped taking is stopped, so its history
    stays visible.
  * Every statement names the owner. Periods have no owner column, so each
    one reaches its definition's `user_id` (mcp_server/test_tool_scoping.py
    scans this file).

Pure apart from the connection it is handed: no network, no logging of names,
doses or notes. It runs on the app's pooled connection, on the MCP server's
Postgres wrapper, and on SQLite (the MCP development file and the tests).
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any, Optional

# ─── Bounds ────────────────────────────────────────────────────────────────

MAX_NAME = 120
MAX_NOTES = 500
MAX_BRAND = 120
MAX_CATEGORY = 60
MAX_DOSE_TEXT = 80          # a hand-typed dose string, from the app's forms
MAX_URL = 2048
MAX_POSITION = 10_000
MAX_REORDER = 500
EARLIEST = date(2000, 1, 1)

# The largest single dose accepted per unit: a ceiling against a slipped
# decimal (50000 typed for 5000), set well above any real label. It can't
# catch a wrong unit whose numbers are plausible (mg written for IU), and it
# is not a statement about what is safe to take.
UNIT_MAX = {
    "mg": 20_000.0,
    "mcg": 20_000.0,
    "g": 100.0,
    "IU": 100_000.0,
    "ml": 100.0,
    "drop": 60.0,
    "capsule": 20.0,
    "tablet": 20.0,
    "softgel": 20.0,
    "gummy": 20.0,
    "scoop": 10.0,
    "serving": 10.0,
    "spray": 20.0,
    "lozenge": 20.0,
    "tsp": 10.0,
    "tbsp": 5.0,
    "packet": 10.0,
}
UNITS = tuple(UNIT_MAX)

_UNIT_ALIASES = {
    "mg": "mg", "milligram": "mg", "milligrams": "mg",
    "mcg": "mcg", "µg": "mcg", "μg": "mcg", "ug": "mcg", "microgram": "mcg", "micrograms": "mcg",
    "g": "g", "gram": "g", "grams": "g",
    "iu": "IU", "i.u.": "IU", "i.u": "IU",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "millilitres": "ml",
    "drop": "drop", "drops": "drop",
    "capsule": "capsule", "capsules": "capsule", "cap": "capsule", "caps": "capsule",
    "tablet": "tablet", "tablets": "tablet", "tab": "tablet", "tabs": "tablet",
    "softgel": "softgel", "softgels": "softgel",
    "gummy": "gummy", "gummies": "gummy",
    "scoop": "scoop", "scoops": "scoop",
    "serving": "serving", "servings": "serving",
    "spray": "spray", "sprays": "spray",
    "lozenge": "lozenge", "lozenges": "lozenge",
    "tsp": "tsp", "teaspoon": "tsp", "teaspoons": "tsp",
    "tbsp": "tbsp", "tablespoon": "tbsp", "tablespoons": "tbsp",
    "packet": "packet", "packets": "packet", "sachet": "packet", "sachets": "packet",
}
# Counted units read as words, so they take a plural ("2 capsules").
_PLURAL = {"drop": "drops", "capsule": "capsules", "tablet": "tablets", "softgel": "softgels",
           "gummy": "gummies", "scoop": "scoops", "serving": "servings", "spray": "sprays",
           "lozenge": "lozenges", "packet": "packets"}

FORMS = ("capsule", "tablet", "softgel", "powder", "liquid", "gummy", "chewable",
         "lozenge", "spray", "other")
KINDS = ("supplement", "prescription", "otc")
MAX_ACTIVE_INGREDIENTS = 30
MAX_TARGET_BIOMARKERS = 10
TIMINGS = ("morning", "evening", "morning_and_evening")
FREQUENCIES = ("daily", "every_other_day", "three_times_weekly", "twice_weekly", "weekly",
               "monthly", "as_needed")
# How a non-daily frequency reads after the dose ("5000 IU, weekly").
_FREQUENCY_TEXT = {"every_other_day": "every other day", "three_times_weekly": "3x weekly",
                   "twice_weekly": "2x weekly", "weekly": "weekly", "monthly": "monthly",
                   "as_needed": "as needed"}
END_REASONS = ("dose_change", "paused", "stopped")

PERIOD_COLUMNS = ("id", "brand", "morning_dose", "evening_dose", "morning_amount",
                  "evening_amount", "dose_unit", "form", "frequency", "notes", "start_date",
                  "end_date", "end_reason")
# The structured dose. Written together, cleared together.
STRUCTURED = ("morning_amount", "evening_amount", "dose_unit", "form", "frequency")
# What decides whether two periods are the same dose.
DOSE_FIELDS = ("brand", "morning_dose", "evening_dose") + STRUCTURED


class SupplementInvalid(ValueError):
    """A field out of range. `field` names it; the message never quotes the
    value, so nothing a model or a client wrote reaches an error or a log."""

    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class SupplementNotFound(LookupError):
    """No such supplement (or period) for this person. Someone else's id
    reads exactly the same as one that doesn't exist."""


class SupplementConflict(ValueError):
    """The write contradicts what is stored (already current, overlapping a
    period, a duplicate name). The message is ours and names no values."""


# ─── Pure helpers ──────────────────────────────────────────────────────────

_MISSING = object()


def clean_text(value: Any, field: str, limit: int, *, multiline: bool = False) -> str:
    """Plain text: control and format characters removed (newlines kept only
    when `multiline`), whitespace collapsed, then held to `limit`."""
    if not isinstance(value, str):
        raise SupplementInvalid(field, "must be text")
    keep = "\n" if multiline else ""
    out = "".join(
        ch for ch in value
        if ch in keep or ch in " \t"
        or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp")
    )
    if multiline:
        out = "\n".join(" ".join(line.split()) for line in out.split("\n")).strip()
    else:
        out = " ".join(out.split())
    if len(out) > limit:
        raise SupplementInvalid(field, f"at most {limit} characters")
    return out


def optional_text(value: Any, field: str, limit: int, *, multiline: bool = False) -> Optional[str]:
    """clean_text, with None and blank both meaning "none"."""
    if value is None:
        return None
    return clean_text(value, field, limit, multiline=multiline) or None


def clean_name(value: Any) -> str:
    name = clean_text(value, "name", MAX_NAME) if value is not None else ""
    if not name:
        raise SupplementInvalid("name", "is required")
    return name


def clean_url(value: Any) -> Optional[str]:
    if value is None:
        return None
    url = clean_text(value, "info_url", MAX_URL)
    if not url:
        return None
    if any(c.isspace() for c in url):
        raise SupplementInvalid("info_url", "must be a single URL")
    if not url.lower().startswith(("http://", "https://")):
        raise SupplementInvalid("info_url", "must start with http:// or https://")
    return url


def image_url_or_none(value: Any) -> Optional[str]:
    """An og:image URL or local path: kept when http(s):// or root/protocol-relative
    (starting with '/'), dropped (never an error) for javascript:, data:, etc."""
    if value is None:
        return None
    try:
        url = clean_text(value, "image_url", MAX_URL)
    except SupplementInvalid:
        return None
    if not url or any(c.isspace() for c in url):
        return None
    low = url.lower()
    if low.startswith(("http://", "https://")) or url.startswith("/"):
        return url
    return None


def parse_date(value: Any, field: str, today: date, *, default: Any = _MISSING) -> Optional[date]:
    """A YYYY-MM-DD from 2000-01-01 to tomorrow (a day ahead of the server, for
    whoever is already in tomorrow). None or "" returns `default`, which is
    None unless given."""
    if value is None or value == "":
        return None if default is _MISSING else default
    if isinstance(value, datetime):
        raise SupplementInvalid(field, "must be YYYY-MM-DD")
    if isinstance(value, date):
        day = value
    elif isinstance(value, str):
        try:
            day = date.fromisoformat(value.strip())
        except ValueError:
            raise SupplementInvalid(field, "must be YYYY-MM-DD") from None
    else:
        raise SupplementInvalid(field, "must be YYYY-MM-DD")
    if day < EARLIEST:
        raise SupplementInvalid(field, "must be on or after 2000-01-01")
    if day > today + timedelta(days=1):
        raise SupplementInvalid(field, "can't be more than a day in the future")
    return day


def normalize_unit(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise SupplementInvalid("dose_unit", "must be text")
    unit = _UNIT_ALIASES.get(value.strip().lower().rstrip("."))
    if unit is None:
        unit = _UNIT_ALIASES.get(value.strip().lower())
    if unit is None:
        raise SupplementInvalid("dose_unit", f"must be one of {', '.join(UNITS)}")
    return unit


def _enum(value: Any, field: str, allowed: tuple) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise SupplementInvalid(field, "must be text")
    v = value.strip().lower().replace("-", "_").replace(" ", "_")
    if v not in allowed:
        raise SupplementInvalid(field, f"must be one of {', '.join(allowed)}")
    return v


def normalize_form(value: Any) -> Optional[str]:
    return _enum(value, "form", FORMS)


def normalize_kind(value: Any) -> Optional[str]:
    return _enum(value, "kind", KINDS)


def normalize_end_reason(value: Any) -> Optional[str]:
    return _enum(value, "end_reason", END_REASONS)


def clean_active_ingredients(value: Any) -> Optional[str]:
    """Validate and serialize a list of {name, amount?, unit?} ingredients as JSON."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            value = json.loads(stripped)
        except ValueError:
            raise SupplementInvalid("active_ingredients", "must be a JSON list") from None
    if not isinstance(value, list):
        raise SupplementInvalid("active_ingredients", "must be a list")
    if len(value) > MAX_ACTIVE_INGREDIENTS:
        raise SupplementInvalid("active_ingredients", f"at most {MAX_ACTIVE_INGREDIENTS} items")
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            raise SupplementInvalid("active_ingredients", "each item must be an object")
        name = clean_text(item.get("name") or "", "active_ingredients", 80)
        if not name:
            continue
        amt = item.get("amount")
        out_amt: Optional[float] = None
        if amt is not None and amt != "":
            if isinstance(amt, bool) or not isinstance(amt, (int, float)) or not math.isfinite(float(amt)) or float(amt) <= 0:
                raise SupplementInvalid("active_ingredients", "amount must be a positive number")
            out_amt = round(float(amt), 3)
        unit_raw = optional_text(item.get("unit"), "active_ingredients", 20)
        if unit_raw:
            try:
                unit = normalize_unit(unit_raw)
            except SupplementInvalid:
                unit = unit_raw.lower()
        else:
            unit = None
        cleaned.append({"name": name, "amount": out_amt, "unit": unit})
    return json.dumps(cleaned) if cleaned else None


def clean_target_biomarkers(value: Any) -> Optional[str]:
    """Validate and serialize a list of target biomarker names as JSON."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            value = json.loads(stripped)
        except ValueError:
            raise SupplementInvalid("target_biomarkers", "must be a JSON list") from None
    if not isinstance(value, list):
        raise SupplementInvalid("target_biomarkers", "must be a list")
    if len(value) > MAX_TARGET_BIOMARKERS:
        raise SupplementInvalid("target_biomarkers", f"at most {MAX_TARGET_BIOMARKERS} items")
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in value:
        name = clean_text(item, "target_biomarkers", 80)
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        cleaned.append(name)
    return json.dumps(cleaned) if cleaned else None


def parse_json_list_field(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    if not raw or not isinstance(raw, str):
        return []
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def normalize_timing(value: Any) -> Optional[str]:
    return _enum(value, "timing", TIMINGS)


def normalize_frequency(value: Any) -> Optional[str]:
    return _enum(value, "frequency", FREQUENCIES)


def amount(value: Any, field: str, unit: str) -> float:
    """A dose above zero and at most the unit's ceiling, to 3 decimals."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SupplementInvalid(field, "must be a number")
    v = float(value)
    hi = UNIT_MAX[unit]
    if not math.isfinite(v) or v <= 0:
        raise SupplementInvalid(field, "must be greater than 0")
    if v > hi:
        raise SupplementInvalid(field, f"must be at most {hi:g} {unit}")
    v = round(v, 3)
    if v <= 0:
        raise SupplementInvalid(field, "must be greater than 0")
    return v


def format_amount(v: float) -> str:
    """5000.0 -> "5000", 0.5 -> "0.5", never exponent notation."""
    return f"{v:.3f}".rstrip("0").rstrip(".")


def dose_text(value: Optional[float], unit: Optional[str], frequency: Optional[str]) -> Optional[str]:
    """What the app shows in a dose slot: "5000 IU", "2 capsules, every other day"."""
    if value is None or unit is None:
        return None
    word = _PLURAL.get(unit, unit) if unit in _PLURAL and value != 1 else unit
    text = f"{format_amount(value)} {word}"
    suffix = _FREQUENCY_TEXT.get(frequency or "daily")
    return f"{text}, {suffix}" if suffix else text


_TEXT_DOSE_RE = re.compile(r"^(\d{1,6}(?:\.\d{1,3})?)\s*([A-Za-zµμ][A-Za-z.]{0,15})$")


def parse_text_dose(text: Any) -> Optional[tuple[float, str]]:
    """(amount, unit) from a dose typed in the app, only when it is exactly a
    number and a known unit: "200mg", "1.5g", "3000 IU", "3 capsules". None
    for anything else ("1-2 caps", "200mg + 100mg", "2 caps w/ food", "1/2
    tablet") and for an amount outside the unit's bounds, so nothing is ever
    guessed."""
    if not isinstance(text, str):
        return None
    m = _TEXT_DOSE_RE.match(text.strip())
    if not m:
        return None
    try:
        unit = normalize_unit(m.group(2))
        return amount(float(m.group(1)), "dose_amount", unit), unit
    except SupplementInvalid:
        return None


def as_structured(period: Optional[dict]) -> Optional[dict]:
    """A period whose dose was typed by hand, with the structured dose filled
    in when every slot it uses parses exactly and in one unit. The typed text
    is kept as it was; a period that doesn't parse comes back unchanged."""
    if not period or period.get("dose_unit") is not None:
        return period
    slots = {k: period.get(k) for k in ("morning_dose", "evening_dose") if period.get(k)}
    if not slots:
        return period
    parsed = {k: parse_text_dose(v) for k, v in slots.items()}
    if any(v is None for v in parsed.values()) or len({u for _, u in parsed.values()}) != 1:
        return period
    out = dict(period)
    out["dose_unit"] = next(iter(parsed.values()))[1]
    out["morning_amount"] = parsed["morning_dose"][0] if "morning_dose" in parsed else None
    out["evening_amount"] = parsed["evening_dose"][0] if "evening_dose" in parsed else None
    # Typed text never carried a frequency; it read as the plain daily dose.
    out["frequency"] = period.get("frequency") or "daily"
    return out


def timing_of(period: Optional[dict]) -> Optional[str]:
    """Which slots a period uses, from its amounts or, for a dose typed by
    hand, from which strings are set."""
    if not period:
        return None
    m = period.get("morning_amount") is not None or (period.get("dose_unit") is None and period.get("morning_dose"))
    e = period.get("evening_amount") is not None or (period.get("dose_unit") is None and period.get("evening_dose"))
    if m and e:
        return "morning_and_evening"
    if e:
        return "evening"
    if m:
        return "morning"
    return None


def structured_dose(raw: dict, inherit: Optional[dict] = None) -> dict:
    """The period's dose columns from structured input, filling anything not
    given from `inherit` (the current period) when there is one.

    `raw` keys: dose_amount, dose_unit, timing, evening_amount, form,
    frequency, brand. A key that is absent inherits; a key present with None
    clears it (brand, form) or takes the default (timing, frequency).

    With no amount at all (and none to inherit), the period records that the
    supplement is taken with no dose: every dose column is None.

    A hand-typed dose is read through `as_structured`: "200mg" carries over
    as 200 mg. One that doesn't parse exactly carries over only as typed, so
    any change that would need its values (timing, frequency, unit, evening
    amount) asks for dose_amount and dose_unit instead of guessing."""
    inherit = as_structured(inherit) or {}
    has_structure = inherit.get("dose_unit") is not None

    def given(key):
        return key in raw

    unit = normalize_unit(raw.get("dose_unit")) if given("dose_unit") else None
    if unit is None and has_structure:
        unit = inherit["dose_unit"]

    timing = normalize_timing(raw.get("timing")) if given("timing") else None
    if timing is None:
        timing = timing_of(inherit) or "morning"

    main_raw = raw.get("dose_amount") if given("dose_amount") else None
    evening_raw = raw.get("evening_amount") if given("evening_amount") else None
    if main_raw is None and evening_raw is not None and timing != "morning_and_evening":
        raise SupplementInvalid("evening_amount", "only applies when timing is morning_and_evening")

    if main_raw is None and given("dose_unit") and has_structure and unit != inherit.get("dose_unit"):
        raise SupplementInvalid("dose_amount", "is required when the unit changes")

    if main_raw is not None:
        if unit is None:
            raise SupplementInvalid("dose_unit", "is required with dose_amount")
        main = amount(main_raw, "dose_amount", unit)
    elif has_structure:
        main = inherit.get("morning_amount") if inherit.get("morning_amount") is not None \
            else inherit.get("evening_amount")
    else:
        main = None
        if unit is not None:
            raise SupplementInvalid("dose_amount", "is required with dose_unit")
        if any(given(k) for k in ("timing", "evening_amount", "frequency")) \
                and (inherit.get("morning_dose") or inherit.get("evening_dose")):
            # Typed by hand in a form that doesn't parse: no values to carry
            # into a new timing or frequency, and the text can't be rewritten
            # to match one.
            raise SupplementInvalid(
                "dose_amount", "and dose_unit are required: the current dose is typed text "
                               "that isn't a plain amount and unit")

    form = normalize_form(raw.get("form")) if given("form") else inherit.get("form")
    frequency = normalize_frequency(raw.get("frequency")) if given("frequency") else inherit.get("frequency")
    brand = optional_text(raw.get("brand"), "brand", MAX_BRAND) if given("brand") else inherit.get("brand")

    if main is None:
        # No amount given or on record: a dose typed by hand carries over as
        # typed, and a supplement added with no dose stays without one.
        return {"brand": brand, "morning_dose": inherit.get("morning_dose"),
                "evening_dose": inherit.get("evening_dose"), "morning_amount": None,
                "evening_amount": None, "dose_unit": None, "form": form, "frequency": frequency}

    frequency = frequency or "daily"
    if timing == "morning_and_evening":
        if evening_raw is not None:
            evening = amount(evening_raw, "evening_amount", unit)
        elif main_raw is None and inherit.get("evening_amount") is not None and inherit.get("morning_amount") is not None:
            evening = inherit["evening_amount"]
        else:
            evening = main
        morning = main
    elif timing == "evening":
        morning, evening = None, main
    else:
        morning, evening = main, None
    same_dose = (has_structure and unit == inherit.get("dose_unit")
                 and frequency == (inherit.get("frequency") or "daily")
                 and morning == inherit.get("morning_amount") and evening == inherit.get("evening_amount"))
    return {
        "brand": brand,
        # The same dose keeps its text as it was written ("200mg" stays).
        "morning_dose": inherit.get("morning_dose") if same_dose else dose_text(morning, unit, frequency),
        "evening_dose": inherit.get("evening_dose") if same_dose else dose_text(evening, unit, frequency),
        "morning_amount": morning,
        "evening_amount": evening,
        "dose_unit": unit,
        "form": form,
        "frequency": frequency,
    }


def text_dose(raw: dict) -> dict:
    """The period's dose columns from the app's hand-typed strings. Writing a
    string clears the structured dose, which no longer describes it."""
    out = {}
    for key, limit in (("brand", MAX_BRAND), ("morning_dose", MAX_DOSE_TEXT), ("evening_dose", MAX_DOSE_TEXT)):
        if key in raw:
            out[key] = optional_text(raw[key], key, limit)
    if "morning_dose" in out or "evening_dose" in out:
        for key in STRUCTURED:
            out[key] = None
    return out


# ─── Connections ───────────────────────────────────────────────────────────


def _is_sqlite(conn) -> bool:
    import sqlite3
    return isinstance(conn, sqlite3.Connection)


@contextmanager
def _transaction(conn):
    """All-or-nothing on either connection: the MCP wrapper's transaction(),
    else commit/rollback (the app's pooled connection, or SQLite)."""
    tx = getattr(type(conn), "transaction", None)
    if tx is not None:
        with conn.transaction():
            yield conn
        return
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _day(value) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _iso(value) -> Optional[str]:
    d = _day(value)
    return d.isoformat() if d else None


def _float(value) -> Optional[float]:
    return None if value is None else float(value)


# ─── Reads (owner-scoped) ──────────────────────────────────────────────────

_PERIOD_ORDER = ("ORDER BY (CASE WHEN sp.end_date IS NULL THEN 0 ELSE 1 END), "
                 "COALESCE(sp.start_date, '1900-01-01') DESC, sp.id DESC")


def valid_id(value: Any) -> Optional[int]:
    """An id as an int, or None for anything that can't be one: a bool, a
    fraction, text that isn't a number, or a number outside BIGINT (which
    would raise in the driver rather than match nothing)."""
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        out = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if -2**63 <= out < 2**63 else None


def _definition(conn, user_id: int, def_id: Any, *, include_archived: bool = False, lock: bool = False):
    def_id = valid_id(def_id)
    if def_id is None:
        raise SupplementNotFound("supplement not found")
    sql = ("SELECT id, name, category, info_url, image_url, notes, position, archived_at, "
           "kind, active_ingredients, target_biomarkers "
           "FROM supplement_definitions WHERE id = ? AND user_id = ?")
    if not include_archived:
        sql += " AND archived_at IS NULL"
    if lock and not _is_sqlite(conn):
        sql += " FOR UPDATE"
    row = conn.execute(sql, (def_id, user_id)).fetchone()
    if row is None:
        raise SupplementNotFound("supplement not found")
    return dict(row)


def _periods(conn, user_id: int, def_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT sp.id, sp.brand, sp.morning_dose, sp.evening_dose, sp.morning_amount, "
        "sp.evening_amount, sp.dose_unit, sp.form, sp.frequency, sp.notes, sp.start_date, "
        "sp.end_date, sp.end_reason "
        "FROM supplement_periods sp JOIN supplement_definitions d ON d.id = sp.definition_id "
        "WHERE sp.definition_id = ? AND d.user_id = ? " + _PERIOD_ORDER,
        (def_id, user_id),
    ).fetchall()
    out = []
    for r in rows:
        p = {k: r[k] for k in PERIOD_COLUMNS}
        p["start_date"] = _day(p["start_date"])
        p["end_date"] = _day(p["end_date"])
        p["morning_amount"] = _float(p["morning_amount"])
        p["evening_amount"] = _float(p["evening_amount"])
        out.append(p)
    return out


def _period_out(p: Optional[dict]) -> Optional[dict]:
    if p is None:
        return None
    out = dict(p)
    out["start_date"] = _iso(p["start_date"])
    out["end_date"] = _iso(p["end_date"])
    out["timing"] = timing_of(p)
    return out


def stored(conn, user_id: int, def_id: int, *, include_archived: bool = False) -> dict:
    """One supplement as it reads back, in get_supplements' shape: the
    definition, whether it is current, the current and latest periods, and
    every period (open first, then newest start)."""
    d = _definition(conn, user_id, def_id, include_archived=include_archived)
    periods = _periods(conn, user_id, d["id"])
    current = next((p for p in periods if p["end_date"] is None), None)
    return {
        "id": int(d["id"]),
        "name": d["name"],
        "kind": d.get("kind") or "supplement",
        "category": d["category"],
        "info_url": d["info_url"],
        "image_url": d["image_url"],
        "notes": d["notes"],
        "active_ingredients": parse_json_list_field(d.get("active_ingredients")),
        "target_biomarkers": parse_json_list_field(d.get("target_biomarkers")),
        "archived": d["archived_at"] is not None,
        "is_current": current is not None,
        "current_period": _period_out(current),
        "latest_period": _period_out(periods[0] if periods else None),
        "period_count": len(periods),
        "periods": [_period_out(p) for p in periods],
    }


# ─── Writes ────────────────────────────────────────────────────────────────


def _insert_period(conn, user_id: int, def_id: int, values: dict) -> int:
    """A period on a definition the person owns. The INSERT selects from the
    definition with its owner in the WHERE, so an id that isn't theirs
    inserts nothing."""
    cols = [k for k in PERIOD_COLUMNS if k != "id" and k in values]
    row = conn.execute(
        f"INSERT INTO supplement_periods (definition_id, {', '.join(cols)}) "
        f"SELECT d.id, {', '.join('?' for _ in cols)} FROM supplement_definitions d "
        "WHERE d.id = ? AND d.user_id = ? RETURNING id",
        tuple(values[c] for c in cols) + (def_id, user_id),
    ).fetchone()
    if row is None:
        raise SupplementNotFound("supplement not found")
    return int(row["id"])


def _update_period(conn, user_id: int, def_id: int, period_id: int, values: dict) -> None:
    if not values:
        return
    cols = list(values)
    row = conn.execute(
        f"UPDATE supplement_periods SET {', '.join(f'{c} = ?' for c in cols)}, "
        "updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND definition_id = ? AND definition_id IN "
        "(SELECT id FROM supplement_definitions WHERE id = ? AND user_id = ?) RETURNING id",
        tuple(values[c] for c in cols) + (period_id, def_id, def_id, user_id),
    ).fetchone()
    if row is None:
        raise SupplementNotFound("period not found")


def _touch(conn, user_id: int, def_id: int) -> None:
    conn.execute("UPDATE supplement_definitions SET updated_at = CURRENT_TIMESTAMP "
                 "WHERE id = ? AND user_id = ?", (def_id, user_id))


def _span(p: dict) -> tuple[date, date]:
    return (p["start_date"] or date.min, p["end_date"] or date.max)


def _overlapping(periods: list[dict], start: date, end: Optional[date]) -> Optional[dict]:
    lo, hi = start, end or date.max
    for p in periods:
        a, b = _span(p)
        if a <= hi and lo <= b:
            return p
    return None


def _same_period(p: dict, values: dict) -> bool:
    return (p["start_date"] == values.get("start_date") and p["end_date"] == values.get("end_date")
            and all(p.get(k) == values.get(k) for k in DOSE_FIELDS))


def _make_room(conn, user_id: int, def_id: int, name: str, periods: list[dict], start: date,
               end: Optional[date], today: date) -> list[dict]:
    """A deleted supplement added again (MCP): what the person says now wins
    over the deleted entry's periods where the two overlap, and nothing is
    destroyed.

    A period that began before the new one ends the day before it (its start
    unknown counts as before). One that began on or after the new start
    can't be shortened to fit, so it is set aside: moved, unchanged, to a
    separate archived entry ("<name> (set aside <date>)"), which every read
    already hides. History that doesn't overlap stays where it was."""
    aside = []
    for p in periods:
        if _overlapping([p], start, end) is None:
            continue
        if p["start_date"] is None or p["start_date"] < start:
            _update_period(conn, user_id, def_id, p["id"], {
                "end_date": start - timedelta(days=1), "end_reason": p["end_reason"] or "stopped"})
        else:
            aside.append(p)
    if aside:
        # Shorten the name, not the suffix, so the label stays within MAX_NAME
        # however many have been set aside today.
        suffix = f" (set aside {today.isoformat()})"
        label, n = f"{name[:MAX_NAME - len(suffix)]}{suffix}", 1
        while conn.execute(
                "SELECT 1 FROM supplement_definitions WHERE user_id = ? AND lower(name) = lower(?)",
                (user_id, label)).fetchone() is not None:
            n += 1
            tail = f"{suffix} #{n}"
            label = f"{name[:MAX_NAME - len(tail)]}{tail}"
        holder = int(conn.execute(
            "INSERT INTO supplement_definitions (user_id, name, position, archived_at) "
            "VALUES (?, ?, 0, CURRENT_TIMESTAMP) RETURNING id",
            (user_id, label),
        ).fetchone()["id"])
        for p in aside:
            moved = conn.execute(
                "UPDATE supplement_periods SET definition_id = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND definition_id = ? AND definition_id IN "
                "(SELECT id FROM supplement_definitions WHERE id = ? AND user_id = ?) "
                "AND ? IN (SELECT id FROM supplement_definitions WHERE id = ? AND user_id = ?) RETURNING id",
                (holder, p["id"], def_id, def_id, user_id, holder, holder, user_id),
            ).fetchone()
            if moved is None:
                raise SupplementNotFound("period not found")
    return _periods(conn, user_id, def_id)


def add(conn, user_id: int, *, name: Any, period: dict, today: date, category: Any = None,
        info_url: Any = None, image_url: Optional[str] = None, notes: Any = None,
        kind: Any = None, active_ingredients: Any = None, target_biomarkers: Any = None,
        allow_overlap: bool = False) -> dict:
    """Add a supplement, or a new period on the one already of that name.

    `period` holds the dose columns (from `structured_dose` or `text_dose`)
    and start_date / end_date, already parsed. `notes` goes on the period,
    and on the definition too when the definition is new.

    The name matches case-insensitively, archived definitions included: a
    deleted supplement that comes back is revived rather than left as a
    hidden twin (the app has always done this). Without `allow_overlap`, the
    revived entry's periods give way where they overlap the new one
    (`_make_room`: ended early, or set aside on an archived entry; never
    deleted): it was deleted, and what the person says now wins.

    Returns `stored()` plus `created` (False when an identical period was
    already there), `new_supplement` and `revived`.

    `allow_overlap` is the app's create form, which has always added a period
    to a supplement already being taken. Without it (MCP), a period that
    overlaps one already stored is refused: a supplement that is current
    changes dose through change_dose, not a second open period."""
    name = clean_name(name)
    kind_val = normalize_kind(kind) or "supplement"
    category = optional_text(category, "category", MAX_CATEGORY)
    info_url = clean_url(info_url)
    image_url = image_url_or_none(image_url)
    notes = optional_text(notes, "notes", MAX_NOTES, multiline=True)
    ing_json = clean_active_ingredients(active_ingredients)
    targets_json = clean_target_biomarkers(target_biomarkers)
    start, end = period.get("start_date"), period.get("end_date")
    if start and end and end < start:
        raise SupplementInvalid("end_date", "must be on or after start_date")
    values = {k: period.get(k) for k in DOSE_FIELDS}
    values.update(start_date=start, end_date=end, notes=notes)
    if end is not None and period.get("end_reason"):
        values["end_reason"] = period["end_reason"]

    with _transaction(conn):
        existing = conn.execute(
            "SELECT id, archived_at FROM supplement_definitions "
            "WHERE user_id = ? AND lower(name) = lower(?) ORDER BY id LIMIT 1",
            (user_id, name),
        ).fetchone()
        new_supplement = existing is None
        revived = False
        if existing is None:
            nxt = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS p FROM supplement_definitions WHERE user_id = ?",
                (user_id,),
            ).fetchone()["p"]
            row = conn.execute(
                "INSERT INTO supplement_definitions "
                "(user_id, name, kind, category, info_url, image_url, notes, active_ingredients, target_biomarkers, position) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING RETURNING id",
                (user_id, name, kind_val, category, info_url, image_url, notes, ing_json, targets_json, nxt),
            ).fetchone()
            if row is None:
                # A concurrent add of the same name, in any case, won (the
                # unique index on (user_id, lower(name)), m199); use its row.
                row = conn.execute(
                    "SELECT id FROM supplement_definitions WHERE user_id = ? AND lower(name) = lower(?) "
                    "ORDER BY id LIMIT 1",
                    (user_id, name),
                ).fetchone()
                if row is None:
                    raise SupplementConflict("a supplement with that name could not be added")
                new_supplement = False
            def_id = int(row["id"])
            _definition(conn, user_id, def_id, include_archived=True, lock=True)
        else:
            def_id = int(existing["id"])
            d = _definition(conn, user_id, def_id, include_archived=True, lock=True)
            revived = d["archived_at"] is not None
            stored_name = d["name"]
            sets, params = [], []
            for col, value in (
                ("category", category), ("info_url", info_url), ("image_url", image_url),
                ("active_ingredients", ing_json), ("target_biomarkers", targets_json),
            ):
                if value is not None:
                    sets.append(f"{col} = ?")
                    params.append(value)
            if kind is not None:
                sets.append("kind = ?")
                params.append(kind_val)
            if revived:
                sets.append("archived_at = NULL")
            if sets:
                conn.execute(
                    f"UPDATE supplement_definitions SET {', '.join(sets)}, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ? AND user_id = ?",
                    tuple(params) + (def_id, user_id),
                )

        periods = _periods(conn, user_id, def_id)
        same = next((p for p in periods if _same_period(p, values)), None)
        if same is not None:
            created = False
        else:
            if not allow_overlap:
                if start is None:
                    raise SupplementInvalid("start_date", "is required")
                if revived:
                    periods = _make_room(conn, user_id, def_id, stored_name, periods, start, end, today)
                clash = _overlapping(periods, start, end)
                if clash is not None:
                    if clash["end_date"] is None:
                        raise SupplementConflict(
                            f"already being taken (current since {_iso(clash['start_date']) or 'an unknown date'}, "
                            f"supplement_id {def_id}); change its dose with update_supplement_dose")
                    raise SupplementConflict(
                        f"overlaps an earlier period ({_iso(clash['start_date']) or '?'} to "
                        f"{_iso(clash['end_date'])}) of supplement_id {def_id}")
            _insert_period(conn, user_id, def_id, values)
            created = True

    out = stored(conn, user_id, def_id)
    out.update(created=created, new_supplement=new_supplement, revived=revived)
    return out


def _open_periods(periods: list[dict]) -> list[dict]:
    return [p for p in periods if p["end_date"] is None]


def change_dose(conn, user_id: int, def_id: Any, raw: dict, *, today: date,
                effective_date: Any = None, notes: Any = _MISSING) -> dict:
    """Change how a current supplement is taken (amount, unit, timing, form,
    frequency or brand): the current period ends the day before
    `effective_date` (default today) with end_reason dose_change, and a new
    one starts on it. Anything not given carries over from the current
    period, notes included.

    `effective_date` equal to the current period's start corrects that period
    in place (the dose was wrong from the start; there is no history yet to
    keep). A change that matches what is stored writes nothing.

    Returns `stored()` plus `changed` and `corrected_in_place`."""
    eff = parse_date(effective_date, "effective_date", today, default=today)
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, lock=True)
        periods = _periods(conn, user_id, d["id"])
        opened = _open_periods(periods)
        if not opened:
            raise SupplementConflict(
                f"supplement_id {d['id']} is not currently being taken; use resume_supplement to start it again")
        current = opened[0]
        new = structured_dose(raw, current)
        new_notes = current["notes"] if notes is _MISSING else optional_text(notes, "notes", MAX_NOTES, multiline=True)
        # Against the current dose as read ("200mg" is 200 mg daily), so
        # restating a hand-typed dose is not a change.
        base = as_structured(current)
        unchanged = all(base.get(k) == new.get(k) for k in DOSE_FIELDS) and new_notes == current["notes"]
        start = current["start_date"]
        corrected = False
        if unchanged:
            changed = False
        elif start is not None and eff == start:
            _update_period(conn, user_id, d["id"], current["id"], dict(new, notes=new_notes))
            changed = corrected = True
        else:
            if start is not None and eff < start:
                raise SupplementInvalid(
                    "effective_date", f"must be on or after the current dose's start ({start.isoformat()})")
            ended = eff - timedelta(days=1)
            for p in opened:
                if p["start_date"] is not None and p["start_date"] > ended:
                    raise SupplementConflict(
                        f"another open period of supplement_id {d['id']} starts on or after the effective date")
                _update_period(conn, user_id, d["id"], p["id"], {"end_date": ended, "end_reason": "dose_change"})
            _insert_period(conn, user_id, d["id"], dict(new, start_date=eff, end_date=None, notes=new_notes))
            changed = True
        if changed:
            _touch(conn, user_id, d["id"])
    out = stored(conn, user_id, d["id"])
    out.update(changed=changed, corrected_in_place=corrected)
    return out


def end_current(conn, user_id: int, def_id: Any, *, reason: str, today: date,
                end_date: Any = None, notes: Any = None) -> dict:
    """Pause or stop a current supplement: every open period ends on
    `end_date` (the last day it was taken; default today) with `reason`.
    `notes` is appended to the period being closed.

    A repeat finds it already ended on that day and writes nothing
    (`changed: False`)."""
    if reason not in ("paused", "stopped"):
        raise SupplementInvalid("reason", "must be paused or stopped")
    end = parse_date(end_date, "end_date", today, default=today)
    note = optional_text(notes, "notes", MAX_NOTES, multiline=True)
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, lock=True)
        periods = _periods(conn, user_id, d["id"])
        opened = _open_periods(periods)
        if not opened:
            latest = periods[0] if periods else None
            if latest is not None and latest["end_date"] == end:
                out = stored(conn, user_id, d["id"])
                out.update(changed=False)
                return out
            raise SupplementConflict(f"supplement_id {d['id']} is not currently being taken")
        for p in opened:
            if p["start_date"] is not None and end < p["start_date"]:
                raise SupplementInvalid(
                    "end_date", f"must be on or after the current dose's start ({p['start_date'].isoformat()})")
        for p in opened:
            values = {"end_date": end, "end_reason": reason}
            if note:
                merged = f"{p['notes']}\n{note}" if p["notes"] else note
                if len(merged) > MAX_NOTES:
                    raise SupplementInvalid("notes", f"at most {MAX_NOTES} characters with the period's notes")
                values["notes"] = merged
            _update_period(conn, user_id, d["id"], p["id"], values)
        _touch(conn, user_id, d["id"])
    out = stored(conn, user_id, d["id"])
    out.update(changed=True)
    return out


def resume(conn, user_id: int, def_id: Any, raw: dict, *, today: date,
           start_date: Any = None, notes: Any = _MISSING) -> dict:
    """Start a paused or stopped supplement again: a new open period from
    `start_date` (default today), its dose carried over from the most recent
    period unless given. The start has to fall after every earlier period.

    A repeat finds it already current from that day and writes nothing."""
    start = parse_date(start_date, "start_date", today, default=today)
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, lock=True)
        periods = _periods(conn, user_id, d["id"])
        opened = _open_periods(periods)
        if opened:
            if opened[0]["start_date"] == start:
                out = stored(conn, user_id, d["id"])
                out.update(changed=False)
                return out
            raise SupplementConflict(
                f"supplement_id {d['id']} is already being taken; change its dose with update_supplement_dose")
        latest = periods[0] if periods else None
        if any(k in raw for k in ("morning_dose", "evening_dose")):
            new = text_dose(raw)
            if "brand" not in new and latest:
                new["brand"] = latest.get("brand")
            if "form" in raw:
                new["form"] = normalize_form(raw.get("form"))
            elif latest:
                new["form"] = latest.get("form")
            if "frequency" in raw:
                new["frequency"] = normalize_frequency(raw.get("frequency"))
            elif latest:
                new["frequency"] = latest.get("frequency")
        else:
            new = structured_dose(raw, latest)
        new_notes = (latest["notes"] if latest else None) if notes is _MISSING \
            else optional_text(notes, "notes", MAX_NOTES, multiline=True)
        last_end = max((p["end_date"] for p in periods if p["end_date"]), default=None)
        if last_end is not None and start <= last_end:
            raise SupplementInvalid("start_date", f"must be after the last period ended ({last_end.isoformat()})")
        _insert_period(conn, user_id, d["id"], dict(new, start_date=start, end_date=None, notes=new_notes))
        _touch(conn, user_id, d["id"])
    out = stored(conn, user_id, d["id"])
    out.update(changed=True)
    return out


DETAIL_FIELDS = (
    "name", "kind", "category", "info_url", "image_url", "notes", "position",
    "active_ingredients", "target_biomarkers",
)


def _clean_details(fields: dict) -> dict:
    values = {}
    for key, raw in fields.items():
        if key not in DETAIL_FIELDS:
            continue
        if key == "name":
            values["name"] = clean_name(raw)
        elif key == "kind":
            values["kind"] = normalize_kind(raw) or "supplement"
        elif key == "category":
            values["category"] = optional_text(raw, "category", MAX_CATEGORY)
        elif key == "info_url":
            values["info_url"] = clean_url(raw)
        elif key == "image_url":
            values["image_url"] = image_url_or_none(raw)
        elif key == "notes":
            values["notes"] = optional_text(raw, "notes", MAX_NOTES, multiline=True)
        elif key == "active_ingredients":
            values["active_ingredients"] = clean_active_ingredients(raw)
        elif key == "target_biomarkers":
            values["target_biomarkers"] = clean_target_biomarkers(raw)
        elif key == "position":
            if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= MAX_POSITION:
                raise SupplementInvalid("position", f"must be a whole number from 0 to {MAX_POSITION}")
            values["position"] = raw
    return values


def _write_details(conn, user_id: int, d: dict, values: dict) -> bool:
    """Inside the caller's transaction, on a definition it has locked."""
    if "name" in values:
        clash = conn.execute(
            "SELECT id FROM supplement_definitions WHERE user_id = ? AND lower(name) = lower(?) AND id <> ?",
            (user_id, values["name"], d["id"]),
        ).fetchone()
        if clash is not None:
            raise SupplementConflict(
                f"another supplement already has that name (supplement_id {int(clash['id'])})")
    changed = any(d.get(k) != v for k, v in values.items())
    if changed:
        cols = list(values)
        conn.execute(
            f"UPDATE supplement_definitions SET {', '.join(f'{c} = ?' for c in cols)}, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            tuple(values[c] for c in cols) + (d["id"], user_id),
        )
    return changed


def update_details(conn, user_id: int, def_id: Any, fields: dict) -> dict:
    """The definition's own fields: name, category, info_url, image_url,
    notes, position. Keys absent are left alone; None clears (except name).
    Nothing about the dose or its history changes."""
    values = _clean_details(fields)
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, lock=True)
        changed = _write_details(conn, user_id, d, values)
    out = stored(conn, user_id, d["id"])
    out.update(changed=changed)
    return out


def archive(conn, user_id: int, def_id: Any) -> dict:
    """Delete an entry made by mistake: set archived_at. Its periods stay in
    the database, out of every read; adding the same name again revives it.
    A repeat is harmless (`changed: False`)."""
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, include_archived=True, lock=True)
        changed = d["archived_at"] is None
        if changed:
            conn.execute(
                "UPDATE supplement_definitions SET archived_at = CURRENT_TIMESTAMP, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
                (d["id"], user_id),
            )
    return {"id": int(d["id"]), "name": d["name"], "archived": True, "changed": changed}


def reorder(conn, user_id: int, ids: Any) -> None:
    """The app's drag order: position = index, for the person's own ids."""
    if not isinstance(ids, list) or len(ids) > MAX_REORDER:
        raise SupplementInvalid("supplement_ids", f"must be a list of at most {MAX_REORDER}")
    with _transaction(conn):
        for position, def_id in enumerate(ids):
            if not isinstance(def_id, int) or valid_id(def_id) is None:
                raise SupplementInvalid("supplement_ids", "must be whole numbers")
            conn.execute(
                "UPDATE supplement_definitions SET position = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND user_id = ?",
                (position, def_id, user_id),
            )


# ─── The app's period forms (hand-typed doses) ─────────────────────────────


def _period_fields(raw: dict, today: date) -> dict:
    """The app's period body: brand, morning_dose, evening_dose, form, frequency,
    end_reason, notes, start_date, end_date, only the keys present."""
    values = text_dose(raw)
    if "form" in raw:
        values["form"] = normalize_form(raw["form"])
    if "frequency" in raw:
        values["frequency"] = normalize_frequency(raw["frequency"])
    if "end_reason" in raw:
        values["end_reason"] = normalize_end_reason(raw["end_reason"])
    if "notes" in raw:
        values["notes"] = optional_text(raw["notes"], "notes", MAX_NOTES, multiline=True)
    for key in ("start_date", "end_date"):
        if key in raw:
            values[key] = parse_date(raw[key], key, today)
    if "end_date" in values and values["end_date"] is None:
        values["end_reason"] = None
    return values


def _period_row(conn, user_id: int, def_id: int, period_id: int) -> dict:
    p = next((p for p in _periods(conn, user_id, def_id) if p["id"] == period_id), None)
    if p is None:
        raise SupplementNotFound("period not found")
    return p


def add_period(conn, user_id: int, def_id: Any, raw: dict, *, today: date) -> dict:
    """The app's "+ New period" and "Change dose": a period as typed."""
    values = _period_fields(raw, today)
    if values.get("start_date") and values.get("end_date") and values["end_date"] < values["start_date"]:
        raise SupplementInvalid("end_date", "must be on or after start_date")
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, include_archived=True, lock=True)
        period_id = _insert_period(conn, user_id, d["id"], values)
        _touch(conn, user_id, d["id"])
    return _period_out(_period_row(conn, user_id, d["id"], period_id))


def edit_period(conn, user_id: int, def_id: Any, period_id: Any, raw: dict, *, today: date) -> dict:
    """The app's in-place edit of one period, keys present only."""
    values = _period_fields(raw, today)
    period_id = valid_id(period_id)
    if period_id is None:
        raise SupplementNotFound("period not found")
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, include_archived=True, lock=True)
        p = _period_row(conn, user_id, d["id"], period_id)
        if not values:
            # After the ownership check, as the route always answered: 404
            # for someone else's period, then 400 for an empty edit.
            raise SupplementInvalid("period", "no fields to update")
        start = values.get("start_date", p["start_date"])
        end = values.get("end_date", p["end_date"])
        if start and end and end < start:
            raise SupplementInvalid("end_date", "must be on or after start_date")
        _update_period(conn, user_id, d["id"], period_id, values)
        _touch(conn, user_id, d["id"])
    return _period_out(_period_row(conn, user_id, d["id"], period_id))


def delete_period(conn, user_id: int, def_id: Any, period_id: Any) -> None:
    """The app's period delete (a period entered by mistake)."""
    def_id, period_id = valid_id(def_id), valid_id(period_id)
    if def_id is None or period_id is None:
        raise SupplementNotFound("period not found")
    with _transaction(conn):
        row = conn.execute(
            "DELETE FROM supplement_periods WHERE id = ? AND definition_id = ? AND definition_id IN "
            "(SELECT id FROM supplement_definitions WHERE id = ? AND user_id = ?) RETURNING id",
            (period_id, def_id, def_id, user_id),
        ).fetchone()
        if row is None:
            raise SupplementNotFound("period not found")


def update_latest(conn, user_id: int, def_id: Any, fields: dict, *, today: date) -> None:
    """The app's supplement edit form: definition fields go to the
    definition, period fields to the latest period (one is created if there
    are none). Keys absent are left alone. One transaction: a period part
    that is refused leaves the definition's changes unsaved too."""
    detail = _clean_details({k: v for k, v in fields.items() if k in DETAIL_FIELDS})
    period = {k: v for k, v in fields.items()
              if k in ("brand", "morning_dose", "evening_dose", "form", "frequency", "end_reason", "start_date", "end_date")}
    period_values = _period_fields(period, today) if period else {}
    with _transaction(conn):
        d = _definition(conn, user_id, def_id, include_archived=True, lock=True)
        if detail:
            _write_details(conn, user_id, d, detail)
        if not period_values:
            return
        periods = _periods(conn, user_id, d["id"])
        if periods:
            p = periods[0]
            start = period_values.get("start_date", p["start_date"])
            end = period_values.get("end_date", p["end_date"])
            if start and end and end < start:
                raise SupplementInvalid("end_date", "must be on or after start_date")
            _update_period(conn, user_id, d["id"], p["id"], period_values)
        else:
            if period_values.get("start_date") and period_values.get("end_date") \
                    and period_values["end_date"] < period_values["start_date"]:
                raise SupplementInvalid("end_date", "must be on or after start_date")
            _insert_period(conn, user_id, d["id"], period_values)
        _touch(conn, user_id, d["id"])


def change_dose_period(
    conn,
    user_id: int,
    def_id: Any,
    raw: dict,
    *,
    today: date,
    end_current: Any = None,
    start_next: Any = None,
) -> dict:
    """Atomic web-app dose change (hand-typed dose strings + form/frequency).

    Closes every currently-open period on `end_current` (default `start_next - 1 day`,
    or `today` if `start_next` is not set) with `end_reason = 'dose_change'` and
    opens a new period on `start_next` (default `today`) in one transaction.
    If `start_next` equals the current period's start date, updates it in place.
    """
    eff = parse_date(start_next, "start_date", today, default=today)
    explicit_end = parse_date(end_current, "end_date", today) if end_current else None
    new_vals = _period_fields(
        {k: v for k, v in raw.items() if k in ("brand", "morning_dose", "evening_dose", "form", "frequency", "notes")},
        today,
    )
    if not new_vals.get("morning_dose") and not new_vals.get("evening_dose"):
        raise SupplementInvalid("morning_dose", "or evening_dose is required")

    with _transaction(conn):
        d = _definition(conn, user_id, def_id, lock=True)
        periods = _periods(conn, user_id, d["id"])
        opened = _open_periods(periods)
        if not opened:
            raise SupplementConflict(f"supplement_id {d['id']} is not currently being taken")
        current = opened[0]
        cur_start = current["start_date"]
        if cur_start is not None and eff == cur_start and explicit_end is None:
            _update_period(conn, user_id, d["id"], current["id"], new_vals)
        else:
            close_on = explicit_end if explicit_end is not None else (eff - timedelta(days=1))
            for p in opened:
                if p["start_date"] is not None and close_on < p["start_date"]:
                    # Same-day dose change when user kept defaults: clamp close_on to p["start_date"]
                    # only when explicit_end was not provided; reject an explicit end before start.
                    if explicit_end is not None:
                        raise SupplementInvalid(
                            "end_date", f"must be on or after the current dose's start ({p['start_date'].isoformat()})"
                        )
                    close_on = p["start_date"]
                _update_period(conn, user_id, d["id"], p["id"], {"end_date": close_on, "end_reason": "dose_change"})
            if close_on > eff:
                raise SupplementInvalid("start_date", f"must be on or after end_date ({close_on.isoformat()})")
            _insert_period(conn, user_id, d["id"], dict(new_vals, start_date=eff, end_date=None))
        _touch(conn, user_id, d["id"])
    return stored(conn, user_id, d["id"])


def merge_definitions(conn, user_id: int, source_id: Any, target_id: Any) -> dict:
    """Merge duplicate `source_id` into `target_id` for the same person.

    Moves every dosing period from `source_id` onto `target_id`, closes
    redundant open periods on `source_id` when `target_id` already has one,
    rewrites any source-scoped cached image URL to `target_id`, fills any
    missing metadata on `target_id` from `source_id`, and archives `source_id`.
    Atomic and owner-scoped on both ids.
    """
    src_id = valid_id(source_id)
    tgt_id = valid_id(target_id)
    if src_id is None or tgt_id is None:
        raise SupplementNotFound("supplement not found")
    if src_id == tgt_id:
        raise SupplementInvalid("source_id", "cannot merge a supplement into itself")

    with _transaction(conn):
        # Lock in ascending id order so concurrent merges can never deadlock
        lo, hi = (src_id, tgt_id) if src_id < tgt_id else (tgt_id, src_id)
        _definition(conn, user_id, lo, lock=True)
        _definition(conn, user_id, hi, lock=True)
        src = _definition(conn, user_id, src_id, lock=True)
        tgt = _definition(conn, user_id, tgt_id, lock=True)

        # If target already has an open period, close source's open period(s)
        # before moving so merging two active rows never leaves two open periods.
        tgt_open = _open_periods(_periods(conn, user_id, tgt_id))
        if tgt_open:
            src_open = _open_periods(_periods(conn, user_id, src_id))
            tgt_start = tgt_open[0]["start_date"]
            for p in src_open:
                if tgt_start and (p["start_date"] is None or p["start_date"] < tgt_start):
                    end_on = tgt_start - timedelta(days=1)
                else:
                    end_on = p["start_date"] or tgt_start or date.today()
                _update_period(conn, user_id, src_id, p["id"], {"end_date": end_on, "end_reason": "stopped"})

        conn.execute(
            "UPDATE supplement_periods SET definition_id = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE definition_id = ? "
            "AND definition_id IN (SELECT id FROM supplement_definitions WHERE id = ? AND user_id = ?) "
            "AND ? IN (SELECT id FROM supplement_definitions WHERE id = ? AND user_id = ?)",
            (tgt_id, src_id, src_id, user_id, tgt_id, tgt_id, user_id),
        )

        # Backfill missing image/url/category on target from source, rewriting
        # any source-scoped cached image URL to point at target_id.
        fills = {}
        for col in ("image_url", "info_url", "category", "active_ingredients", "target_biomarkers"):
            if not tgt.get(col) and src.get(col):
                val = src[col]
                if col == "image_url" and isinstance(val, str):
                    src_prefix = f"/api/supplements/{src_id}/image/"
                    if val.startswith(src_prefix):
                        val = f"/api/supplements/{tgt_id}/image/{val[len(src_prefix):]}"
                fills[col] = val
        if fills:
            cols = list(fills)
            conn.execute(
                f"UPDATE supplement_definitions SET {', '.join(f'{c} = ?' for c in cols)}, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
                tuple(fills[c] for c in cols) + (tgt_id, user_id),
            )
        else:
            _touch(conn, user_id, tgt_id)

        conn.execute(
            "UPDATE supplement_definitions SET archived_at = CURRENT_TIMESTAMP, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            (src_id, user_id),
        )
    return stored(conn, user_id, tgt_id)
