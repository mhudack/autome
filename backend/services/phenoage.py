"""Levine PhenoAge (2018) biological-age computation (#68).

Pure formula + marker resolution; no DB access here so it's unit-testable. The
router (backend/routers/phenoage.py) supplies markers from blood_test_results
and DOB from user_profile, persists results, and exposes the endpoints.

Reference: Levine et al. 2018, "An epigenetic biomarker of aging for lifespan
and healthspan," Aging. Inputs use the formula's expected units:
  albumin g/L · creatinine umol/L · glucose mmol/L · CRP mg/L (converted to
  mg/dL inside the formula) · lymphocyte % · MCV fL · RDW % · ALP U/L ·
  WBC x10^9/L (== 1000 cells/uL, no conversion) · age years.
"""

import math

try:
    from .biomarker_registry import sample_condition_of
except ImportError:  # imported as a top-level module by its test
    from biomarker_registry import sample_condition_of  # type: ignore

# DB biomarker_name -> formula input key. CRP prefers hs-CRP; the router passes
# whichever it resolved. Each input is required (completeness gate).
REQUIRED_MARKERS = ("albumin", "creatinine", "glucose", "crp",
                    "lymphocyte_pct", "mcv", "rdw", "alp", "wbc")

# Which blood_test_results biomarker_name(s) supply each "simple" input (one
# stored value, taken as-is). Matched case-insensitively. Lymphocyte % and WBC
# are handled specially below because lymphocyte_pct may need to be *derived*
# from an absolute count + a same-draw WBC (see resolve_markers).
MARKER_SOURCES = {
    "albumin": ["Albumin"],
    "creatinine": ["Creatinine"],
    "glucose": ["Glucose", "Glucose (Fasting)", "Fasting Glucose"],
    # Not taken by _latest: CRP is chosen by _pick_crp (hs-CRP first, a
    # censored standard CRP left out) and glucose by _pick_glucose (a random
    # draw left out). Listed for the names.
    "crp": ["hs-CRP", "CRP", "C-Reactive Protein"],
    # Since m139 rows carry the registry's display name, which for these two
    # is spelled out; the abbreviations are rows from before it.
    "mcv": ["MCV", "Mean corpuscular volume"],
    "rdw": ["RDW", "Red cell distribution width"],
    "alp": ["ALP", "Alkaline Phosphatase"],
}

# Glucose reported without a fasting state. Levine is calibrated on NHANES
# *fasting* glucose, so a random draw biases PhenoAge upward — exclude and flag.
# Since m139 "Glucose (Random)" is stored as "Glucose", with the lab's name in
# original_name and the state in sample_condition, so all three are read.
GLUCOSE_REJECT = {"glucose (random)", "random glucose", "glucose, random",
                  "glucose (non-fasting)", "non-fasting glucose", "glucose, non-fasting"}
# A post-load draw (an OGTT's 2-hour glucose, a postprandial one) is not
# fasting either: sample_condition 'post_load' (HUD-81).
NON_FASTING_CONDITIONS = {"random", "non_fasting", "non-fasting", "nonfasting", "fed", "postprandial",
                          "post_load"}

# CRP names: hs-CRP is preferred. Not because Levine used one: NHANES III
# measured CRP by latex-enhanced nephelometry, with a detection limit of
# about 2.1 mg/L, so many of the training values were censored. hs-CRP is
# preferred because it reads the low range where most results fall, where a
# standard assay prints only "<x".
HS_CRP_NAMES = {"hs-crp", "hscrp", "hs crp", "high-sensitivity crp", "high sensitivity crp",
                "c-reactive protein, cardiac"}
STANDARD_CRP_NAMES = {"crp", "c-reactive protein"}
# A standard CRP printed as "<x" with x at or above this (mg/L) says only that
# the CRP is below a limit high enough to matter: "<5" read as 5 adds about
# 0.2 to the formula's linear term over a typical 0.5. Left out, and flagged.
# Below it ("<0.3", the hs-CRP floor) the limit is used and the result flagged.
CRP_CENSORED_LIMIT = 1.0

# Lymphocyte differential (may be reported as a % directly, or as an absolute
# count that must be converted with a same-draw WBC).
LYMPHOCYTE_NAMES = {"lymphocyte %", "lymphocytes %", "lymphocyte percent",
                    "lymphocytes", "lymphocyte", "lymphocyte count",
                    "lymphocyte absolute", "absolute lymphocytes"}
WBC_NAMES = {"white cell count", "white blood cells", "white blood cell count",
             "white blood cell", "wbc", "leukocytes", "leucocytes"}

# Units that denote an absolute cell count (thousands/uL). Lymphocyte and WBC in
# any of these share a scale, so lymph%/wbc gives a unitless percentage
# regardless of which of these it is. Matched case-insensitively.
ABS_COUNT_UNITS = {"x10^9/l", "10^9/l", "x10e9/l", "k/ul", "x10^3/ul",
                   "10^3/ul", "x10*3/ul"}
PCT_UNITS = {"%", "percent"}

# Physiological plausibility gates applied before the model call. A value
# outside these is almost certainly a wrong-field/wrong-unit ingest (e.g. an
# absolute lymphocyte count landing in a percentage field) — exclude and flag
# rather than feed the model a nonsense input. Ranges from the ticket.
PLAUSIBILITY = {
    "lymphocyte_pct": (5.0, 60.0),
    "wbc": (2.0, 20.0),
    "albumin": (20.0, 60.0),
    "mcv": (60.0, 120.0),
    "rdw": (10.0, 25.0),
    "crp": (0.01, 100.0),
    # HUD-28: these three had no gate, and the formula exponentiates a sum
    # weighted by them — glucose above ~3,700 overflowed math.exp and broke
    # the endpoint on every view. Units as stored: mmol/L, umol/L, U/L. A
    # glucose in mg/dL (~90) lands outside too, which is the point.
    "glucose": (1.5, 40.0),
    "creatinine": (15.0, 2000.0),
    "alp": (5.0, 3000.0),
}

# Any input older than this (relative to the panel's as-of date) downgrades the
# confidence flag on the result.
STALE_MARKER_DAYS = 180

# What test supplies a missing marker, for the "needs data" message.
MARKER_HELP = {
    "lymphocyte_pct": "lymphocyte % — order a CBC with differential",
    "crp": "hs-CRP or CRP — order an inflammation marker",
    "glucose": "fasting glucose — a random draw isn't valid for PhenoAge",
}


def _norm(s):
    return (s or "").strip().lower()


def _latest(rows, names):
    """Most recent row (by date) whose name is in `names` (case-insensitive).
    Returns the row dict or None. `rows` are already date-filtered/sorted-safe;
    we max() explicitly so callers don't have to pre-sort."""
    names = {n.lower() for n in names}
    cand = [r for r in rows if _norm(r["name"]) in names and r["value"] is not None]
    return max(cand, key=lambda r: r["date"]) if cand else None


def _derive_lymphocyte_pct(rows):
    """Resolve lymphocyte % as a (value, date, flag) tuple.

    Priority:
      1. A direct percentage (unit '%', or a "... %" name).
      2. An absolute count converted with a WBC from the SAME draw (report_id):
         100 * lymph_count / wbc_count. Never cross draws — a lymph count from
         one panel over a WBC from another is not a valid percentage.
    Returns (value|None, date|None, flag|None). flag is set to explain an
    exclusion (e.g. an absolute count with no same-draw WBC)."""
    lymph = [r for r in rows if _norm(r["name"]) in LYMPHOCYTE_NAMES
             and r["value"] is not None]
    if not lymph:
        return None, None, None

    # 1. Direct percentage.
    pct = [r for r in lymph if _norm(r["unit"]) in PCT_UNITS
           or "%" in _norm(r["name"])]
    if pct:
        r = max(pct, key=lambda r: r["date"])
        return r["value"], r["date"], None

    # 2. Absolute count -> convert with same-draw WBC.
    counts = [r for r in lymph if _norm(r["unit"]) in ABS_COUNT_UNITS]
    # Newest count first, so we prefer the most recent convertible draw.
    for lr in sorted(counts, key=lambda r: r["date"], reverse=True):
        wbc = next((w for w in rows
                    if w.get("report_id") == lr.get("report_id")
                    and _norm(w["name"]) in WBC_NAMES
                    and _norm(w["unit"]) in ABS_COUNT_UNITS
                    and w["value"]), None)
        if wbc:
            return 100.0 * lr["value"] / wbc["value"], lr["date"], None

    # A count exists but couldn't be converted (no same-draw WBC): flag, exclude.
    return None, None, "lymphocyte_absolute_no_same_draw_wbc"


def _is_non_fasting_glucose(r) -> bool:
    """A random or non-fasting draw: by the stored sample_condition, or by
    the printed name read the way storage reads it (any case, punctuation or
    word order: "Glucose Non-Fasting", "Random Glucose"), for rows stored
    before that reading."""
    return (_norm(r.get("sample_condition")) in NON_FASTING_CONDITIONS
            or _norm(r.get("original_name")) in GLUCOSE_REJECT
            or _norm(r["name"]) in GLUCOSE_REJECT
            or any(sample_condition_of(n) in NON_FASTING_CONDITIONS
                   for n in (r.get("original_name"), r.get("name")) if n))


def _pick_glucose(rows):
    """(row|None, flag|None): the newest glucose not drawn random or
    non-fasting. Levine is calibrated on NHANES fasting glucose; a random
    draw biases PhenoAge upward. A glucose with no recorded state is used
    (most panels don't print one)."""
    names = {n.lower() for n in MARKER_SOURCES["glucose"]} | GLUCOSE_REJECT
    cand = [r for r in rows if _norm(r["name"]) in names]
    usable = [r for r in cand if not _is_non_fasting_glucose(r)]
    if usable:
        return max(usable, key=lambda r: r["date"]), None
    return None, ("glucose_random_excluded" if cand else None)


def _pick_crp(rows):
    """(row|None, flags): the CRP input.

    hs-CRP is preferred: the newest hs-CRP is used unless a standard CRP is
    from a later draw. A standard CRP printed as "<x" with x >= 1 mg/L is
    left out (it only says the CRP is under a limit, and reading it as x
    inflates PhenoAge); a smaller limit is used as the value and flagged."""
    flags = []
    hs = [r for r in rows if _norm(r["name"]) in HS_CRP_NAMES]
    std = [r for r in rows if _norm(r["name"]) in STANDARD_CRP_NAMES]
    usable_std = []
    for r in std:
        if (r.get("value_comparator") or "").startswith("<") and r["value"] >= CRP_CENSORED_LIMIT:
            continue
        usable_std.append(r)
    best_hs = max(hs, key=lambda r: r["date"]) if hs else None
    best_std = max(usable_std, key=lambda r: r["date"]) if usable_std else None
    pick = best_hs
    if best_std is not None and (best_hs is None or best_std["date"] > best_hs["date"]):
        pick = best_std
    # Said only when a censored CRP is what would otherwise have been used.
    newest_std = max(std, key=lambda r: r["date"]) if std else None
    if newest_std is not None and newest_std is not best_std and (
            pick is None or newest_std["date"] > pick["date"]):
        flags.append(f"crp_censored_excluded({newest_std['value_comparator']}{newest_std['value']:g})")
    if pick is not None and pick.get("value_comparator"):
        flags.append(f"crp_censored_at_limit({pick['value_comparator']}{pick['value']:g})")
    return pick, flags


def resolve_markers(rows, as_of):
    """Select the PhenoAge inputs from raw blood_test_results rows.

    `rows`: list of dicts with keys name, value, unit, report_id, date (a
    date object), and optionally sample_condition, original_name and
    value_comparator (m162), which decide glucose and CRP. `as_of`: only rows on/before this date are considered, so the
    same function serves both the current computation and per-panel backfill.

    Returns (markers, dates, flags, missing):
      markers  {key: value}   resolved formula inputs (may be incomplete)
      dates    {key: date}    the source date for each resolved input
      flags    [str]          review/quality notes (rejected/derived/gated)
      missing  [str]          required inputs that couldn't be resolved
    """
    rows = [r for r in rows if r.get("date") and r["date"] <= as_of
            and r["value"] is not None]
    markers, dates, flags = {}, {}, []

    # Simple inputs: most recent value for the source name.
    for key, names in MARKER_SOURCES.items():
        if key in ("glucose", "crp"):
            continue
        r = _latest(rows, names)
        if r is not None:
            markers[key], dates[key] = r["value"], r["date"]

    # Glucose: fasting (or unstated) only. A random draw is the only glucose
    # available -> not valid, and said so.
    gluc, gluc_flag = _pick_glucose(rows)
    if gluc is not None:
        markers["glucose"], dates["glucose"] = gluc["value"], gluc["date"]
    if gluc_flag:
        flags.append(gluc_flag)

    # CRP: hs-CRP first; a standard CRP censored at a high limit left out.
    crp, crp_flags = _pick_crp(rows)
    if crp is not None:
        markers["crp"], dates["crp"] = crp["value"], crp["date"]
    flags.extend(crp_flags)

    # WBC: most recent absolute count.
    wbc = _latest(rows, WBC_NAMES)
    if wbc is not None:
        markers["wbc"], dates["wbc"] = wbc["value"], wbc["date"]

    # Lymphocyte %: direct or same-draw-derived.
    lymph_val, lymph_date, lymph_flag = _derive_lymphocyte_pct(rows)
    if lymph_val is not None:
        markers["lymphocyte_pct"], dates["lymphocyte_pct"] = lymph_val, lymph_date
    if lymph_flag:
        flags.append(lymph_flag)

    # Plausibility gates: an out-of-range value is a bad ingest, not biology.
    for key, (lo, hi) in PLAUSIBILITY.items():
        if key in markers and not (lo <= markers[key] <= hi):
            flags.append(f"{key}_out_of_range({markers[key]:g})")
            markers.pop(key)
            dates.pop(key, None)

    missing = [k for k in REQUIRED_MARKERS if k not in markers]
    return markers, dates, flags, missing


def compute_phenoage(markers: dict, age_years: float) -> dict:
    """markers: {key: value} in the units above. age_years at the test date.

    Returns {phenoage, delta, mortality_risk, xb} or raises ValueError if an
    input is non-finite. Caller enforces the completeness gate before calling."""
    alb = markers["albumin"]
    creat = markers["creatinine"]
    gluc = markers["glucose"]
    crp = markers["crp"]                 # mg/L
    lymph = markers["lymphocyte_pct"]
    mcv = markers["mcv"]
    rdw = markers["rdw"]
    alp = markers["alp"]
    wbc = markers["wbc"]

    xb = (
        -19.9067
        - 0.0336 * alb
        + 0.0095 * creat
        + 0.1953 * gluc
        + 0.0954 * math.log(crp / 10.0)   # mg/L -> mg/dL inside ln
        - 0.0120 * lymph
        + 0.0268 * mcv
        + 0.3306 * rdw
        + 0.0019 * alp
        + 0.0554 * wbc
        + 0.0804 * age_years
    )
    g = 0.0076927
    m = 1 - math.exp(-math.exp(xb) * (math.exp(120 * g) - 1) / g)
    phenoage = 141.50225 + math.log(-0.00553 * math.log(1 - m)) / 0.090165
    return {
        "phenoage": round(phenoage, 1),
        "delta": round(phenoage - age_years, 1),
        "mortality_risk_10yr": round(m, 4),
        "xb": round(xb, 4),
    }


def years_between(dob, on_date) -> float:
    """Age in years (with fraction) from dob to on_date (both date objects)."""
    return (on_date - dob).days / 365.2425
