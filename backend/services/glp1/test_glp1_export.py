#!/usr/bin/env python3
"""GLP-1 export (HUD-149, 2.6), with no database.

    .venv/bin/python backend/services/glp1/test_glp1_export.py
"""

from __future__ import annotations

import csv
import io
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.glp1 import export as X  # noqa: E402
from backend.services.glp1 import store as S  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


REG = {"id": 7, "user_id": 1, "drug_id": "wegovy", "custom_name": None, "compounded": False,
       "route": "injection", "dose_mg": 0.5, "entered_units": None, "concentration_mg_per_ml": None,
       "schedule": "weekly", "interval_days": None, "weekday": 2, "started_on": date(2026, 1, 5),
       "ended_on": None}
DOSE = {"id": 3, "user_id": 1, "client_id": "00000000-0000-0000-0000-000000000001", "regimen_id": 7,
        "status": "taken", "taken_at": datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc), "tz": "America/New_York",
        "local_date": date(2026, 1, 5), "dose_mg": 0.5, "site": "abdomen", "note": "=HYPERLINK(\"x\")",
        "created_at": datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)}
SYM = {"local_date": date(2026, 1, 6), "symptom": "nausea", "severity": 2}

S.regimens = lambda conn, uid: [REG] if uid == 1 else []
S.doses = lambda conn, uid, *a, **k: [DOSE] if uid == 1 else []
S.symptoms = lambda conn, uid, *a, **k: [SYM] if uid == 1 else []

d = X.build(None, 1)
check("json carries all three tables", len(d["regimens"]) == len(d["doses"]) == len(d["symptoms"]) == 1)
check("json is serializable", bool(json.dumps(d)))
check("regimen dates are ISO", d["regimens"][0]["started_on"] == "2026-01-05" and d["regimens"][0]["ended_on"] is None)
check("dose time carries its offset and zone",
      d["doses"][0]["taken_at"].endswith("-05:00") and d["doses"][0]["tz"] == "America/New_York", d["doses"][0])
check("no user_id or client_id leaks", all("user_id" not in r and "client_id" not in r
                                           for r in d["regimens"] + d["doses"]))
check("json note stays raw", d["doses"][0]["note"] == DOSE["note"])
check("taken_at is the local wall time with offset", d["doses"][0]["taken_at"] == "2026-01-05T03:00:00-05:00",
      d["doses"][0]["taken_at"])
other = X.build(None, 2)
check("another person gets none of it", not (other["regimens"] or other["doses"] or other["symptoms"]))

rows = list(csv.reader(io.StringIO(X.to_csv(d, "doses"))))
check("csv header is the dose fields", tuple(rows[0]) == X.DOSE_FIELDS)
check("csv formula note is neutralized", rows[1][rows[0].index("note")].startswith("'="), rows[1])
check("csv regimens and symptoms render", len(list(csv.reader(io.StringIO(X.to_csv(d, "regimens"))))) == 2
      and len(list(csv.reader(io.StringIO(X.to_csv(d, "symptoms"))))) == 2)

sym = list(csv.reader(io.StringIO(X.to_csv(d, "symptoms"))))
check("symptoms csv row", sym[1] == ["2026-01-06", "nausea", "2"], sym)
reg = list(csv.reader(io.StringIO(X.to_csv(d, "regimens"))))
check("regimens csv row: dose and empty ended_on", reg[1][reg[0].index("dose_mg")] == "0.5"
      and reg[1][reg[0].index("ended_on")] == "", reg)
for lead in "=+-@\t\r":
    check(f"formula lead {lead!r} quoted", X._safe(lead + "x").startswith("'"))
check("plain text untouched", X._safe("felt fine") == "felt fine" and X._safe(2) == 2)
S.regimens = S.doses = S.symptoms = lambda *a, **k: []
empty = X.build(None, 1)
check("empty gives empty arrays and header-only csv", empty["doses"] == [] and
      X.to_csv(empty, "doses").strip() == ",".join(X.DOSE_FIELDS))

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall ok")
