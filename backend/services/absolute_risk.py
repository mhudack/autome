"""Absolute risk: clinical calculators, a PRS overlay, a family-history
multiplier — as a stored stage, with every input named.

Percentiles do not answer "what is my 10-year risk". This stage does,
where it honestly can:

  * Clinical calculators (PREVENT 2023, QRISK3) run only when their
    coefficient files are vendored under backend/data/risk_models/ — a
    model with no file is stored with status `coefficients_not_vendored`
    and no number. Nothing is estimated from remembered coefficients.
  * Inputs come from the person's latest observed values (labs, BP, body
    composition, profile, questionnaire). A missing required input is
    stored as `missing_input` with the gap named, never defaulted.
  * The PRS overlay multiplies the baseline hazard by HR^z (Elliott 2020,
    Riveros-Mckay 2021): needs the score's hazard ratio per SD from its
    publication (panel.json `hr_per_sd`); until filled, the with-PRS
    estimate is `not_available` and says why. Stored beside the
    without-PRS estimate.
  * Family history applies a published multiplier from
    family_history_multipliers.json, stored with its source; when it
    exceeds what the PRS implies, `family_leads` is set so the insight
    leads with it.
  * Referral criteria (Lynch-style, NICE FH-style, premature CAD) are
    evaluated from the structured history and flagged as T1 actions.
  * Population baselines by age and sex come from vendored incidence
    tables; a missing table leaves the baseline `not_available`.

Every row records model, version, inputs used and inputs missing. The
range is the point estimate ± the model's stated uncertainty where the
model gives one, else ±20% of the estimate labelled as such.
"""

from __future__ import annotations

import json
import logging
import math
import os
import uuid
from datetime import date
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)
Log = Callable[[str], None]

MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "risk_models")

CONDITIONS = {
    # condition: (prs pgs_id, calculators, incidence key)
    "cardiovascular disease": {"pgs_id": "PGS000019", "calculators": ["PREVENT-2023", "QRISK3-2017"], "incidence": "cvd"},
    "coronary artery disease": {"pgs_id": "PGS000019", "calculators": [], "incidence": "cad"},
    "type 2 diabetes": {"pgs_id": "PGS000125", "calculators": [], "incidence": "t2d"},
    "atrial fibrillation": {"pgs_id": "PGS000035", "calculators": [], "incidence": "af"},
    "colorectal cancer": {"pgs_id": "PGS000055", "calculators": [], "incidence": "crc"},
    "prostate cancer": {"pgs_id": "PGS000714", "calculators": [], "incidence": "prostate"},
    "breast cancer": {"pgs_id": "PGS000050", "calculators": [], "incidence": "breast"},
    "alzheimer's disease": {"pgs_id": "PGS000334", "calculators": [], "incidence": "ad"},
}


# --------------------------------------------------------------- config --

def _load(name: str) -> Optional[dict]:
    path = os.path.join(MODELS_DIR, name)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def family_rules() -> dict:
    return _load("family_history_multipliers.json") or {"rules": [], "referral_criteria": []}


def incidence_table(region: str) -> Optional[dict]:
    return _load(f"incidence_{region.lower()}.json")


def calculator(model: str) -> Optional[dict]:
    return _load({"PREVENT-2023": "prevent_2023.json", "QRISK3-2017": "qrisk3_2017.json"}.get(model, ""))


# --------------------------------------------------------------- inputs --

def gather_inputs(conn, user_id) -> dict[str, Any]:
    """The person's latest values for every input a calculator may need,
    each with its date; None where nothing is on record."""
    from .biomarker_registry import canonical_of
    inputs: dict[str, Any] = {}

    def put(key, value, source, when=None, unit=None):
        inputs[key] = {"value": value, "source": source, "date": str(when) if when else None, "unit": unit}

    # Profile: birth date, sex, height.
    try:
        r = conn.execute("SELECT date_of_birth, height_cm FROM user_profile WHERE user_id = ?", [user_id]).fetchone()
        if r and r["date_of_birth"]:
            dob = r["date_of_birth"] if isinstance(r["date_of_birth"], date) else date.fromisoformat(str(r["date_of_birth"]))
            age = (date.today() - dob).days / 365.25
            put("age", round(age, 1), "user_profile.date_of_birth", dob, "years")
        if r and r["height_cm"]:
            put("height_cm", float(r["height_cm"]), "user_profile.height_cm", None, "cm")
    except Exception:
        conn.rollback()
    sex = None
    try:
        q = conn.execute("SELECT status FROM genome_qc_reports WHERE user_id = ? ORDER BY created_at DESC LIMIT 1", [user_id]).fetchone()
        qs = conn.execute("SELECT sex_profile, sex_inferred FROM genome_qc_reports WHERE user_id = ? ORDER BY created_at DESC LIMIT 1", [user_id]).fetchone()
        if qs:
            sex = qs["sex_profile"] or qs["sex_inferred"]
            if sex:
                put("sex", sex, "profile" if qs["sex_profile"] else "genome QC sex inference", None, None)
    except Exception:
        conn.rollback()
    # Questionnaire: smoking status.
    try:
        r = conn.execute("SELECT answer FROM health_questionnaire WHERE user_id = ? AND question_key = 'smoking_status' "
                         "ORDER BY updated_at DESC LIMIT 1", [user_id]).fetchone()
        if r and r["answer"]:
            put("smoking", str(r["answer"]).lower(), "questionnaire.smoking_status")
    except Exception:
        conn.rollback()
    # Diagnosed diabetes.
    try:
        r = conn.execute("SELECT condition FROM personal_medical_history WHERE user_id = ? AND lower(condition) LIKE '%diabet%' LIMIT 1", [user_id]).fetchone()
        put("diabetes", bool(r), "personal_medical_history")
    except Exception:
        conn.rollback()
    # Labs.
    lab_keys = {"total_cholesterol": "total_cholesterol", "hdl_cholesterol": "hdl", "ldl_cholesterol": "ldl",
                "non_hdl_cholesterol": "non_hdl", "egfr": "egfr", "hba1c": "hba1c", "creatinine": "creatinine"}
    lab_skipped: dict[str, list[str]] = {}
    stale_noted: set[str] = set()
    try:
        rows = conn.execute("""
            SELECT b.biomarker_name, b.value, b.unit, r.test_date, b.canonical_id
            FROM blood_test_results b JOIN blood_test_reports r ON r.id = b.report_id
            WHERE r.user_id = ? AND b.value IS NOT NULL AND b.unresolved IS NULL
            ORDER BY r.test_date DESC
        """, [user_id]).fetchall()
        for row in rows:
            # Rows stored as printed (unresolved) are excluded above: never
            # re-resolved by name or converted.
            cid = row["canonical_id"] or canonical_of(row["biomarker_name"], row["unit"])
            key = lab_keys.get(cid)
            if key and key not in inputs:
                converted = _lab_in_canonical_units(cid, row["value"], row["unit"])
                if converted is None:
                    # HUD-129: a value that can't be put in the canonical
                    # unit is skipped, never used raw — a raw 130 mg/dL LDL
                    # read as mmol/L clears the FH threshold. The skip is
                    # named; an older row that converts may stand in, with
                    # its own date, if it is recent enough.
                    unit = (row["unit"] or "").strip()
                    lab_skipped.setdefault(key, []).append(
                        f"{LAB_LABELS[key]} of {row['test_date']} has no usable unit"
                        + (f" ({unit})" if unit else " (none recorded)"))
                    continue
                if key in lab_skipped and _years_before_today(row["test_date"]) > STAND_IN_MAX_AGE_YEARS:
                    if key not in stale_noted:
                        stale_noted.add(key)
                        lab_skipped[key].append(f"{LAB_LABELS[key]} of {row['test_date']} is more than "
                                                f"{STAND_IN_MAX_AGE_YEARS} years old; not used in its place")
                    continue
                put(key, converted[0], f"blood_test_results.{cid}", row["test_date"], converted[1])
    except Exception:
        conn.rollback()
    for key, notes in lab_skipped.items():
        if key in inputs:
            inputs[key]["skipped"] = notes
        else:
            inputs[key] = {"value": None, "source": "blood_test_results", "date": None, "unit": None, "skipped": notes}
    # Blood pressure: median of the last 14 readings.
    try:
        rows = conn.execute("SELECT systolic, diastolic, date FROM withings_blood_pressure WHERE user_id = ? "
                            "AND systolic IS NOT NULL ORDER BY timestamp DESC LIMIT 14", [user_id]).fetchall()
        if rows:
            sbp = sorted(r["systolic"] for r in rows)[len(rows) // 2]
            put("sbp", float(sbp), f"withings_blood_pressure (median of last {len(rows)})", rows[0]["date"], "mmHg")
    except Exception:
        conn.rollback()
    # Weight → BMI.
    try:
        r = conn.execute("SELECT weight, date FROM withings_measurements WHERE user_id = ? AND weight IS NOT NULL "
                         "AND COALESCE(is_outlier, FALSE) = FALSE "
                         "ORDER BY timestamp DESC LIMIT 1", [user_id]).fetchone()
        if r and inputs.get("height_cm"):
            h = inputs["height_cm"]["value"] / 100
            put("bmi", round(float(r["weight"]) / (h * h), 1), "withings_measurements.weight / profile height", r["date"], "kg/m2")
    except Exception:
        conn.rollback()
    return inputs


# How old a lab value may be and still stand in for a newer one that was
# skipped for its unit (HUD-129, physician review).
STAND_IN_MAX_AGE_YEARS = 5

LAB_LABELS = {"total_cholesterol": "Total cholesterol", "hdl": "HDL", "ldl": "LDL", "non_hdl": "Non-HDL cholesterol",
              "egfr": "eGFR", "hba1c": "HbA1c", "creatinine": "Creatinine"}


def _years_before_today(when) -> float:
    """Years between a test date and today; infinite when unreadable."""
    try:
        d = when if isinstance(when, date) else date.fromisoformat(str(when)[:10])
    except Exception:
        return math.inf
    return (date.today() - d).days / 365.25


def lab_notes(inputs: dict) -> list[str]:
    """The lab values skipped for their unit, and stand-ins refused for age."""
    return [n for v in inputs.values() if isinstance(v, dict) for n in (v.get("skipped") or [])]


def _lab_in_canonical_units(cid: str, value, unit) -> Optional[tuple[float, str]]:
    """(value, unit) in the analyte's canonical unit, or None when it can't
    be: a missing unit, a unit with no written-down conversion (which
    to_canonical_units passes through unchanged) or a conversion error.
    Pure. HUD-129."""
    from .biomarker_registry import canonical_unit_of, to_canonical_units, unit_key
    target = canonical_unit_of(cid)
    if not target or not (unit or "").strip():
        return None
    try:
        v, u = to_canonical_units(cid, value, unit)
        v = float(v)
    except Exception:
        return None
    if unit_key(u) != unit_key(target) or not math.isfinite(v):
        return None
    return v, target


# ------------------------------------------------------- family history --

def structured_family_history(conn, user_id) -> list[dict]:
    try:
        rows = conn.execute("""
            SELECT relation, condition, age_of_onset, degree, condition_code, confirmed, notes
            FROM family_medical_history WHERE user_id = ?
        """, [user_id]).fetchall()
    except Exception:
        conn.rollback()
        return []
    out = []
    for r in rows:
        rel = (r["relation"] or "").lower()
        degree = r["degree"] or (1 if rel in ("mother", "father", "sibling", "brother", "sister", "son", "daughter", "child") else 2)
        sex = "female" if rel in ("mother", "sister", "daughter", "maternal_grandmother", "paternal_grandmother", "aunt") else \
              "male" if rel in ("father", "brother", "son", "maternal_grandfather", "paternal_grandfather", "uncle") else None
        out.append({"relation": rel, "condition": (r["condition"] or "").lower(), "onset": r["age_of_onset"],
                    "degree": degree, "sex": sex, "confirmed": r["confirmed"], "code": r["condition_code"]})
    return out


def _matches(entry: dict, rule: dict, sex_specific: bool = True) -> bool:
    if not any(m.strip() in entry["condition"] for m in rule.get("match", [])):
        return False
    if entry["degree"] > rule.get("degree", 1):
        return False
    onset = entry.get("onset")
    if rule.get("max_onset") is not None and (onset is None or onset > rule["max_onset"]):
        return False
    if sex_specific and (rule.get("max_onset_male") is not None or rule.get("max_onset_female") is not None):
        limit = rule.get("max_onset_male") if entry.get("sex") == "male" else rule.get("max_onset_female") if entry.get("sex") == "female" else None
        if limit is None:
            limit = max(x for x in (rule.get("max_onset_male"), rule.get("max_onset_female")) if x is not None)
        if onset is None or onset > limit:
            return False
    return True


def family_multiplier(condition: str, history: list[dict], rules: Optional[dict] = None) -> tuple[Optional[float], Optional[str]]:
    """The largest applicable published multiplier for a condition and
    its source, or (None, None) when no rule matches."""
    rules = rules or family_rules()
    best: tuple[Optional[float], Optional[str]] = (None, None)
    for rule in rules.get("rules", []):
        if rule["condition"] != condition:
            continue
        n = sum(1 for e in history if _matches(e, rule))
        if n >= rule.get("min_relatives", 1) and (best[0] is None or rule["multiplier"] > best[0]):
            best = (rule["multiplier"], rule["source"])
    return best


def referral_flags(history: list[dict], inputs: dict, rules: Optional[dict] = None) -> list[dict]:
    """Patterns meeting a referral threshold, as T1 actions."""
    rules = rules or family_rules()
    out = []
    for crit in rules.get("referral_criteria", []):
        matched = [e for e in history if any(m.strip() in e["condition"] for m in crit.get("match", crit.get("family_match", [])))]
        ok = False
        if crit["key"] == "amsterdam_ii_like":
            first = [e for e in matched if e["degree"] == 1]
            ok = len(matched) >= crit.get("min_relatives", 3) and bool(first) and \
                any((e.get("onset") or 999) < crit.get("max_onset_any", 50) for e in matched)
        elif crit["key"] == "nice_fh_like":
            ldl = (inputs.get("ldl") or {}).get("value")
            premature = [e for e in matched if e["degree"] == 1 and _matches(e, {"match": crit["family_match"], "degree": 1,
                                                                              "max_onset_male": crit["max_onset_male"],
                                                                              "max_onset_female": crit["max_onset_female"]})]
            ok = ldl is not None and ldl >= crit["ldl_min_mmol"] and bool(premature)
        elif crit["key"] == "early_onset_cad":
            ok = any(e["degree"] == 1 and _matches(e, {"match": crit["match"], "degree": 1,
                                                       "max_onset_male": crit["max_onset_male"],
                                                       "max_onset_female": crit["max_onset_female"]}) for e in matched)
        if ok:
            out.append({"key": crit["key"], "condition": crit.get("condition"), "label": crit["label"], "rule": crit["rule"], "action": crit["action"],
                        "source": crit["source"], "evidence_tier": "T1",
                        "relatives": [f"{e['relation']} ({e['condition']}{', ' + str(e['onset']) if e.get('onset') else ''})" for e in matched]})
    return out


# The rows a criterion's flag goes on, where that is not just its own
# condition. FH has no CONDITIONS entry; it bears on both. Premature
# family CHD is a QRISK3 input, so its action sits beside the calculator
# number on the CVD row as well as on CAD.
REFERRAL_ROWS_BY_KEY = {
    "nice_fh_like": ("cardiovascular disease", "coronary artery disease"),
    "early_onset_cad": ("cardiovascular disease", "coronary artery disease"),
}


def flags_for_condition(condition: str, flags: list[dict], rules: Optional[dict] = None) -> list[dict]:
    """The referral flags that belong on one condition's rows (HUD-129):
    a Lynch flag is not a CVD action. A flag stored before it carried its
    condition is matched through its criterion key. A flag whose rows
    can't be resolved stays on every row, with a warning: losing a
    referral is worse than misplacing one."""
    by_key = {c["key"]: c.get("condition") for c in (rules or family_rules()).get("referral_criteria", [])}
    out = []
    for f in flags or []:
        crit_condition = f.get("condition") or by_key.get(f.get("key"))
        rows = REFERRAL_ROWS_BY_KEY.get(f.get("key")) or ((crit_condition,) if crit_condition else ())
        if not any(r in CONDITIONS for r in rows):
            logger.warning("referral flag %r has no resolvable condition (%r); kept on every row",
                           f.get("key"), crit_condition)
            out.append(f)
        elif condition in rows:
            out.append(f)
    return out


# ------------------------------------------------------------- overlay --

def prs_overlay(baseline_risk: float, z: Optional[float], hr_per_sd: Optional[float]) -> Optional[float]:
    """Baseline hazard scaled by HR^z (Elliott 2020 / Riveros-Mckay 2021):
    risk_with = 1 - (1 - baseline)^(HR^z). None without a hazard ratio."""
    if z is None or hr_per_sd is None or hr_per_sd <= 0:
        return None
    return 1 - (1 - baseline_risk) ** (hr_per_sd ** z)


def z_from_percentile(pct: Optional[float]) -> Optional[float]:
    """Inverse normal of a percentile (Acklam's approximation)."""
    if pct is None:
        return None
    p = min(max(pct / 100.0, 1e-6), 1 - 1e-6)
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    plow = 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > 1 - plow:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


# The ages each calculator was derived and validated on, inclusive, in
# whole years (HUD-129). Outside them the model gives no number.
VALIDATED_AGE_RANGES = {"PREVENT-2023": (30, 79), "QRISK3-2017": (25, 84)}


def age_outside_validated_range(model_name: Optional[str], age: Optional[float]) -> Optional[str]:
    """Why the calculator doesn't apply at this age, or None when it does
    (or the model has no stated range, or the age is unknown)."""
    rng = VALIDATED_AGE_RANGES.get(model_name or "")
    if not rng or age is None:
        return None
    lo, hi = rng
    if age < lo or age >= hi + 1:
        return f"age {age:g} outside the {model_name} validated range {lo}-{hi}"
    return None


def cox_risk(model: dict, sex: str, inputs: dict, model_name: Optional[str] = None) -> tuple[Optional[float], list[str]]:
    """A vendored Cox-type model: 1 - S0^exp(sum β(x - mean)). Returns
    (risk, missing_inputs). Coefficient files follow README.md. With a
    `model_name` that has a validated age range, an age outside it (or no
    age) gives no number; run_stage stores that as `out_of_range`."""
    if model_name in VALIDATED_AGE_RANGES:
        age = (inputs.get("age") or {}).get("value")
        if age is None:
            return None, ["age"]
        reason = age_outside_validated_range(model_name, age)
        if reason:
            return None, [reason]
    spec = (model.get("sex") or {}).get(sex)
    if not spec:
        return None, [f"model has no {sex} coefficients"]
    missing = [k for k in model.get("inputs", []) if k not in inputs or inputs[k].get("value") is None]
    if missing:
        return None, missing
    lp = 0.0
    for term, beta in (spec.get("terms") or {}).items():
        x = _term_value(term, inputs)
        if x is None:
            return None, [term]
        lp += beta * (x - (spec.get("means") or {}).get(term, 0.0))
    s0 = spec.get("baseline_survival")
    if s0 is None:
        return None, ["baseline_survival"]
    return 1 - s0 ** math.exp(lp), []


def _term_value(term: str, inputs: dict) -> Optional[float]:
    v = lambda k: (inputs.get(k) or {}).get("value")  # noqa: E731
    if term == "log_age":
        return math.log(v("age")) if v("age") else None
    if term == "age":
        return v("age")
    if term in ("sbp", "bmi", "egfr", "hdl", "total_cholesterol", "non_hdl", "ldl"):
        return v(term)
    if term == "smoking":
        s = v("smoking")
        return None if s is None else (1.0 if str(s).startswith("current") or s in ("yes", "smoker") else 0.0)
    if term == "diabetes":
        return None if v("diabetes") is None else (1.0 if v("diabetes") else 0.0)
    return v(term)


def scaled_hr(hr: float, region_share: float) -> float:
    """The published HR per SD describes the full score; its APOE-excluded
    version keeps sqrt(1 - region share) of the SD in trait terms, so its
    HR per SD is exp(ln HR x sqrt(1 - share)) (spec §1.5). An
    approximation, recorded as one on every row it feeds."""
    return math.exp(math.log(hr) * math.sqrt(1 - region_share))


# ---------------------------------------------------------------- stage --

def run_stage(conn, user_id, *, region: str = "UK", log: Optional[Log] = None) -> dict[str, Any]:
    log = log or (lambda _m: None)
    run_id = f"risk-{uuid.uuid4().hex[:10]}"
    inputs = gather_inputs(conn, user_id)
    history = structured_family_history(conn, user_id)
    rules = family_rules()
    flags = referral_flags(history, inputs, rules)
    sex = (inputs.get("sex") or {}).get("value")
    age = (inputs.get("age") or {}).get("value")
    rows = [dict(r) for r in conn.execute(
        "SELECT pgs_id, percentile, z, calibrated, evidence_tier, apoe_excluded FROM prs_scores WHERE user_id = ?",
        [user_id]).fetchall()]
    by_version = {False: {r["pgs_id"]: r for r in rows if not r.get("apoe_excluded")},
                  True: {r["pgs_id"]: r for r in rows if r.get("apoe_excluded")}}
    from .prs_scoring import panel_entry
    summary: dict[str, int] = {}
    written = 0

    def store(condition, model, version, horizon, status, **f):
        nonlocal written
        conn.execute("""
            INSERT INTO absolute_risk
                (user_id, condition, model, model_version, horizon_years, region, status,
                 risk_low, risk_mid, risk_high, baseline_low, baseline_mid, baseline_high,
                 risk_without_prs, risk_with_prs, prs_pgs_id, prs_percentile, prs_hr_per_sd, prs_source,
                 family_multiplier, family_source, family_leads, inputs, missing_inputs, referral_flags, run_id,
                 apoe_excluded, computed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (user_id, condition, model, horizon_years, apoe_excluded) DO UPDATE SET
                model_version = EXCLUDED.model_version, region = EXCLUDED.region, status = EXCLUDED.status,
                risk_low = EXCLUDED.risk_low, risk_mid = EXCLUDED.risk_mid, risk_high = EXCLUDED.risk_high,
                baseline_low = EXCLUDED.baseline_low, baseline_mid = EXCLUDED.baseline_mid, baseline_high = EXCLUDED.baseline_high,
                risk_without_prs = EXCLUDED.risk_without_prs, risk_with_prs = EXCLUDED.risk_with_prs,
                prs_pgs_id = EXCLUDED.prs_pgs_id, prs_percentile = EXCLUDED.prs_percentile,
                prs_hr_per_sd = EXCLUDED.prs_hr_per_sd, prs_source = EXCLUDED.prs_source,
                family_multiplier = EXCLUDED.family_multiplier, family_source = EXCLUDED.family_source,
                family_leads = EXCLUDED.family_leads, inputs = EXCLUDED.inputs, missing_inputs = EXCLUDED.missing_inputs,
                referral_flags = EXCLUDED.referral_flags, run_id = EXCLUDED.run_id, computed_at = now()
        """, [user_id, condition, model, version, horizon, region, status,
              f.get("risk_low"), f.get("risk_mid"), f.get("risk_high"),
              f.get("baseline_low"), f.get("baseline_mid"), f.get("baseline_high"),
              f.get("risk_without_prs"), f.get("risk_with_prs"), f.get("prs_pgs_id"), f.get("prs_percentile"),
              f.get("prs_hr_per_sd"), f.get("prs_source"), f.get("family_multiplier"), f.get("family_source"),
              f.get("family_leads"), json.dumps(f.get("inputs") or {}),
              json.dumps((f.get("missing_inputs") or []) + lab_notes(inputs)),
              json.dumps(flags_for_condition(condition, flags, rules)), run_id, bool(f.get("apoe_excluded"))])
        summary[status] = summary.get(status, 0) + 1
        written += 1

    incidence = incidence_table(region)
    from .disclosure import XAPOE_PGS_IDS, region_share_max
    # Both versions for everyone (HUD-109): the full scores, and for a
    # condition whose score has an APOE-excluded version, the same models
    # computed from that version — served to a person who hides APOE.
    for excluded_version in (False, True):
        prs = by_version[excluded_version]
        for condition, spec in CONDITIONS.items():
            pgs_id = spec["pgs_id"]
            if excluded_version and pgs_id not in XAPOE_PGS_IDS:
                continue
            score = prs.get(pgs_id) or {}
            entry = panel_entry(pgs_id)
            hr = entry.get("hr_per_sd")
            share = region_share_max(pgs_id) if excluded_version else None
            if excluded_version and hr and share is not None:
                hr = scaled_hr(hr, share)
            fam_mult, fam_src = family_multiplier(condition, history, rules)
            z = score.get("z") if score.get("calibrated") else None
            prs_rr = (hr ** z) if (hr and z is not None) else None
            family_leads = bool(fam_mult and (prs_rr is None or fam_mult > prs_rr))
            source = (f"HR per SD from {entry.get('publication', {}).get('first_author')} "
                      f"{entry.get('publication', {}).get('year')}" if hr else
                      "hazard ratio per SD not filled in panel.json; PRS overlay not available")
            if excluded_version:
                source += (f"; {pgs_id}_xAPOE (APOE region excluded); HR per SD scaled by sqrt(1 - region share "
                           f"{share}) — an approximation" if hr and share is not None
                           else f"; {pgs_id}_xAPOE (APOE region excluded)")
            common = {"prs_pgs_id": pgs_id, "prs_percentile": score.get("percentile"), "prs_hr_per_sd": hr,
                      "apoe_excluded": excluded_version,
                      "prs_source": source,
                      "family_multiplier": fam_mult, "family_source": fam_src, "family_leads": family_leads,
                      "inputs": {k: v for k, v in inputs.items()}}
            # Clinical calculators.
            for model in spec["calculators"]:
                coef = calculator(model)
                if coef is None:
                    store(condition, model, None, 10, "coefficients_not_vendored",
                          missing_inputs=[f"backend/data/risk_models/{model}: coefficients not vendored (see README.md)"], **common)
                    continue
                out_of_range = age_outside_validated_range(model, age)
                if out_of_range:
                    store(condition, model, coef.get("version"), coef.get("horizon_years", 10), "out_of_range",
                          missing_inputs=[out_of_range], **common)
                    continue
                if not sex:
                    store(condition, model, coef.get("version"), coef.get("horizon_years", 10), "missing_input",
                          missing_inputs=["sex"], **common)
                    continue
                risk, missing = cox_risk(coef, sex, inputs, model)
                if risk is None:
                    store(condition, model, coef.get("version"), coef.get("horizon_years", 10), "missing_input",
                          missing_inputs=missing, **common)
                    continue
                unc = coef.get("uncertainty_fraction", 0.2)
                with_prs = prs_overlay(risk, z, hr)
                store(condition, model, coef.get("version"), coef.get("horizon_years", 10), "estimated",
                      risk_low=risk * (1 - unc), risk_mid=risk, risk_high=risk * (1 + unc),
                      risk_without_prs=risk, risk_with_prs=with_prs, missing_inputs=[], **common)
            # Population incidence × PRS × family history.
            for horizon in (10, None):
                key = spec["incidence"]
                table = (incidence or {}).get(key) if incidence else None
                model = "incidence-x-PRS"
                if table is None:
                    store(condition, model, None, horizon or 0, "incidence_table_not_vendored",
                          missing_inputs=[f"backend/data/risk_models/incidence_{region.lower()}.json[{key}]"], **common)
                    continue
                if not sex or age is None:
                    store(condition, model, table.get("version"), horizon or 0, "missing_input",
                          missing_inputs=[k for k in ("sex", "age") if not (inputs.get(k) or {}).get("value")], **common)
                    continue
                base = _baseline_from_table(table, sex, age, horizon)
                if base is None:
                    store(condition, model, table.get("version"), horizon or 0, "missing_input",
                          missing_inputs=[f"no {sex} baseline for age {age:.0f} at horizon {horizon or 'lifetime'}"], **common)
                    continue
                risk = base
                if prs_rr:
                    risk = 1 - (1 - base) ** prs_rr
                with_prs = risk if prs_rr else None
                if fam_mult:
                    risk = 1 - (1 - risk) ** fam_mult
                unc = table.get("uncertainty_fraction", 0.2)
                store(condition, model, table.get("version"), horizon or 0, "estimated",
                      risk_low=risk * (1 - unc), risk_mid=risk, risk_high=risk * (1 + unc),
                      baseline_low=base * (1 - unc), baseline_mid=base, baseline_high=base * (1 + unc),
                      risk_without_prs=base if not fam_mult else 1 - (1 - base) ** fam_mult,
                      risk_with_prs=with_prs, missing_inputs=[], **common)
    conn.commit()
    log(f"absolute risk: {written} rows — {summary}; referral flags: {[f['key'] for f in flags]}")
    return {"run_id": run_id, "rows": written, "statuses": summary, "referral_flags": flags,
            "inputs_present": sorted(k for k, v in inputs.items() if v.get("value") is not None)}


def _baseline_from_table(table: dict, sex: str, age: float, horizon: Optional[int]) -> Optional[float]:
    """Vendored incidence tables: {"male": {"10y": [[age_lo, age_hi, risk], ...], "lifetime": ...}}."""
    rows = (table.get(sex) or {}).get("10y" if horizon == 10 else "lifetime") or []
    for lo, hi, risk in rows:
        if lo <= age < hi:
            return float(risk)
    return None


def load_risk(conn, user_id, condition: Optional[str] = None) -> list[dict]:
    q = "SELECT * FROM absolute_risk WHERE user_id = ?"
    params: list = [user_id]
    if condition:
        q += " AND lower(condition) LIKE ?"
        params.append(f"%{condition.lower()}%")
    q += " ORDER BY condition, model, horizon_years"
    out = []
    rules = family_rules()
    for r in conn.execute(q, params).fetchall():
        d = dict(r)
        for k in ("inputs", "missing_inputs", "referral_flags"):
            if isinstance(d.get(k), str):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    pass
        d["computed_at"] = str(d.get("computed_at"))
        if isinstance(d.get("referral_flags"), list):
            # Rows stored before HUD-129 carry every flag.
            d["referral_flags"] = flags_for_condition(d.get("condition"), d["referral_flags"], rules)
        out.append(d)
    # Alzheimer's estimates leave while APOE is not shown (HUD-66). A row
    # whose polygenic score is withheld (HUD-109 review S1) keeps what the
    # score did not touch and loses what it did, with one constant reason
    # (disclosure.withheld_risk) — until phase B computes it from the
    # score's APOE-excluded version.
    from .disclosure import apoe_hidden, row_is_apoe, withheld_risk, withheld_score_ids
    for d in out:
        d["apoe_excluded"] = bool(d.get("apoe_excluded"))
    if not out:
        return out
    if not apoe_hidden(conn, user_id):
        # The full versions only (HUD-109): never both.
        return [d for d in out if not d["apoe_excluded"]]
    out = [d for d in out if not row_is_apoe(d)]
    # A row computed from a score's APOE-excluded version replaces the full
    # one (HUD-109 phase B1); where there is none yet, what the withheld
    # score touched is withheld.
    have_x = {(d["condition"], d["model"], d["horizon_years"]) for d in out if d["apoe_excluded"]}
    withheld = withheld_score_ids(conn, user_id)
    served = []
    for d in out:
        if d["apoe_excluded"]:
            served.append(d)
        elif (d["condition"], d["model"], d["horizon_years"]) in have_x:
            continue
        else:
            served.append(withheld_risk(d) if d.get("prs_pgs_id") in withheld else d)
    return served
