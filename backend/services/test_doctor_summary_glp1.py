#!/usr/bin/env python3
"""The GLP-1 section of the doctor summary (HUD-454), with no database.

    .venv/bin/python backend/services/test_doctor_summary_glp1.py

The store is stubbed with synthetic rows; the real queries run against
Postgres in test_glp1_pg.py. What this pins: absent when tracking is off,
the shape and wording of what's returned, the person's weight unit, dates
and sources on every figure, and that only this person's id reaches the store.
"""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import doctor_summary as D  # noqa: E402
from backend.services import units as U  # noqa: E402
from backend.services.glp1 import store as G  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


TODAY = date(2026, 10, 11)
SEEN: list = []


def _reg(i, drug, dose, start, end=None):
    return {"id": i, "user_id": 1, "drug_id": drug, "custom_name": None, "compounded": False,
            "route": "injection", "dose_mg": dose, "entered_units": None, "concentration_mg_per_ml": None,
            "schedule": "weekly", "interval_days": None, "weekday": 2, "started_on": start, "ended_on": end}


REGS = [_reg(2, "wegovy", 1.0, date(2026, 8, 1)), _reg(1, "wegovy", 0.25, date(2026, 5, 1), date(2026, 7, 31))]


def _dose(i, reg, status, day):
    return {"id": i, "regimen_id": reg, "status": status, "local_date": day}


DOSES = [_dose(5, 2, "taken", date(2026, 10, 6)), _dose(4, 2, "late", date(2026, 9, 29)),
         _dose(3, 2, "missed", date(2026, 9, 22)), _dose(2, 1, "taken", date(2026, 7, 24)),
         _dose(1, 1, "taken", date(2026, 7, 17))]
SYMS = [{"local_date": date(2026, 10, 9), "symptom": "nausea", "severity": 2},
        {"local_date": date(2026, 10, 8), "symptom": "nausea", "severity": 3},
        {"local_date": date(2026, 10, 8), "symptom": "fatigue", "severity": 1},
        {"local_date": date(2026, 10, 7), "symptom": "headache", "severity": 0}]
PERIODS = [
    {"label": "Wegovy", "started_on": "2026-05-01", "ended_on": "2026-07-31", "weight_from": "2026-05-02",
     "weight_to": "2026-07-30", "weight_days": 89, "weight_start_kg": 100.0, "weight_end_kg": 95.0,
     "weight_change_kg": -5.0, "fat_mass_change_kg": -4.0, "fat_share_pct": 80},
    {"label": "Wegovy", "started_on": "2026-08-01", "ended_on": None, "weight_from": None, "weight_to": None,
     "weight_days": None, "weight_start_kg": None, "weight_end_kg": None, "weight_change_kg": None,
     "fat_mass_change_kg": None, "fat_share_pct": None},
]
HBA1C = {"first_dose": "2026-05-01",
         "before": {"date": "2026-03-01", "value": 6.1, "unit": "%"},
         "after": {"date": "2026-09-01", "value": 5.6, "unit": "%"}}


class Cur:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append((sql, list(params)))
        return Cur({"n": 2})


ON = {"v": True}


def install(unit="kg"):
    G.enabled = lambda conn, uid: SEEN.append(uid) or ON["v"]
    G.regimens = lambda conn, uid: SEEN.append(uid) or REGS
    G.doses = lambda conn, uid, *a, **k: SEEN.append(uid) or DOSES
    G.symptoms = lambda conn, uid, *a, **k: SEEN.append(uid) or SYMS
    G.series = lambda conn, uid, s, e: SEEN.append(uid) or {"periods": PERIODS, "hba1c": HBA1C}
    U.units_for = lambda conn, uid: {"units.body_weight": unit}


install()
ON["v"] = False
check("absent when tracking is off", D.load_glp1(Conn(), 1, TODAY) is None)

ON["v"] = True
conn = Conn()
out = D.load_glp1(conn, 1, TODAY)
check("regimens newest first, doses counted", [r["started_on"] for r in out["regimens"]] ==
      ["2026-08-01", "2026-05-01"] and out["regimens"][0]["doses_taken"] == 2
      and out["regimens"][0]["doses_missed"] == 1 and out["regimens"][0]["last_dose"] == "2026-10-06"
      and out["regimens"][1]["last_dose"] == "2026-07-24", out["regimens"])
check("the current regimen is open, the old one ended", out["regimens"][0]["ended_on"] is None
      and out["regimens"][1]["ended_on"] == "2026-07-31")
p = {x["started_on"]: x for x in out["periods"]}
check("period weight in kg with dates and source", p["2026-05-01"]["weight_start"] == "100.0 kg"
      and p["2026-05-01"]["weight_end"] == "95.0 kg" and p["2026-05-01"]["weight_change"] == "−5.0 kg"
      and p["2026-05-01"]["fat_mass_change"] == "−4.0 kg" and p["2026-05-01"]["weight_from"] == "2026-05-02"
      and p["2026-05-01"]["weight_to"] == "2026-07-30" and p["2026-05-01"]["source"] == "Withings", p)
check("a period with no weigh-ins has no figures and no source", p["2026-08-01"]["weight_change"] is None
      and p["2026-08-01"]["source"] is None)
check("symptoms count days, worst severity, last date; zero entries left out",
      [(s["symptom"], s["days"], s["worst"], s["last"]) for s in out["symptoms"]["items"]] ==
      [("nausea", 2, "severe", "2026-10-09"), ("fatigue", 1, "mild", "2026-10-08")], out["symptoms"])
check("symptom window is stated", out["symptoms"]["start"] == "2026-07-14" and out["symptoms"]["end"] == "2026-10-11"
      and out["symptoms"]["days"] == 90 and out["symptoms"]["days_logged"] == 2, out["symptoms"])
check("HbA1c before and after, each dated", out["hba1c"]["before"]["date"] == "2026-03-01"
      and out["hba1c"]["after"]["value"] == 5.6 and out["hba1c"]["first_dose"] == "2026-05-01"
      and out["hba1c"]["source"] == "Lab report", out["hba1c"])
check("the symptom count query is the person's", all("user_id = ?" in s and 1 in a for s, a in conn.sql), conn.sql)
check("only this person's id reached the store", set(SEEN) == {1}, set(SEEN))

install("lb")
out = D.load_glp1(Conn(), 1, TODAY)
p = {x["started_on"]: x for x in out["periods"]}["2026-05-01"]
check("weights follow the person's unit", p["weight_start"] == "220.5 lb" and p["weight_change"] == "−11.0 lb", p)

G.regimens = lambda conn, uid: []
G.doses = lambda conn, uid, *a, **k: []
empty = D.load_glp1(Conn(), 1, TODAY)
check("tracking on with nothing logged is an empty section, not absent",
      empty is not None and empty["regimens"] == [] and empty["periods"] == [] and empty["symptoms"] is None)

check("a zero change carries no sign", D._signed_weight(0.02, "kg") == "0.0 kg", D._signed_weight(0.02, "kg"))

# The keys load_glp1 reads must be the ones the real rules produce (the store is
# stubbed above, so a rename in rules.py would otherwise pass here).
from backend.services.glp1 import rules as R  # noqa: E402

days = [{"date": f"2026-09-{d:02d}", "protein_g_per_kg": None, "protein_g": None, "weight_kg": None,
         "under_floor": False, "_weight": 90.0 - d * 0.1, "_fat": 20.0 - d * 0.05, "_weighed_on": f"2026-09-{d:02d}"}
        for d in range(1, 11)]
real = R.periods([_reg(9, "wegovy", 1.0, date(2026, 9, 1))], days, date(2026, 9, 1), date(2026, 9, 10))[0]
need = {"label", "started_on", "ended_on", "weight_from", "weight_to", "weight_days", "weight_start_kg",
        "weight_end_kg", "weight_change_kg", "fat_mass_change_kg", "fat_share_pct"}
check("the period keys the section reads exist in the rules' output", need <= set(real), need - set(real))
real_h = R.hba1c_before_after([{"canonical_id": "hba1c", "value": 5.5, "unit": "%", "date": "2026-09-01"}],
                              date(2026, 8, 1))
check("the HbA1c keys exist in the rules' output", {"first_dose", "before", "after"} <= set(real_h)
      and {"date", "value", "unit"} <= set(real_h["after"]), real_h)

# A failing store is one section's error, not the page's: build() records it.
G.enabled = lambda conn, uid: True
G.regimens = lambda conn, uid: (_ for _ in ()).throw(RuntimeError("boom"))
val, err = D._safe("glp1", D.load_glp1, Conn(), 4242, TODAY)
check("a failing section comes back null with an error", val is None and err == "unavailable", (val, err))

ids = []
install()
G.enabled = lambda conn, uid: ids.append(uid) or True
G.regimens = lambda conn, uid: ids.append(uid) or REGS
G.doses = lambda conn, uid, *a, **k: ids.append(uid) or DOSES
G.symptoms = lambda conn, uid, *a, **k: ids.append(uid) or SYMS
G.series = lambda conn, uid, s, e: ids.append(uid) or {"periods": PERIODS, "hba1c": HBA1C}
c2 = Conn()
D.load_glp1(c2, 4242, TODAY)
check("a distinctive user id reaches every call", set(ids) == {4242} and all(4242 in a for _, a in c2.sql), (set(ids), c2.sql))

print("FAILED" if failures else "ok", len(failures) or "")
sys.exit(1 if failures else 0)
