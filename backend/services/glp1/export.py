"""GLP-1 export (HUD-149, item 2.6): the person's regimens, doses and
symptoms as JSON, or one table at a time as CSV.

Rows are the database's, for the caller only (every query is scoped by
user_id). Times carry their timezone: `taken_at` is ISO 8601 with its
offset and `tz` names the zone the dose was logged in. Doses are in mg.
Free text (a dose note) is neutralized against spreadsheet formulas in CSV.
Nothing here is logged or sent anywhere.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from . import store as S

CSV_PARTS = ("regimens", "doses", "symptoms")

REGIMEN_FIELDS = ("id", "drug_id", "custom_name", "compounded", "route", "dose_mg", "entered_units",
                  "concentration_mg_per_ml", "schedule", "interval_days", "weekday", "started_on",
                  "ended_on")
DOSE_FIELDS = ("id", "regimen_id", "status", "taken_at", "tz", "local_date", "dose_mg", "site", "note",
               "created_at")
SYMPTOM_FIELDS = ("local_date", "symptom", "severity")

# No row cap beyond what a person can have logged; doses are read in full.
_ALL_DOSES = 100_000


def _regimen(r: dict) -> dict:
    out = {f: r.get(f) for f in REGIMEN_FIELDS}
    for k in ("started_on", "ended_on"):
        out[k] = out[k].isoformat() if out[k] else None
    return out


def build(conn, user_id) -> dict[str, Any]:
    regs = S.regimens(conn, user_id)
    ds = S.doses(conn, user_id, limit=_ALL_DOSES)
    syms = S.symptoms(conn, user_id)
    return {
        "regimens": [_regimen(r) for r in regs],
        "doses": [{k: v for k, v in S.dose_json(d).items() if k != "client_id"} for d in ds],
        "symptoms": [{"local_date": s["local_date"].isoformat(), "symptom": s["symptom"],
                      "severity": s["severity"]} for s in syms],
        "note": "Severity: 0 none, 1 mild, 2 moderate, 3 severe. Doses are in mg. "
                "Times are ISO 8601 with their offset; tz is the zone the dose was logged in.",
    }


def _safe(v: Any) -> Any:
    """A cell that starts with = + - @ tab or CR would run as a formula in a
    spreadsheet; a leading apostrophe makes it text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_csv(data: dict, part: str) -> str:
    fields = {"regimens": REGIMEN_FIELDS, "doses": DOSE_FIELDS, "symptoms": SYMPTOM_FIELDS}[part]
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(fields)
    for row in data[part]:
        w.writerow(["" if row.get(f) is None else _safe(row.get(f)) for f in fields])
    return out.getvalue()
