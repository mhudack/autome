"""Modeled GLP-1 level curve (HUD-147).

An estimate from the label's half-life and Tmax, never a measurement. The
longevity physician's constraints, each held here and not in the screen:

  * the unit is percent of steady state, never ng/mL;
  * half-lives and Tmax come from the US labels only (HALF_LIFE below);
  * a +/-30% band around the estimate;
  * the curve stops at the moment it was asked for: no projection;
  * a missed dose adds nothing (it is a gap, listed in `missed_days`);
  * one curve per drug, never summed across drugs;
  * a compounded product is modeled from the logged mg and flagged
    `strength_unverified`;
  * a daily liraglutide, or any drug with no label half-life here, gets a
    phase strip (days since the last dose), not a curve;
  * the injection site is not modeled.

Model: one compartment, first-order absorption and elimination. A unit dose
gives f(t) = ka/(ka-ke) * (e^-ke t - e^-ka t); ke = ln2 / half-life, and ka
is the rate whose peak falls at Tmax. Doses add (superposition). The integral
of f is 1/ke, so a dose D repeated every tau days settles to an average of
D/(ke*tau); that is 100%. At each moment 100% is the average steady state for
the dose strength the person was on then (the latest taken dose), so a step up
reads above 100% for a few weeks and the first weeks read below it.

Pure: no database, no network.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from . import catalog as C

BAND = 0.30                # +/-30% of the estimate
LOOKBACK_DAYS = 70         # ten half-lives of the slowest drug; older doses are under 0.1%
STRIP_MAX_DAYS = LOOKBACK_DAYS  # a strip older than this is a drug long stopped
MIN_PCT = 1.0              # below this the line breaks: the drug is effectively gone
SAMPLES_PER_DAY = 4


@dataclass(frozen=True)
class PK:
    half_life_days: float
    tmax_days: float
    half_life_text: str
    tmax_text: str


# From the US prescribing information, as the physician read it. Midpoint of a
# labeled Tmax range where the label gives a range.
_SEMA_INJ = PK(7.0, 2.0, "about 1 week", "1 to 3 days")
_SEMA_ORAL = PK(7.0, 1 / 24, "about 1 week", "about 1 hour")
_TIRZ = PK(5.0, 40 / 24, "about 5 days", "8 to 72 hours")
_DULA = PK(5.0, 2.0, "about 5 days", "24 to 72 hours")

HALF_LIFE: dict[tuple[str, str], PK] = {
    ("semaglutide", C.INJECTION): _SEMA_INJ,
    ("semaglutide", C.ORAL): _SEMA_ORAL,
    ("tirzepatide", C.INJECTION): _TIRZ,
    ("dulaglutide", C.INJECTION): _DULA,
}


def pk_for(drug_id: str, route: str) -> Optional[PK]:
    d = C.get(drug_id)
    if d is None or d.custom_name or not d.generic:
        return None
    if d.compounded and route == C.ORAL:
        return None   # no label, and tablet absorption varies too much for a band
    return HALF_LIFE.get((d.generic, route))


def _solve_ka(ke: float, tmax: float) -> float:
    """The absorption rate whose one-compartment peak is at `tmax` days."""
    def peak(ka: float) -> float:
        return math.log(ka / ke) / (ka - ke)
    lo, hi = ke * 1.0001, ke * 2.0
    while peak(hi) > tmax and hi < 1e6:
        hi *= 2
    for _ in range(80):
        mid = (lo + hi) / 2
        if peak(mid) > tmax:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def unit_response(pk: PK):
    ke = math.log(2) / pk.half_life_days
    ka = _solve_ka(ke, pk.tmax_days)

    def f(t: float) -> float:
        if t <= 0:
            return 0.0
        return ka / (ka - ke) * (math.exp(-ke * t) - math.exp(-ka * t))
    return f, ke


@dataclass(frozen=True)
class TakenDose:
    at: datetime            # aware
    mg: float
    interval_days: float    # the regimen's gap between doses


def interval_for(schedule: str, interval_days) -> float:
    if schedule == C.DAILY:
        return 1.0
    if schedule == C.EVERY_N_DAYS and interval_days:
        return float(interval_days)
    return 7.0


def curve(pk: PK, doses: list[TakenDose], start: date, end: date, now: datetime, tz) -> list[dict]:
    """Points from `start` through `end`, never past `now`: {t, pct, low,
    high}, `t` an ISO time in `tz`. pct is None where the level is under
    MIN_PCT, so the line breaks instead of drawing a zero. The arithmetic is
    in UTC, so a clock change doesn't move a dose."""
    f, ke = unit_response(pk)
    doses = sorted(doses, key=lambda d: d.at.astimezone(timezone.utc))
    ats = [d.at.astimezone(timezone.utc) for d in doses]
    lo = 0   # first dose still inside the lookback window

    def point(t: datetime) -> dict:
        nonlocal lo
        tu = t.astimezone(timezone.utc)
        while lo < len(ats) and (tu - ats[lo]).total_seconds() > LOOKBACK_DAYS * 86400:
            lo += 1
        hi = lo
        while hi < len(ats) and ats[hi] <= tu:
            hi += 1
        pct = None
        if hi > lo and doses[hi - 1].mg > 0:
            ref = doses[hi - 1]
            total = sum(doses[k].mg * f((tu - ats[k]).total_seconds() / 86400) for k in range(lo, hi))
            pct = total * ke * ref.interval_days / ref.mg * 100
        if pct is None or pct < MIN_PCT:
            return {"t": t.isoformat(), "pct": None, "low": None, "high": None}
        return {"t": t.isoformat(), "pct": round(pct, 1),
                "low": round(pct * (1 - BAND), 1), "high": round(pct * (1 + BAND), 1)}

    # Sample in UTC from the local start of `start`; the clock moves forward only.
    t = datetime(start.year, start.month, start.day, tzinfo=tz).astimezone(timezone.utc)
    step = timedelta(days=1) / SAMPLES_PER_DAY
    stop = min(now, datetime(end.year, end.month, end.day, tzinfo=tz).astimezone(timezone.utc) + timedelta(days=1))
    out: list[dict] = []
    last = None
    while t <= stop:
        out.append(point(t.astimezone(tz)))
        last = t
        t += step
    if stop == now and (last is None or last < now):
        out.append(point(now.astimezone(tz)))
    return out


def as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
