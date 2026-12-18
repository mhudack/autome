#!/usr/bin/env python3
"""HUD-432: the current zone follows the newest evidence, not a carried-over
New York. Run: .venv/bin/python backend/services/test_location_stale_zone.py
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import location as L  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


NY, LDN = (40.71, -74.0), (51.5, -0.12)


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class DB:
    """fixes: [(ts_utc, (lat, lon))]; device: (tz, aware updated_at) | None;
    days: {iso day: (primary_tz, tz_source)}."""

    def __init__(self, fixes=(), device=None, days=None):
        self.fixes, self.device, self.days = sorted(fixes), device, days or {}
        self.savepoints = []

    def rollback(self):
        pass

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "SAVEPOINT" in q:
            self.savepoints.append(q)
            return _Cur([])
        if q.startswith("SELECT tz, updated_at FROM user_time_zones"):
            return _Cur([{"tz": self.device[0], "updated_at": self.device[1]}] if self.device else [])
        if "FROM location_fixes" in q and q.startswith("SELECT"):
            before = params[1]
            if "ts_utc >=" in q:
                lo, hi = params[1], params[2]
                return _Cur(sorted(({"lat": p[0], "lon": p[1], "ts_utc": t}
                                    for t, p in self.fixes if lo <= t < hi), key=lambda r: r["ts_utc"]))
            rows = [{"lat": p[0], "lon": p[1], "ts_utc": t} for t, p in self.fixes
                    if t <= before and (len(p) < 3 or p[2] <= L.MAX_TRUSTED_ACCURACY_M)]
            rows.sort(key=lambda r: r["ts_utc"], reverse=True)
            if q.startswith("SELECT ts_utc FROM"):
                return _Cur([{"ts_utc": r["ts_utc"]} for r in rows[:1]])
            if "ts_utc >=" in q:
                lo, hi = params[1], params[2]
                return _Cur(sorted(({"lat": p[0], "lon": p[1], "ts_utc": t}
                                    for t, p in self.fixes if lo <= t < hi), key=lambda r: r["ts_utc"]))
            return _Cur(rows[:1])
        if q.startswith("SELECT primary_tz, tz_source FROM location_days"):
            d = self.days.get(str(params[1]))
            return _Cur([{"primary_tz": d[0], "tz_source": d[1]}] if d else [])
        if q.startswith("SELECT primary_tz FROM location_days"):
            before = str(params[1])
            ds = [k for k in self.days if k < before]
            return _Cur([{"primary_tz": self.days[max(ds)][0]}] if ds else [])
        raise AssertionError(q)


def utc(*a):
    return datetime(*a)


ny_fix = (utc(2026, 10, 26, 12, 13), NY)
london_report = ("Europe/London", datetime(2026, 10, 31, 16, 38, tzinfo=timezone.utc))
now = utc(2026, 11, 7, 11, 0)

print("stale New York fix, device later reported London")
db = DB([ny_fix], london_report, {"2026-11-06": ("America/New_York", "carried")})
check("tz_at now is London", L.tz_at(db, 1, now) == "Europe/London")
check("tz_for a carried day is London", L.tz_for(db, 1, "2026-11-06") == "Europe/London")
check("a day before the device report stays New York", L.tz_at(db, 1, utc(2026, 10, 28, 12)) == "America/New_York")

print("a fresh fix beats the device zone")
db = DB([(utc(2026, 11, 7, 9, 0), NY)], london_report)
check("fresh New York fix wins", L.tz_at(db, 1, now) == "America/New_York")

print("New York fix, then London fix: London wins")
db = DB([ny_fix, (utc(2026, 10, 30, 10, 0), LDN)], None)
check("London wins", L.tz_at(db, 1, utc(2026, 10, 30, 12)) == "Europe/London")

print("no fixes, no device zone: Europe/London")
db = DB()
check("tz_at falls back to London", L.tz_at(db, 1, now) == "Europe/London")
check("tz_for falls back to London", L.tz_for(db, 1, "2026-11-07") == "Europe/London")

print("a device report older than the newest fix is ignored")
db = DB([(utc(2026, 11, 1, 9, 0), NY)], london_report)
check("older report ignored", L.tz_at(db, 1, utc(2026, 11, 7, 11)) == "America/New_York")

print("rollup: a no-fix day follows the device zone")
db = DB([ny_fix], london_report)
check("resolve_day_tz", L.resolve_day_tz(db, 1, "2026-11-05")[1] == "Europe/London")

print("rollup keeps the full tuple")
check("start_tz is where he woke, end_tz the device zone",
      L.resolve_day_tz(DB([ny_fix], london_report), 1, "2026-11-05")
      == ("Europe/London", "Europe/London", "carried"))
check("a day the report falls inside: wakes in New York, ends in London",
      L.resolve_day_tz(DB([ny_fix], london_report, {"2026-10-30": ("America/New_York", "carried")}), 1, "2026-10-31")[:2]
      == ("America/New_York", "Europe/London"))

print("the 36 hour edge")
db = DB([(utc(2026, 11, 6, 0, 0), NY)], ("Europe/London", datetime(2026, 11, 6, 6, tzinfo=timezone.utc)))
check("35h59m old: the fix", L.tz_at(db, 1, utc(2026, 11, 7, 11, 59)) == "America/New_York")
check("36h01m old: the later device report", L.tz_at(db, 1, utc(2026, 11, 7, 12, 1)) == "Europe/London")

print("an inaccurate recent fix does not make the zone fresh")
db = DB([ny_fix, (utc(2026, 11, 7, 10, 0), (51.5, -0.12, 50000))], london_report)
check("ignored", L.tz_at(db, 1, now) == "Europe/London")

print("only carried days are overridden; a day decided by fixes is final")
db = DB([ny_fix], london_report, {"2026-11-06": ("America/New_York", "fix")})
check("tz_source fix stays", L.tz_for(db, 1, "2026-11-06") == "America/New_York")

print("a bad device zone is ignored, and failures roll back to the savepoint only")
db = DB([ny_fix], ("Not/AZone", datetime(2026, 10, 31, tzinfo=timezone.utc)))
check("junk zone ignored", L.tz_at(db, 1, now) == "America/New_York")
class Boom(DB):
    def execute(self, sql, params=()):
        if "FROM user_time_zones" in sql:
            raise RuntimeError("boom")
        return super().execute(sql, params)
db = Boom([ny_fix], london_report)
check("a failing lookup keeps the carried zone", L.tz_at(db, 1, now) == "America/New_York")
check("and only rolled back to the savepoint", any(q.startswith("ROLLBACK TO SAVEPOINT") for q in db.savepoints))

print("day boundaries")
check("London July midnight", L._midnight_utc("Europe/London", "2026-07-03") == utc(2026, 7, 2, 23, 0))
check("London November midnight", L._midnight_utc("Europe/London", "2026-11-03") == utc(2026, 11, 3, 0, 0))
check("2026-10-25 is 25 hours in London",
      L.day_bounds_utc(DB(days={"2026-10-24": ("Europe/London", "fix")}), 1, "2026-10-25")
      == (utc(2026, 10, 24, 23, 0), utc(2026, 10, 26, 0, 0)))

print("UTC conversion by zone rules")
def to_utc(day, hh, mm, tz):
    return datetime.combine(date.fromisoformat(day), datetime.min.time().replace(hour=hh, minute=mm),
                            tzinfo=ZoneInfo(tz)).astimezone(timezone.utc).replace(tzinfo=None)
check("London November is UTC+0", to_utc("2026-11-03", 8, 0, "Europe/London") == utc(2026, 11, 3, 8, 0))
check("London July is UTC+1", to_utc("2026-07-03", 8, 0, "Europe/London") == utc(2026, 7, 3, 7, 0))
check("DST-change day, before the change (BST)", to_utc("2026-10-25", 0, 30, "Europe/London") == utc(2026, 10, 24, 23, 30))
check("DST-change day, after the change (GMT)", to_utc("2026-10-25", 12, 0, "Europe/London") == utc(2026, 10, 25, 12, 0))

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")
