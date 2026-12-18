"""Checks on blood test rows read by AI before they are stored (HUD-28).

The rule-based parser reads a known layout; the AI fallback reads pixels, and
what comes back is whatever the model believed it saw. Each row ends up in one
of three places:

  kept        may be stored in canonical form (canonical id, SI unit);
  unresolved  may be stored only as printed, with no canonical id, so it is
              never converted or charted against SI history;
  dropped     not stored at all.

A row is dropped when it looks wrong, not merely unfamiliar:

  1. the value is not a number (or a "<x" / ">x" detection limit, stored as
     x with its comparator in value_comparator, m162; or a short qualitative
     result such as "Reactive", kept as value NULL with its words in
     value_text, m236, HUD-401), or it
     is negative, or outside the magnitude the REAL column can hold
     (1e-6 <= |v| <= 1e7; zero is a routine result and allowed);
  2. the value, once converted, is outside a deliberately wide bound for a
     common analyte. The bounds catch a misread (a decimal point lost, mg/dL
     read as mmol/L, a reference bound taken for the result), not judge a
     result. Anything a living person could have is inside them.

A row is unresolved when its unit can't be trusted to say what scale it is
on: a unit the registry can't convert for a known analyte, or no unit at all
for an analyte commonly reported in more than one unit (vitamin D 30 is
ng/mL in the US and would be stored as 30 nmol/L). For a missing unit the
row's own reference range is tried first; when both printed bounds point at
exactly one unit, the row is kept in that unit (unit_inferred, m162). Insulin
(ALWAYS_AMBIGUOUS) is never inferred.

Rows the rule-based parser read go through resolve_rule_rows: the same unit
resolution and the same caps, but a value outside the plausible bounds is
stored as printed rather than dropped, and nothing is refused.

Only dropped rows count toward refusal. When more than a quarter of the read
is dropped, or there are more rows than any panel has, the read as a whole is
not trusted and the upload is refused instead of storing part of a panel.

Names, units, the lab name and the filename are text a model or a person
supplied, so they are NFKC-normalized, invisible and control characters
removed, and lengths capped before any of it is stored (clean_text). A NaN or
infinity anywhere, value or range, is refused or dropped: one stored NaN
breaks every endpoint that serializes the row. The test date must be a real
date between 1990 and tomorrow (valid_test_date).

Pure functions, no database: name resolution uses the registry's in-memory
alias map, or a resolver the caller passes (db_resolver reads the alias table
without writing to it). Either way the row's unit goes in with its name, as
it does at storage, so a "%" differential is never checked as a count.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Optional

try:
    from . import biomarker_registry as breg
except ImportError:  # imported as a top-level module by its test
    import biomarker_registry as breg  # type: ignore

# Canonical analyte -> (low, high) in the registry's canonical unit, inclusive.
# Wide on purpose: each spans well past anything survivable at both ends.
PLAUSIBLE_RANGES: dict[str, tuple[float, float]] = {
    "glucose": (0.5, 60.0),                   # mmol/L
    "hba1c": (10.0, 200.0),                   # mmol/mol
    "total_cholesterol": (0.5, 50.0),         # mmol/L
    "hdl_cholesterol": (0.05, 8.0),
    "ldl_cholesterol": (0.05, 30.0),
    "non_hdl_cholesterol": (0.05, 45.0),
    "triglycerides": (0.05, 350.0),
    "creatinine": (5.0, 3500.0),              # umol/L
    "urea": (0.3, 100.0),                     # mmol/L
    "egfr": (1.0, 250.0),
    "alt": (1.0, 20000.0),                    # U/L
    "ast": (1.0, 20000.0),
    "ggt": (1.0, 10000.0),
    "alkaline_phosphatase": (1.0, 10000.0),
    "bilirubin": (0.5, 1500.0),               # umol/L
    "albumin": (6.0, 80.0),                   # g/L
    "total_protein": (20.0, 200.0),           # g/L
    "sodium": (80.0, 220.0),                  # mmol/L
    "potassium": (0.8, 15.0),
    "chloride": (60.0, 160.0),
    "calcium": (0.5, 6.0),
    "magnesium": (0.1, 5.0),
    "haemoglobin": (20.0, 260.0),             # g/L
    "haematocrit": (0.05, 0.85),              # L/L
    "red_cell_count": (0.5, 10.0),            # x10^12/L
    "white_blood_cell_count": (0.01, 1500.0), # x10^9/L
    "platelets": (1.0, 5000.0),
    "mcv": (40.0, 160.0),                     # fL
    "tsh": (0.001, 1000.0),                   # mIU/L
    "free_t4": (0.5, 200.0),                  # pmol/L
    "free_t3": (0.3, 60.0),
    "ferritin": (0.5, 1000000.0),             # ug/L
    "vitamin_d": (1.0, 2000.0),               # nmol/L
    "testosterone": (0.01, 200.0),            # nmol/L
    "c_reactive_protein": (0.0, 1000.0),      # mg/L
    "hs_crp": (0.0, 1000.0),
    "heart_rate": (15.0, 300.0),              # bpm
    "systolic_bp": (40.0, 320.0),             # mmHg
    "diastolic_bp": (15.0, 220.0),
    "blood_oxygen": (40.0, 100.0),            # %
    # The white-cell differential as absolute counts, x10^9/L. Wide enough
    # for a leukemic count; tight enough that cells/uL printed as x10^9/L
    # (3477 for 3.477) is caught. A "Lymphocyte %" printed in a count unit
    # is moved to the count (breg.for_unit) and checked here, not as a %.
    "neutrophils_absolute": (0.0, 300.0),
    "lymphocytes_absolute": (0.0, 1000.0),
    "monocytes_absolute": (0.0, 300.0),
    "eosinophils_absolute": (0.0, 200.0),
    "basophils_absolute": (0.0, 100.0),
    "immature_granulocytes_absolute": (0.0, 300.0),
}
# Every analyte whose canonical unit is a percentage: 0 to 100 (the
# differential percentages, RDW, transferrin saturation). An entry above
# with a tighter bound keeps it.
for _cid, _entry in breg.REGISTRY.items():
    if _entry[2] == "%":
        PLAUSIBLE_RANGES.setdefault(_cid, (0.0, 100.0))

# Analytes commonly printed in more than one unit: those with a written-down
# conversion that changes the number. For these a missing unit says nothing
# about scale. (Ferritin ng/mL = ug/L, sodium mEq/L = mmol/L and the like
# convert at 1.0, so a missing unit is safe to read as canonical.)
MULTI_UNIT: frozenset[str] = frozenset(
    cid for cid, convs in breg.CONVERSIONS.items()
    if any(tuple(f) != (1.0, 0.0) for f in convs.values()))

# Never read as canonical when printed with no unit, never inferred: units
# that differ by an assay-dependent factor (insulin) or don't convert (Lp(a)).
ALWAYS_AMBIGUOUS: frozenset[str] = breg.ALWAYS_AMBIGUOUS

# A typical adult reference interval in the canonical unit, used only to read
# the scale of a printed range when the unit is missing. A candidate unit fits
# when BOTH printed bounds, converted through it, are each within RANGE_FIT of
# the typical bound; a range with one bound (">40", "<150", "0-5") is never
# read. Exactly one candidate scale must fit, or the row stays unresolved.
#
# Left out on purpose, after a physician's review found each misread:
#   testosterone   female ranges (2-45 ng/dL) land on the male nmol/L scale;
#   folate, serum and red cell   x2.266 is inside the spread of lab ranges
#                  (Labcorp RBC folate 498-1590 ng/mL fits nmol/L);
#   hemoglobin, MCHC   Dutch labs print mmol/L (8.5-11), which fits g/dL;
#   CRP, hs-CRP    the low bound is 0, so there is only one bound to read.
TYPICAL_SI_RANGES: dict[str, tuple[float, float]] = {
    "glucose": (3.9, 5.6),
    "hba1c": (20.0, 42.0),
    "total_cholesterol": (3.0, 5.2),
    "hdl_cholesterol": (1.0, 2.0),
    "ldl_cholesterol": (1.5, 3.4),
    "non_hdl_cholesterol": (2.0, 4.0),
    "triglycerides": (0.4, 1.7),
    "apolipoprotein_a1": (1.0, 1.8),
    "apolipoprotein_b": (0.5, 1.2),
    "creatinine": (60.0, 110.0),
    "urea": (2.5, 7.8),
    "uric_acid": (200.0, 420.0),
    "bilirubin": (3.0, 20.0),
    "albumin": (35.0, 50.0),
    "total_protein": (60.0, 80.0),
    "globulin": (20.0, 35.0),
    "calcium": (2.2, 2.6),
    "calcium_corrected": (2.2, 2.6),
    "phosphate": (0.8, 1.5),
    "magnesium": (0.7, 1.0),
    "iron": (10.0, 30.0),
    "tibc": (45.0, 72.0),
    "uibc": (20.0, 62.0),
    "free_t4": (12.0, 22.0),
    "free_t3": (3.1, 6.8),
    "free_testosterone": (0.2, 0.6),
    "vitamin_d": (62.0, 175.0),
    "vitamin_b12_active": (25.0, 150.0),
    "haematocrit": (0.36, 0.50),
}
RANGE_FIT = 1.6

# More than this share of an AI read dropped, and the read is refused.
MAX_DROPPED_FRACTION = 0.25
# More rows than any real panel: the read is refused rather than truncated.
MAX_ROWS = 200
MAX_NAME_LEN = 80
MAX_UNIT_LEN = 40
MAX_LAB_NAME_LEN = 120
MAX_FILENAME_LEN = 200
EARLIEST_TEST_DATE = date(1990, 1, 1)
# What a Postgres REAL column takes without overflow, with room for a unit
# conversion on top. Zero is allowed separately.
MIN_MAGNITUDE = 1e-6
MAX_MAGNITUDE = 1e7

UNRESOLVED_NO_UNIT = "unit missing"
# What a "<5" / ">=90" printed result was, stored in value_comparator (m162)
# beside the limit in `value`.
COMPARATORS = ("<", "<=", ">", ">=")
UNRESOLVED_UNIT = "unit not recognized"
# A unit that converts two ways and nothing on the row says which (HUD-81):
# plain "Urea" in mg/dL with no printed range is urea (x0.1665) to a European
# lab and BUN (x0.357) to a US one, 2.1x apart.
UNRESOLVED_AMBIGUOUS = "unit ambiguous"
# A rule-parsed value that converts to something outside PLAUSIBLE_RANGES
# (HUD-81). Stored as printed rather than dropped: a rule parser reads a known
# layout, so the number is what the lab printed, and only its scale is in
# doubt.
UNRESOLVED_IMPLAUSIBLE = "value outside plausible range"

# Invisible and control characters: C0/C1 controls (Cc), format characters
# such as zero-width spaces, joiners and bidi overrides (Cf), and the line and
# paragraph separators (Zl, Zp). "Glu\u200bcose" displays as Glucose but would
# otherwise skip the glucose checks and start a second series.
_DROP_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
# NFKC folds superscript digits into plain ones, which would turn "x10⁹/L"
# into "x109/L"; they are written as powers first.
_SUPERSCRIPT_RUN = re.compile("\\^?([\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+)")
_SUPERSCRIPT_DIGITS = str.maketrans("\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079",
                                    "0123456789")


def clean_text(raw, max_len: int) -> Optional[str]:
    """Model- or user-supplied text made safe to store and show: NFKC
    normalized, whitespace (including line breaks) collapsed to one space,
    invisible and control characters removed, length capped. None for
    nothing left."""
    if raw is None or isinstance(raw, bool):
        return None
    s = _SUPERSCRIPT_RUN.sub(lambda m: "^" + m.group(1).translate(_SUPERSCRIPT_DIGITS), str(raw))
    s = unicodedata.normalize("NFKC", s)
    s = "".join(" " if c.isspace() else c for c in s
                if c.isspace() or unicodedata.category(c) not in _DROP_CATEGORIES)
    s = re.sub(r" +", " ", s).strip()
    return s[:max_len].rstrip() or None


def clean_name(raw) -> Optional[str]:
    """An analyte name as clean_text leaves it, for the handler to apply to a
    raw name before resolving it, so storage and validation see one name."""
    return clean_text(raw, MAX_NAME_LEN)


def valid_test_date(raw, today: Optional[date] = None) -> Optional[str]:
    """The test date as YYYY-MM-DD if it is a real ISO date between
    1990-01-01 and tomorrow, else None. A far-future date would be the
    "latest" panel forever and breaks age arithmetic."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        d = raw.date()
    elif isinstance(raw, date):
        d = raw
    else:
        s = str(raw).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", s):
            return None
        try:
            d = date.fromisoformat(s[:10])
        except ValueError:
            return None
    latest = (today or date.today()) + timedelta(days=1)
    if not (EARLIEST_TEST_DATE <= d <= latest):
        return None
    return d.isoformat()


def within_magnitude(v: float) -> bool:
    """Zero, or a magnitude a REAL column holds: 1e-6 <= |v| <= 1e7."""
    return v == 0 or MIN_MAGNITUDE <= abs(v) <= MAX_MAGNITUDE


def finite_or_none(raw) -> Optional[float]:
    """A reference bound: a finite, non-negative number inside the magnitude
    cap, or None."""
    v = parse_value(raw)
    return v if v is not None and v >= 0 and within_magnitude(v) else None


# ASCII digits only, no underscores: "1_000", Arabic-Indic or full-width
# digits are not values. A comma only as a thousands separator, so "1,5"
# is not read as 15.
_NUMBER = r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?"
_PLAIN = re.compile(rf"^{_NUMBER}$")
_LIMIT_FORM = re.compile(rf"^([<>]=?|[\u2264\u2265]|[<>]\s*or\s*=)\s*({_NUMBER})$", re.I)
# The comparator at the front of a rule parser's value_text ("<0.30",
# "> 2000", "< or = 5", "≤5"), whatever follows the number.
_LEADING_COMPARATOR = re.compile(r"^\s*([<>]\s*(?:or\s*)?=?|[\u2264\u2265])\s*[0-9.]", re.I)


def _comparator(token: str) -> Optional[str]:
    t = re.sub(r"\s|or", "", token.lower())
    return {"\u2264": "<=", "\u2265": ">="}.get(t, t if t in COMPARATORS else None)
_THOUSANDS = re.compile(r"^-?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?$")


def parse_value(raw) -> Optional[float]:
    """A finite number from what the model returned, or None.

    Accepts a number, a numeric string in ASCII digits (with commas only as
    thousands separators), and a "<0.5" / ">90" detection-limit form (read
    as the limit, like the rule-based parser). Booleans, words, ranges and
    anything with text attached are not values."""
    return parse_value_with_comparator(raw)[0]


def parse_value_with_comparator(raw) -> tuple[Optional[float], Optional[str]]:
    """parse_value, plus the comparator a detection-limit form carried:
    "<0.30" is (0.3, "<"), ">=90" and "≥90" are (90.0, ">="), "< or = 5"
    is (5.0, "<="), and a plain number has None. (None, None) for anything
    that isn't a value. The comparator is what makes "<5" not mean 5: store
    it (value_comparator, m162) beside the limit."""
    if raw is None or isinstance(raw, bool):
        return None, None
    comparator = None
    try:
        if isinstance(raw, (int, float)):
            v = float(raw)
        elif isinstance(raw, str):
            s = raw.strip()
            if _THOUSANDS.match(s):
                v = float(s.replace(",", ""))
            elif _PLAIN.match(s):
                v = float(s)
            else:
                m = _LIMIT_FORM.match(s)
                if not m:
                    return None, None
                comparator = _comparator(m.group(1))
                v = float(m.group(2))
        else:
            return None, None
    except (ValueError, OverflowError):  # float(10**400) overflows
        return None, None
    return (v, comparator) if math.isfinite(v) else (None, None)


# HUD-401: results a lab prints in words, not a number. Only these are kept
# (value NULL, value_text the words): a model can return any string as a
# value, and "INS" or "SEE NOTE" or a hallucinated sentence is still a row
# with no result in it. The word may be followed by a short qualifier ("Non
# Reactive (<1:10)", "Positive 1:160"), nothing longer or with other punctuation.
MAX_QUALITATIVE_LEN = 60
_QUALITATIVE = re.compile(
    r"^(?:weakly\s+|weak\s+|strongly\s+)?"
    r"(?:non[\s-]?reactive|reactive|negative|positive|not\s+detected|none\s+detected|"
    r"non[\s-]?detected|undetectable|detected|absent|present|trace|indeterminate|equivocal|"
    r"borderline|non[\s-]?immune|not\s+immune|immune)\b"
    r"(?:\s*[(\-:]?\s*[\w<>=/.,:% ]{1,30}\)?)?$", re.I)


def qualitative_text(row: dict) -> Optional[str]:
    """The words a lab printed for a result with no number ("Non Reactive"),
    from the row's value or, for the rule parser, its value_text; None when
    there is a number to parse or the text isn't a qualitative result."""
    for key in ("value", "value_text"):
        raw = row.get(key)
        if isinstance(raw, str):
            text = clean_text(raw, MAX_QUALITATIVE_LEN + 1)
            if text and len(text) <= MAX_QUALITATIVE_LEN and _QUALITATIVE.match(text):
                return text
    return None


def comparator_of_text(text) -> Optional[str]:
    """The comparator at the front of a printed result ("<0.30", "> 2000",
    "< or = 5", "≤5"), or None. For the rule parser's value_text, which
    keeps the sign its float value lost."""
    if not isinstance(text, str):
        return None
    m = _LEADING_COMPARATOR.match(text)
    return _comparator(m.group(1)) if m else None


def _pretty_unit(key: str) -> str:
    """A registry conversion key ("ng/ml") as a lab prints it ("ng/mL")."""
    return re.sub(r"/([dm]?)l$", lambda m: "/" + m.group(1) + "L", key)


def infer_unit(cid: str, range_low, range_high, name=None) -> Optional[str]:
    """The unit a row with no unit was printed in, read from its reference
    range, or None unless exactly one candidate scale fits.

    Conservative on purpose; a row left unresolved is stored as printed,
    which is safe, and a wrong guess is not. Both bounds must be printed and
    positive, and both must fit; a single bound is never read. Candidate
    units are counted by conversion factor, so ug/L and ng/mL (one factor)
    are one fit, not two. `name` is the printed name, for conversions that
    depend on it (urea vs BUN in mg/dL)."""
    if cid in ALWAYS_AMBIGUOUS:
        return None
    typical = TYPICAL_SI_RANGES.get(cid)
    target = breg.canonical_unit_of(cid)
    if not typical or not target or min(typical) <= 0:
        return None
    if range_low is None or range_high is None or not (0 < range_low < range_high):
        return None
    candidates = [target] + [_pretty_unit(k) for k, f in breg.CONVERSIONS.get(cid, {}).items()
                             if tuple(f) != (1.0, 0.0)]
    fits: dict = {}   # conversion factor -> first unit with it
    for unit in candidates:
        lo, out_lo = breg.to_canonical_units(cid, range_low, unit, name, range_high)
        hi, out_hi = breg.to_canonical_units(cid, range_high, unit, name, range_high)
        if out_lo != target or out_hi != target or not lo or not hi or lo <= 0 or hi <= 0:
            continue
        if all(1 / RANGE_FIT <= float(c) / t <= RANGE_FIT for c, t in ((lo, typical[0]), (hi, typical[1]))):
            factor = (breg.to_canonical_units(cid, 1.0, unit, name, range_high)[0],
                      breg.to_canonical_units(cid, 1000.0, unit, name, range_high)[0])
            fits.setdefault(factor, unit)
    return next(iter(fits.values())) if len(fits) == 1 else None


def _resolve_unit(cid, name, unit, ranges) -> tuple[Optional[str], Optional[str], bool]:
    """(unit, unresolved reason, inferred) for a row resolved to `cid`.

    A missing unit on an analyte printed in more than one unit is read from
    the reference range (infer_unit) or left unresolved; on an
    ALWAYS_AMBIGUOUS analyte it is always unresolved. A unit the registry
    can't convert to the canonical one is unresolved."""
    if not cid or not breg.canonical_unit_of(cid):
        return unit, None, False
    if unit is None:
        if cid in ALWAYS_AMBIGUOUS:
            return None, UNRESOLVED_NO_UNIT, False
        if cid in MULTI_UNIT:
            inferred = infer_unit(cid, ranges.get("range_low"), ranges.get("range_high"), name)
            if inferred is None:
                return None, UNRESOLVED_NO_UNIT, False
            return inferred, None, True
        return None, None, False
    if not breg.can_convert(cid, unit, name, ranges.get("range_high")):
        return unit, UNRESOLVED_UNIT, False
    if _urea_scale_unknown(cid, name, unit, ranges.get("range_high")):
        return unit, UNRESOLVED_AMBIGUOUS, False
    return unit, None, False


def _urea_scale_unknown(cid, name, unit, range_high) -> bool:
    """Plain "Urea" in mg/dL with no printed range high: urea or BUN, and
    nothing on the row says which. A name that says nitrogen is BUN, and a
    printed range high settles the scale (breg.BUN_RANGE_HIGH_MAX)."""
    if cid != "urea" or breg.unit_key(unit) != "mg/dl" or range_high is not None:
        return False
    return not breg._is_urea_nitrogen(name)


def stored_fields(row: dict) -> dict:
    """The m162 columns, and original_unit, for a row that came through
    check_row / validate_ai_rows / resolve_rule_rows:

      original_unit     what the lab printed: None when the unit was inferred
                        (row["unit"] then holds the inferred unit, which is
                        what the value converts from);
      unit_inferred     True when row["unit"] was read off the reference range;
      value_comparator  '<', '<=', '>', '>=' for a printed limit, else None;
      flag_critical     True when the lab marked the result critical or panic
                        (the parser's or the AI read's row["critical"], and
                        only a real True: HUD-95)."""
    inferred = bool(row.get("unit_inferred"))
    return {
        "original_unit": row.get("printed_unit") if inferred else row.get("unit"),
        "unit_inferred": inferred,
        "value_comparator": row.get("value_comparator"),
        "flag_critical": row.get("critical") is True,
    }


@dataclass
class Validation:
    kept: list = field(default_factory=list)
    # Rows to store as printed: no canonical id, no conversion. Each carries
    # row["unresolved"] = the reason (UNRESOLVED_NO_UNIT / UNRESOLVED_UNIT).
    unresolved: list = field(default_factory=list)
    dropped: list = field(default_factory=list)   # (name, reason)
    too_many_rows: bool = False

    @property
    def total(self) -> int:
        return len(self.kept) + len(self.unresolved) + len(self.dropped)

    @property
    def dropped_count(self) -> int:
        return len(self.dropped)

    @property
    def dropped_names(self) -> list:
        """Names of the rows not stored, to tell the person which results
        weren't read. For the API response only: never logs or analytics."""
        if self.too_many_rows:
            return []
        return [n for n, _ in self.dropped if n]

    @property
    def refused(self) -> bool:
        """Too much of the read failed for the rest of it to be trusted.
        Unresolved rows are stored as printed and don't count as failures."""
        if self.too_many_rows:
            return True
        if not self.total:
            return False
        if not self.kept and not self.unresolved:
            return True
        return self.dropped_count > self.total * MAX_DROPPED_FRACTION


def _mark_qualitative(row: dict, name: str, text: str) -> None:
    """Clean a row whose result is words (qualitative_text) the way check_row
    cleans a numeric one: no value, the words in value_text, no comparator,
    and no unit work, since nothing is converted or charted."""
    row["name"], row["value"], row["value_text"] = name, None, text
    row["unit"] = clean_text(row.get("unit"), MAX_UNIT_LEN)
    for k in ("range_low", "range_high"):
        if k in row:
            row[k] = finite_or_none(row.get(k))
    if "category" in row:
        row["category"] = clean_text(row["category"], MAX_NAME_LEN)
    row["value_comparator"] = None
    row["unit_inferred"] = False
    row["critical"] = row.get("critical") is True
    row.pop("unresolved", None)


def check_row(row: dict, canonical_of=breg.canonical_of,
              resolver: Optional[Callable] = None) -> Optional[str]:
    """None if the row may be stored, else a short reason it may not.

    On success the row is cleaned in place: the name and unit with control
    and invisible characters removed, `value` as the parsed float, and
    reference bounds that aren't finite or are outside the magnitude cap set
    to None. A row that may be stored only as printed also gets
    row["unresolved"] set to the reason. A unit read from the reference range
    is written to row["unit"] (convert from it), with row["unit_inferred"]
    True and row["printed_unit"] None (store that as original_unit).
    row["value_comparator"] is the comparator of a "<5"-style value, or None.
    stored_fields(row) gives the columns to store."""
    resolve = resolver or canonical_of
    raw_name = row.get("name")
    if isinstance(raw_name, str) and len(raw_name.strip()) > MAX_NAME_LEN:
        return "name too long"
    name = clean_text(raw_name, MAX_NAME_LEN)
    if not name:
        return "no name"
    value, comparator = parse_value_with_comparator(row.get("value"))
    if value is None:
        text = qualitative_text(row)
        if text is None:
            return "value is not a number"
        _mark_qualitative(row, name, text)
        return None
    if value < 0:
        return "value is negative"
    if not within_magnitude(value):
        return "value outside magnitude cap"
    ranges = {k: finite_or_none(row.get(k)) for k in ("range_low", "range_high")}
    unit = clean_text(row.get("unit"), MAX_UNIT_LEN)
    # Resolved with the unit, as storage resolves it: "Immature Granulocytes
    # 0 %" is the percentage, not the absolute count, and only the unit says
    # so (breg.for_unit). for_unit is applied again in case a resolver
    # ignores the unit; it is idempotent.
    cid = breg.for_unit(resolve(name, unit), unit)
    unit, unresolved, inferred = _resolve_unit(cid, name, unit, ranges)
    bounds = PLAUSIBLE_RANGES.get(cid or "")
    if bounds and not unresolved:
        converted, _ = breg.to_canonical_units(cid, value, unit, name, ranges.get("range_high"))
        lo, hi = bounds
        if not (lo <= float(converted) <= hi):
            return "value outside plausible range"
    row["name"], row["unit"], row["value"] = name, unit, value
    for k, v in ranges.items():
        if k in row:
            row[k] = v
    if "category" in row:
        row["category"] = clean_text(row["category"], MAX_NAME_LEN)
    row["value_comparator"] = comparator
    row["unit_inferred"] = inferred
    # HUD-95: the model's critical marker counts only as a JSON true.
    row["critical"] = row.get("critical") is True
    if inferred:
        row["printed_unit"] = None
    if unresolved:
        row["unresolved"] = unresolved
    return None


def validate_ai_rows(rows: list, canonical_of=breg.canonical_of,
                     resolver: Optional[Callable] = None) -> Validation:
    """Split AI-read rows into kept, unresolved and dropped.

    `resolver(name, unit)` maps a cleaned name and the row's unit to a
    canonical id, the way breg.resolve(conn, name, unit=...) does. The handler passes
    db_resolver(conn) so validation sees the id storage will use; it
    defaults to the registry's seed-only map.

    More than MAX_ROWS is refused outright, without checking each row: no
    real panel is that long, and truncating would store part of one."""
    result = Validation()
    if len(rows) > MAX_ROWS:
        result.too_many_rows = True
        result.dropped = [("", "too many rows")] * len(rows)
        return result
    for row in rows:
        if not isinstance(row, dict):
            result.dropped.append(("", "not a row"))
            continue
        reason = check_row(row, canonical_of, resolver)
        if reason is not None:
            result.dropped.append((clean_text(row.get("name"), MAX_NAME_LEN) or "", reason))
        elif row.get("unresolved"):
            result.unresolved.append(row)
        else:
            result.kept.append(row)
    return result


@dataclass
class RuleResolution:
    """Rule-parser rows after resolve_rule_rows.

    rows     every row to store: resolved, unit-inferred or unresolved (each
             marked as check_row marks it; stored_fields(row) gives the
             m162 columns);
    dropped  (name, reason) for rows with no number to store."""
    rows: list = field(default_factory=list)
    dropped: list = field(default_factory=list)

    @property
    def unresolved(self) -> list:
        return [r for r in self.rows if r.get("unresolved")]

    @property
    def inferred(self) -> list:
        return [r for r in self.rows if r.get("unit_inferred")]


def resolve_rule_rows(rows: list, resolver: Optional[Callable] = None,
                      canonical_of=breg.canonical_of) -> RuleResolution:
    """The unit half of check_row, for rows the rule-based parser read.

    A rule parser reads a known layout, so none of the AI read's drop policy
    applies: no plausibility bound, no refusal. What does apply is the unit.
    A row printed with no unit, for an analyte printed in more than one,
    would otherwise be stored as SI; a unit the registry can't convert
    (insulin in pmol/L, WBC in /uL) would keep the canonical id in a foreign
    unit. So each row is marked, in place, exactly as check_row marks it:

      row["unresolved"]       the reason, when the unit can't be trusted;
      row["unit"]             the unit read off the reference range, when it
                              was inferred, with row["unit_inferred"] True
                              and row["printed_unit"] None;
      row["value_comparator"] '<', '<=', '>', '>=' from value_text (or a
                              string value), else None.

    The AI read's caps apply too (HUD-81), so nothing a REAL column can't
    hold reaches the insert and nothing implausible is filed under a
    canonical id:

      * no finite number, or one outside the magnitude cap (zero, or
        1e-6 <= |v| <= 1e7, within_magnitude): dropped, as the AI read
        drops it;
      * a value that, converted, is outside PLAUSIBLE_RANGES: kept, but
        stored as printed (row["unresolved"] = UNRESOLVED_IMPLAUSIBLE)
        rather than dropped, since a rule parser reads the number the lab
        printed and only its scale is in doubt. The bounds are the AI
        read's, wide enough for any real extreme.

    `resolver(name, unit)` is db_resolver(conn) in the handler, as for the
    AI read."""
    resolve = resolver or canonical_of
    out = RuleResolution()
    for row in rows:
        if not isinstance(row, dict):
            out.dropped.append(("", "not a row"))
            continue
        name = clean_text(row.get("name"), MAX_NAME_LEN)
        raw = row.get("value")
        value, comparator = parse_value_with_comparator(raw)
        if value is None:
            text = qualitative_text(row) if name else None
            if text is None:
                out.dropped.append((name or "", "value is not a number"))
                continue
            _mark_qualitative(row, name, text)
            out.rows.append(row)
            continue
        if not within_magnitude(value):
            out.dropped.append((name or "", "value outside magnitude cap"))
            continue
        comparator = comparator or comparator_of_text(row.get("value_text"))
        unit = clean_text(row.get("unit"), MAX_UNIT_LEN)
        ranges = {k: finite_or_none(row.get(k)) for k in ("range_low", "range_high")}
        cid = breg.for_unit(resolve(name, unit), unit) if name else None
        unit, unresolved, inferred = _resolve_unit(cid, name, unit, ranges)
        bounds = PLAUSIBLE_RANGES.get(cid or "")
        if bounds and not unresolved:
            converted, _ = breg.to_canonical_units(cid, value, unit, name, ranges.get("range_high"))
            if not (bounds[0] <= float(converted) <= bounds[1]):
                unresolved, inferred = UNRESOLVED_IMPLAUSIBLE, False
                unit = clean_text(row.get("unit"), MAX_UNIT_LEN)
        row["unit"], row["value"] = unit, value
        for k, v in ranges.items():
            if k in row:
                row[k] = v
        row["value_comparator"] = comparator
        row["unit_inferred"] = inferred
        if inferred:
            row["printed_unit"] = None
        if unresolved:
            row["unresolved"] = unresolved
        else:
            row.pop("unresolved", None)
        out.rows.append(row)
    return out


def db_resolver(conn) -> Callable[..., Optional[str]]:
    """A resolver that matches breg.resolve(conn, name, unit=...) without
    writing: the alias table exactly, then by normalized form, then the seed
    map (storage seeds the table before it resolves), with the unit settling
    a differential's count against its percentage. Nothing goes to the review
    queue, and the alias table is read once per resolver."""
    cache: dict = {}

    def load():
        exact: dict = {}
        normalized: dict = {}
        for a in conn.execute("SELECT raw_name, canonical_id FROM biomarker_aliases", ()).fetchall():
            exact.setdefault(str(a["raw_name"]).lower().strip(), a["canonical_id"])
            normalized.setdefault(breg.normalize(a["raw_name"]), a["canonical_id"])
        cache["exact"], cache["normalized"] = exact, normalized

    def resolve(raw_name: str, unit=None) -> Optional[str]:
        if not raw_name:
            return None
        if not cache:
            load()
        key = raw_name.lower().strip()
        if key in cache["exact"]:
            return breg.for_unit(cache["exact"][key], unit)
        for norm in (breg.normalize(raw_name), breg.normalize(breg.strip_glued_value(raw_name))):
            if norm in cache["normalized"]:
                return breg.for_unit(cache["normalized"][norm], unit)
        return breg.canonical_of(raw_name, unit)

    return resolve
