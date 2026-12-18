#!/usr/bin/env python3
"""GLP-1 tracking's rules, with no database (HUD-140).

The catalog against the physician's table (criterion 3) and its warnings
(criterion 4), units to milligrams (5), bounds (security G6), local dates
and the next dose across DST (7), the static prompts (10), the daily series'
gaps (13), and that the migrations' CHECK lists match the code's.

    .venv/bin/python backend/services/glp1/test_glp1_rules.py
"""

from __future__ import annotations

import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.glp1 import catalog as C  # noqa: E402
from backend.services.glp1 import rules as R  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def refused(code, fn, *a, **k):
    try:
        fn(*a, **k)
    except R.Invalid as e:
        return e.code == code
    return False


TODAY = date(2026, 10, 11)

# docs/plans/hud-140-prebuild.md, "Catalog", row for row: id -> (route, interval, steps, max).
PHYSICIAN = {
    "wegovy_inj": ("injection", "weekly", [0.25, 0.5, 1, 1.7, 2.4, 7.2], 7.2),
    "wegovy_tab": ("oral", "daily", [1.5, 4, 9, 25], 25),
    "ozempic_inj": ("injection", "weekly", [0.25, 0.5, 1, 2], 2),
    "ozempic_tab": ("oral", "daily", [1.5, 4, 9], 9),
    "rybelsus": ("oral", "daily", [3, 7, 14], 14),
    "mounjaro": ("injection", "weekly", [2.5, 5, 7.5, 10, 12.5, 15], 15),
    "zepbound": ("injection", "weekly", [2.5, 5, 7.5, 10, 12.5, 15], 15),
    "foundayo": ("oral", "daily", [0.8, 2.5, 5.5, 9, 14.5, 17.2], 17.2),
    "victoza": ("injection", "daily", [0.6, 1.2, 1.8], 1.8),
    "saxenda": ("injection", "daily", [0.6, 1.2, 1.8, 2.4, 3], 3),
    "trulicity": ("injection", "weekly", [0.75, 1.5, 3, 4.5], 4.5),
}


def test_catalog_is_the_physicians_table():
    for id_, (route, sched, steps, mx) in PHYSICIAN.items():
        d = C.get(id_)
        check(f"{id_}: exactly its labeled steps, route, schedule and maximum",
              d is not None and list(d.steps_mg) == steps and d.routes == (route,) and d.schedule == sched
              and d.max_mg() == mx, d)
    check("plus compounded semaglutide, compounded tirzepatide and other, nothing else",
          set(C.IDS) == set(PHYSICIAN) | {"compounded_semaglutide", "compounded_tirzepatide", "other"}, C.IDS)
    cs = C.get("compounded_semaglutide")
    check("compounded semaglutide: injected max 7.2, oral 25, no steps",
          cs.max_mg("injection") == 7.2 and cs.max_mg("oral") == 25 and not cs.steps_mg and cs.compounded)
    check("compounded tirzepatide: injected max 15", C.get("compounded_tirzepatide").max_mg("injection") == 15)
    check("other: free-text name, no steps, no maximum",
          C.get("other").custom_name and not C.get("other").steps_mg and C.get("other").max_mg() is None)
    src = (ROOT / "backend/services/glp1/catalog.py").read_text()
    doc = src.split('"""')[1]
    check("decision 3's three items are cited in catalog.py",
          "Wegovy 7.2 mg" in doc and "Oral Wegovy" in doc and "Rybelsus 1.5 / 4 / 9 mg" in doc
          and "novo-pi.com" in doc and "uspl.lilly.com" in doc)
    check("the picker searches brand and generic names",
          {d.id for d in C.search("semaglutide")} >= {"wegovy_inj", "ozempic_inj", "ozempic_tab", "rybelsus"}
          and [d.id for d in C.search("rybelsus (uk")] == ["ozempic_tab"]
          and {d.id for d in C.search("ZEPBOUND")} == {"zepbound"} and len(C.search("")) == len(C.DRUGS))
    j = C.as_json(C.get("ozempic_inj"))
    check("catalog JSON shape", j["steps_mg"] == [0.25, 0.5, 1, 2] and j["max_mg"] == 2
          and j["route"] == "injection" and j["prescribing_info_url"].startswith("https://dailymed.nlm.nih.gov/"), j)


def test_warnings_keyed_by_catalog_id():
    w = C.warnings("ozempic_inj", "injection", 1.5)
    check("Ozempic 1.5 mg: the off-label warning, saved anyway",
          w == [{"code": "off_label_step", "catalog_id": "ozempic_inj", "label_region": "US",
                 "message": "Not a labeled step for Ozempic injection (0.25, 0.5, 1, 2 mg)."}], w)
    w = C.warnings("ozempic_inj", "injection", 3)
    check("Ozempic 3 mg: the maximum warning only",
          w == [{"code": "above_max", "catalog_id": "ozempic_inj", "label_region": "US",
                 "message": "Above the labeled maximum for Ozempic injection (2 mg)."}], w)
    check("a labeled step: no warning", C.warnings("ozempic_inj", "injection", 2) == [])
    check("1 mg is a step for Ozempic injection, not Ozempic tablets (keyed by id, not brand)",
          C.warnings("ozempic_inj", "injection", 1) == []
          and C.warnings("ozempic_tab", "oral", 1)[0]["catalog_id"] == "ozempic_tab")
    check("Wegovy 7.2 is labeled", C.warnings("wegovy_inj", "injection", 7.2) == [])
    check("compounded semaglutide 5 mg injected: no step check",
          C.warnings("compounded_semaglutide", "injection", 5) == [])
    w = C.warnings("compounded_semaglutide", "injection", 8)
    check("compounded semaglutide 8 mg injected: above the molecule's maximum",
          w and w[0]["code"] == "above_max" and "(7.2 mg)" in w[0]["message"], w)
    check("compounded semaglutide 8 mg oral: under the oral maximum",
          C.warnings("compounded_semaglutide", "oral", 8) == [])
    check("other / investigational: never warned", C.warnings("other", "injection", 99) == [])


def _reg(**kw):
    body = {"drug_id": "ozempic_inj", "dose_mg": 1, "started_on": "2026-10-05"}
    body.update(kw)
    return R.regimen_input(body, TODAY)


def test_regimen_input_and_units():
    r = _reg(dose_mg=None, entered_units=20, concentration_mg_per_ml=2.5, drug_id="compounded_semaglutide",
             route="injection", schedule="weekly")
    check("20 units at 2.5 mg/mL is 0.5 mg, with units and concentration kept",
          r.dose_mg == 0.5 and r.entered_units == 20 and r.concentration_mg_per_ml == 2.5, r)
    check("units without a concentration don't save",
          refused("units_need_concentration", _reg, dose_mg=None, entered_units=20))
    check("a concentration without units doesn't save",
          refused("units_need_concentration", _reg, concentration_mg_per_ml=2.5))
    check("units on an oral medicine are refused",
          refused("invalid_units", _reg, drug_id="rybelsus", entered_units=20, concentration_mg_per_ml=2.5))
    check("units over 100 refused", refused("invalid_units", _reg, entered_units=101, concentration_mg_per_ml=1))
    check("concentration 0 refused", refused("invalid_concentration", _reg, entered_units=10,
                                             concentration_mg_per_ml=0))
    check("concentration over 100 refused", refused("invalid_concentration", _reg, entered_units=10,
                                                    concentration_mg_per_ml=100.5))
    for bad in (0, -1, 100.01, "x", True, float("nan")):
        check(f"dose {bad!r} refused", refused("invalid_dose", _reg, dose_mg=bad))
    check("dose 100 accepted", _reg(dose_mg=100).dose_mg == 100)
    check("an unknown drug_id is refused", refused("invalid_drug", _reg, drug_id="ozempic"))
    check("a drug_id that isn't a string is refused", refused("invalid_drug", _reg, drug_id=["ozempic_inj"]))
    check("route must match the catalog", refused("invalid_route", _reg, route="oral"))
    check("compounded needs a route", refused("invalid_route", _reg, drug_id="compounded_semaglutide",
                                              schedule="weekly"))
    check("compounded needs a schedule", refused("invalid_schedule", _reg, drug_id="compounded_tirzepatide"))
    check("other needs a name", refused("invalid_name", _reg, drug_id="other", route="oral", schedule="daily"))
    check("a name over 80 characters is refused",
          refused("invalid_name", _reg, drug_id="other", route="oral", schedule="daily", custom_name="x" * 81))
    r = _reg(drug_id="other", route="oral", schedule="daily", custom_name=" Retatru\x00tide\x1b ")
    check("control characters stripped from the name", r.custom_name == "Retatrutide", r.custom_name)
    check("a custom name on a catalog drug is dropped", _reg(custom_name="mine").custom_name is None)
    check("every_n_days needs 1-30", refused("invalid_schedule", _reg, schedule="every_n_days", interval_days=31)
          and refused("invalid_schedule", _reg, schedule="every_n_days", interval_days=0)
          and _reg(schedule="every_n_days", interval_days=30).interval_days == 30)
    check("weekly defaults to the start day's weekday", _reg().weekday == date(2026, 10, 5).weekday() == 0)
    check("weekday 7 refused", refused("invalid_schedule", _reg, weekday=7))
    check("a start before 2000 refused", refused("invalid_date", _reg, started_on="1999-12-31"))
    check("a start two days ahead refused", refused("invalid_date", _reg, started_on="2026-10-13"))
    check("tomorrow allowed (time zones)", _reg(started_on="2026-10-12").started_on == date(2026, 10, 12))


def test_dose_input_and_local_dates():
    d = R.dose_input({"status": "taken", "taken_at": "2026-10-05T23:30:00", "tz": "America/New_York"},
                     "injection", None, TODAY)
    check("23:30 in New York keeps that day (stored as the local date)",
          d.local_date == date(2026, 10, 5) and d.taken_at.astimezone(timezone.utc).day == 6, d)
    d2 = R.dose_input({"taken_at": "2026-10-06T03:30:00+00:00", "tz": "America/New_York"}, "injection", None, TODAY)
    check("the same instant given in UTC is the same New York day", d2.local_date == date(2026, 10, 5))
    later = date(2026, 11, 5)
    ny = R.dose_input({"status": "taken", "taken_at": "2026-11-01T23:30:00", "tz": "America/New_York"},
                      "injection", None, later)
    check("23:30 on New York's clock-change night (Nov 1) is Nov 1, at -05:00 after the change",
          ny.local_date == date(2026, 11, 1) and ny.taken_at.utcoffset() == timedelta(hours=-5)
          and ny.taken_at.astimezone(timezone.utc) == datetime(2026, 11, 2, 4, 30, tzinfo=timezone.utc), ny)
    ln = R.dose_input({"status": "late", "taken_at": "2026-10-25T23:30:00", "tz": "Europe/London"},
                      "injection", None, later)
    check("23:30 on London's clock-change night (Oct 25) is Oct 25, in GMT",
          ln.local_date == date(2026, 10, 25) and ln.taken_at.utcoffset() == timedelta(0) and ln.status == "late", ln)
    ny_from_london = R.local_date_of(ny.taken_at.astimezone(__import__("zoneinfo").ZoneInfo("Europe/London")),
                                     "America/New_York")
    check("…and read from London it stays Nov 1", ny_from_london == date(2026, 11, 1))
    nd = R.next_due("weekly", date(2026, 10, 25), None, 6, date(2026, 10, 25))
    check("weekly Sunday dose on Oct 25 (London change) and Nov 1 (New York change): next Sundays",
          nd == date(2026, 11, 1) and R.next_due("weekly", date(2026, 10, 25), None, 6, nd) == date(2026, 11, 8))
    m = R.dose_input({"status": "missed", "local_date": "2026-10-05"}, "injection", "Europe/London", TODAY)
    check("a missed dose saves without a time", m.taken_at is None and m.local_date == date(2026, 10, 5))
    check("a missed dose with a time is refused",
          refused("invalid_status", R.dose_input, {"status": "missed", "taken_at": "2026-10-05T10:00:00",
                                                   "local_date": "2026-10-05"}, "injection", "UTC", TODAY))
    check("a bad zone is refused", refused("invalid_tz", R.dose_input,
                                           {"taken_at": "2026-10-05T10:00:00", "tz": "Mars/Base"},
                                           "injection", None, TODAY))
    check("a path in the zone is refused", refused("invalid_tz", R.dose_input,
                                                   {"taken_at": "2026-10-05T10:00:00", "tz": "../../etc/passwd"},
                                                   "injection", None, TODAY))
    check("a site on an oral dose is refused",
          refused("invalid_site", R.dose_input, {"taken_at": "2026-10-05T10:00", "site": "thigh_left"},
                  "oral", "UTC", TODAY))
    check("an unknown site is refused",
          refused("invalid_site", R.dose_input, {"taken_at": "2026-10-05T10:00", "site": "left"},
                  "injection", "UTC", TODAY))
    check("a note over 500 characters is refused",
          refused("invalid_note", R.dose_input, {"taken_at": "2026-10-05T10:00", "note": "x" * 501},
                  "injection", "UTC", TODAY))
    check("a dose in 1999 is refused", refused("invalid_date", R.dose_input, {"taken_at": "1999-01-01T10:00"},
                                               "injection", "UTC", TODAY))
    check("a client id must be a UUID", refused("invalid_client_id", R.client_uuid, "1; drop table"))
    check("no client id: one is made", len(R.client_uuid(None)) == 36)


def test_next_due():
    # Weekly on Monday. US DST ends Sunday Nov 1 2026; UK Oct 25.
    reg = {"id": 1, "schedule": "weekly", "started_on": date(2026, 10, 5), "interval_days": None, "weekday": 0}
    check("before any dose, starting on the injection day: that day",
          R.next_due("weekly", date(2026, 10, 5), None, 0, None) == date(2026, 10, 5))
    nd = R.next_due("weekly", date(2026, 10, 7), None, 6, None)
    check("start Wednesday, inject Sundays: the first dose is due that Sunday (P1)",
          date(2026, 10, 7).weekday() == 2 and nd == date(2026, 10, 11) and nd.weekday() == 6, nd)
    reg_ws = {"id": 5, "schedule": "weekly", "started_on": date(2026, 10, 7), "interval_days": None, "weekday": 6}
    n = R.next_dose(reg_ws, [], date(2026, 10, 8))
    check("…and after a Change dose (a new regimen with no doses yet) the same",
          n["date"] == "2026-10-11" and n["days_until"] == 3 and n["last_dose"] is None, n)
    check("daily before any dose: the start date", R.next_due("daily", date(2026, 10, 7), None, None, None)
          == date(2026, 10, 7))
    nd = R.next_due("weekly", date(2026, 10, 5), None, 0, date(2026, 10, 26))
    check("weekly keeps its weekday across DST (Oct 26 -> Nov 2, both Mondays)",
          nd == date(2026, 11, 2) and nd.weekday() == 0, nd)
    check("a late Tuesday dose: due the next Monday",
          R.next_due("weekly", date(2026, 10, 5), None, 0, date(2026, 10, 27)) == date(2026, 11, 2))
    check("daily: the next day", R.next_due("daily", date(2026, 10, 5), None, None, date(2026, 10, 31))
          == date(2026, 11, 1))
    check("every 10 days", R.next_due("every_n_days", date(2026, 10, 5), 10, None, date(2026, 10, 25))
          == date(2026, 11, 4))
    doses = [{"id": 1, "regimen_id": 1, "status": "taken", "local_date": date(2026, 10, 5),
              "taken_at": datetime(2026, 10, 6, 3, 30, tzinfo=timezone.utc), "dose_mg": 1.0},
             {"id": 2, "regimen_id": 1, "status": "missed", "local_date": date(2026, 10, 12),
              "taken_at": None, "dose_mg": 1.0}]
    n = R.next_dose(reg, doses, date(2026, 10, 12))
    check("a missed dose moves next due on; last dose is the last taken",
          n["date"] == "2026-10-19" and n["last_dose"] == {"local_date": "2026-10-05", "dose_mg": 1, "status": "taken"}
          and n["due_today"] is False and n["days_until"] == 7, n)
    n = R.next_dose(reg, doses[:1], date(2026, 10, 12))
    check("due today", n["due_today"] is True and n["days_until"] == 0, n)


def _sym(day, symptom, sev):
    return {"local_date": day, "symptom": symptom, "severity": sev}


def test_prompts():
    ids = lambda ps: [p["id"] for p in ps]  # noqa: E731
    none = {"insulin_or_sulfonylurea": False, "procedure_date": None}
    t = TODAY
    check("nothing logged: no prompts", R.prompts([], none, t) == [])
    a = R.prompts([_sym(t - timedelta(days=13), "abdominal_pain", 3)], none, t)
    check("severe abdominal pain 13 days ago: A, with its exact text",
          ids(a) == ["A"] and a[0]["text"] == "Severe abdominal pain can be serious. Contact a clinician promptly."
          and a[0]["until"] == t.isoformat(), a)
    check("…and gone on day 15", R.prompts([_sym(t - timedelta(days=14), "abdominal_pain", 3)], none, t) == [])
    check("moderate abdominal pain: no prompt", R.prompts([_sym(t, "abdominal_pain", 2)], none, t) == [])
    b = R.prompts([_sym(t, "vomiting", 3)], none, t)
    check("severe vomiting: B, with its exact text",
          ids(b) == ["B"] and b[0]["text"] == ("Vomiting or being unable to keep fluids down can be serious. "
                                               "Contact a clinician promptly."), b)
    check("mild vomiting one day: no prompt", R.prompts([_sym(t, "vomiting", 1)], none, t) == [])
    check("vomiting on 2 consecutive days: B",
          ids(R.prompts([_sym(t - timedelta(days=3), "vomiting", 1), _sym(t - timedelta(days=2), "vomiting", 1)],
                        none, t)) == ["B"])
    check("vomiting on 2 days apart: no prompt",
          R.prompts([_sym(t - timedelta(days=3), "vomiting", 1), _sym(t - timedelta(days=1), "vomiting", 1)],
                    none, t) == [])
    check("can't keep fluids down: B", ids(R.prompts([_sym(t, "cannot_keep_fluids_down", 3)], none, t)) == ["B"])
    check("vomiting 0 (none) never counts",
          R.prompts([_sym(t, "vomiting", 0), _sym(t - timedelta(days=1), "vomiting", 0)], none, t) == [])
    d = R.prompts([], {"insulin_or_sulfonylurea": True, "procedure_date": None}, t)
    check("insulin or sulfonylurea: D, with the prebuild's wording",
          ids(d) == ["D"] and d[0]["text"] == ("Insulin or a sulfonylurea taken with a GLP-1 medicine can raise "
                                               "the chance of low blood sugar. Talk to your prescriber."), d)
    e = R.prompts([], {"insulin_or_sulfonylurea": False, "procedure_date": t}, t)
    check("a procedure today: E until that day",
          ids(e) == ["E"] and e[0]["until"] == t.isoformat() and e[0]["text"].startswith(
              "Tell the team doing your procedure that you take a GLP-1 medicine."), e)
    check("a procedure yesterday: no E",
          R.prompts([], {"insulin_or_sulfonylurea": False, "procedure_date": t - timedelta(days=1)}, t) == [])
    allp = R.prompts([_sym(t, "abdominal_pain", 3), _sym(t, "vomiting", 3)],
                     {"insulin_or_sulfonylurea": True, "procedure_date": t + timedelta(days=5)}, t)
    check("A, B, D, E in order; no C", ids(allp) == ["A", "B", "D", "E"])
    text = " ".join(p["text"] for p in allp) + R.PREGNANCY_NOTE
    check("no pancreatitis, dehydration or triage words",
          not re.search(r"pancreatitis|dehydrat|emergency|911|urgent", text, re.I))
    check("the pregnancy line is the prebuild's fixed text",
          R.PREGNANCY_NOTE == "If you're pregnant or trying to conceive, talk to your prescriber about this medicine.")
    check("no prompt mentions dose timing", not re.search(r"\b(dose|skip|delay|next)\b", text.replace(
        "GLP-1 medicine", ""), re.I))


def test_series_gaps_and_table():
    start, end = date(2026, 10, 1), date(2026, 10, 10)
    food = {date(2026, 10, 2): {"calories": 2000, "protein": 100, "alcohol": None},
            date(2026, 10, 9): {"calories": 1800, "protein": 140, "alcohol": 2}}
    weigh = [{"date": date(2026, 9, 26), "weight": 100.0, "fat_ratio": 20.0},
             {"date": date(2026, 10, 2), "weight": 98.0, "fat_ratio": None}]
    days = R.build_days(start, end, food, weigh, {date(2026, 10, 3): 51}, None)
    by = {d["date"]: d for d in days}
    check("a day without food entries is null, never 0",
          by["2026-10-01"]["calories"] is None and by["2026-10-01"]["protein_g"] is None
          and by["2026-10-01"]["alcohol_drinks"] is None)
    check("a logged day without drinks is 0 drinks", by["2026-10-02"]["alcohol_drinks"] == 0)
    check("weight: 7-day mean of weigh-ins ending that day",
          by["2026-10-02"]["weight_kg"] == 99.0 and by["2026-10-01"]["weight_kg"] == 100.0, by["2026-10-02"])
    check("fat mass = weight x body fat %, mean over readings with one",
          by["2026-10-02"]["fat_mass_kg"] == 20.0 and by["2026-10-02"]["fat_free_mass_kg"] == 80.0)
    check("no weigh-in in the prior 7 days: weight is a gap", by["2026-10-09"]["weight_kg"] is None
          and by["2026-10-09"]["protein_g_per_kg"] is None)
    check("resting HR: a gap where there is none", by["2026-10-03"]["resting_hr"] == 51
          and by["2026-10-04"]["resting_hr"] is None)
    check("g/kg and the floor on a day with both", by["2026-10-02"]["protein_g_per_kg"] == round(100 / 99, 2)
          and by["2026-10-02"]["under_floor"] is True and by["2026-10-02"]["floor_g"] == round(1.2 * 99))
    check("floor_g follows the weight: there without food, null without a weight",
          by["2026-10-01"]["floor_g"] == 120 and by["2026-10-09"]["floor_g"] is None)
    # N5: weigh-ins averaged per day before the 7-day mean.
    two = R.build_days(date(2026, 10, 2), date(2026, 10, 2), {}, [
        {"date": date(2026, 9, 26), "weight": 100.0, "fat_ratio": None},
        {"date": date(2026, 10, 2), "weight": 98.0, "fat_ratio": None},
        {"date": date(2026, 10, 2), "weight": 96.0, "fat_ratio": None}], {}, None)
    check("two weigh-ins on one day count as one day in the 7-day mean (98.5, not 98.0)",
          two[0]["weight_kg"] == 98.5, two[0]["weight_kg"])
    # N2: one weight for the floor and the count: each day's own 7-day mean.
    loss = R.build_days(date(2026, 10, 1), date(2026, 10, 20),
                        {date(2026, 10, 1): {"calories": 1, "protein": 115, "alcohol": None},
                         date(2026, 10, 20): {"calories": 1, "protein": 115, "alcohol": None}},
                        [{"date": date(2026, 10, 1), "weight": 100.0, "fat_ratio": None},
                         {"date": date(2026, 10, 20), "weight": 90.0, "fat_ratio": None}], {}, None)
    first, last = loss[0], loss[-1]
    check("each day's floor and under-floor use that day's 7-day mean",
          first["floor_g"] == 120 and first["under_floor"] is True
          and last["floor_g"] == 108 and last["under_floor"] is False, (first, last))
    f = R.protein_floor(loss)
    check("the caption's floor is the last day with a weight, the same weight",
          f["as_of"] == "2026-10-20" and f["grams"] == last["floor_g"] and f["weight_kg"] == 90.0
          and f["weighed_on"] == "2026-10-20" and f["basis"] == "7_day_mean", f)
    # N4: a day with only part of its food logged is a logged day, under the floor.
    part = R.build_days(date(2026, 10, 2), date(2026, 10, 2),
                        {date(2026, 10, 2): {"calories": 300, "protein": 20, "alcohol": None}},
                        [{"date": date(2026, 10, 2), "weight": 90.0, "fat_ratio": None}], {}, None)
    check("a partly logged day (breakfast only) counts as under the floor",
          part[0]["under_floor"] is True and part[0]["protein_g"] == 20, part[0])
    part_p = R.periods([{"id": 9, "drug_id": "mounjaro", "custom_name": None, "dose_mg": 5.0, "schedule": "weekly",
                         "started_on": date(2026, 10, 2), "ended_on": None}], part, date(2026, 10, 2),
                       date(2026, 10, 2))[0]
    check("…and in the table", part_p["days_logged"] == 1 and part_p["days_under_floor"] == 1, part_p)
    regs = [{"id": 1, "drug_id": "ozempic_inj", "custom_name": None, "dose_mg": 0.5, "schedule": "weekly",
             "started_on": date(2026, 9, 1), "ended_on": date(2026, 10, 4)},
            {"id": 2, "drug_id": "ozempic_inj", "custom_name": None, "dose_mg": 1.0, "schedule": "weekly",
             "started_on": date(2026, 10, 5), "ended_on": None},
            {"id": 3, "drug_id": "rybelsus", "custom_name": None, "dose_mg": 3.0, "schedule": "daily",
             "started_on": date(2026, 10, 6), "ended_on": None}]
    m = R.markers(regs, start, end)
    check("a dose change is marked '0.5 → 1 mg'; a new drug starts its own series at '3 mg'",
          [(x["label"], x["kind"], x["series"]) for x in m]
          == [("0.5 → 1 mg", "change", "ozempic_inj"), ("3 mg", "start", "rybelsus")], m)
    doses = [{"id": 1, "regimen_id": 2, "status": "taken", "local_date": date(2026, 10, 5)},
             {"id": 2, "regimen_id": 3, "status": "taken", "local_date": date(2026, 10, 6)},
             {"id": 3, "regimen_id": 2, "status": "missed", "local_date": date(2026, 10, 12)}]
    inj = R.injection_days(regs, doses, start, end)
    check("injection-day ticks for weekly regimens only, taken doses only",
          [x["date"] for x in inj] == ["2026-10-05"], inj)
    p = {x["regimen_id"]: x for x in R.periods(regs, days, start, end)}
    check("the table clips each regimen to the range and counts gaps",
          p[1]["days"] == 4 and p[1]["days_logged"] == 1 and p[1]["days_averaged"] == 1
          and p[1]["days_no_food"] == 3
          and p[2]["days"] == 6 and p[2]["avg_protein_g_per_kg"] is None
          and p[2]["days_no_weight"] == 2 and p[1]["days_under_floor"] == 1, p)
    check("days_logged counts food days without a weigh-in (N1); the average uses days_averaged",
          p[2]["days_logged"] == 1 and p[2]["days_averaged"] == 0, p[2])


def test_floor_and_adjusted_weight():
    days = R.build_days(date(2026, 8, 14), date(2026, 8, 16), {},
                        [{"date": date(2026, 8, 14), "weight": 75.0, "fat_ratio": None}], {}, None)
    f = R.protein_floor(days)
    check("1.2 g/kg at the 7-day mean, named with its last weigh-in",
          f == {"g_per_kg": 1.2, "grams": 90, "weight_kg": 75.0, "weighed_on": "2026-08-14",
                "as_of": "2026-08-16", "basis": "7_day_mean", "adjusted": False, "actual_weight_kg": 75.0}, f)
    w, adj = R.adjusted_weight(120.0, 175)
    ref = 25 * 1.75 * 1.75
    check("BMI 39 with a height: adjusted body weight", adj and w == round(ref + 0.4 * (120 - ref), 1), w)
    w, adj = R.adjusted_weight(80.0, 175)
    check("BMI 26 is adjusted too (from 25 up, N3)", adj and w == round(ref + 0.4 * (80 - ref), 1), w)
    check("BMI 25 or under: the scale weight", R.adjusted_weight(ref, 175) == (ref, False)
          and R.adjusted_weight(70.0, 175) == (70.0, False))
    # No step: just above and just below any BMI give weights within a gram.
    steps = [R.adjusted_weight(25 * 1.75 * 1.75 * k, 175)[0] for k in (0.999, 1.001, 1.199, 1.201)]
    check("no step at BMI 25 or BMI 30", abs(steps[1] - steps[0]) < 0.2 and abs(steps[3] - steps[2]) < 0.2, steps)
    check("no height: the scale weight", R.adjusted_weight(120.0, None) == (120.0, False))
    check("no weight in the range: no floor",
          R.protein_floor(R.build_days(date(2026, 8, 1), date(2026, 8, 2), {}, [], {}, 180)) is None)


def test_range_bounds():
    check("default range: 90 days to today", R.parse_range(None, None, TODAY) == (TODAY - timedelta(days=89), TODAY))
    check("3 years is the most", refused("invalid_range", R.parse_range, "2023-01-01", "2026-10-11", TODAY))
    check("from after to refused", refused("invalid_range", R.parse_range, "2026-10-10", "2026-10-01", TODAY))


def test_migrations_match_the_code():
    m197 = (ROOT / "backend/migrations/m197_glp1_regimens_doses.py").read_text()
    m198 = (ROOT / "backend/migrations/m198_glp1_symptoms_context.py").read_text()
    sys.path.insert(0, str(ROOT / "backend/migrations"))
    import m197_glp1_regimens_doses as A
    import m198_glp1_symptoms_context as B
    check("m197's sites are the code's", tuple(A.SITES) == R.SITES)
    check("m198's symptoms are the code's", tuple(B.SYMPTOMS) == R.SYMPTOMS)
    check("statuses, routes and schedules are CHECKed",
          "'taken', 'late', 'missed'" in m197 and "'injection', 'oral'" in m197
          and "'weekly', 'daily', 'every_n_days'" in m197)
    check("context kinds: no pregnancy, nothing kept as off",
          "pregnancy" not in m198.split('"""')[2] and "active" not in m198.split('"""')[2]
          and "'insulin_or_sulfonylurea', 'procedure'" in m198)
    check("bounds are the rules' (dose, units, concentration, interval, name, note)",
          "dose_mg <= 100" in m197 and "entered_units <= 100" in m197 and "concentration_mg_per_ml <= 100" in m197
          and "BETWEEN 1 AND 30" in m197 and "BETWEEN 1 AND 80" in m197 and "<= 500" in m197)
    check("double tap: unique (user_id, client_id); one open regimen per drug",
          "UNIQUE (user_id, client_id)" in m197 and "WHERE ended_on IS NULL" in m197)
    check("numbered in the claimed range", A.MIGRATION_VERSION == 197 and B.MIGRATION_VERSION == 198)

def test_hrv_source_fallback():
    d1, d2 = date(2026, 10, 1), date(2026, 10, 2)
    src, got = R.hrv_choice({d1: 44.0}, {d1: 70.0, d2: 72.0})
    check("Oura first: any Oura reading in range wins, Apple's days unused (never mixed)",
          src == "oura" and got == {d1: 44.0}, (src, got))
    src, got = R.hrv_choice({}, {d2: 72.0})
    check("no Oura: Apple Health", src == "apple_health" and got == {d2: 72.0}, (src, got))
    src, got = R.hrv_choice({d1: None}, {})
    check("neither: no source, no values", src is None and got == {}, (src, got))
    days = R.build_days(d1, date(2026, 10, 3), {}, [], {}, None, {d2: 61.6})
    check("HRV per day, a gap where there is none (never 0)",
          [d["hrv_ms"] for d in days] == [None, 62, None], [d["hrv_ms"] for d in days])
    check("build_days without an hrv argument still works",
          R.build_days(d1, d1, {}, [], {}, None)[0]["hrv_ms"] is None)


def _weigh(day, w, fr=None):
    return {"date": day, "weight": w, "fat_ratio": fr}


def test_period_headline():
    reg = [{"id": 1, "drug_id": "ozempic_inj", "custom_name": None, "dose_mg": 1.0, "schedule": "weekly",
            "started_on": date(2026, 9, 1), "ended_on": date(2026, 10, 6)}]
    start, end = date(2026, 9, 1), date(2026, 10, 6)
    # 100 kg at 30% fat (30 kg) -> 96.9 kg at 28.69% (27.8 kg): -3.1 kg, -2.2 kg fat.
    weigh = [_weigh(date(2026, 9, 1), 100.0, 30.0), _weigh(date(2026, 10, 6), 96.9, 27.8 / 96.9 * 100)]
    days = R.build_days(start, end, {}, weigh, {}, None)
    p = R.periods(reg, days, start, end)[0]
    # Oct 6's 7-day mean is the Oct 6 reading alone (Sep 1 is out of its window).
    check("change between the 7-day means at the first and last weighed day",
          p["weight_change_kg"] == -3.1 and p["weight_from"] == "2026-09-01"
          and p["weight_days"] == 35, p)
    check("fat share of the change", p["fat_mass_change_kg"] == -2.2 and p["fat_share_pct"] == 71, p)
    check("the source is named", p["body_source"] == "withings", p)
    # The first day after Sep 1 inside the 7-day window still averages Sep 1.
    check("ends are 7-day means, not single readings",
          days[3]["weight_kg"] == 100.0 and p["weight_end_kg"] == 96.9, (days[3], p))

    no_fat_end = [_weigh(date(2026, 9, 1), 100.0, 30.0), _weigh(date(2026, 10, 6), 96.9, None)]
    p = R.periods(reg, R.build_days(start, end, {}, no_fat_end, {}, None), start, end)[0]
    check("no body-fat reading at one end: weight change kept, fat share omitted",
          p["weight_change_kg"] == -3.1 and p["fat_share_pct"] is None and p["fat_mass_change_kg"] is None, p)
    no_fat_start = [_weigh(date(2026, 9, 1), 100.0, None), _weigh(date(2026, 10, 6), 96.9, 28.0)]
    p = R.periods(reg, R.build_days(start, end, {}, no_fat_start, {}, None), start, end)[0]
    check("no body-fat reading at the start: fat share omitted", p["fat_share_pct"] is None, p)

    opposite = [_weigh(date(2026, 9, 1), 100.0, 30.0), _weigh(date(2026, 10, 6), 99.0, 32.0)]
    p = R.periods(reg, R.build_days(start, end, {}, opposite, {}, None), start, end)[0]
    check("weight down, fat mass up: no share (it would be negative)",
          p["weight_change_kg"] == -1.0 and p["fat_share_pct"] is None and p["fat_mass_change_kg"] == 1.7, p)
    flat = [_weigh(date(2026, 9, 1), 100.0, 30.0), _weigh(date(2026, 10, 6), 100.0, 29.0)]
    p = R.periods(reg, R.build_days(start, end, {}, flat, {}, None), start, end)[0]
    check("no change in weight: no share (nothing to divide)",
          p["weight_change_kg"] == 0.0 and p["fat_share_pct"] is None, p)

    # 100 kg / 30 kg fat -> 97 kg / 26 kg fat: fat fell 4 kg on a 3 kg loss (133%).
    over = [_weigh(date(2026, 9, 1), 100.0, 30.0), _weigh(date(2026, 10, 6), 97.0, 26.0 / 97.0 * 100)]
    p = R.periods(reg, R.build_days(start, end, {}, over, {}, None), start, end)[0]
    check("fat moved more than weight: no share (it would exceed 100%)",
          p["weight_change_kg"] == -3.0 and p["fat_share_pct"] is None, p)
    small = [_weigh(date(2026, 9, 1), 100.0, 30.0), _weigh(date(2026, 10, 6), 99.0, 29.5 / 99.0 * 100)]
    p = R.periods(reg, R.build_days(start, end, {}, small, {}, None), start, end)[0]
    check("weight moved under 1.5 kg: no share (scale body fat is mostly noise)",
          p["weight_change_kg"] == -1.0 and p["fat_share_pct"] is None, p)

    one = [_weigh(date(2026, 9, 20), 98.0, 30.0)]
    days = R.build_days(start, end, {}, one, {}, None)
    p = R.periods(reg, days, start, end)[0]
    check("one weigh-in fills 7 days of means but is no change: no headline",
          p["weight_change_kg"] is None and p["fat_share_pct"] is None, p)
    p = R.periods(reg, R.build_days(start, end, {}, [], {}, None), start, end)[0]
    check("no weigh-in: no headline at all",
          p["weight_change_kg"] is None and p["weight_days"] is None and p["body_source"] is None, p)


def test_labs_against_dose_periods():
    from datetime import date as D
    r = R.lab_row("2026-03-01T00:00:00", "hba1c", "HbA1c", 5.9, "%", 4.0, 5.6, None)
    check("a lab keeps its own reference range and a date-only day",
          r["date"] == "2026-03-01" and r["reference_low"] == 4.0 and r["reference_high"] == 5.6, r)
    r = R.lab_row("2026-03-01", "alt", "ALT", 30, "U/L", None, 40, "<=")
    check("a bound the lab didn't print is null, never a guess",
          r["reference_low"] is None and r["reference_high"] == 40.0 and r["range_comparator"] == "<=", r)
    check("only HbA1c, glucose, lipids and ALT are read",
          set(R.LAB_IDS) == {"hba1c", "glucose", "ldl_cholesterol", "triglycerides", "alt"}, R.LAB_IDS)

    def a1c(d, v):
        return R.lab_row(d, "hba1c", "HbA1c", v, "%", 4.0, 5.6, None)
    labs = [a1c("2026-01-10", 6.1), a1c("2026-03-01", 5.9), a1c("2026-08-01", 5.4),
            R.lab_row("2026-08-01", "glucose", "Glucose", 90, "mg/dL", 70, 99, None)]
    out = R.hba1c_before_after(labs, D(2026, 4, 1))
    check("HbA1c: the latest result before the first dose, the latest after",
          out["before"]["value"] == 5.9 and out["after"]["value"] == 5.4, out)
    out = R.hba1c_before_after(labs, D(2026, 9, 1))
    check("HbA1c: no result after the first dose leaves 'after' empty", out["after"] is None, out)
    check("HbA1c: no first dose, no comparison", R.hba1c_before_after(labs, None) is None)
    check("HbA1c: no HbA1c results, no comparison",
          R.hba1c_before_after(labs[3:], D(2026, 4, 1)) is None)
    out = R.hba1c_before_after(labs, D(2026, 3, 1))
    check("HbA1c drawn on the day of the first dose counts as before", out["before"]["value"] == 5.9, out)


def test_labs_follow_the_persons_units():
    from backend.services import lab_units
    labs = [R.lab_row("2026-03-01", "hba1c", "HbA1c", 38, "mmol/mol", None, None, None),
            R.lab_row("2026-03-01", "alt", "ALT", 22, "U/L", None, 40, "<=")]
    us = R.convert_labs(labs, "us", lab_units)
    check("US units: HbA1c converts to % with its unit", us[0]["unit"] == "%" and 5.4 < us[0]["value"] < 5.8, us[0])
    check("an analyte that never converts is untouched, comparator kept",
          us[1]["value"] == 22 and us[1]["unit"] == "U/L" and us[1]["reference_high"] == 40
          and us[1]["range_comparator"] == "<=", us[1])
    si = R.convert_labs(labs, "si", lab_units)
    check("SI: nothing changes", si == labs, si)
    check("the input is untouched", labs[0]["unit"] == "mmol/mol" and labs[0]["value"] == 38)
    check("dates and names survive conversion", us[0]["date"] == "2026-03-01" and us[0]["name"] == "HbA1c")


def test_dose_day_grid():
    d = date(2026, 9, 1)

    def day(i):
        return d + timedelta(days=i)

    doses = [day(0), day(7), day(14)]
    # Severity 2 on day 1 after each of three doses; severity 0 logged once on day 2.
    syms = [{"date": day(1), "symptom": "nausea", "severity": 2},
            {"date": day(8), "symptom": "nausea", "severity": 3},
            {"date": day(15), "symptom": "nausea", "severity": 1},
            {"date": day(2), "symptom": "nausea", "severity": 0},
            {"date": day(9), "symptom": "vomiting", "severity": 1}]
    food = {day(0): {"calories": 2000.0, "protein": 100.0}, day(7): {"calories": 1800.0, "protein": 90.0},
            day(14): {"calories": 1600.0, "protein": 80.0}, day(3): {"calories": 1000.0, "protein": None}}
    g = R.dose_day_grid(doses, syms, food, day(0), day(20))
    n = next(r for r in g["symptoms"] if r["symptom"] == "nausea")["cells"]
    check("a symptom's cell is the mean of its entries at that offset, with its n",
          n[1] == {"n": 3, "value": 2.0}, n[1])
    check("below the minimum n the cell is empty but still carries its n",
          n[2] == {"n": 1, "value": None}, n[2])
    check("a logged 0 counts in n; a day with no entry does not", n[0] == {"n": 0, "value": None}
          and n[3]["n"] == 0, (n[0], n[3]))
    check("symptoms keep the form's order and unlogged ones have no row",
          [r["symptom"] for r in g["symptoms"]] == ["nausea", "vomiting"], g["symptoms"])
    check("calories: mean per offset with n, empty under the minimum",
          g["calories"][0] == {"n": 3, "value": 1800.0} and g["calories"][3] == {"n": 1, "value": None}, g["calories"])
    check("protein skips a day with null protein", g["protein"][3]["n"] == 0 and g["protein"][0]["value"] == 90.0)
    check("shape: seven columns, the minimum is reported", g["days"] == 7 and g["min_n"] == R.GRID_MIN_N
          and len(g["calories"]) == 7)
    # A skipped dose: days 7+ after the last dose have no offset, and days before the first dose neither.
    g2 = R.dose_day_grid([day(5)], [{"date": day(2), "symptom": "nausea", "severity": 3},
                                    {"date": day(13), "symptom": "nausea", "severity": 3}], {}, day(0), day(20))
    check("days before the first dose or seven or more after the last count nowhere", g2["symptoms"] == [], g2)
    # Out-of-range entries are ignored; the dose before the window still anchors it.
    g3 = R.dose_day_grid([day(0)], [{"date": day(1), "symptom": "nausea", "severity": 2}] * 3,
                         {}, day(1), day(3))
    check("a dose before the window anchors its days", g3["symptoms"][0]["cells"][1]["n"] == 3, g3)
    g4 = R.dose_day_grid([day(0)], [{"date": day(1), "symptom": "nausea", "severity": 2}] * 3, {}, day(2), day(3))
    check("entries outside the window are ignored", g4["symptoms"] == [], g4)
    check("no doses, no grid", R.dose_day_grid([], syms, food, day(0), day(20))["symptoms"] == [])
    # Boundaries: offset 6 is in, 7 is out; n of 2 is empty, 3 is not.
    s6 = [{"date": day(i), "symptom": "nausea", "severity": 1} for i in (6, 7)]
    g5 = R.dose_day_grid([day(0)], s6, {}, day(0), day(20))
    check("offset 6 is the last column; offset 7 counts nowhere",
          g5["symptoms"][0]["cells"][6]["n"] == 1 and sum(c["n"] for c in g5["symptoms"][0]["cells"]) == 1, g5)
    two = [{"date": day(1), "symptom": "nausea", "severity": 2}] * 2
    check("two entries stay empty at the minimum of three",
          R.dose_day_grid([day(0)], two, {}, day(0), day(5))["symptoms"][0]["cells"][1] == {"n": 2, "value": None})
    check("entries on the first and last day of the window both count",
          sum(c["n"] for c in R.dose_day_grid([day(0)], [{"date": day(1), "symptom": "nausea", "severity": 1},
                                                          {"date": day(3), "symptom": "nausea", "severity": 1}],
                                              {}, day(1), day(3))["symptoms"][0]["cells"]) == 2)
    check("a dose after the entry does not anchor it",
          R.dose_day_grid([day(5)], [{"date": day(1), "symptom": "nausea", "severity": 1}], {}, day(0), day(9))["symptoms"] == [])
    check("a symptom on the dose day is offset 0",
          R.dose_day_grid([day(0)], [{"date": day(0), "symptom": "nausea", "severity": 1}], {}, day(0), day(5))
          ["symptoms"][0]["cells"][0]["n"] == 1)
    # Partly logged days and today stay out of intake.
    f2 = {day(1): {"calories": 150.0, "protein": 5.0}, day(2): {"calories": 2000.0, "protein": 90.0},
          day(3): {"calories": 2000.0, "protein": 90.0}}
    g6 = R.dose_day_grid([day(0)], [], f2, day(0), day(3), today=day(3))
    check("a snack-only day and today are not intake days",
          [c["n"] for c in g6["calories"]] == [0, 0, 1, 0, 0, 0, 0], g6["calories"])
    check("the response shape is fixed: no coefficient anywhere",
          set(g6) == {"from", "to", "days", "min_n", "min_kcal", "symptoms", "calories", "protein"}
          and all(set(c) == {"n", "value"} for c in g6["calories"] + g6["protein"]))


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001 — a crash is a failure
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
