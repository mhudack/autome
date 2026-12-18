"""Retest intervals for flagged lab results (HUD-402).

The weekly digest says "A lab result is due for a retest." when the latest
result for a marker was flagged by the lab and its draw is older than the
marker's interval here. The line never names the test (CLAUDE.md, Email).

The intervals are the longevity-physician's (Nov 7 2026), general guidance
and not advice for one person. Markers left out (differentials, indices
derived from another marker) are ones where a single flag is usually noise.
Lp(a) and TPO antibodies are left out too: largely fixed, measured once, so a
"retest" nudge is noise. Critical results are never a digest reminder: a critical flag belongs on the
"talk to your doctor" surface (blood_flag_actions), not in a weekly email.
"""

from __future__ import annotations

RETEST_DAYS = {
    # Lipids
    "ldl_cholesterol": 120, "non_hdl_cholesterol": 120, "total_cholesterol": 120,
    "triglycerides": 90, "hdl_cholesterol": 180, "apolipoprotein_b": 120,
    "apob_apoa1_ratio": 180, "cholesterol_hdl_ratio": 180, "apolipoprotein_a1": 180,
    # Glycemic
    "hba1c": 90, "glucose": 90, "insulin": 120,
    # Thyroid
    "tsh": 60, "free_t4": 60, "free_t3": 60, "total_t4": 60,
    # Vitamins, minerals, iron
    "vitamin_d": 90, "vitamin_b12": 90, "vitamin_b12_active": 90,
    "folate_serum": 90, "red_cell_folate": 120,
    "ferritin": 90, "iron": 90, "transferrin_saturation": 90, "tibc": 90,
    "magnesium": 60, "zinc": 90, "copper": 90, "homocysteine": 120,
    # Kidney, electrolytes
    "creatinine": 60, "egfr": 60, "urea": 90, "uric_acid": 120,
    "sodium": 30, "potassium": 30, "calcium": 60, "calcium_corrected": 60,
    "phosphate": 60, "bicarbonate": 60,
    # Liver
    "alt": 60, "ast": 60, "ggt": 90, "alkaline_phosphatase": 90, "bilirubin": 90, "albumin": 90,
    # Hormones, prostate
    "testosterone": 90, "free_testosterone": 90, "shbg": 120,
    "free_androgen_index": 120, "cortisol": 60, "psa": 90,
    # Blood count, inflammation
    "haemoglobin": 45, "haematocrit": 60, "platelets": 45,
    "white_blood_cell_count": 45, "red_cell_count": 90, "mcv": 90,
    "hs_crp": 30, "c_reactive_protein": 30, "esr": 60, "creatine_kinase": 30,
}


def reminder_due(draw_day, interval_days: int, window_end) -> bool:
    """True in the one weekly window that contains the day the retest came
    due, and again in the window containing each later multiple of the
    interval, so a marker is raised once per interval, not every week. The
    window is the 7 days ending `window_end`."""
    due = (window_end - draw_day).days - interval_days
    return due >= 0 and due % interval_days < 7
