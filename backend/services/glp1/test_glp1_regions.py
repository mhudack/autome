#!/usr/bin/env python3
"""GLP-1 labels by region, with no database (HUD-146).

The UK and EU rows against the physician's table
(docs/plans/hud-146-labels.md), the warnings in each region, the "Not
authorized in" tag, the missed-dose text, the region from an address, the
`glp1.region` preference over the address, and the preference's enum check.

    .venv/bin/python backend/services/glp1/test_glp1_regions.py
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.glp1 import catalog as C  # noqa: E402
from backend.services.glp1 import store as S  # noqa: E402
from backend.services.glp1.region import region_from_address  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def codes(w):
    return [x["code"] for x in w]


# ── The physician's table ──────────────────────────────────────────────────

def _doc_rows() -> list[dict]:
    """The python block in the plan, evaluated as data."""
    doc = (ROOT / "docs/plans/hud-146-labels.md").read_text()
    block = re.search(r"```python\n(.*?)```", doc, re.S).group(1)
    ns: dict = {}
    exec(compile(block, "hud-146-labels.md", "exec"), {"__builtins__": {"dict": dict}}, ns)  # noqa: S102
    return ns["UK_EU_LABELS"]


def test_catalog_matches_the_physicians_rows():
    if not (ROOT / "docs/plans/hud-146-labels.md").exists():
        return
    rows = _doc_rows()
    check("the doc has rows", len(rows) >= 20, len(rows))
    seen = set()
    for row in rows:
        regions = {"both": (C.UK, C.EU), "neither": (C.UK, C.EU)}.get(row["region"], (row["region"],))
        for reg in regions:
            if (row["catalog_id"], reg) in seen:
                continue   # the generic rows that follow a brand's row
            seen.add((row["catalog_id"], reg))
            lab = C.label(row["catalog_id"], reg)
            check(f"{row['catalog_id']} {reg}: present", lab is not None)
            if lab is None:
                continue
            check(f"{row['catalog_id']} {reg}: steps and maximum are the physician's",
                  list(lab.steps_mg) == row["steps_mg"] and lab.max_mg == row["max_mg"],
                  (lab.steps_mg, lab.max_mg, row["steps_mg"], row["max_mg"]))
            unauthorized = not row["steps_mg"]
            check(f"{row['catalog_id']} {reg}: authorized as the doc says",
                  lab.authorized is not unauthorized, lab.status)
    check("every branded product has a US, UK and EU row",
          all((d.id, r) in C.LABELS for d in C.DRUGS if not (d.compounded or d.custom_name) for r in C.REGIONS))


def test_every_row_has_a_source():
    for (drug_id, reg), lab in C.LABELS.items():
        check(f"{drug_id} {reg}: a source", isinstance(lab.source, str) and lab.source.startswith("https://"),
              lab.source)
        check(f"{drug_id} {reg}: a missed-dose rule or none, never blank",
              lab.missed_dose is None or lab.missed_dose.strip() != "")


# ── Warnings by region ─────────────────────────────────────────────────────

def test_rybelsus_by_region():
    check("EU Rybelsus (1.5 mg start) 50 mg: no warning", C.warnings("ozempic_tab", "oral", 50, "EU") == [])
    check("EU Rybelsus (1.5 mg start) 25 mg: no warning", C.warnings("ozempic_tab", "oral", 25, "EU") == [])
    check("EU Rybelsus (3 mg start) 50 mg: no warning", C.warnings("rybelsus", "oral", 50, "EU") == [])
    w = C.warnings("ozempic_tab", "oral", 14, "UK")
    check("UK Rybelsus 14 mg: above the UK maximum (9 mg)",
          codes(w) == ["above_max"] and w[0]["label_region"] == "UK" and "UK" in w[0]["message"]
          and "9 mg" in w[0]["message"], w)
    w = C.warnings("ozempic_tab", "oral", 7, "UK")
    check("UK Rybelsus 7 mg: not a UK step", codes(w) == ["off_label_step"] and "1.5, 4, 9 mg" in w[0]["message"], w)
    check("US Ozempic tablets 50 mg: above the US maximum", codes(C.warnings("ozempic_tab", "oral", 50, "US")) == ["above_max"])
    w = C.warnings("rybelsus", "oral", 25, "UK")
    check("UK Rybelsus (3 mg start), discontinued: still its own UK label (max 14)",
          codes(w) == ["above_max"] and w[0]["label_region"] == "UK", w)
    check("US warning wording unchanged",
          C.warnings("ozempic_inj", "injection", 3, "US")[0]["message"]
          == "Above the labeled maximum for Ozempic injection (2 mg).")
    check("an unknown region is US", C.warnings("ozempic_tab", "oral", 50, "XX") == C.warnings("ozempic_tab", "oral", 50, "US"))


def test_unauthorized_uses_the_us_label_and_is_tagged():
    w = C.warnings("zepbound", "injection", 17.5, "UK")
    check("UK Zepbound 17.5 mg: checked against the US label",
          codes(w) == ["above_max"] and w[0]["label_region"] == "US" and "US" in w[0]["message"], w)
    check("UK Zepbound 15 mg: a US step, no warning", C.warnings("zepbound", "injection", 15, "UK") == [])
    check("EU Foundayo 17.2 mg: a US step, no warning", C.warnings("foundayo", "oral", 17.2, "EU") == [])
    for drug_id, reg, tag in (("zepbound", "UK", "Not authorized in the UK"),
                              ("zepbound", "EU", "Not authorized in the EU"),
                              ("foundayo", "EU", "Not authorized in the EU"),
                              ("rybelsus", "UK", "Discontinued in the UK")):
        j = C.as_json(C.get(drug_id), reg)
        check(f"{drug_id} in {reg}: tagged {tag!r}, still in the picker",
              j["region_tag"] == tag and C.get(drug_id) in C.search(""), j["region_tag"])
    j = C.as_json(C.get("zepbound"), "UK")
    check("UK Zepbound JSON: not authorized, US steps", j["authorized"] is False and j["label_region"] == "US"
          and j["steps_mg"] == [2.5, 5, 7.5, 10, 12.5, 15] and j["max_mg"] == 15, j)
    check("no tag where authorized", C.as_json(C.get("mounjaro"), "UK")["region_tag"] is None
          and C.as_json(C.get("zepbound"), "US")["region_tag"] is None)
    check("Foundayo is authorized in the UK", C.as_json(C.get("foundayo"), "UK")["authorized"] is True)


def test_catalog_json_by_region():
    j = C.as_json(C.get("ozempic_tab"), "EU")
    check("EU Rybelsus JSON: EU steps to 50", j["steps_mg"] == [1.5, 4, 9, 25, 50] and j["max_mg"] == 50
          and j["max_mg_by_route"] == {"oral": 50} and j["label_region"] == "EU"
          and j["region_label"] == "Rybelsus (1.5 mg start)", j)
    us = C.as_json(C.get("ozempic_tab"))
    check("the US JSON keeps its HUD-140 fields and values",
          us["steps_mg"] == [1.5, 4, 9] and us["max_mg"] == 9 and us["label"] == "Ozempic tablets"
          and set(us["labels"]) == {"US", "UK", "EU"}, us)
    check("compounded: no label, the molecule's maximum",
          C.as_json(C.get("compounded_semaglutide"), "EU")["max_mg_by_route"] == {"injection": 7.2, "oral": 25})
    check("missed-dose text by region (Wegovy: 5 days in the UK, 2 days before the next in the US)",
          "5 days" in C.missed_dose("wegovy_inj", "UK") and "2 days" in C.missed_dose("wegovy_inj", "US"))
    check("UK generics are searchable", [d.id for d in C.search("Diavic")] == ["victoza"]
          and [d.id for d in C.search("nevolat")] == ["saxenda"])


# ── The region ─────────────────────────────────────────────────────────────

def test_region_from_address():
    cases = [
        (("10 Downing St, London", "SW1A 2AA", "Europe/London"), "UK"),
        (("Bath", "ZZ99 1AB", None), "UK"),
        (("12 Rue de Rivoli, 75001 Paris, France", None, "Europe/London"), "EU"),
        (("Hauptstr. 1, 10115 Berlin", None, "Europe/Berlin"), "EU"),
        (("Karl Johans gate 1, Oslo, Norway", None, None), "EU"),
        (("1 Main St, Springfield, IL 62701", None, "Europe/London"), "US"),
        (("1 Main St, Springfield, USA", None, "Europe/London"), "US"),
        (("Bahnhofstrasse 1, Zürich, Switzerland", None, "Europe/Zurich"), "US"),
        (("", None, "America/New_York"), "US"),
        ((None, None, None), "US"),
        (("Somewhere", None, "Europe/Dublin"), "EU"),
    ]
    for args, want in cases:
        check(f"{args} -> {want}", region_from_address(*args) == want, region_from_address(*args))


class _Row(dict):
    pass


class _Conn:
    """user_preferences and user_addresses for one person, recording each
    query so the test can see they filter on that person."""

    def __init__(self, pref=..., address=None, fail=False):
        self.pref, self.address, self.fail, self.queries = pref, address, fail, []

    def execute(self, sql, params=()):
        self.queries.append((sql, list(params)))
        if self.fail:
            raise RuntimeError("down")
        pref, address = self.pref, self.address

        class Cur:
            def fetchone(self_inner):
                if "user_preferences" in sql:
                    return None if pref is ... else _Row(value=pref)
                return _Row(address) if address else None
        return Cur()

    def rollback(self):
        pass


def test_region_resolution():
    uk_home = {"address": "Brighton", "postcode": "ZZ99 1AC", "timezone": "Europe/London"}
    fr_home = {"address": "Paris, France", "postcode": None, "timezone": "Europe/Paris"}
    check("no preference, UK primary address: UK from the address",
          S.region(_Conn(address=uk_home), 7) == ("UK", "address"))
    check("no preference, French address: EU", S.region(_Conn(address=fr_home), 7) == ("EU", "address"))
    check("no preference, no address: US", S.region(_Conn(), 7) == ("US", "default"))
    check("an override beats the address", S.region(_Conn(pref="EU", address=uk_home), 7) == ("EU", "preference"))
    check("an override stored as a JSON string (SQLite)", S.region(_Conn(pref='"US"', address=uk_home), 7)
          == ("US", "preference"))
    check("a junk preference falls through to the address",
          S.region(_Conn(pref="FR", address=uk_home), 7) == ("UK", "address"))
    check("a failed read: US, no raise", S.region(_Conn(fail=True), 7) == ("US", "default"))
    check("no user: US, no query", S.region(_Conn(pref="UK"), None) == ("US", "default"))
    c = _Conn(address=uk_home)
    S.region(c, 7)
    check("every read filters on the person",
          len(c.queries) == 2 and all("user_id = ?" in q and p[0] == 7 for q, p in c.queries), c.queries)
    check("the primary address first", "ORDER BY is_primary DESC" in c.queries[1][0])

    reg = {"id": 1, "drug_id": "ozempic_tab", "custom_name": None, "compounded": False, "route": "oral",
           "dose_mg": 50, "entered_units": None, "concentration_mg_per_ml": None, "schedule": "daily",
           "interval_days": None, "weekday": None, "started_on": __import__("datetime").date(2026, 9, 1),
           "ended_on": None}
    check("a regimen's warnings use the region: EU 50 mg clean, US over the maximum",
          S.regimen_json(reg, False, "EU")["warnings"] == []
          and codes(S.regimen_json(reg, False)["warnings"]) == ["above_max"])
    check("a regimen carries its region's missed-dose rule",
          S.regimen_json(reg, False, "EU")["missed_dose"] == C.missed_dose("ozempic_tab", "EU"))


def test_preference_is_an_enum():
    from fastapi import HTTPException
    from backend.auth.dependencies import User
    from backend.routers import preferences as P
    someone = User(email="someone@example.com", name="Someone", picture="", user_id=7)
    check("unset by default (from the address)", P.DEFAULTS["glp1.region"] is None)
    for bad in ("uk", "GB", "FR", "", None, 1, True, ["UK"], {"r": "UK"}):
        try:
            P.set_preferences(P.PreferenceUpdate(values={"glp1.region": bad}), user=someone)
            check(f"glp1.region={bad!r} refused", False)
        except HTTPException as e:
            check(f"glp1.region={bad!r} refused with 400", e.status_code == 400 and "US, UK, EU" in e.detail)
        except Exception as e:  # noqa: BLE001 — reached the database: not refused
            check(f"glp1.region={bad!r} refused", False, repr(e))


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
