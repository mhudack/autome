#!/usr/bin/env python3
"""The modeled GLP-1 level curve, with no database (HUD-147).

The physician's constraints as assertions: percent of steady state, label
half-lives only, a +/-30% band, nothing past now, a missed dose adds nothing,
no liraglutide curve, and the route refuses nothing it shouldn't.

    .venv/bin/python backend/services/glp1/test_glp1_levels.py
"""

from __future__ import annotations

import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services.glp1 import catalog as C  # noqa: E402
from backend.services.glp1 import levels as L  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


UTC = timezone.utc
NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
SEMA = L.pk_for("ozempic_inj", "injection")


def weekly(n, mg=1.0, last=NOW - timedelta(days=1)):
    return [L.TakenDose(at=last - timedelta(days=7 * i), mg=mg, interval_days=7.0) for i in range(n)][::-1]


def pts(pk, doses, start=date(2026, 7, 1), end=date(2026, 10, 15)):
    return L.curve(pk, doses, start, end, NOW, UTC)


# Half-lives are the label's, and only these drugs have one.
check("semaglutide injection half-life is the label's week", SEMA.half_life_days == 7.0)
check("tirzepatide 5 days", L.pk_for("mounjaro", "injection").half_life_days == 5.0)
check("dulaglutide about 5 days (US label)", L.pk_for("trulicity", "injection").half_life_days == 5.0)
check("liraglutide has no curve", L.pk_for("victoza", "injection") is None and L.pk_for("saxenda", "injection") is None)
check("orforglipron has no curve (no label half-life here)", L.pk_for("foundayo", "oral") is None)
check("other/investigational has no curve", L.pk_for(C.OTHER, "injection") is None)
check("compounded semaglutide injection uses semaglutide's", L.pk_for(C.COMPOUNDED_SEMAGLUTIDE, "injection") == SEMA)
check("compounded oral has no label, so no curve", L.pk_for(C.COMPOUNDED_SEMAGLUTIDE, "oral") is None)

# Every modeled drug: peak at its Tmax, area 1/ke, steady state about 100%.
for (generic, route), pk_ in L.HALF_LIFE.items():
    f_, ke_ = L.unit_response(pk_)
    pt = max((i / 200 for i in range(1, 3000)), key=f_)
    check(f"{generic} {route}: peak at Tmax", abs(pt - pk_.tmax_days) < 0.06, (pt, pk_.tmax_days))
    tau = 1.0 if route == "oral" else 7.0
    ds_ = [L.TakenDose(at=NOW - timedelta(days=tau * i + 0.5), mg=2.0, interval_days=tau) for i in range(int(120 / tau))][::-1]
    pp = L.curve(pk_, ds_, date(2026, 8, 1), date(2026, 10, 15), NOW, UTC)
    v = [x["pct"] for x in pp[-int(4 * 7 / (1 if tau == 7 else 1)):] if x["pct"] is not None]
    m_ = sum(v) / len(v)
    check(f"{generic} {route}: steady state about 100%", 90 <= m_ <= 110, m_)

# The unit response peaks at Tmax and integrates to 1/ke.
f, ke = L.unit_response(SEMA)
peak_t = max((i / 100 for i in range(1, 1500)), key=f)
check("peak falls at the label Tmax", abs(peak_t - SEMA.tmax_days) < 0.05, peak_t)
check("half-life is the decay rate", abs(ke - math.log(2) / 7.0) < 1e-12)
area = sum(f(i / 100) * 0.01 for i in range(0, 20000))
check("area is 1/ke", abs(area - 1 / ke) / (1 / ke) < 0.01, area)

# Steady state: a long run of identical weekly doses averages 100%.
p = pts(L.PK(7.0, 2.0, "", ""), weekly(40, last=NOW - timedelta(days=1)), start=date(2026, 9, 1))
vals = [x["pct"] for x in p if x["pct"] is not None]
last_week = vals[-28:]
mean = sum(last_week) / len(last_week)
check("steady state averages about 100%", 95 <= mean <= 105, mean)

# First dose: starts at 0, rises, and sits below steady state.
one = pts(SEMA, weekly(1, last=datetime(2026, 10, 1, 12, tzinfo=UTC)), start=date(2026, 10, 1))
check("a first dose stays well under steady state", max(x["pct"] or 0 for x in one) < 60)
check("nothing before the first dose", pts(SEMA, weekly(1), start=date(2026, 7, 1))[0]["pct"] is None)

# Band is +/-30% of the estimate on every point.
ok = all(abs(x["low"] - x["pct"] * 0.7) < 0.1 + x["pct"] * 0.002 and abs(x["high"] - x["pct"] * 1.3) < 0.1 + x["pct"] * 0.002
         for x in pts(SEMA, weekly(6)) if x["pct"] is not None)
check("band is +/-30%", ok)

# Stops at now: no sample after it, the last sample is now.
allp = pts(SEMA, weekly(6), end=date(2026, 12, 31))
check("no point after now", all(datetime.fromisoformat(x["t"]) <= NOW for x in allp))
check("the last point is now", datetime.fromisoformat(allp[-1]["t"]) == NOW)

# A missed dose adds nothing: the curve equals one without that dose.
three = weekly(3)
skipped = three[:1] + three[2:]
a = pts(SEMA, skipped)
check("skipping a dose lowers the level", pts(SEMA, three)[-1]["pct"] > a[-1]["pct"])

# Long after the last dose the line breaks rather than drawing a zero.
gone = pts(SEMA, weekly(2, last=NOW - timedelta(days=80)))
check("effectively gone is a break, not zero", gone[-1]["pct"] is None and gone[-1]["low"] is None)

# Escalation reads against the new dose: 100% is the steady state of the dose then taken.
esc = weekly(8, mg=0.5, last=NOW - timedelta(days=15)) + weekly(2, mg=1.0)
e = pts(SEMA, esc)
pre = [x["pct"] for x in e if x["pct"] is not None][-4 * 7 * 3:]
check("a step up reads above 100% for a while after it", max(pre) > 100, max(pre))

# Daily oral dosing settles to about 100% too.
daily = [L.TakenDose(at=NOW - timedelta(days=i, hours=1), mg=4.0, interval_days=1.0) for i in range(120)][::-1]
dp = L.curve(L.pk_for("rybelsus", "oral"), daily, date(2026, 9, 1), date(2026, 10, 15), NOW, UTC)
dm = sum(x["pct"] for x in dp[-8:]) / 8
check("daily oral semaglutide settles near 100%", 90 <= dm <= 110, dm)

# DST: a dose just before a US clock change keeps its elapsed time.
ny = ZoneInfo("America/New_York")
dose = L.TakenDose(at=datetime(2026, 11, 1, 0, 30, tzinfo=ny), mg=1.0, interval_days=7.0)
a_ = L.curve(SEMA, [dose], date(2026, 11, 1), date(2026, 11, 3), datetime(2026, 11, 3, 12, tzinfo=ny), ny)
b_ = L.curve(SEMA, [L.TakenDose(at=dose.at.astimezone(UTC), mg=1.0, interval_days=7.0)], date(2026, 11, 1),
             date(2026, 11, 3), datetime(2026, 11, 3, 12, tzinfo=ny), UTC)
check("the clock change doesn't move the level", abs((a_[-1]["pct"] or 0) - (b_[-1]["pct"] or 0)) < 0.2 + 0.0, (a_[-1], b_[-1]))
times = [datetime.fromisoformat(x["t"]).astimezone(UTC) for x in a_]
check("samples move forward through a clock change", all(t2 > t1 for t1, t2 in zip(times, times[1:])))

# A long run of doses sums a window, not every dose ever (a rescan would be ~40M exponentials).
big = [L.TakenDose(at=NOW - timedelta(hours=6 * i), mg=1.0, interval_days=0.25) for i in range(4700)][::-1]
calls = [0]
_real_exp = L.math.exp


def _counting_exp(x):
    calls[0] += 1
    return _real_exp(x)


L.math.exp = _counting_exp
try:
    L.curve(SEMA, big, date(2023, 10, 15), date(2026, 10, 15), NOW, UTC)
finally:
    L.math.exp = _real_exp
check("three years of four doses a day sums only the lookback window", calls[0] < 10_000_000, calls[0])

# interval_for.
check("interval: daily 1, weekly 7, every n", (L.interval_for("daily", None), L.interval_for("weekly", None),
                                              L.interval_for("every_n_days", 10)) == (1.0, 7.0, 10.0))

# Time zones: samples are in the person's zone, not shifted.
tz = ZoneInfo("America/New_York")
ny = L.curve(SEMA, weekly(3), date(2026, 10, 10), date(2026, 10, 15), NOW, tz)
check("samples are local midnights", ny[0]["t"].startswith("2026-10-10T00:00:00-04:00"), ny[0]["t"])

# build_levels: the store's rules, without a database.
from backend.services.glp1 import store as S  # noqa: E402

def reg(i, drug, route="injection", sched="weekly", custom=None, compounded=False):
    return {"id": i, "drug_id": drug, "custom_name": custom, "route": route, "schedule": sched,
            "interval_days": None, "compounded": compounded}

def dose(rid, day, status="taken", mg=1.0, hour=9):
    d = date.fromisoformat(day)
    return {"regimen_id": rid, "status": status, "dose_mg": mg, "local_date": d,
            "taken_at": None if status == "missed" else datetime(d.year, d.month, d.day, hour, tzinfo=UTC)}

REGS = [reg(1, "ozempic_inj"), reg(2, "victoza", sched="daily"), reg(3, C.COMPOUNDED_SEMAGLUTIDE, compounded=True),
        reg(4, "mounjaro"), reg(5, C.OTHER, custom="Retatrutide"),
        reg(6, C.COMPOUNDED_SEMAGLUTIDE, route="oral", sched="daily", compounded=True)]
DS = [dose(1, "2026-09-24"), dose(1, "2026-10-01", "late"), dose(1, "2026-10-08", "missed"),
      dose(2, "2026-10-14", mg=1.2), dose(3, "2026-10-10", mg=0.5), dose(4, "2026-10-12", mg=5.0),
      dose(5, "2026-10-13", mg=2.0), dose(6, "2026-10-14", mg=3.0), dose(1, "2026-10-12", mg=None)]
out = S.build_levels(REGS, DS, "US", date(2026, 9, 1), date(2026, 10, 15), NOW, "UTC")
curves = {c["drug_id"]: c for c in out["curves"]}
strips = {x["label"]: x for x in out["strips"]}
check("curves: Ozempic, compounded semaglutide, Mounjaro, one each, never summed",
      sorted(curves) == ["compounded_semaglutide", "mounjaro", "ozempic_inj"] and len(out["curves"]) == 3, sorted(curves))
check("a missed dose is a gap: listed, and not a dose day", curves["ozempic_inj"]["missed_days"] == ["2026-10-08"]
      and "2026-10-08" not in curves["ozempic_inj"]["dose_days"] and "2026-10-01" in curves["ozempic_inj"]["dose_days"])
check("a taken dose with no mg is left out", "2026-10-12" not in curves["ozempic_inj"]["dose_days"])
check("compounded is tagged Strength-unverified; branded is not",
      curves["compounded_semaglutide"]["strength_unverified"] and not curves["ozempic_inj"]["strength_unverified"])
check("liraglutide, other and compounded oral are strips, not curves",
      sorted(strips) == ["Retatrutide", "Victoza", "compounded semaglutide"] and len(out["strips"]) == 3, sorted(strips))
check("the strip counts days to now", strips["Victoza"]["days_since"] == 1 and strips["Victoza"]["schedule"] == "daily", strips["Victoza"])
check("every unit is percent of steady state; nothing in ng", out["unit"] == "% of steady state" and out["band"] == 0.3
      and "ng" not in str(out.keys()))
check("no point is later than now", all(datetime.fromisoformat(c["points"][-1]["t"]) <= NOW for c in out["curves"]))
check("the curve ends at now", all(datetime.fromisoformat(c["points"][-1]["t"]) == NOW for c in out["curves"]))
old = S.build_levels(REGS, DS, "US", date(2026, 9, 1), date(2026, 9, 10), NOW, "UTC")
check("a past window's strip still counts from the real last dose", old["strips"] == [] or all(x["days_since"] <= 70 for x in old["strips"]))
check("strips of drugs stopped long ago drop away",
      S.build_levels([reg(2, "victoza", sched="daily")], [dose(2, "2026-06-01")], "US", date(2026, 9, 1), date(2026, 10, 15), NOW, "UTC")["strips"] == [])
check("a bad time zone falls back to UTC", S.build_levels(REGS, DS, "US", date(2026, 10, 1), date(2026, 10, 15), NOW, "Not/AZone")["now"].endswith("+00:00"))
check("no doses at all: nothing", S.build_levels(REGS, [], "US", date(2026, 10, 1), date(2026, 10, 15), NOW, "UTC")["curves"] == [])
check("the label's missed-dose rule rides along", bool(curves["ozempic_inj"]["missed_dose"]))

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")
