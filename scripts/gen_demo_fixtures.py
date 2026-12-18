#!/usr/bin/env python3
"""Generate the HUD-30 demo fixtures (backend/data/demo/).

    .venv/bin/python scripts/gen_demo_fixtures.py            # rewrite them
    .venv/bin/python scripts/gen_demo_fixtures.py --out DIR  # somewhere else

The demo is a made-up person, Robin Sample, with a year of sleep, activity,
food, mood and workouts, three lab panels, a few journal pages and a
synthetic genome. Everything in it comes from this file and one seed:

  * No database, no network, no file read. The generator imports only the
    standard library and writes only to its output directory
    (backend/routers/test_demo_isolation.py scans the imports).
  * Deterministic: `random.Random(SEED)` and nothing else draws a number, so
    the same bytes come out every run. The suite regenerates into a temp
    directory and compares byte for byte, which is what keeps a hand edit, or
    anything pasted from a real record, out of the committed files.
  * Dates are day offsets from "today" (0 is today, -364 a year ago). The
    server turns them into dates with a pure function when it serves them.
  * Labs: a trajectory per marker, seeded noise, then the flag is computed
    from the reference range, so value, range and flag cannot disagree.
    Derived markers are computed, not drawn: non-HDL = total - HDL, total
    cholesterol from Friedewald (LDL + HDL + TG / 2.2, mmol/L), eGFR from
    creatinine by CKD-EPI 2021. Units are the app's canonical ones
    (backend/services/biomarker_registry.py).
  * Genome: each gene's two alleles are drawn from a published-frequency
    table with the seeded generator, and the phenotype follows from the
    diplotype by CPIC's allele-function and activity-score rules encoded
    below. Nothing is taken from any real call set.

answers.json in the same directory is not written here. It is the pre-run
AI answers, written offline from these fixtures alone (see answers_prompt.md
beside it) and checked number by number against them by
backend/routers/test_demo_fixtures.py.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend" / "data" / "demo"
SEED = 30
MARKER = "SYNTHETIC DEMO FIXTURE"
GENERATOR = "scripts/gen_demo_fixtures.py"
DEMO_USER_ID = -1          # SERIAL can never produce it

DAYS = 365                 # offsets -364 .. 0
ALCOHOL_CUT = -185         # weeknight drinks stop from this day
DEADLINE = (-120, -101)    # a work launch: short sleep, low mood
LAB_DAYS = (-340, -170, -14)
RACE_DAY = -40


def r1(x):
    return round(x + 0.0, 1)


def r2(x):
    return round(x + 0.0, 2)


# ── Persona ────────────────────────────────────────────────────────────────

PERSONA = {
    "user_id": DEMO_USER_ID,
    "display_name": "Robin Sample (Demo)",
    "first_name": "Robin",
    "email": "robin.sample@example.com",
    "sex": "female",
    "age_years": 41,
    "height_cm": 168,
    "photo": None,
    "address": None,
    "sources": [
        {"name": "Sleep ring", "brings": "Sleep, HRV, resting heart rate, readiness, steps"},
        {"name": "Smart scale", "brings": "Weight"},
        {"name": "Food log", "brings": "Calories, macros, alcohol, caffeine"},
        {"name": "Workout log", "brings": "Runs and strength sessions"},
        {"name": "Journal", "brings": "Daily notes and mood"},
        {"name": "Lab reports", "brings": "Three blood panels"},
        {"name": "Genome", "brings": "Whole-genome sequencing, pharmacogenomics"},
    ],
}


# ── A year of days ─────────────────────────────────────────────────────────

def weekday(day):
    """0 = Monday. Day 0 is fixed as a Sunday so the weekly shape is stable
    in the fixtures; the server shifts dates, not weekdays, so the served
    weekday can differ. Nothing shown depends on the weekday name."""
    return (day + 6) % 7


def in_deadline(day):
    return DEADLINE[0] <= day <= DEADLINE[1]


def gen_days(rng):
    rows = []
    for day in range(-(DAYS - 1), 1):
        wd = weekday(day)
        weekend = wd >= 4                       # Fri, Sat, Sun evenings
        # Drinks: before the cut, most evenings have some and weekends more;
        # after it, weeknights are dry and weekends lighter.
        if day < ALCOHOL_CUT:
            p, hi = (0.75, 3) if weekend else (0.45, 2)
        else:
            p, hi = (0.35, 2) if weekend else (0.04, 1)
        drinks = rng.randint(1, hi) if rng.random() < p else 0

        progress = (day + DAYS - 1) / (DAYS - 1)            # 0 → 1 over the year
        after = min(1.0, max(0.0, (day - ALCOHOL_CUT) / 21.0))  # 3-week ramp

        sleep_h = 7.15 + rng.gauss(0, 0.45) - 0.22 * drinks + (0.35 if wd == 6 else 0)
        if in_deadline(day):
            sleep_h -= 0.95
        sleep_h = min(9.3, max(4.6, sleep_h))

        hrv = 40.0 + 5.5 * after + 1.5 * progress - 3.6 * drinks + rng.gauss(0, 3.2)
        if in_deadline(day):
            hrv -= 6.0
        hrv = max(18.0, hrv)

        rhr = 59.5 - 2.5 * progress + 1.3 * drinks + rng.gauss(0, 1.1)
        if in_deadline(day):
            rhr += 2.0

        sleep_score = 76 + 7.5 * (sleep_h - 7.15) + 0.35 * (hrv - 43) - 2.2 * drinks + rng.gauss(0, 3)
        readiness = 74 + 0.6 * (hrv - 43) - 1.1 * (rhr - 58) + 3.0 * (sleep_h - 7.15) + rng.gauss(0, 3)

        steps = int(round(rng.gauss(9800, 2400) + (2500 if wd == 5 else 0) - (1800 if in_deadline(day) else 0), -1))
        steps = max(2100, steps)

        weight = 68.4 - 2.3 * progress + rng.gauss(0, 0.28)

        # Food: macros drawn, calories computed from them (4/4/9, 7 kcal per
        # gram of alcohol at 14 g a drink), so the total always adds up.
        protein = rng.gauss(108, 12)
        carbs = rng.gauss(215, 32) + (25 if weekend else 0)
        fat = rng.gauss(72, 11)
        fiber = rng.gauss(27, 5)
        alcohol_g = 14 * drinks
        calories = 4 * protein + 4 * carbs + 9 * fat + 7 * alcohol_g
        caffeine = max(0, int(round(rng.gauss(210, 55) + (60 if in_deadline(day) else 0), -1)))

        mood = 3.6 + 0.35 * after + rng.gauss(0, 0.6) - (0.9 if in_deadline(day) else 0)
        mood = int(min(5, max(1, round(mood))))

        rows.append({
            "day": day,
            "sleep_hours": r2(sleep_h),
            "sleep_score": int(min(97, max(45, round(sleep_score)))),
            "readiness": int(min(97, max(45, round(readiness)))),
            "hrv_ms": int(round(hrv)),
            "resting_hr": int(round(rhr)),
            "steps": steps,
            "weight_kg": r1(weight),
            "calories": int(round(calories)),
            "protein_g": int(round(protein)),
            "carbs_g": int(round(carbs)),
            "fat_g": int(round(fat)),
            "fiber_g": int(round(fiber)),
            "alcohol_drinks": drinks,
            "caffeine_mg": caffeine,
            "mood": mood,
        })
    # Weight is a morning weigh-in, not every day: about five days in seven.
    for row in rows:
        if rng.random() < 0.28:
            row["weight_kg"] = None
    return rows


# ── Workouts ───────────────────────────────────────────────────────────────

STRENGTH_A = [("Back squat", 5, 5, 52.5), ("Romanian deadlift", 3, 8, 50.0), ("Walking lunge", 3, 10, 12.0)]
STRENGTH_B = [("Bench press", 5, 5, 37.5), ("Barbell row", 4, 8, 35.0), ("Overhead press", 3, 6, 25.0)]


def pace_str(sec_per_km):
    s = int(round(sec_per_km))
    return f"{s // 60}:{s % 60:02d}"


def gen_workouts(rng, days):
    by_day = {d["day"]: d for d in days}
    out = []
    n = 0
    for day in range(-(DAYS - 1), 1):
        wd = weekday(day)
        progress = (day + DAYS - 1) / (DAYS - 1)
        skip = 0.35 if in_deadline(day) else 0.12
        session = None
        if day == RACE_DAY:
            session = "race"
        elif RACE_DAY < day <= RACE_DAY + 4:
            session = None                       # rest after the race
        elif wd in (0, 3):
            session = "strength_a" if wd == 0 else "strength_b"
        elif wd == 1:
            session = "easy_run"
        elif wd == 5:
            session = "long_run"
        elif wd == 6 and rng.random() < 0.25:
            session = "ride"
        if session is None or (session != "race" and rng.random() < skip):
            continue
        n += 1
        hr_base = by_day[day]["resting_hr"]
        # Easy pace drops from about 6:25 to 5:50 per km over the year.
        easy = 385 - 35 * progress + rng.gauss(0, 6)
        w = {"workout_no": n, "day": day, "notes": None}
        if session.startswith("strength"):
            lifts = STRENGTH_A if session == "strength_a" else STRENGTH_B
            step, rungs = (2.5, 8) if session == "strength_a" else (2.5, 4)
            exercises = []
            for name, sets, reps, start in lifts:
                kg = start + step * math.floor(progress * rungs) if name in ("Back squat", "Bench press", "Romanian deadlift") else start
                exercises.append({"name": name, "sets": sets, "reps": reps, "weight_kg": kg})
            dur = int(round(rng.gauss(52, 6)))
            w.update({"type": "Strength", "title": "Lower body" if session == "strength_a" else "Upper body",
                      "duration_min": dur, "avg_hr": int(round(hr_base + 54 + rng.gauss(0, 5))),
                      "kcal": int(round(dur * 6.1 + rng.gauss(0, 20))), "distance_km": None,
                      "pace_per_km": None, "exercises": exercises})
        elif session in ("easy_run", "long_run", "race"):
            if session == "race":
                km, pace = 21.1, easy - 52
            elif session == "long_run":
                km, pace = r1(9 + 7 * min(1.0, progress * 1.2) + rng.gauss(0, 0.8)), easy + 8
            else:
                km, pace = r1(5.5 + rng.gauss(0, 0.6)), easy
            secs = km * pace
            w.update({"type": "Run", "title": "Half marathon" if session == "race" else ("Long run" if session == "long_run" else "Easy run"),
                      "duration_min": int(round(secs / 60)),
                      "avg_hr": int(round(hr_base + (105 if session == "race" else 88) + rng.gauss(0, 4))),
                      "kcal": int(round(km * 62 + rng.gauss(0, 15))), "distance_km": km,
                      "pace_per_km": pace_str(pace), "exercises": []})
            if session == "race":
                w["elapsed"] = f"{int(secs // 3600)}:{int(secs % 3600 // 60):02d}:{int(secs % 60):02d}"
        else:
            dur = int(round(rng.gauss(70, 12)))
            w.update({"type": "Ride", "title": "Bike ride", "duration_min": dur,
                      "avg_hr": int(round(hr_base + 70 + rng.gauss(0, 5))),
                      "kcal": int(round(dur * 7.5)), "distance_km": r1(dur * 0.4),
                      "pace_per_km": None, "exercises": []})
        out.append(w)
    return out


# ── Labs ───────────────────────────────────────────────────────────────────

# canonical_id: (name, category, unit, low, high, decimals, (v1, v2, v3), noise sd)
# Ranges as a lab prints them for an adult woman. A one-sided range has None
# on the open side.
LAB_MARKERS = [
    ("ldl_cholesterol", "LDL Cholesterol", "Lipids", "mmol/L", None, 3.0, 1, (3.6, 3.3, 3.1), 0.05),
    ("hdl_cholesterol", "HDL Cholesterol", "Lipids", "mmol/L", 1.2, None, 2, (1.42, 1.51, 1.58), 0.02),
    ("triglycerides", "Triglycerides", "Lipids", "mmol/L", None, 1.7, 1, (1.4, 1.1, 0.9), 0.04),
    ("apolipoprotein_b", "Apolipoprotein B", "Lipids", "g/L", 0.6, 1.17, 2, (1.12, 1.04, 0.98), 0.02),
    ("alt", "ALT", "Liver", "U/L", None, 33, 0, (29, 22, 19), 1.5),
    ("ast", "AST", "Liver", "U/L", None, 32, 0, (25, 22, 21), 1.2),
    ("ggt", "GGT", "Liver", "U/L", 6, 42, 0, (47, 28, 22), 1.5),
    ("creatinine", "Creatinine", "Kidney", "umol/L", 45, 84, 0, (68, 70, 69), 2.0),
    ("glucose", "Glucose", "Metabolic", "mmol/L", 3.9, 5.5, 1, (5.1, 5.0, 4.9), 0.08),
    ("hba1c", "HbA1c", "Metabolic", "mmol/mol", 20, 41, 0, (36, 35, 35), 0.6),
    ("tsh", "TSH", "Thyroid", "mIU/L", 0.27, 4.2, 2, (2.1, 1.9, 2.0), 0.15),
    ("free_t4", "Free T4", "Thyroid", "pmol/L", 12, 22, 1, (15.8, 16.1, 15.9), 0.4),
    ("haemoglobin", "Hemoglobin", "Hematology", "g/L", 120, 150, 0, (116, 126, 131), 1.5),
    ("platelets", "Platelets", "Hematology", "x10^9/L", 150, 400, 0, (282, 265, 271), 8),
    ("white_blood_cell_count", "White Cell Count", "Hematology", "x10^9/L", 4.0, 11.0, 1, (6.1, 5.8, 5.6), 0.3),
    ("ferritin", "Ferritin", "Iron", "ug/L", 15, 150, 0, (12, 24, 33), 1.2),
    ("vitamin_d", "Vitamin D", "Vitamins", "nmol/L", 50, 175, 0, (38, 74, 66), 2.5),
    ("hs_crp", "hs-CRP", "Inflammation", "mg/L", None, 3.0, 1, (2.1, 1.2, 0.8), 0.1),
]


def flag_for(value, low, high):
    if low is not None and value < low:
        return "L"
    if high is not None and value > high:
        return "H"
    return None


def egfr_ckd_epi_2021(creat_umol, age, female):
    """CKD-EPI 2021 (race-free), creatinine in µmol/L → mL/min/1.73m²."""
    scr = creat_umol / 88.4
    k, a = (0.7, -0.241) if female else (0.9, -0.302)
    v = 142 * min(scr / k, 1) ** a * max(scr / k, 1) ** -1.200 * 0.9938 ** age
    return v * (1.012 if female else 1)


def gen_labs(rng):
    reports = []
    for i, day in enumerate(LAB_DAYS):
        results = []
        vals = {}
        for cid, name, cat, unit, low, high, dec, traj, sd in LAB_MARKERS:
            v = round(traj[i] + rng.gauss(0, sd), dec)
            if dec == 0:
                v = int(v)
            vals[cid] = v
            results.append({"canonical_id": cid, "name": name, "category": cat, "unit": unit,
                            "value": v, "range_low": low, "range_high": high,
                            "flag": flag_for(v, low, high)})
        # Derived, never drawn.
        age = PERSONA["age_years"] - (1 if day < -200 else 0)
        derived = [
            ("total_cholesterol", "Total Cholesterol", "Lipids", "mmol/L", None, 5.0,
             round(vals["ldl_cholesterol"] + vals["hdl_cholesterol"] + vals["triglycerides"] / 2.2, 1)),
            ("non_hdl_cholesterol", "Non-HDL Cholesterol", "Lipids", "mmol/L", None, 4.0, None),
            ("haematocrit", "Hematocrit", "Hematology", "L/L", 0.36, 0.46,
             round(vals["haemoglobin"] * 0.003 + rng.gauss(0, 0.004), 2)),
            ("egfr", "eGFR", "Kidney", "mL/min/1.73m^2", 60, None,
             int(round(egfr_ckd_epi_2021(vals["creatinine"], age, True)))),
        ]
        for cid, name, cat, unit, low, high, v in derived:
            if cid == "non_hdl_cholesterol":
                tc = next(r["value"] for r in results if r["canonical_id"] == "total_cholesterol")
                v = round(tc - vals["hdl_cholesterol"], 1)
            results.append({"canonical_id": cid, "name": name, "category": cat, "unit": unit,
                            "value": v, "range_low": low, "range_high": high,
                            "flag": flag_for(v, low, high)})
        reports.append({"report_no": i + 1, "day": day, "lab_name": "Example Diagnostics (fictional)",
                        "fasting": True, "results": results})
    return reports


# ── Synthetic genome: pharmacogenomics ─────────────────────────────────────

# Allele frequencies, approximate European-ancestry values from the PharmGKB
# / CPIC frequency tables. Rounded; they only have to make plausible draws.
FREQ = {
    "CYP2C19": [("*1", 0.63), ("*2", 0.15), ("*3", 0.01), ("*17", 0.21)],
    "CYP2C9": [("*1", 0.80), ("*2", 0.13), ("*3", 0.07)],
    "CYP2D6": [("*1", 0.36), ("*2", 0.28), ("*4", 0.19), ("*5", 0.03), ("*10", 0.03), ("*41", 0.11)],
    "CYP3A5": [("*1", 0.07), ("*3", 0.93)],
    "SLCO1B1": [("*1", 0.84), ("*5", 0.02), ("*15", 0.14)],
    "ABCG2": [("rs2231142 G", 0.89), ("rs2231142 T", 0.11)],
    "TPMT": [("*1", 0.955), ("*3A", 0.035), ("*3C", 0.005), ("*2", 0.005)],
    "DPYD": [("Reference", 0.985), ("c.1905+1G>A (*2A)", 0.008), ("c.2846A>T", 0.007)],
}

CYP2D6_AS = {"*1": 1.0, "*2": 1.0, "*4": 0.0, "*5": 0.0, "*10": 0.25, "*41": 0.5}
CYP2C9_AS = {"*1": 1.0, "*2": 0.5, "*3": 0.0}
DPYD_AS = {"Reference": 1.0, "c.1905+1G>A (*2A)": 0.0, "c.2846A>T": 0.5}
NO_FUNCTION = {"CYP2C19": {"*2", "*3"}, "SLCO1B1": {"*5", "*15"}, "TPMT": {"*3A", "*3C", "*2"}}


def draw(rng, gene):
    def one():
        x, acc = rng.random(), 0.0
        for allele, f in FREQ[gene]:
            acc += f
            if x < acc:
                return allele
        return FREQ[gene][-1][0]
    order = [a for a, _ in FREQ[gene]]
    pair = sorted([one(), one()], key=order.index)
    return pair


def phenotype(gene, a, b):
    """Diplotype → (phenotype, activity score or None), per CPIC."""
    if gene == "CYP2C19":
        nf = sum(x in NO_FUNCTION[gene] for x in (a, b))
        inc = sum(x == "*17" for x in (a, b))
        if nf == 2:
            return "Poor metabolizer", None
        if nf == 1:
            return "Intermediate metabolizer", None        # *1/*2 and *2/*17 alike
        if inc == 2:
            return "Ultrarapid metabolizer", None
        if inc == 1:
            return "Rapid metabolizer", None
        return "Normal metabolizer", None
    if gene == "CYP2C9":
        s = CYP2C9_AS[a] + CYP2C9_AS[b]
        return ("Normal metabolizer" if s == 2 else "Intermediate metabolizer" if s >= 1 else "Poor metabolizer"), s
    if gene == "CYP2D6":
        s = CYP2D6_AS[a] + CYP2D6_AS[b]
        if s == 0:
            p = "Poor metabolizer"
        elif s < 1.25:
            p = "Intermediate metabolizer"
        elif s <= 2.25:
            p = "Normal metabolizer"
        else:
            p = "Ultrarapid metabolizer"
        return p, s
    if gene == "CYP3A5":
        n = (a, b).count("*1")
        return ("Normal metabolizer" if n == 2 else "Intermediate metabolizer" if n == 1 else "Poor metabolizer"), None
    if gene == "SLCO1B1":
        nf = sum(x in NO_FUNCTION[gene] for x in (a, b))
        return ("Normal function" if nf == 0 else "Decreased function" if nf == 1 else "Poor function"), None
    if gene == "ABCG2":
        t = (a, b).count("rs2231142 T")
        return ("Normal function" if t == 0 else "Decreased function" if t == 1 else "Poor function"), None
    if gene == "TPMT":
        nf = sum(x in NO_FUNCTION[gene] for x in (a, b))
        return ("Normal metabolizer" if nf == 0 else "Intermediate metabolizer" if nf == 1 else "Poor metabolizer"), None
    if gene == "DPYD":
        s = DPYD_AS[a] + DPYD_AS[b]
        return ("Normal metabolizer" if s == 2 else "Intermediate metabolizer" if s >= 1 else "Poor metabolizer"), s
    raise ValueError(gene)


# CPIC guidance per gene and phenotype, written as CPIC writes it: to the
# prescriber. Statins are not here; they are in STATINS below, because CPIC's
# 2022 statin guideline keys several of them on two genes at once.
GUIDANCE = {
    "CYP2C19": {
        "Ultrarapid metabolizer": [
            ("Clopidogrel", "Prescribe the standard dose."),
            ("Omeprazole, lansoprazole, pantoprazole", "Increase the starting daily dose by 100%."),
            ("Citalopram, escitalopram", "Consider an alternative not mainly metabolized by CYP2C19."),
        ],
        "Rapid metabolizer": [
            ("Clopidogrel", "Prescribe the standard dose."),
            ("Omeprazole, lansoprazole, pantoprazole", "Prescribe the standard starting daily dose; for H. pylori or erosive esophagitis, increase it by 50–100%."),
            ("Citalopram, escitalopram", "Prescribe the standard starting dose."),
        ],
        "Normal metabolizer": [
            ("Clopidogrel", "Prescribe the standard dose."),
            ("Omeprazole, lansoprazole, pantoprazole", "Prescribe the standard starting daily dose; for H. pylori or erosive esophagitis, consider increasing it by 50–100%."),
            ("Citalopram, escitalopram", "Prescribe the standard starting dose."),
        ],
        "Intermediate metabolizer": [
            ("Clopidogrel", "For ACS or PCI, prescribe prasugrel or ticagrelor at the standard dose if not contraindicated."),
            ("Omeprazole, lansoprazole, pantoprazole", "Prescribe the standard starting daily dose; for therapy over 12 weeks, consider a 50% reduction once effective."),
            ("Citalopram, escitalopram", "Prescribe the standard starting dose; slower titration may be considered."),
        ],
        "Poor metabolizer": [
            ("Clopidogrel", "Avoid; prescribe prasugrel or ticagrelor if not contraindicated."),
            ("Omeprazole, lansoprazole, pantoprazole", "Prescribe the standard starting daily dose; for therapy over 12 weeks, consider a 50% reduction once effective."),
            ("Citalopram, escitalopram", "Consider a 50% lower starting dose and slower titration, or an alternative."),
        ],
    },
    "CYP2C9": {
        "Normal metabolizer": [("Celecoxib, ibuprofen, flurbiprofen", "Prescribe the standard starting dose.")],
        "Intermediate metabolizer": [("Celecoxib, ibuprofen, flurbiprofen", "AS1.5")],
        "Poor metabolizer": [("Celecoxib, ibuprofen, flurbiprofen", "Prescribe 25–50% of the lowest recommended starting dose, or an alternative.")],
    },
    "CYP2D6": {
        "Normal metabolizer": [("Codeine, tramadol", "Prescribe the standard dose.")],
        "Intermediate metabolizer": [("Codeine, tramadol", "Prescribe label-recommended dosing; if there is no response, consider a non-tramadol, non-codeine opioid.")],
        "Poor metabolizer": [("Codeine, tramadol", "Avoid (reduced pain relief); prescribe a non-tramadol, non-codeine opioid.")],
        "Ultrarapid metabolizer": [("Codeine, tramadol", "Avoid (risk of toxicity).")],
    },
    "CYP3A5": {
        "Poor metabolizer": [("Tacrolimus", "Prescribe the standard starting dose, with drug monitoring.")],
        "Intermediate metabolizer": [("Tacrolimus", "Increase the starting dose 1.5 to 2 times, with drug monitoring.")],
        "Normal metabolizer": [("Tacrolimus", "Increase the starting dose 1.5 to 2 times, with drug monitoring.")],
    },
    # Statin guidance for these two lives in STATINS.
    "SLCO1B1": {"Normal function": [], "Decreased function": [], "Poor function": []},
    "ABCG2": {"Normal function": [], "Decreased function": [], "Poor function": []},
    # NUDT15 isn't drawn, so the line says what TPMT alone supports.
    "TPMT": {
        "Normal metabolizer": [("Azathioprine, mercaptopurine", "No TPMT-based change.")],
        "Intermediate metabolizer": [("Azathioprine, mercaptopurine", "Start at 30–80% of the normal dose.")],
        "Poor metabolizer": [("Azathioprine, mercaptopurine", "Prescribe an alternative, or a drastically reduced dose.")],
    },
    "DPYD": {
        "Normal metabolizer": [("Fluorouracil, capecitabine", "Prescribe the standard dose.")],
        "Intermediate metabolizer": [("Fluorouracil, capecitabine", "Reduce the starting dose by 50%.")],
        "Poor metabolizer": [("Fluorouracil, capecitabine", "Avoid.")],
    },
}


def nsaid_text(text, score):
    """CPIC's NSAID guidance splits CYP2C9 intermediate metabolizers by
    activity score; the person gets only the line for their own score."""
    if text != "AS1.5":
        return text
    return ("Prescribe the standard starting dose." if score == 1.5
            else "Prescribe the lowest recommended starting dose and titrate with caution.")


# CPIC 2022 statin guideline (PMC9035072). Five statins key on SLCO1B1
# alone; rosuvastatin on SLCO1B1 with ABCG2; fluvastatin on SLCO1B1 with
# CYP2C9 (Table 6). Function: N normal, D decreased, P poor.
USUAL = "Prescribe the usual starting dose."
STATIN_SLCO1B1 = {
    "Simvastatin": {"N": USUAL, "D": "Prescribe an alternative statin; if simvastatin is used, under 20 mg a day.",
                    "P": "Prescribe an alternative statin."},
    "Atorvastatin": {"N": USUAL, "D": "Prescribe 40 mg a day or less as a starting dose; myopathy risk may rise at 40 mg.",
                     "P": "Prescribe 20 mg a day or less as a starting dose; if more is needed, consider rosuvastatin or combination therapy."},
    "Lovastatin": {"N": USUAL, "D": "Prescribe an alternative statin; if lovastatin is used, 20 mg a day or less.",
                   "P": "Prescribe an alternative statin."},
    "Pitavastatin": {"N": USUAL, "D": "Prescribe 2 mg a day or less as a starting dose; if more is needed, consider an alternative statin or combination therapy.",
                     "P": "Prescribe 1 mg a day or less as a starting dose; if more is needed, consider an alternative statin or combination therapy."},
    "Pravastatin": {"N": USUAL, "D": "Prescribe the usual starting dose; myopathy risk may rise above 40 mg a day.",
                    "P": "Prescribe 40 mg a day or less as a starting dose; if 40 mg is tolerated but more is needed, consider a higher dose, an alternative statin or combination therapy."},
}


def fn_code(phenotype):
    return {"Normal function": "N", "Decreased function": "D", "Poor function": "P"}[phenotype]


def rosuvastatin(slco, abcg2):
    """SLCO1B1 × ABCG2."""
    if abcg2 == "P":
        return "Prescribe 10 mg a day or less as a starting dose." if slco in ("D", "P") \
            else "Prescribe 20 mg a day or less as a starting dose."
    if slco == "D":
        return "Prescribe the usual starting dose; myopathy risk may rise above 20 mg a day."
    if slco == "P":
        return "Prescribe 20 mg a day or less as a starting dose."
    return USUAL


def fluvastatin(cyp2c9, slco):
    """CYP2C9 (N/I/P metabolizer) × SLCO1B1 (N/D/P function)."""
    cap20 = "Prescribe 20 mg a day or less as a starting dose; if more is needed, consider an alternative statin or combination therapy."
    alt = "Prescribe an alternative statin."
    table = {
        ("N", "N"): USUAL, ("I", "N"): "Prescribe 40 mg a day or less as a starting dose.", ("P", "N"): cap20,
        ("N", "D"): "Prescribe the usual starting dose; myopathy risk may rise above 40 mg a day.", ("I", "D"): cap20, ("P", "D"): alt,
        ("N", "P"): "Prescribe 40 mg a day or less as a starting dose.", ("I", "P"): alt, ("P", "P"): alt,
    }
    return table[(cyp2c9, slco)]


def gen_statins(genes):
    ph = {g["gene"]: g["phenotype"] for g in genes}
    slco = fn_code(ph["SLCO1B1"])
    abcg2 = fn_code(ph["ABCG2"])
    cyp2c9 = {"Normal metabolizer": "N", "Intermediate metabolizer": "I", "Poor metabolizer": "P"}[ph["CYP2C9"]]
    out = [{"drugs": d, "genes": ["SLCO1B1"], "text": rows[slco]} for d, rows in STATIN_SLCO1B1.items()]
    out.append({"drugs": "Rosuvastatin", "genes": ["SLCO1B1", "ABCG2"], "text": rosuvastatin(slco, abcg2)})
    out.append({"drugs": "Fluvastatin", "genes": ["CYP2C9", "SLCO1B1"], "text": fluvastatin(cyp2c9, slco)})
    for x in out:
        x["source"] = "CPIC"
    return out


PGX_ORDER = ["CYP2C19", "CYP2C9", "CYP2D6", "CYP3A5", "SLCO1B1", "ABCG2", "TPMT", "DPYD"]


def gen_pgx(rng):
    genes = []
    for gene in PGX_ORDER:
        a, b = draw(rng, gene)
        if gene == "ABCG2":
            diplotype = f"rs2231142 {a.split()[-1]}/{b.split()[-1]}"
        else:
            diplotype = f"{a}/{b}"
        pheno, score = phenotype(gene, a, b)
        genes.append({
            "gene": gene,
            "diplotype": diplotype,
            "phenotype": pheno,
            "activity_score": score,
            "guidance": [{"drugs": d, "text": nsaid_text(t, score), "source": "CPIC"} for d, t in GUIDANCE[gene][pheno]],
        })
    return {"source": "Synthetic genome", "genes": genes, "statins": gen_statins(genes)}


# ── Journal ────────────────────────────────────────────────────────────────

def hm(hours):
    """7.36 → '7h 22m', the way a person would write a night's sleep."""
    m = int(round(hours * 60))
    return f"{m // 60}h {m % 60:02d}m"


def gen_journal(days, workouts, labs):
    by_day = {d["day"]: d for d in days}
    race = next(w for w in workouts if w["day"] == RACE_DAY)
    l1, _, l3 = labs
    v = lambda rep, cid: next(r["value"] for r in rep["results"] if r["canonical_id"] == cid)  # noqa: E731
    first_long = next(w for w in workouts if w["title"] == "Long run")
    # The long run nearest day -150, whatever the draw made of it.
    easy_run = min((w for w in workouts if w["title"] == "Long run"), key=lambda w: abs(w["day"] + 150))
    pages = [
        (-352, "A year of keeping track",
         "Starting the year with two goals: a half marathon in the fall, and sleeping like a person "
         f"who isn't tired all the time. First long run of the plan was {first_long['distance_km']} km "
         f"at {first_long['pace_per_km']} per km and it felt hard."),
        (LAB_DAYS[0] + 2, "First blood panel",
         f"Results back. Ferritin {v(l1, 'ferritin')} ug/L and vitamin D {v(l1, 'vitamin_d')} nmol/L, both under range, "
         f"which would explain some of the tiredness. GGT {v(l1, 'ggt')} U/L, also over. "
         "The doctor suggested iron and vitamin D and a recheck in six months."),
        (ALCOHOL_CUT, "Weeknights off",
         "Trying something simple: no drinks Monday through Thursday. Weekends as normal, more or less. "
         "Curious whether the ring notices."),
        (easy_run["day"], "Long run felt easy",
         f"{easy_run['distance_km']} km this morning at {easy_run['pace_per_km']} per km and I could have kept going. "
         "Not sure if it's the iron, the training or the weeknights off. Probably all three."),
        (DEADLINE[0] + 2, "Launch weeks",
         "The product launch is three weeks out and the evenings have gone. Working until midnight, "
         "coffee after lunch, skipping Tuesday runs. Writing this down so I remember it was a choice."),
        (DEADLINE[1] + 3, "Shipped",
         f"Launch went out. Slept {hm(by_day[DEADLINE[1] + 3]['sleep_hours'])} last night. "
         "Back to the plan on Monday."),
        (RACE_DAY, "Race day",
         f"Half marathon in {race['elapsed']}. Average heart rate {race['avg_hr']}. "
         "Legs went at kilometer 17 but I held on. Under two hours was the goal."),
        (LAB_DAYS[2] + 1, "Third panel",
         f"Ferritin {v(l3, 'ferritin')}, vitamin D {v(l3, 'vitamin_d')}: both back in range. "
         f"LDL {v(l3, 'ldl_cholesterol')} mmol/L, down from {v(l1, 'ldl_cholesterol')} but still over the lab's line. "
         "Booking a visit to talk it through."),
    ]
    out = []
    for day, title, body in pages:
        out.append({"day": day, "title": title, "body": body, "mood": by_day[day]["mood"]})
    return out


# ── Write ──────────────────────────────────────────────────────────────────

def build():
    rng = random.Random(SEED)
    days = gen_days(rng)
    workouts = gen_workouts(rng, days)
    labs = gen_labs(rng)
    pgx = gen_pgx(rng)
    journal = gen_journal(days, workouts, labs)
    head = {"marker": MARKER, "generator": GENERATOR, "seed": SEED}
    return {
        "persona.json": {**head, "persona": PERSONA},
        "daily.json": {**head, "rows": days},
        "workouts.json": {**head, "workouts": workouts},
        "labs.json": {**head, "reports": labs},
        "pgx.json": {**head, **pgx},
        "journal.json": {**head, "pages": journal},
    }


GENERATED = ("persona.json", "daily.json", "workouts.json", "labs.json", "pgx.json", "journal.json")


def dump(obj) -> str:
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def write(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, obj in build().items():
        (out / name).write_text(dump(obj), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    write(args.out)
    print(f"wrote {len(GENERATED)} files to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
