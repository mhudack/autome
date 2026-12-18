#!/usr/bin/env python3
"""The supplement stack's one write path (HUD-142).

services/supplement_stack.py is what the MCP tools (add_supplement,
update_supplement_dose, update_supplement_details, pause_supplement,
resume_supplement, stop_supplement, delete_supplement) and the app's
/api/supplements routes write through. This pins:

  bounds    name 120, notes 500, a dose above 0 and under its unit's ceiling,
            dates 2000-01-01..tomorrow, enums; refused, never clamped, and the
            error never quotes the input
  history   a dose change ends the current period the day before and opens a
            new one; only a correction dated the period's own start rewrites it
  current   pause / stop / resume move a supplement in and out of
            get_supplements' "current" (a period with no end_date)
  idempotent  a repeated add returns the stored period (created: false); a
            repeated change, pause, stop, resume or delete writes nothing
  scoping   another person's supplement id reads as not found, for every write
  one path  the MCP tools and the routes call the service and hold no SQL
            of their own; nothing here logs, and the MCP analytics event
            carries no name or dose

Runs on SQLite (the MCP development path the service also serves). The
Postgres path, the routes themselves and a concurrent double add are
backend/routers/test_supplements_pg.py.
"""

import ast
import asyncio
import json
import math
import os
import sqlite3
import sys
import tempfile
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("FULLDNA_SQL_ALLOW_SQLITE", "1")

from backend.services import supplement_stack as S  # noqa: E402

failures: list[str] = []
TODAY = date(2026, 10, 14)
A, B = 42, 43


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:400]}")
        failures.append(name)


def raises(exc, fn, *args, field=None, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc as e:
        return field is None or getattr(e, "field", None) == field
    return False


SCHEMA = """
CREATE TABLE supplement_definitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    user_email TEXT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'supplement',
    category TEXT, info_url TEXT, image_url TEXT, notes TEXT,
    active_ingredients TEXT, target_biomarkers TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at TIMESTAMP,
    UNIQUE (user_id, name)
);
CREATE UNIQUE INDEX idx_supdef_user_lower_name_unique ON supplement_definitions (user_id, lower(name));
CREATE TABLE supplement_periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    definition_id INTEGER NOT NULL REFERENCES supplement_definitions(id) ON DELETE CASCADE,
    brand TEXT, morning_dose TEXT, evening_dose TEXT, notes TEXT,
    start_date DATE, end_date DATE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    morning_amount DOUBLE PRECISION, evening_amount DOUBLE PRECISION,
    dose_unit TEXT, form TEXT, frequency TEXT, end_reason TEXT
);
"""

DB = os.path.join(tempfile.mkdtemp(prefix="supp-stack-"), "t.db")


def connect():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def setup_db():
    c = connect()
    c.executescript(SCHEMA)
    c.commit()
    c.close()


def q(sql, params=()):
    c = connect()
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


def run(fn, *args, **kwargs):
    c = connect()
    try:
        return fn(c, *args, **kwargs)
    finally:
        c.close()


def dose(**kw):
    return S.structured_dose(kw)


def add(uid, name, *, start=TODAY, end=None, notes=None, **dose_kw):
    period = dose(**dose_kw)
    period.update(start_date=start, end_date=end)
    return run(S.add, uid, name=name, period=period, today=TODAY, notes=notes)


# ─── Bounds (pure) ─────────────────────────────────────────────────────────

def test_names_and_text():
    check("a name is required", raises(S.SupplementInvalid, S.clean_name, None, field="name")
          and raises(S.SupplementInvalid, S.clean_name, "   ", field="name"))
    check("121 characters is refused", raises(S.SupplementInvalid, S.clean_name, "x" * 121, field="name"))
    check("120 is fine", S.clean_name("x" * 120) == "x" * 120)
    check("control and format characters are removed",
          S.clean_name("Vit\x00amin‮ D3\x1b") == "Vitamin D3", S.clean_name("Vit\x00amin‮ D3\x1b"))
    check("a name that isn't text is refused", raises(S.SupplementInvalid, S.clean_name, 12, field="name"))
    check("notes over 500 are refused",
          raises(S.SupplementInvalid, S.optional_text, "n" * 501, "notes", S.MAX_NOTES, field="notes"))
    check("500 is fine", S.optional_text("n" * 500, "notes", S.MAX_NOTES) == "n" * 500)
    try:
        S.clean_name("SECRET-" + "x" * 200)
    except S.SupplementInvalid as e:
        check("the error never quotes the input", "SECRET" not in str(e), str(e))


def test_doses():
    for bad, label in ((0, "zero"), (-1, "negative"), (float("nan"), "NaN"), (float("inf"), "infinity"),
                       (True, "a bool"), ("5000", "a string"), (0.0001, "below 0.001")):
        check(f"a dose that is {label} is refused",
              raises(S.SupplementInvalid, dose, dose_amount=bad, dose_unit="mg", field="dose_amount"))
    for unit, hi in S.UNIT_MAX.items():
        check(f"{unit}: its ceiling is accepted and just above it refused",
              dose(dose_amount=hi, dose_unit=unit)["morning_amount"] == hi
              and raises(S.SupplementInvalid, dose, dose_amount=hi * 1.01, dose_unit=unit, field="dose_amount"))
    check("an unknown unit is refused",
          raises(S.SupplementInvalid, dose, dose_amount=1, dose_unit="pinch", field="dose_unit"))
    check("an amount without a unit is refused",
          raises(S.SupplementInvalid, dose, dose_amount=1, field="dose_unit"))
    check("a unit without an amount is refused",
          raises(S.SupplementInvalid, dose, dose_unit="mg", field="dose_amount"))
    check("unit aliases", [S.normalize_unit(u) for u in ("µg", "ug", "iu", "Capsules", "tabs", "mL")]
          == ["mcg", "mcg", "IU", "capsule", "tablet", "ml"])
    for field, fn in (("timing", S.normalize_timing), ("form", S.normalize_form),
                      ("frequency", S.normalize_frequency)):
        check(f"{field} outside its enum is refused", raises(S.SupplementInvalid, fn, "hourly", field=field))
    check("enums are forgiving of case and spaces",
          S.normalize_timing("Morning and evening") == "morning_and_evening"
          and S.normalize_frequency("every-other-day") == "every_other_day")
    check("evening_amount needs timing morning_and_evening",
          raises(S.SupplementInvalid, dose, evening_amount=1, dose_unit="mg", field="evening_amount"))


def test_dose_text():
    check("5000 IU", dose(dose_amount=5000, dose_unit="IU")["morning_dose"] == "5000 IU")
    check("counted units take a plural", dose(dose_amount=2, dose_unit="capsules")["morning_dose"] == "2 capsules"
          and dose(dose_amount=1, dose_unit="capsule")["morning_dose"] == "1 capsule"
          and dose(dose_amount=2, dose_unit="gummy")["morning_dose"] == "2 gummies")
    check("no exponent, no trailing zeros", dose(dose_amount=0.5, dose_unit="mg")["morning_dose"] == "0.5 mg"
          and dose(dose_amount=20000, dose_unit="mg")["morning_dose"] == "20000 mg")
    d = dose(dose_amount=50000, dose_unit="IU", frequency="weekly")
    check("a non-daily frequency is in the text", d["morning_dose"] == "50000 IU, weekly", d)
    d = dose(dose_amount=200, dose_unit="mg", timing="evening")
    check("evening only", d["morning_dose"] is None and d["evening_dose"] == "200 mg"
          and d["evening_amount"] == 200 and d["morning_amount"] is None, d)
    d = dose(dose_amount=2, dose_unit="capsule", timing="morning_and_evening", evening_amount=1)
    check("morning and evening, different amounts",
          (d["morning_dose"], d["evening_dose"]) == ("2 capsules", "1 capsule"), d)
    d = dose()
    check("no dose at all is allowed and stores none",
          all(d[k] is None for k in ("morning_dose", "evening_dose", "morning_amount", "dose_unit")), d)


def test_dates():
    check("YYYY-MM-DD only", raises(S.SupplementInvalid, S.parse_date, "14/10/2026", "start_date", TODAY))
    check("before 2000 is refused", raises(S.SupplementInvalid, S.parse_date, "1999-12-31", "start_date", TODAY))
    check("2000-01-01 is fine", S.parse_date("2000-01-01", "start_date", TODAY) == date(2000, 1, 1))
    check("tomorrow is fine", S.parse_date((TODAY + timedelta(days=1)).isoformat(), "d", TODAY)
          == TODAY + timedelta(days=1))
    check("the day after is refused",
          raises(S.SupplementInvalid, S.parse_date, (TODAY + timedelta(days=2)).isoformat(), "d", TODAY))
    check("a number is refused", raises(S.SupplementInvalid, S.parse_date, 20261014, "d", TODAY))


# ─── Adding ────────────────────────────────────────────────────────────────

IDS: dict = {}


def test_add():
    out = add(A, "Vitamin D3", dose_amount=5000, dose_unit="IU", form="softgel", brand="Thorne",
              notes="with breakfast")
    IDS["d3"] = out["id"]
    cur = out["current_period"]
    check("created, new, current", out["created"] and out["new_supplement"] and out["is_current"], out)
    check("the dose as values and as text",
          (cur["morning_amount"], cur["dose_unit"], cur["form"], cur["frequency"], cur["morning_dose"],
           cur["timing"]) == (5000, "IU", "softgel", "daily", "5000 IU", "morning"), cur)
    check("dated today, open", cur["start_date"] == TODAY.isoformat() and cur["end_date"] is None, cur)
    check("notes on the period and the new definition", cur["notes"] == "with breakfast"
          and out["notes"] == "with breakfast", out)
    check("owned by the caller", q("SELECT user_id FROM supplement_definitions WHERE id = ?", (out["id"],))
          == [{"user_id": A}])

    again = add(A, "vitamin d3", dose_amount=5000, dose_unit="IU", form="softgel", brand="Thorne")
    check("a repeat returns the stored period, created false",
          again["id"] == out["id"] and again["created"] is False and again["period_count"] == 1, again)

    clash = None
    try:
        add(A, "Vitamin D3", dose_amount=2000, dose_unit="IU")
    except S.SupplementConflict as e:
        clash = str(e)
    check("a different dose on a current supplement is refused, pointing at update_supplement_dose",
          clash and "update_supplement_dose" in clash and "2000" not in clash, clash)
    check("and nothing was written", len(q("SELECT id FROM supplement_periods")) == 1)

    old = add(A, "VITAMIN D3", start=date(2025, 1, 1), end=date(2025, 3, 31), dose_amount=1000, dose_unit="IU")
    check("an earlier, finished course goes on the same supplement",
          old["id"] == out["id"] and old["created"] and old["period_count"] == 2 and old["is_current"], old)
    check("the current period is still the current one",
          old["current_period"]["morning_dose"] == "5000 IU", old["current_period"])
    check("a course overlapping one on record is refused",
          raises(S.SupplementConflict, add, A, "Vitamin D3", start=date(2025, 3, 1), end=date(2025, 4, 30),
                 dose_amount=1, dose_unit="IU"))
    check("an end before the start is refused",
          raises(S.SupplementInvalid, add, A, "Magnesium", start=date(2025, 3, 1), end=date(2025, 2, 1),
                 field="end_date"))
    nodose = add(A, "Creatine")
    check("added with no dose", nodose["created"] and nodose["current_period"]["morning_dose"] is None, nodose)
    IDS["creatine"] = nodose["id"]


# ─── Changing the dose keeps history ───────────────────────────────────────

def test_change_dose_keeps_history():
    eff = TODAY + timedelta(days=1)
    out = run(S.change_dose, A, IDS["d3"], {"dose_amount": 2000}, today=TODAY, effective_date=eff.isoformat())
    periods = out["periods"]
    old = next(p for p in periods if p["morning_dose"] == "5000 IU")
    new = out["current_period"]
    check("changed, a new period", out["changed"] and not out["corrected_in_place"]
          and out["period_count"] == 3, out)
    check("the old period ends the day before, as a dose change",
          old["end_date"] == TODAY.isoformat() and old["end_reason"] == "dose_change", old)
    check("the old dose is untouched", (old["morning_amount"], old["dose_unit"], old["start_date"])
          == (5000, "IU", TODAY.isoformat()), old)
    check("the new period starts on the effective date",
          new["start_date"] == eff.isoformat() and new["end_date"] is None, new)
    check("what wasn't given carries over: unit, form, brand, timing, notes",
          (new["morning_dose"], new["dose_unit"], new["form"], new["brand"], new["timing"], new["notes"])
          == ("2000 IU", "IU", "softgel", "Thorne", "morning", "with breakfast"), new)

    again = run(S.change_dose, A, IDS["d3"], {"dose_amount": 2000}, today=TODAY, effective_date=eff.isoformat())
    check("a repeat writes nothing", again["changed"] is False and again["period_count"] == 3, again)

    fixed = run(S.change_dose, A, IDS["d3"], {"dose_amount": 2500}, today=TODAY, effective_date=eff.isoformat())
    check("dated the current period's start, it corrects that period",
          fixed["corrected_in_place"] and fixed["period_count"] == 3
          and fixed["current_period"]["morning_dose"] == "2500 IU", fixed)
    check("an effective date before the current start is refused",
          raises(S.SupplementInvalid, run, S.change_dose, A, IDS["d3"], {"dose_amount": 1},
                 today=TODAY, effective_date=TODAY.isoformat(), field="effective_date"))

    moved = run(S.change_dose, A, IDS["d3"], {"timing": "evening"}, today=TODAY + timedelta(days=5),
                effective_date=(TODAY + timedelta(days=5)).isoformat())
    cur = moved["current_period"]
    check("a timing change carries the amount", (cur["morning_dose"], cur["evening_dose"], cur["timing"])
          == (None, "2500 IU", "evening"), cur)
    check("a unit change needs an amount",
          raises(S.SupplementInvalid, run, S.change_dose, A, IDS["d3"], {"dose_unit": "mcg"},
                 today=TODAY + timedelta(days=9), effective_date=(TODAY + timedelta(days=9)).isoformat(),
                 field="dose_amount"))

    # A dose typed in the app: text only, no structure.
    pid = add(A, "Fish oil", dose_amount=1, dose_unit="capsule")["current_period"]["id"]
    fid = q("SELECT definition_id FROM supplement_periods WHERE id = ?", (pid,))[0]["definition_id"]
    run(S.edit_period, A, fid, pid, {"morning_dose": "2 caps w/ food"}, today=TODAY)
    row = q("SELECT morning_dose, morning_amount, dose_unit FROM supplement_periods WHERE id = ?", (pid,))[0]
    check("a hand-typed dose clears the structured one", row == {"morning_dose": "2 caps w/ food",
                                                                 "morning_amount": None, "dose_unit": None}, row)
    b = run(S.change_dose, A, fid, {"brand": "Nordic"}, today=TODAY + timedelta(days=2),
            effective_date=(TODAY + timedelta(days=2)).isoformat())
    check("a brand change keeps a hand-typed dose as typed",
          b["current_period"]["morning_dose"] == "2 caps w/ food" and b["current_period"]["brand"] == "Nordic",
          b["current_period"])
    check("a frequency change on a hand-typed dose asks for the amount and unit (nutritionist 8)",
          raises(S.SupplementInvalid, run, S.change_dose, A, fid, {"frequency": "weekly"},
                 today=TODAY + timedelta(days=4), effective_date=(TODAY + timedelta(days=4)).isoformat(),
                 field="dose_amount"))
    check("a timing change on a hand-typed dose asks for the amount",
          raises(S.SupplementInvalid, run, S.change_dose, A, fid, {"timing": "evening"},
                 today=TODAY + timedelta(days=4), effective_date=(TODAY + timedelta(days=4)).isoformat(),
                 field="dose_amount"))


# ─── Pause, stop, resume and get_supplements' "current" ────────────────────

def _mcp():
    import dna_server as D
    D.get_db = connect
    D.current_user_id = lambda: A
    D._local_today = lambda: TODAY
    return D


def _current_names(D):
    return {s["name"] for s in json.loads(D.get_supplements("current"))["supplements"]}


def test_pause_resume_stop():
    D = _mcp()
    mg = add(A, "Magnesium glycinate", start=TODAY - timedelta(days=30), dose_amount=200, dose_unit="mg",
             timing="evening")
    IDS["mg"] = mg["id"]
    check("current before the pause", "Magnesium glycinate" in _current_names(D))
    p = run(S.end_current, A, mg["id"], reason="paused", today=TODAY, notes="lab test Friday")
    check("paused: ends today, end_reason paused, not current",
          p["changed"] and not p["is_current"] and p["latest_period"]["end_date"] == TODAY.isoformat()
          and p["latest_period"]["end_reason"] == "paused", p)
    check("get_supplements agrees: gone from current, listed in past",
          "Magnesium glycinate" not in _current_names(D)
          and "Magnesium glycinate" in {s["name"] for s in json.loads(D.get_supplements("past"))["supplements"]})
    check("a repeat of the pause writes nothing",
          run(S.end_current, A, mg["id"], reason="paused", today=TODAY)["changed"] is False)
    check("pausing on another day when not current is refused",
          raises(S.SupplementConflict, run, S.end_current, A, mg["id"], reason="stopped",
                 today=TODAY, end_date=(TODAY - timedelta(days=1)).isoformat()))
    check("resuming on or before the last end is refused",
          raises(S.SupplementInvalid, run, S.resume, A, mg["id"], {}, today=TODAY, field="start_date"))
    r = run(S.resume, A, mg["id"], {}, today=TODAY + timedelta(days=1),
            start_date=(TODAY + timedelta(days=1)).isoformat())
    check("resumed at the same dose and timing, current again",
          r["is_current"] and r["current_period"]["evening_dose"] == "200 mg"
          and r["current_period"]["timing"] == "evening" and r["period_count"] == 2, r)
    check("get_supplements lists it as current again", "Magnesium glycinate" in _current_names(D))
    check("a repeat of the resume writes nothing",
          run(S.resume, A, mg["id"], {}, today=TODAY + timedelta(days=1),
              start_date=(TODAY + timedelta(days=1)).isoformat())["changed"] is False)
    check("resuming something current is refused",
          raises(S.SupplementConflict, run, S.resume, A, mg["id"], {}, today=TODAY + timedelta(days=1),
                 start_date=TODAY.isoformat()))
    check("a stop dated before the period started is refused",
          raises(S.SupplementInvalid, run, S.end_current, A, mg["id"], reason="stopped",
                 today=TODAY + timedelta(days=1), end_date=TODAY.isoformat(), field="end_date"))
    s = run(S.end_current, A, mg["id"], reason="stopped", today=TODAY + timedelta(days=1))
    check("stopped: end_reason stopped, both stretches kept",
          not s["is_current"] and s["latest_period"]["end_reason"] == "stopped" and s["period_count"] == 2, s)
    check("get_supplements('current') excludes a stopped supplement (QA 6)",
          "Magnesium glycinate" not in _current_names(D))
    check("summary counts agree", json.loads(D.get_supplements_summary())["current_supplements"]
          == len(_current_names(D)))


# ─── Details and delete ────────────────────────────────────────────────────

def test_details_and_delete():
    out = run(S.update_details, A, IDS["creatine"], {"name": "Creatine monohydrate", "notes": "5 g",
                                                      "category": "performance"})
    check("renamed, notes and category set", (out["name"], out["notes"], out["category"])
          == ("Creatine monohydrate", "5 g", "performance") and out["changed"], out)
    check("the dose and periods are untouched", out["period_count"] == 1, out)
    check("a rename onto another supplement's name is refused",
          raises(S.SupplementConflict, run, S.update_details, A, IDS["creatine"], {"name": "vitamin d3"}))
    check("null clears notes", run(S.update_details, A, IDS["creatine"], {"notes": None})["notes"] is None)
    check("a repeat changes nothing",
          run(S.update_details, A, IDS["creatine"], {"category": "performance"})["changed"] is False)

    D = _mcp()
    gone = run(S.archive, A, IDS["creatine"])
    check("deleted is archived", gone["archived"] and gone["changed"]
          and q("SELECT archived_at IS NOT NULL AS a FROM supplement_definitions WHERE id = ?",
                (IDS["creatine"],)) == [{"a": 1}], gone)
    check("its periods are kept", len(q("SELECT id FROM supplement_periods WHERE definition_id = ?",
                                        (IDS["creatine"],))) == 1)
    check("and it is out of every read", "Creatine monohydrate" not in
          {s["name"] for s in json.loads(D.get_supplements("all"))["supplements"]})
    check("a repeat is harmless", run(S.archive, A, IDS["creatine"])["changed"] is False)
    check("other writes treat it as gone",
          raises(S.SupplementNotFound, run, S.change_dose, A, IDS["creatine"], {"dose_amount": 5,
                                                                                "dose_unit": "g"}, today=TODAY))
    back = add(A, "Creatine Monohydrate", start=TODAY, dose_amount=5, dose_unit="g")
    check("adding the same name revives it (the app's rule)", back["revived"] and back["id"] == IDS["creatine"]
          and back["created"] is True, back)
    check("and what is said now replaces the deleted entry's overlapping period",
          back["period_count"] == 1 and back["current_period"]["morning_dose"] == "5 g", back)
    aside = q("SELECT d.id, d.name, d.archived_at, d.user_id, p.morning_dose, p.start_date, p.end_date "
              "FROM supplement_definitions d JOIN supplement_periods p ON p.definition_id = d.id "
              "WHERE d.name LIKE 'Creatine Monohydrate (set aside%'")
    check("which is set aside on an archived entry, unchanged, not deleted (security 1)",
          len(aside) == 1 and aside[0]["archived_at"] is not None and aside[0]["user_id"] == A
          and aside[0]["morning_dose"] is None and aside[0]["start_date"] == TODAY.isoformat()
          and aside[0]["end_date"] is None, aside)

    # A deleted entry with real, earlier history keeps the part that doesn't overlap.
    old = add(A, "Iron bisglycinate", start=TODAY - timedelta(days=40), dose_amount=18, dose_unit="mg")
    run(S.archive, A, old["id"])
    again = add(A, "iron bisglycinate", start=TODAY - timedelta(days=10), dose_amount=36, dose_unit="mg")
    earlier = next(p for p in again["periods"] if p["morning_dose"] == "18 mg")
    check("an earlier period of a deleted entry ends the day before the new one",
          again["revived"] and again["period_count"] == 2
          and earlier["end_date"] == (TODAY - timedelta(days=11)).isoformat()
          and earlier["start_date"] == (TODAY - timedelta(days=40)).isoformat(), again)
    run(S.archive, A, again["id"])


# ─── Another person ────────────────────────────────────────────────────────

def test_scoping():
    before = q("SELECT * FROM supplement_periods ORDER BY id")
    defs_before = q("SELECT * FROM supplement_definitions ORDER BY id")
    sid = IDS["d3"]
    for label, fn, args, kw in (
            ("change_dose", S.change_dose, (sid, {"dose_amount": 1, "dose_unit": "mg"}), {"today": TODAY}),
            ("end_current", S.end_current, (sid,), {"reason": "stopped", "today": TODAY}),
            ("resume", S.resume, (sid, {}), {"today": TODAY}),
            ("update_details", S.update_details, (sid, {"name": "mine now"}), {}),
            ("archive", S.archive, (sid,), {}),
            ("stored", S.stored, (sid,), {}),
            ("add_period", S.add_period, (sid, {"morning_dose": "x"}), {"today": TODAY}),
            ("edit_period", S.edit_period, (sid, before[0]["id"], {"morning_dose": "x"}), {"today": TODAY}),
            ("delete_period", S.delete_period, (sid, before[0]["id"]), {}),
            ("update_latest", S.update_latest, (sid, {"brand": "x"}), {"today": TODAY})):
        check(f"{label}: another person's id is not found",
              raises(S.SupplementNotFound, run, fn, B, *args, **kw))
    run(S.reorder, B, [sid])
    check("reorder of another person's id changes nothing",
          q("SELECT * FROM supplement_definitions ORDER BY id") == defs_before)
    check("and no period of A's moved", q("SELECT * FROM supplement_periods ORDER BY id") == before)
    mine = add(B, "Vitamin D3", dose_amount=1000, dose_unit="IU")
    check("B's same-named supplement is B's own", mine["new_supplement"] and mine["id"] != sid
          and mine["period_count"] == 1, mine)
    check("A's is unchanged", run(S.stored, A, sid)["period_count"] == 4)
    for bad in ("1 OR 1=1", None, True, 1.5, 1.5e300, 2**70):
        check(f"a malformed id ({bad!r}) is not found", raises(S.SupplementNotFound, run, S.archive, A, bad))
    check("and none of them archived anything",
          q("SELECT * FROM supplement_definitions ORDER BY id") == defs_before
          or len(q("SELECT id FROM supplement_definitions WHERE archived_at IS NULL AND user_id = ?", (A,)))
          == len([d for d in defs_before if d["archived_at"] is None and d["user_id"] == A]))


def test_a_failed_write_rolls_back():
    c = connect()
    c.execute("CREATE TRIGGER boom BEFORE INSERT ON supplement_periods WHEN NEW.evening_dose = '9 mg' "
              "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    c.commit()
    c.close()
    before = q("SELECT * FROM supplement_periods ORDER BY id")
    try:
        run(S.change_dose, A, IDS["d3"], {"dose_amount": 9, "dose_unit": "mg"}, today=TODAY + timedelta(days=20),
            effective_date=(TODAY + timedelta(days=20)).isoformat())
        check("the failure surfaces", False)
    except sqlite3.DatabaseError:
        check("the failure surfaces", True)
    c = connect()
    c.execute("DROP TRIGGER boom")
    c.commit()
    c.close()
    check("the current period was not left closed", q("SELECT * FROM supplement_periods ORDER BY id") == before)


# ─── Review fixes (HUD-142 reviews) ────────────────────────────────────────

def test_units_and_frequencies_added():
    for unit, hi in (("spray", 20), ("lozenge", 20), ("tsp", 10), ("tbsp", 5), ("packet", 10)):
        check(f"{unit}: up to {hi}", dose(dose_amount=hi, dose_unit=unit)["dose_unit"] == unit
              and raises(S.SupplementInvalid, dose, dose_amount=hi + 0.5, dose_unit=unit, field="dose_amount"))
    check("aliases for the new units", [S.normalize_unit(u) for u in ("sprays", "teaspoons", "Tablespoon",
                                                                      "sachets", "lozenges")]
          == ["spray", "tsp", "tbsp", "packet", "lozenge"])
    check("plurals", dose(dose_amount=2, dose_unit="spray")["morning_dose"] == "2 sprays"
          and dose(dose_amount=1.5, dose_unit="tsp")["morning_dose"] == "1.5 tsp")
    check("monthly", dose(dose_amount=100000, dose_unit="IU", frequency="monthly")["morning_dose"]
          == "100000 IU, monthly")


# Synthetic inputs covering supported dose formats.
SAMPLE_TEXT = {"125mg": (125.0, "mg"), "275mg": (275.0, "mg"), "4 capsules": (4.0, "capsule"),
               "2.5g": (2.5, "g"), "800 IU": (800.0, "IU"), "2 scoops": (2.0, "scoop"),
               "5g": (5.0, "g"), "1 capsule": (1.0, "capsule")}


def test_hand_typed_doses_parse_exactly():
    for text, want in SAMPLE_TEXT.items():
        check(f"{text!r} reads as {want}", S.parse_text_dose(text) == want, S.parse_text_dose(text))
    for text in ("1-2 capsules", "200mg + 100mg", "2 caps w/ food", "1/2 tablet", "200 mg magnesium",
                 "a scoop", "200", "mg", "50000mg", "0mg", "1e3 mg", "200 mgs", ""):
        check(f"{text!r} is refused, not guessed", S.parse_text_dose(text) is None, S.parse_text_dose(text))
    p = {"morning_dose": "200mg", "evening_dose": "1 capsule", "dose_unit": None}
    check("morning and evening in different units don't parse", S.as_structured(p) is p)


def _text_period(name, morning, evening=None, start=TODAY - timedelta(days=60)):
    d = add(A, name, start=start)
    pid = d["current_period"]["id"]
    run(S.edit_period, A, d["id"], pid, {"morning_dose": morning, "evening_dose": evening}, today=TODAY)
    return d["id"]


def test_changes_on_sample_doses():
    later = TODAY + timedelta(days=1)
    for i, (text, (amt, unit)) in enumerate(SAMPLE_TEXT.items()):
        sid = _text_period(f"Sample {i}", text, text if i % 2 else None)
        both = bool(i % 2)
        # Restating it is not a change.
        same = run(S.change_dose, A, sid, {"frequency": "daily"}, today=TODAY, effective_date=later.isoformat())
        check(f"{text!r}: restating it daily changes nothing", same["changed"] is False, same)
        out = run(S.change_dose, A, sid, {"timing": "evening"}, today=TODAY, effective_date=later.isoformat())
        cur = out["current_period"]
        check(f"{text!r}: a timing change carries {amt:g} {unit} over",
              cur["evening_amount"] == amt and cur["dose_unit"] == unit and cur["morning_dose"] is None
              and cur["evening_dose"] == S.dose_text(amt, unit, "daily"), cur)
        old = next(p for p in out["periods"] if p["end_date"])
        check(f"{text!r}: the typed period is kept as typed",
              old["morning_dose"] == text and old["evening_dose"] == (text if both else None)
              and old["dose_unit"] is None, old)
        stop = run(S.end_current, A, sid, reason="stopped", today=later)
        res = run(S.resume, A, sid, {}, today=TODAY + timedelta(days=3),
                  start_date=(TODAY + timedelta(days=3)).isoformat())
        check(f"{text!r}: resume brings back the last dose", not stop["is_current"] and res["is_current"]
              and res["current_period"]["evening_amount"] == amt, res["current_period"])
    # A brand change keeps the typed text, now with its values.
    sid = _text_period("Sample brand", "275mg", "275mg")
    out = run(S.change_dose, A, sid, {"brand": "Pure"}, today=TODAY, effective_date=TODAY.isoformat())
    cur = out["current_period"]
    check("a brand change keeps '275mg' as typed, with its values filled in",
          (cur["morning_dose"], cur["evening_dose"], cur["morning_amount"], cur["dose_unit"], cur["brand"])
          == ("275mg", "275mg", 275.0, "mg", "Pure"), cur)
    sid = _text_period("Sample frequency", "4 capsules")
    out = run(S.change_dose, A, sid, {"frequency": "every_other_day"}, today=TODAY,
              effective_date=TODAY.isoformat())
    check("a frequency change on '4 capsules' rewrites the text to match",
          out["current_period"]["morning_dose"] == "4 capsules, every other day"
          and out["current_period"]["frequency"] == "every_other_day", out["current_period"])


def test_a_null_start():
    """A period with an unknown start still has a definite end."""
    d = add(A, "Sample supplement", start=date(2003, 4, 2), dose_amount=125, dose_unit="mg")
    c = connect()
    c.execute("INSERT INTO supplement_periods (definition_id, morning_dose, start_date, end_date) "
              "VALUES (?, '250mg', NULL, '2003-04-01')", (d["id"],))
    c.commit()
    c.close()
    sid = d["id"]
    check("an earlier course overlaps a period whose start is unknown",
          raises(S.SupplementConflict, add, A, "Sample supplement", start=date(2003, 1, 1), end=date(2003, 2, 1),
                 dose_amount=1, dose_unit="mg"))
    out = run(S.change_dose, A, sid, {"dose_amount": 175}, today=TODAY)
    check("a dose change with a null-start period in the history", out["changed"] and out["period_count"] == 3, out)
    out = run(S.end_current, A, sid, reason="stopped", today=TODAY)
    check("stop", not out["is_current"], out)
    out = run(S.resume, A, sid, {}, today=TODAY + timedelta(days=1),
              start_date=(TODAY + timedelta(days=1)).isoformat())
    check("resume after it", out["is_current"] and out["current_period"]["morning_dose"] == "175 mg", out)

    # The null-start period is the current one.
    e = add(A, "Sample without start", start=TODAY)
    c = connect()
    c.execute("UPDATE supplement_periods SET start_date = NULL, morning_dose = '200mg' WHERE definition_id = ?",
              (e["id"],))
    c.commit()
    c.close()
    out = run(S.change_dose, A, e["id"], {"dose_amount": 100}, today=TODAY)
    old = next(p for p in out["periods"] if p["end_date"])
    check("a current period with no start is closed the day before, not corrected",
          not out["corrected_in_place"] and old["start_date"] is None
          and old["end_date"] == (TODAY - timedelta(days=1)).isoformat(), out)
    out = run(S.end_current, A, e["id"], reason="paused", today=TODAY)
    run(S.archive, A, e["id"])
    c = connect()
    c.execute("UPDATE supplement_periods SET end_date = NULL, end_reason = NULL WHERE definition_id = ? "
              "AND start_date IS NULL", (e["id"],))
    c.commit()
    c.close()
    back = add(A, "sample without start", start=TODAY + timedelta(days=1), dose_amount=200, dose_unit="mg")
    nul = next(p for p in back["periods"] if p["start_date"] is None)
    check("re-adding: an open null-start period of the deleted entry ends the day before",
          back["revived"] and back["created"] and nul["end_date"] == TODAY.isoformat(), back)


def test_reorder_ids_are_checked():
    check("reorder refuses an id outside BIGINT (security 3)",
          raises(S.SupplementInvalid, run, S.reorder, A, [2**70], field="supplement_ids"))
    check("and a bool", raises(S.SupplementInvalid, run, S.reorder, A, [True], field="supplement_ids"))
    mine = [r["id"] for r in q("SELECT id FROM supplement_definitions WHERE user_id = ? AND archived_at IS NULL "
                               "ORDER BY id DESC", (A,))]
    run(S.reorder, A, mine)
    check("a person's own reorder sets positions", [r["id"] for r in q(
        "SELECT id FROM supplement_definitions WHERE user_id = ? AND archived_at IS NULL ORDER BY position",
        (A,))] == mine)


def test_update_latest_is_one_transaction():
    sid = IDS["mg"]
    before = q("SELECT name FROM supplement_definitions WHERE id = ?", (sid,))
    check("a refused period part fails the edit (QA 4)",
          raises(S.SupplementInvalid, run, S.update_latest, A, sid,
                 {"name": "Renamed", "end_date": "2001-01-01"}, today=TODAY, field="end_date"))
    check("and leaves the rename unsaved", q("SELECT name FROM supplement_definitions WHERE id = ?", (sid,))
          == before, before)


def test_empty_period_edit():
    sid = IDS["mg"]
    pid = run(S.stored, A, sid)["periods"][0]["id"]
    try:
        run(S.edit_period, A, sid, pid, {}, today=TODAY)
        ok = False
    except S.SupplementInvalid as e:
        ok = (e.field, e.message) == ("period", "no fields to update")
    check("an empty period edit is 'no fields to update' (QA 5)", ok)
    check("someone else's period is not found first", raises(S.SupplementNotFound, run, S.edit_period, B, sid,
                                                              pid, {}, today=TODAY))


# ─── The MCP tools ─────────────────────────────────────────────────────────

def test_mcp_tools():
    D = _mcp()
    out = json.loads(D.add_supplement("Zinc", dose_amount=15, dose_unit="mg", form="tablet",
                                      start_date="2026-10-01", notes="after dinner", timing="evening"))
    zid = out["id"]
    check("add_supplement", out["created"] and out["current_period"]["evening_dose"] == "15 mg"
          and out["current_period"]["start_date"] == "2026-10-01", out)
    check("add_supplement again: created false",
          json.loads(D.add_supplement("zinc", dose_amount=15, dose_unit="mg", form="tablet",
                                      start_date="2026-10-01", timing="evening"))["created"] is False)
    out = json.loads(D.update_supplement_dose(zid, dose_amount=25))
    check("update_supplement_dose keeps history", out["changed"] and out["period_count"] == 2
          and out["current_period"]["evening_dose"] == "25 mg"
          and out["periods"][1]["end_date"] == (TODAY - timedelta(days=1)).isoformat(), out)
    out = json.loads(D.update_supplement_dose(zid, form=None))
    check("update_supplement_dose: null clears form", out["current_period"]["form"] is None, out)
    check("update_supplement_dose with nothing to change is an error",
          D.update_supplement_dose(zid).startswith("Error:"))
    out = json.loads(D.update_supplement_details(zid, name="Zinc picolinate", category=None))
    check("update_supplement_details", out["name"] == "Zinc picolinate" and out["category"] is None, out)
    out = json.loads(D.pause_supplement(zid))
    check("pause_supplement", not out["is_current"] and out["latest_period"]["end_reason"] == "paused", out)
    D._local_today = lambda: TODAY + timedelta(days=3)
    out = json.loads(D.resume_supplement(zid))
    check("resume_supplement, at the last dose", out["is_current"]
          and out["current_period"]["evening_dose"] == "25 mg"
          and out["current_period"]["start_date"] == (TODAY + timedelta(days=3)).isoformat(), out)
    out = json.loads(D.stop_supplement(zid))
    check("stop_supplement", not out["is_current"] and out["latest_period"]["end_reason"] == "stopped", out)
    out = json.loads(D.delete_supplement(zid))
    check("delete_supplement", out["archived"] is True, out)
    D._local_today = lambda: TODAY

    for label, res in (
            ("a 121-character name", D.add_supplement("x" * 121)),
            ("501 characters of notes", D.add_supplement("Ferritin test", notes="n" * 501)),
            ("a dose of 0", D.add_supplement("Ferritin test", dose_amount=0, dose_unit="mg")),
            ("a dose over the ceiling", D.add_supplement("Ferritin test", dose_amount=25000, dose_unit="mg")),
            ("an unknown unit", D.add_supplement("Ferritin test", dose_amount=1, dose_unit="spoon")),
            ("an unknown frequency", D.add_supplement("Ferritin test", frequency="hourly")),
            ("a date before 2000", D.add_supplement("Ferritin test", start_date="1999-01-01")),
            ("a date two days out", D.add_supplement("Ferritin test", start_date=(TODAY + timedelta(days=2)).isoformat())),
            ("a bool id", D.stop_supplement(True)),
            ("another person's id", D.stop_supplement(json.loads(json.dumps(
                q("SELECT id FROM supplement_definitions WHERE user_id = ?", (B,))[0]["id"])))),
            ("an id that doesn't exist", D.pause_supplement(99999))):
        check(f"MCP refuses {label}", res.startswith("Error:"), res)
    check("nothing called Ferritin test was written",
          q("SELECT id FROM supplement_definitions WHERE lower(name) = 'ferritin test'") == [])
    check("not-found reads the same for someone else's id and a missing one",
          D.stop_supplement(q("SELECT id FROM supplement_definitions WHERE user_id = ?", (B,))[0]["id"])
          == D.stop_supplement(99999))


def test_mcp_analytics_carry_no_names_or_doses():
    """$mcp_tool_call describes a call by its tool and parameter names
    (routers/mcp.py); this proves the supplement tools' values don't ride
    along in it."""
    D = _mcp()
    import backend.routers.mcp as M
    from backend.services import analytics, activation
    sent = []
    analytics.capture_user = lambda uid, event, props=None, **kw: sent.append((event, props))
    activation.record_call = lambda *a, **k: None
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "manage_supplement",
                       "arguments": {"action": "add", "name": "SECRET-ASHWAGANDHA", "dose_amount": 613, "dose_unit": "mg",
                                     "notes": "SECRET-NOTE"}}}
    resp = asyncio.run(M.handle_request(body, "p42@test", A))
    check("the call went through the tool", "error" not in resp and "SECRET-ASHWAGANDHA" in json.dumps(resp), resp)
    calls = [p for e, p in sent if e == "$mcp_tool_call"]
    blob = json.dumps(calls)
    check("one $mcp_tool_call event", len(calls) == 1, sent)
    check("it carries no name, dose or note", "SECRET" not in blob and "613" not in blob, blob)
    check("only the parameter names", calls and calls[0]["$mcp_parameter_names"]
          == ["action", "dose_amount", "dose_unit", "name", "notes"], blob)


# ─── Static: one service, no SQL in the callers, no logging ───────────────

def _fn_source(path, name):
    src = open(path).read()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return ast.get_source_segment(src, fn)


def test_one_service_for_both_callers():
    server = os.path.join(ROOT, "mcp_server", "dna_server.py")
    router = os.path.join(ROOT, "backend", "routers", "supplements.py")
    for tool, call in (("add_supplement", "S.add("), ("update_supplement_dose", "S.change_dose("),
                       ("update_supplement_details", "S.update_details("), ("_end_supplement", "S.end_current("),
                       ("resume_supplement", "S.resume("), ("delete_supplement", "S.archive(")):
        src = _fn_source(server, tool)
        check(f"MCP {tool} writes through supplement_stack", call in src)
        check(f"MCP {tool} holds no SQL", not any(w in src for w in ("INSERT", "UPDATE ", "DELETE", "SELECT")))
    for route, call in (("create_supplement", "S.add("), ("update_supplement", "S.update_latest"),
                        ("delete_supplement", "S.archive"), ("reorder_supplements", "S.reorder"),
                        ("add_period", "S.add_period"), ("update_period", "S.edit_period"),
                        ("delete_period", "S.delete_period")):
        src = _fn_source(router, route)
        check(f"route {route} writes through supplement_stack", call in src)
        check(f"route {route} holds no write SQL", not any(w in src for w in ("INSERT", "UPDATE ", "DELETE FROM")))
    for tool in ("pause_supplement", "stop_supplement"):
        check(f"MCP {tool} goes through _end_supplement", "_end_supplement(" in _fn_source(server, tool))
    import backend.routers.mcp as M
    check("manage_supplement is registered with a schema",
          "manage_supplement" in M.TOOLS and "manage_supplement" in M.TOOL_DESCRIPTIONS)
    check("manage_supplement covers all 7 lifecycle actions",
          set(M.TOOL_DESCRIPTIONS["manage_supplement"]["inputSchema"]["properties"]["action"]["enum"])
          == {"add", "update_dose", "update_details", "pause", "resume", "stop", "delete"})
    check("manage_supplement's description says it writes and only on request",
          "WRITES to the health record" in M.TOOL_DESCRIPTIONS["manage_supplement"]["description"])


def test_the_service_logs_nothing():
    src = open(os.path.join(ROOT, "backend", "services", "supplement_stack.py")).read()
    tree = ast.parse(src)
    calls = {getattr(n.func, "id", None) or getattr(n.func, "attr", None)
             for n in ast.walk(tree) if isinstance(n, ast.Call)}
    check("no print, no logger, no analytics", not ({"print", "info", "warning", "error", "exception",
                                                      "debug", "capture", "capture_user", "track"} & calls),
          calls & {"print", "info", "warning", "error", "exception", "debug", "capture", "capture_user", "track"})
    check("no network", "httpx" not in src and "requests" not in src and "urllib" not in src)


def _run():
    setup_db()
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:  # a crash is a failure, not a skip
                import traceback
                traceback.print_exc()
                failures.append(f"{name} crashed: {e}")
    if failures:
        print(f"{len(failures)} failed")
        for f in failures:
            print("   ", f)
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
