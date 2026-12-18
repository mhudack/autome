"""The demo's data (HUD-30): committed fixtures, shaped for the demo routes.

Pure. Standard library only: no database, no Claude, no network, nothing
from the rest of the backend. backend/routers/test_demo_isolation.py scans
this file's imports and fails on any of those, because the demo is reachable
by anyone on the internet without signing in, and the only safe thing for
such a route to read is a file that was committed to the repo.

The fixtures (backend/data/demo/*.json) come from scripts/gen_demo_fixtures.py
and store dates as day offsets, 0 being today. `shift_day` turns an offset
into a date against a `today` the caller passes in, so every function here is
a function of (fixtures, today) and nothing else.

Payloads are built once per (resource, today, days) and kept as bytes with
their ETag. A year of daily rows is about 60 KB, so the cache stays small.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "demo"

# The only files a demo route can serve. Loaded once, at import, by name from
# this list: nothing a caller sends is ever part of a path.
_FILES = ("persona", "daily", "workouts", "labs", "pgx", "journal", "answers")


def _load() -> dict:
    out = {}
    for name in _FILES:
        with open(DATA_DIR / f"{name}.json", encoding="utf-8") as fh:
            out[name] = json.load(fh)
    return out


FIXTURES = _load()

DEFAULT_DAYS = 90
MAX_DAYS = 365
# The only windows served, so a cache holds four variants per resource, not
# 365 (D-13, security review S3).
DAY_WINDOWS = (7, 30, 90, 365)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def shift_day(offset: int, today: date) -> str:
    """Day offset → ISO date, against `today`."""
    return (today + timedelta(days=int(offset))).isoformat()


def us_date(offset: int, today: date) -> str:
    """Day offset → 'Aug 16, 2026' (en-US, as the app writes dates)."""
    d = today + timedelta(days=int(offset))
    return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"


def clamp_days(raw) -> int:
    """A `days` query value → one of DAY_WINDOWS: the smallest window that
    covers it, 365 at most. Anything that isn't a short run of digits is the
    default. Never raises and never echoes what it was given."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        n = raw
    elif isinstance(raw, str) and 0 < len(raw) <= 6 and raw.isascii() and raw.isdigit():
        n = int(raw)
    else:
        return DEFAULT_DAYS
    return next((w for w in DAY_WINDOWS if n <= w), MAX_DAYS)


# ── Builders: (fixtures, today, …) → JSON-able ─────────────────────────────

# HUD-425: the demo person's display units, the five units.* keys, resolved
# the way GET /api/preferences resolves anyone's (services/units.py): nothing
# chosen, so from the primary address, and a US address gives the imperial
# set. Written out here because this module imports nothing from the
# backend; test_demo_units.py checks it equals units.resolve() for the
# persona, so a persona with a US address fails there until this follows.
_METRIC_UNITS = {"units.body_weight": "kg", "units.lifting": "kg", "units.temperature": "c",
                 "units.distance": "km", "units.height": "cm", "units.labs": "si"}


def demo_units() -> dict:
    return dict(_METRIC_UNITS)


def build_profile(today: date) -> dict:
    p = FIXTURES["persona"]["persona"]
    return {
        "display_name": p["display_name"],
        "first_name": p["first_name"],
        "sex": p["sex"],
        "age_years": p["age_years"],
        "height_cm": p["height_cm"],
        "first_day": shift_day(FIXTURES["daily"]["rows"][0]["day"], today),
        "last_day": shift_day(FIXTURES["daily"]["rows"][-1]["day"], today),
        "synthetic": True,
        "units": demo_units(),
    }


def build_daily(today: date, days: int) -> dict:
    rows = [r for r in FIXTURES["daily"]["rows"] if r["day"] > -days]
    out = []
    for r in rows:
        row = {k: v for k, v in r.items() if k != "day"}
        row["date"] = shift_day(r["day"], today)
        out.append(row)
    return {"days": days, "rows": out}


def build_workouts(today: date, days: int) -> dict:
    out = []
    for w in FIXTURES["workouts"]["workouts"]:
        if w["day"] <= -days:
            continue
        row = {k: v for k, v in w.items() if k != "day"}
        row["date"] = shift_day(w["day"], today)
        out.append(row)
    out.reverse()                      # newest first, as the app lists them
    return {"days": days, "workouts": out}


def build_blood_trends(today: date) -> list:
    """The shape of GET /api/blood/trends: one series per marker."""
    series: dict = {}
    order = []
    for rep in FIXTURES["labs"]["reports"]:
        for r in rep["results"]:
            key = r["canonical_id"]
            if key not in series:
                order.append(key)
                series[key] = {
                    "canonical_id": key,
                    "biomarker_name": r["name"],
                    "category": r["category"],
                    "unit": r["unit"],
                    "unresolved": None,
                    "data_points": [],
                }
            series[key]["data_points"].append({
                "date": shift_day(rep["day"], today),
                "value": r["value"],
                "flag": r["flag"],
                "range_low": r["range_low"],
                "range_high": r["range_high"],
            })
    return [series[k] for k in order]


def build_blood_reports(today: date) -> dict:
    """The shape of GET /api/blood/reports, newest first, plus each report's
    results so the demo needs no per-report route."""
    reps = []
    for rep in reversed(FIXTURES["labs"]["reports"]):
        reps.append({
            "id": rep["report_no"],
            "test_date": shift_day(rep["day"], today),
            "lab_name": rep["lab_name"],
            "filename": None,
            "biomarker_count": len(rep["results"]),
            "parser": "rules",
            "date_source": "report",
            "unread_count": 0,
            "created_at": None,
            "fasting": rep["fasting"],
            "results": rep["results"],
        })
    return {"reports": reps, "total": len(reps)}


def build_pgx() -> dict:
    p = FIXTURES["pgx"]
    return {"source": p["source"], "genes": p["genes"], "statins": p["statins"]}


def build_journal(today: date) -> dict:
    pages = []
    for pg in reversed(FIXTURES["journal"]["pages"]):
        pages.append({"date": shift_day(pg["day"], today), "title": pg["title"],
                      "body": pg["body"], "mood": pg["mood"]})
    return {"pages": pages}


_PLACEHOLDER = re.compile(r"\{\{day:(-?\d{1,3})\}\}")


def render_answer_text(text: str, today: date) -> str:
    """`{{day:-95}}` → 'Jul 8, 2026'. The answers were written against day
    offsets so the dates in them move with the data."""
    return _PLACEHOLDER.sub(lambda m: us_date(int(m.group(1)), today), text)


def build_answers(today: date) -> dict:
    a = FIXTURES["answers"]
    return {
        "model": a["model"],
        "model_name": a["model_name"],
        "written": a["written"],
        "answers": [
            {
                "slug": x["slug"],
                "question": x["question"],
                "answer": render_answer_text(x["answer"], today),
                "sources": x["sources"],
            }
            for x in a["answers"]
        ],
    }


# ── Bytes + ETag, cached ───────────────────────────────────────────────────

def _encode(obj) -> tuple[bytes, str]:
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode("utf-8")
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    return body, etag


@lru_cache(maxsize=1024)
def payload(resource: str, today: date, days: int = DEFAULT_DAYS) -> tuple[bytes, str]:
    """The response body and ETag for one resource. `resource` is one of the
    fixed names below; anything else is a KeyError, never a file lookup."""
    builders = {
        "profile": lambda: build_profile(today),
        "daily": lambda: build_daily(today, days),
        "workouts": lambda: build_workouts(today, days),
        "blood_trends": lambda: build_blood_trends(today),
        "blood_reports": lambda: build_blood_reports(today),
        "pgx": build_pgx,
        "journal": lambda: build_journal(today),
        "answers": lambda: build_answers(today),
    }
    return _encode(builders[resource]())


RESOURCES = ("profile", "daily", "workouts", "blood_trends", "blood_reports", "pgx", "journal", "answers")
