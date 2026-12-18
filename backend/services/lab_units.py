"""Lab units for display (HUD-123): "as printed (SI)" or US conventional.

Storage and the merged series are canonical (mostly SI; see biomarker_registry
REGISTRY). `units.labs = "us"` turns a series into the unit a US lab prints,
for display only. The factor is the inverse of the one that took the printed
value into canonical (biomarker_registry.CONVERSIONS), so a value converted to
mg/dL here and back by the importer is the number the lab printed (to the
rounding below).

Only the analytes in US_DISPLAY convert, and each was chosen for a reason:

  * Lp(a) and insulin are not here. Lp(a) is nmol/L or mg/dL with no factor
    between them; insulin's factor depends on the assay (ALWAYS_AMBIGUOUS).
  * Urea is not here: its canonical series is urea, and a US report prints
    BUN, a different quantity (x0.357 against x0.1665). Showing urea as
    "BUN mg/dL" would mislabel it.
  * Active B12 (holotranscobalamin) is not here: US labs print it in pmol/L,
    so pg/mL would be a unit no lab uses for that assay (longevity-physician).
    Bicarbonate and anion gap are not here: mmol/L is what labs print and the
    number would not change.
  * CRP and hs-CRP are mg/L in both systems. Cell counts are the same number
    in x10^9/L and K/uL. Ratios, enzymes and eGFR have no second unit.
  * A series stored as printed (`unresolved`) has no trusted unit and is
    never converted, nor is one whose canonical id is missing or unknown.

Reference ranges convert with the value, by the same factor, and are rounded
the same way. A comparator (< or >=) stays as the lab printed it.
"""

from __future__ import annotations

from typing import Optional

from . import biomarker_registry as breg
from .units import round_half_up

# canonical_id -> (the US unit's key in CONVERSIONS, the label shown, decimals)
US_DISPLAY: dict[str, tuple[str, str, int]] = {
    # Lipids: mg/dL, whole numbers (ApoA1 and ApoB too).
    "total_cholesterol": ("mg/dl", "mg/dL", 0),
    "hdl_cholesterol": ("mg/dl", "mg/dL", 0),
    "ldl_cholesterol": ("mg/dl", "mg/dL", 0),
    "non_hdl_cholesterol": ("mg/dl", "mg/dL", 0),
    "vldl_cholesterol": ("mg/dl", "mg/dL", 0),
    "triglycerides": ("mg/dl", "mg/dL", 0),
    "apolipoprotein_a1": ("mg/dl", "mg/dL", 0),
    "apolipoprotein_b": ("mg/dl", "mg/dL", 0),
    # Glycemia
    "glucose": ("mg/dl", "mg/dL", 0),
    "hba1c": ("%", "%", 1),
    # Kidney, urate, bilirubin
    "creatinine": ("mg/dl", "mg/dL", 2),
    "uric_acid": ("mg/dl", "mg/dL", 1),
    "bilirubin": ("mg/dl", "mg/dL", 1),
    # Proteins
    "albumin": ("g/dl", "g/dL", 1),
    "total_protein": ("g/dl", "g/dL", 1),
    "globulin": ("g/dl", "g/dL", 1),
    # Blood count
    "haemoglobin": ("g/dl", "g/dL", 1),
    "mchc": ("g/dl", "g/dL", 1),
    "haematocrit": ("%", "%", 1),
    # Minerals and electrolytes
    "calcium": ("mg/dl", "mg/dL", 1),
    "calcium_corrected": ("mg/dl", "mg/dL", 1),
    "phosphate": ("mg/dl", "mg/dL", 1),
    "magnesium": ("mg/dl", "mg/dL", 1),
    "sodium": ("meq/l", "mEq/L", 0),
    "potassium": ("meq/l", "mEq/L", 1),
    "chloride": ("meq/l", "mEq/L", 0),
    "iron": ("ug/dl", "µg/dL", 0),
    "tibc": ("ug/dl", "µg/dL", 0),
    "uibc": ("ug/dl", "µg/dL", 0),
    "zinc": ("ug/dl", "µg/dL", 0),
    "copper": ("ug/dl", "µg/dL", 0),
    "ferritin": ("ng/ml", "ng/mL", 1),
    "psa": ("ng/ml", "ng/mL", 2),
    # Vitamins
    "vitamin_d": ("ng/ml", "ng/mL", 0),
    "vitamin_b12": ("pg/ml", "pg/mL", 0),
    "folate_serum": ("ng/ml", "ng/mL", 1),
    "red_cell_folate": ("ng/ml", "ng/mL", 0),
    # Hormones
    "testosterone": ("ng/dl", "ng/dL", 0),
    "free_testosterone": ("pg/ml", "pg/mL", 1),
    "free_t4": ("ng/dl", "ng/dL", 2),
    "free_t3": ("pg/ml", "pg/mL", 1),
    "total_t4": ("ug/dl", "µg/dL", 1),
    "cortisol": ("ug/dl", "µg/dL", 1),
}


def _factor(cid: str) -> Optional[tuple[float, float, str, int]]:
    spec = US_DISPLAY.get(cid)
    if not spec:
        return None
    key, label, decimals = spec
    conv = breg.CONVERSIONS.get(cid, {}).get(key)
    if conv is None:      # a registry edit removed it: leave the analyte alone
        return None
    return conv[0], conv[1], label, decimals


def us_unit(cid) -> Optional[str]:
    """The US label for a canonical id, or None when it never converts."""
    f = _factor(cid) if cid else None
    return f[2] if f else None


def to_us(cid, value):
    """(value, label) in the US unit; the input and None when this analyte
    doesn't convert or the value is missing. Inverse of the importer's
    value * mult + add, rounded to the unit's decimals."""
    f = _factor(cid) if cid else None
    if f is None or value is None:
        return value, None
    mult, add, label, decimals = f
    return round_half_up((float(value) - add) / mult, decimals), label


def _in_canonical(cid, unit) -> bool:
    return breg.unit_key(unit) == breg.unit_key(breg.canonical_unit_of(cid))


def apply_to_trends(trends: list[dict], labs: str) -> list[dict]:
    """The series with each convertible one in US units; a copy, the input is
    untouched. `labs` other than 'us' returns the series as they are. A series
    converts only whole: if its unit, or any point's own unit (HUD-40: a
    reading that couldn't be converted keeps the unit it was printed in), is
    not the canonical one, it is left as it is rather than half-converted."""
    if labs != "us":
        return trends
    out = []
    for t in trends:
        cid = t.get("canonical_id")
        label = us_unit(cid)
        pts_in = t.get("data_points", [])
        if (t.get("unresolved") or label is None or not _in_canonical(cid, t.get("unit"))
                or any(p.get("unit") is not None and not _in_canonical(cid, p["unit"]) for p in pts_in)):
            out.append(t)
            continue
        pts = []
        for p in pts_in:
            q = dict(p)
            for k in ("value", "range_low", "range_high"):
                if q.get(k) is not None:
                    q[k] = to_us(cid, q[k])[0]
            if q.get("unit") is not None:
                q["unit"] = label
            pts.append(q)
        out.append({**t, "unit": label, "data_points": pts})
    return out


_ROW_VALUE_KEYS = ("value", "reference_low", "reference_high", "range_low", "range_high")


def apply_to_rows(rows: list[dict], labs: str) -> list[dict]:
    """Stored result rows (as /flagged serves them, in the unit each was
    printed in) in US units. A row converts when it has a canonical id that
    converts, a printed unit, and that unit goes into the canonical one; the
    value and its range follow, and the unit becomes the US label. Any other
    row, and every row when `labs` isn't 'us', is returned as it is."""
    if labs != "us":
        return rows
    out = []
    for r in rows:
        cid, unit = r.get("canonical_id"), r.get("unit")
        label = us_unit(cid)
        if label is None or r.get("unresolved") or not unit or r.get("value") is None:
            out.append(r)
            continue
        name, high = r.get("biomarker_name"), r.get("reference_high")
        canon = breg.canonical_unit_of(cid)
        moved = {}
        ok = True
        for k in _ROW_VALUE_KEYS:
            if r.get(k) is None:
                continue
            v, u = breg.to_canonical_units(cid, r[k], unit, name=name, range_high=high)
            if breg.unit_key(u) != breg.unit_key(canon):
                ok = False
                break
            moved[k] = to_us(cid, v)[0]
        out.append({**r, **moved, "unit": label} if ok else r)
    return out
