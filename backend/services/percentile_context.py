"""What a high polygenic percentile means (HUD-330).

For each served polygenic score at or above the 90th percentile, four
things the percentile alone does not say:

  1. Absolute risk beside the percentile, from the absolute_risk stage
     (`risk_with_prs` against the population baseline for the same age and
     sex). Where the stage has no calibrated baseline, the block says so
     and shows no number.
  2. One line on what the percentile does not mean.
  3. The modifiable factors for that condition, each with the person's own
     latest value, "Unknown" when there is none, or "Out of date" when the
     latest is more than 12 months old.
  4. One concrete, routine action, never stronger than the evidence.

Only the conditions in `absolute_risk.CONDITIONS` are covered, and
Alzheimer's is left out on purpose: its score is gated by the APOE
preference (HUD-66) and a factors list would read around that gate.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any, Optional

THRESHOLD = 90.0
STALE_DAYS = 365

# condition -> modifiable factors (keys below) and one routine action.
FACTORS = {
    "sbp": "Blood pressure",
    "ldl": "LDL cholesterol",
    "bmi": "Body mass index",
    "hba1c": "HbA1c",
    "smoking": "Smoking",
    "alcohol": "Alcohol",
    "sleep_apnea": "Sleep apnea",
}

CONTEXT: dict[str, dict[str, Any]] = {
    "PGS000019": {
        "condition": "coronary artery disease",
        "factors": ["sbp", "ldl", "bmi", "smoking"],
        "action": "Mention this at your next routine physical. Blood pressure and cholesterol checks are routine tests.",
    },
    "PGS000035": {
        "condition": "atrial fibrillation",
        "factors": ["sbp", "alcohol", "sleep_apnea", "bmi"],
        "action": "Mention this at your next routine physical, and tell your doctor about any palpitations or irregular heartbeat.",
    },
    "PGS000125": {
        "condition": "type 2 diabetes",
        "factors": ["bmi", "hba1c"],
        "action": "Mention this at your next routine physical. An HbA1c blood test is a routine check of blood sugar.",
    },
    "PGS000055": {
        "condition": "colorectal cancer",
        "factors": ["bmi", "alcohol", "smoking"],
        "action": "Follow your country's guidelines for colorectal screening, and mention this at your next routine physical.",
    },
    "PGS000714": {
        "condition": "prostate cancer",
        "factors": [],
        "action": "Mention this at your next routine physical. Whether and when to screen is a decision to make with your doctor.",
    },
    "PGS000050": {
        "condition": "breast cancer",
        "factors": ["alcohol", "bmi"],
        "action": "Follow your country's guidelines for breast screening, and mention this at your next routine physical.",
    },
}


def _as_date(v) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


MIN_ALCOHOL_DAYS = 7


def _alcohol(conn, user_id) -> Optional[dict]:
    """Drinks over the logged days of the last 30 days to the latest log
    day. Unlogged days are not zero drinks: fewer than MIN_ALCOHOL_DAYS
    logged days is no answer."""
    try:
        r = conn.execute(
            "SELECT MAX(log_date) AS last_day FROM food_log WHERE user_id = ? AND COALESCE(calories, 0) > 0",
            [user_id]).fetchone()
        last = _as_date(r["last_day"]) if r else None
        if last is None:
            return None
        s = conn.execute(
            "SELECT COUNT(*) AS days, SUM(day_alc) AS n FROM ("
            "  SELECT log_date, SUM(COALESCE(alcohol_drinks, 0)) AS day_alc FROM food_log "
            "  WHERE user_id = ? AND log_date > ? AND log_date <= ? GROUP BY log_date "
            "  HAVING SUM(COALESCE(calories, 0)) > 0 OR SUM(COALESCE(alcohol_drinks, 0)) > 0) d",
            [user_id, (last - timedelta(days=30)).isoformat(), last.isoformat()]).fetchone()
        days = int(s["days"] or 0) if s else 0
        if days < MIN_ALCOHOL_DAYS:
            return None
        n = float(s["n"] or 0)
        return {"value": f"{n:g} drinks over {days} logged days", "date": last}
    except Exception:  # noqa: BLE001
        conn.rollback()
        return None


def factor_rows(keys: list[str], inputs: dict, alcohol: Optional[dict], today: Optional[date] = None) -> list[dict]:
    """One row per factor: label, value text, status (`known`, `out_of_date`,
    `unknown`) and the date of the value. Sleep apnea is never on record, so
    it is always unknown."""
    today = today or date.today()
    out = []
    for key in keys:
        label = FACTORS[key]
        value: Optional[str] = None
        when: Optional[date] = None
        if key == "alcohol" and alcohol:
            value, when = alcohol["value"], alcohol["date"]
        elif key != "alcohol" and key != "sleep_apnea":
            item = inputs.get(key) or {}
            raw = item.get("value")
            if raw is not None:
                unit = item.get("unit")
                value = str(raw).capitalize() if key == "smoking" else f"{raw:g}" + (f" {unit}" if unit else "")
                when = _as_date(item.get("date"))
        if value is None:
            out.append({"key": key, "label": label, "status": "unknown", "value": None, "date": None})
            continue
        # A value with no date can't be shown to be recent; smoking status
        # is a questionnaire answer without one and is shown as given.
        stale = when is not None and (today - when).days > STALE_DAYS
        out.append({"key": key, "label": label, "value": value, "date": when.isoformat() if when else None,
                    "status": "out_of_date" if stale else "known"})
    return out


def _round_per_100(v: float) -> float:
    """"About X": whole numbers from 10 up, halves below, never false precision."""
    return float(round(v)) if v >= 10 else round(v * 2) / 2


def absolute_block(rows: list[dict], pgs_id: str, served_percentile: Optional[float] = None) -> dict:
    """The absolute-risk comparison from the stage's incidence rows for this
    score: the 10-year row, else lifetime. Only `incidence-x-PRS` rows with
    a population baseline: a clinical calculator's "without the score" is
    the person's own risk, not an average. A row computed at a different
    percentile than the one served is stale and is not used."""
    mine = [r for r in rows if r.get("prs_pgs_id") == pgs_id and r.get("status") == "estimated"
            and r.get("model") == "incidence-x-PRS"
            and r.get("risk_with_prs") is not None and r.get("baseline_mid") is not None]
    for r in mine:
        pp = r.get("prs_percentile")
        if served_percentile is not None and pp is not None and abs(float(pp) - float(served_percentile)) > 0.5:
            continue
        out = {"available": True, "model": r.get("model"), "horizon_years": r.get("horizon_years") or None,
               "with_score_per_100": _round_per_100(float(r["risk_with_prs"]) * 100),
               "average_per_100": _round_per_100(float(r["baseline_mid"]) * 100)}
        if r.get("family_multiplier"):
            out["note"] = "This doesn't include your family history."
        return out
    return {"available": False,
            "reason": "No calibrated baseline for this score yet, so there is no absolute risk to show."}


def _horizon_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (r.get("horizon_years") in (None, 0), r.get("horizon_years") or 0))


def doesnt_mean(percentile: float, absolute: dict) -> str:
    """"Most ... never develop it" only where the lifetime figure is shown
    and under 50 in 100; a 10-year figure can't carry a "never"."""
    top = max(1, math.ceil(100 - percentile))
    if absolute.get("available") and not absolute.get("horizon_years") and absolute["with_score_per_100"] < 50:
        return f"Most people in the top {top}% never develop it."
    return f"This is not a diagnosis. Many people in the top {top}% never develop it."


def build(conn, user_id, *, today: Optional[date] = None) -> dict[str, Any]:
    """Context for every served score at or above the threshold, keyed by
    PGS id. Empty when nothing qualifies."""
    from . import absolute_risk, prs_stage
    stored = prs_stage.load_scores(conn, user_id) or {}
    qualifying = []
    for s in stored.get("scores") or []:
        p = s.get("percentile")
        if s.get("pgs_id") in CONTEXT and s.get("calibrated") and p is not None and float(p) >= THRESHOLD:
            qualifying.append(s)
    if not qualifying:
        return {"threshold": THRESHOLD, "items": {}}
    inputs = absolute_risk.gather_inputs(conn, user_id)
    alcohol = _alcohol(conn, user_id)
    items: dict[str, Any] = {}
    for s in qualifying:
        spec = CONTEXT[s["pgs_id"]]
        p = float(s["percentile"])
        rows = _horizon_first(absolute_risk.load_risk(conn, user_id, spec["condition"]))
        abs_block = absolute_block(rows, s["pgs_id"], p)
        if abs_block["available"] and inputs.get("age", {}).get("value") is not None and abs_block["horizon_years"]:
            abs_block["by_age"] = int(round(float(inputs["age"]["value"]) + abs_block["horizon_years"]))
        items[s["pgs_id"]] = {
            "condition": spec["condition"],
            "percentile": p,
            "absolute": abs_block,
            "doesnt_mean": doesnt_mean(p, abs_block),
            "factors": factor_rows(spec["factors"], inputs, alcohol, today),
            "action": spec["action"],
        }
    return {"threshold": THRESHOLD, "items": items}
