#!/usr/bin/env python3
"""Deficit mode: today's goal from actual burn, and an end of day estimate
that converges over waking hours (HUD-458, reversing HUD-414).

Today's goal is the burn so far minus the deficit. The end of day burn estimate
holds non-active burn at its typical level and adds the active burn still to
come, by the person's own shape of the day from Oura's MET data. Finished days
keep their actual burn and a later day plans from typical.

Covers the pure rule (services/planned_burn.py), the REST `_day_goal` against
a fake database, and the MCP mirror `_mcp_day_goal` against in-memory SQLite,
with the same data through both so they can't drift.

`python backend/services/test_planned_burn.py`.
"""

import inspect
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import food  # noqa: E402
from backend.services import planned_burn as PB  # noqa: E402
import dna_server as D  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


TODAY = "2026-10-31"
YESTERDAY = "2026-10-30"
TOMORROW = "2026-11-01"
LONDON = ZoneInfo("Europe/London")  # GMT on these dates
NEW_YORK = ZoneInfo("America/New_York")
DEFICIT = 500
BASE = 2000


def history(totals, end=TODAY):
    """{day: total} for the days before `end`, newest last."""
    d0 = date.fromisoformat(end)
    return {(d0 - timedelta(days=len(totals) - i)).isoformat(): t for i, t in enumerate(totals)}


# Ten ordinary days, 2000–2900 kcal. The 25th percentile of the sorted list
# [2000, 2100, ..., 2900] is at position 2.25: 2200 + 0.25 x 100 = 2225.
TEN = [2000 + 100 * i for i in range(10)]


def test_typical():
    check("25th percentile of ten days", PB.typical_full_day_burn(TEN) == 2225,
          PB.typical_full_day_burn(TEN))
    check("fewer than 7 days says nothing", PB.typical_full_day_burn(TEN[:6]) is None)
    check("unworn and half-synced days are left out",
          PB.typical_full_day_burn(TEN + [0, None, 400, 1100, 1300]) == 2225,
          PB.typical_full_day_burn(TEN + [0, None, 400, 1100, 1300]))
    check("left-out days don't count toward the 7",
          PB.typical_full_day_burn(TEN[:6] + [0, 500, 900]) is None)


def test_rule():
    g = PB.deficit_goal(1800, 2225, DEFICIT, BASE, "today")
    check("today's goal is the burn so far minus the deficit, below typical too",
          (g["goal"], g["basis"], g["planning_burn"]) == (1300, "so_far", 1800), g)
    g = PB.deficit_goal(3000, 2225, DEFICIT, BASE, "today")
    check("and above typical",
          (g["goal"], g["basis"]) == (2500, "so_far"), g)
    g = PB.deficit_goal(1800, 2225, DEFICIT, BASE, "past")
    check("a finished day keeps its actual burn",
          (g["goal"], g["basis"]) == (1300, "actual"), g)
    g = PB.deficit_goal(0, 2225, DEFICIT, BASE, "future")
    check("a later day plans from typical",
          (g["goal"], g["basis"], g["planning_burn"]) == (1725, "typical", 2225), g)
    for typical in (2225, None):
        g = PB.deficit_goal(0, typical, DEFICIT, BASE, "today")
        check(f"no burn yet today (typical {typical}): the base goal",
              (g["goal"], g["basis"], g["planning_burn"]) == (BASE, "none", None), g)
    g = PB.deficit_goal(1400, 2225, DEFICIT, BASE, "today")
    check("the 1200 floor holds", (g["goal"], g["floored"]) == (1200, True), g)
    later = [PB.deficit_goal(b, 2225, DEFICIT, BASE, "today")["goal"] for b in (1800, 2000, 2225, 2600)]
    check("today's goal rises as burn comes in", later == [1300, 1500, 1725, 2100], later)
    check("day_phase", [PB.day_phase(d, TODAY) for d in (YESTERDAY, TODAY, TOMORROW, None)]
          == ["past", "today", "future", "past"])


def at(hour, minute=0, day=TODAY, zone=LONDON):
    return datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00").replace(tzinfo=zone)


def test_sync_horizon():
    h = PB.sync_horizon
    now = at(21)
    raw = lambda n: json.dumps({"class_5_min": "1" * n, "met": {"items": [0] * 1440}})  # noqa: E731
    check("04:00 plus five minutes a character", h(now, raw(36)) == at(7), h(now, raw(36)))
    check("never after now", h(at(6), raw(36)) == at(6))
    check("an array running to now is now", h(now, raw(204)) == now)
    check("longer than a day is capped, then now", h(now, raw(5000)) == now)
    check("before 04:00 it's now", h(at(2), raw(36)) == at(2))
    check("already-decoded raw_json is fine", h(now, {"class_5_min": "1" * 36}) == at(7))
    for bad in (None, "", "not json", "[]", "{}", '{"class_5_min": null}', '{"class_5_min": 12}',
                '{"class_5_min": ""}', "[" * 200000):
        check(f"no class_5_min is the wall clock: {str(bad)[:20]!r}", h(now, bad) == now)
    check("the padded MET array doesn't count", h(now, json.dumps({"met": {"items": [0] * 1440}})) == now)


def test_waking_fraction():
    wake, bed = at(7), at(23)
    f = PB.waking_fraction
    check("f is 0 at wake", f(at(7), wake, bed) == 0.0)
    check("f is 0.5 halfway", f(at(15), wake, bed) == 0.5)
    check("f is 1 at bed", f(at(23), wake, bed) == 1.0)
    check("f clamps to 0 before wake", f(at(3), wake, bed) == 0.0)
    check("f clamps to 1 after bed", f(at(23, 30), wake, bed) == 1.0)
    check("bed before wake means wake + 16 hours", f(at(15), wake, at(6)) == 0.5)
    check("bed equal to wake means wake + 16 hours", f(at(15), wake, at(7)) == 0.5)
    # Oct 25 2026, London falls back at 02:00: wall clock 00:00 to 08:00 is 9 hours.
    d = "2026-10-25"
    check("elapsed time is real time across a clock change, not wall clock",
          abs(f(at(8, day=d), at(0, day=d), at(12, day=d)) - 9 / 13) < 1e-9)
    check("mixed offsets compare as instants",
          f(datetime(2026, 10, 31, 11, tzinfo=timezone(timedelta(hours=-4))), wake, bed) == 0.5)


def test_end_of_day_burn():
    # typical 2225: 2025 non-active + 200 active.
    e = lambda burn, active, share: PB.end_of_day_burn(burn, active, 2225, 2025, share)  # noqa: E731
    check("start of the day is typical", e(1900, 0, 0) == 2225, e(1900, 0, 0))
    check("midday: typical non-active, active so far, the active still to come",
          e(1950, 50, 0.25) == 2025 + 50 + 150, e(1950, 50, 0.25))
    check("evening: nothing still to come", e(2100, 180, 1) == 2025 + 180, e(2100, 180, 1))
    check("non-active isn't blended away with the day (no midday sag)",
          e(1900, 100, 0.5) == 2025 + 100 + 100, e(1900, 100, 0.5))
    check("non-active above typical is used as it stands",
          e(2150, 50, 0.25) == 2100 + 50 + 150, e(2150, 50, 0.25))
    check("share below 0 clamps", e(1950, 50, -3) == e(1950, 50, 0))
    check("share above 1 clamps", e(1950, 50, 3) == e(1950, 50, 1))
    check("no typical, no estimate", PB.end_of_day_burn(1825, 100, None, 2025, 0.5) is None)
    check("no typical non-active, no estimate", PB.end_of_day_burn(1825, 100, 2225, None, 0.5) is None)
    for share in (0, 0.5, 1):
        check(f"burn 0 at share {share} is typical: no data yet, not nothing burned", e(0, 0, share) == 2225)
    check("burn 0 and no typical, no estimate", PB.end_of_day_burn(0, 0, None, None, 0.5) is None)
    check("typical non-active above typical adds no active still to come",
          PB.end_of_day_burn(1500, 100, 2000, 2100, 0) == 2200)
    check("the estimate is never below the burn so far",
          all(e(b, a, x) >= b for b in (500, 2225, 3000) for a in (0, 400, 2000) for x in (0, 0.5, 1)))
    days = [(t, max(0, t - 2025)) for t in TEN]
    check("typical non-active is the median of total minus active", PB.typical_non_active(days) == 2025,
          PB.typical_non_active(days))
    check("typical non-active drops the same days as typical",
          PB.typical_non_active(days + [(0, 0), (None, 0), (400, 0), (1100, 0)]) == 2025)
    check("too few days, no typical non-active", PB.typical_non_active(days[:6]) is None)
    check("no days, no typical non-active", PB.typical_non_active([]) is None)


def mins(h, m=0):
    return h * 60 + m


def test_median_clock():
    m = PB.median_clock
    check("no times, no median", m([]) is None)
    check("evening times", m([mins(22), mins(23), mins(22, 30)]) == mins(22, 30))
    check("across midnight: 23:30, 00:00, 00:30 is midnight, not noon",
          m([mins(23, 30), mins(0), mins(0, 30)]) == 0)
    check("across midnight, even count", m([mins(23), mins(23, 30), mins(0, 30), mins(1)]) == 0)
    check("the median lands after midnight when most nights do",
          m([mins(23, 50), mins(0, 20), mins(0, 30), mins(0, 40), mins(1)]) == mins(0, 30))
    check("an outlier moves it less than a mean would",
          m([mins(22, 30)] * 4 + [mins(4)]) == mins(22, 30))
    check("a day sleeper's times around noon are fine too",
          m([mins(11, 30), mins(12), mins(12, 30)]) == mins(12))


def nights(bed_clock="23:00:00", wake_clock="06:30:00", offset="+00:00", n=10, last=YESTERDAY):
    """Long sleeps in the typical window, stamped the way Oura writes them."""
    d0 = date.fromisoformat(last)
    rows = []
    for i in range(1, n + 1):
        woke = d0 - timedelta(days=i)
        began = woke if bed_clock < "12" else woke - timedelta(days=1)
        rows.append((woke.isoformat(), f"{began.isoformat()}T{bed_clock}{offset}",
                     f"{woke.isoformat()}T{wake_clock}{offset}"))
    return rows


LAST_NIGHT = (TODAY, f"{YESTERDAY}T23:00:00+00:00", f"{TODAY}T08:00:00+00:00")


def test_waking_window():
    w = PB.waking_window
    wake, bed = w(TODAY, LONDON, nights() + [LAST_NIGHT])
    check("wake is the end of today's sleep, bed the typical bedtime",
          (wake, bed) == (at(8), at(23)), (wake, bed))
    wake, bed = w(TODAY, LONDON, nights())
    check("no sleep today: the typical wake time", wake == at(6, 30), wake)
    wake, bed = w(TODAY, LONDON, [])
    check("no sleep at all: 07:00 and wake + 16 hours", (wake, bed) == (at(7), at(23)), (wake, bed))
    wake, bed = w(TODAY, LONDON, [LAST_NIGHT])
    check("sleep today but no window: wake + 16 hours", (wake, bed) == (at(8), at(23) + timedelta(hours=1)), (wake, bed))
    _, bed = w(TODAY, LONDON, nights(bed_clock="00:30:00") + [LAST_NIGHT])
    check("a bedtime after midnight is tomorrow's date", bed == at(0, 30, day=TOMORROW), bed)
    mixed = nights(bed_clock="23:50:00", n=3) + nights(bed_clock="00:10:00", n=4)
    _, bed = w(TODAY, LONDON, mixed + [LAST_NIGHT])
    check("bedtimes either side of midnight average to the night, not noon",
          bed == at(0, 10, day=TOMORROW), bed)
    wake, bed = w(TODAY, LONDON, nights(bed_clock="13:00:00") + [(TODAY, f"{TODAY}T04:00:00+00:00", f"{TODAY}T14:00:00+00:00")])
    check("a typical bedtime before today's wake means wake + 16 hours",
          (wake, bed) == (at(14), at(6, day=TOMORROW)), (wake, bed))
    # Woke 07:00 in New York: 11:00 UTC, stamped with the local offset.
    ny = (TODAY, f"{YESTERDAY}T23:00:00-04:00", f"{TODAY}T07:00:00-04:00")
    wake, bed = w(TODAY, NEW_YORK, nights() + [ny])
    check("after a flight, a London bedtime stays 23:00 on the clock where he is now",
          (wake, bed) == (at(7, zone=NEW_YORK), at(23, zone=NEW_YORK)), (wake, bed))
    # Woke at 23:30 New York on the 30th: 03:30 UTC on the 31st.
    late = (TODAY, f"{YESTERDAY}T15:00:00-04:00", f"{YESTERDAY}T23:30:00-04:00")
    wake, _ = w(TODAY, NEW_YORK, [late])
    check("a wake-up is placed by the zone he is in, whatever the row's day says",
          wake == at(7, zone=NEW_YORK), wake)
    wake, _ = w(TODAY, LONDON, [late])
    check("in London that same wake-up is today", wake == at(3, 30), wake)
    short = (TODAY, f"{TODAY}T02:00:00+00:00", f"{TODAY}T03:00:00+00:00")
    wake, _ = w(TODAY, LONDON, [short, LAST_NIGHT, (TODAY, f"{TODAY}T10:00:00+00:00", f"{TODAY}T11:00:00+00:00")])
    check("of two long sleeps ending today, the longer one", wake == at(8), wake)
    wake, bed = w(TODAY, LONDON, [(TODAY, "garbage", None), (None, None, "not a time")])
    check("unreadable rows are ignored", (wake, bed) == (at(7), at(23)), (wake, bed))
    window_start, window_end = PB.sleep_range(TODAY)
    check("the read covers the window through tomorrow",
          (window_start, window_end) == (PB.window(TODAY)[0], TOMORROW), (window_start, window_end))
    # A sleep from yesterday's window end must not count as typical bedtime data.
    wake, bed = w(TODAY, LONDON, [(YESTERDAY, f"{YESTERDAY}T20:00:00+00:00", f"{YESTERDAY}T21:00:00+00:00")])
    check("yesterday is not in the typical window", (wake, bed) == (at(7), at(23)), (wake, bed))


# Active burn in two equal blocks: 08:00 to 12:00 and 16:00 to 20:00.
TWO_BLOCKS = ((240, 480), (720, 960))
LATE_BLOCK = ((960, 1200),)


def met_day(blocks=TWO_BLOCKS, level=3.0, n=1440):
    """A day's raw_json, its array running from 04:00."""
    items = [1.0] * n
    for a, b in blocks:
        items[a:b] = [level] * (b - a)
    return json.dumps({"met": {"interval": 60, "items": items, "timestamp": "2026-10-20T04:00:00.000+00:00"}})


GOOD = [(2500, met_day())] * 7


def test_curve():
    curve = PB.accrual_curve(GOOD)
    check("curve runs 0 to 1 in 15-minute steps", (len(curve), curve[0], curve[-1]) == (97, 0.0, 1.0), curve)
    at_share = lambda hour, minute=0: PB.share_at(curve, at(hour, minute))  # noqa: E731
    for hour, minute, want in ((8, 0, 0), (10, 0, 0.25), (12, 0, 0.5), (14, 0, 0.5), (18, 0, 0.75), (20, 0, 1), (23, 0, 1)):
        check(f"S at {hour:02d}:{minute:02d}", abs(at_share(hour, minute) - want) < 1e-9, at_share(hour, minute))
    check("before 04:00 today's Oura day hasn't started", at_share(2) == 0.0)
    check("interpolated between steps", abs(PB.share_at(curve, at(10, 7)) - 127 / 480) < 1e-9,
          PB.share_at(curve, at(10, 7)))
    shares = [PB.share_at(curve, at(h, m)) for h in range(24) for m in range(60)]
    check("S is monotonic and within 0..1",
          shares == sorted(shares) and min(shares) >= 0 and max(shares) <= 1)

    mixed = PB.accrual_curve([(2500, met_day())] * 7 + [(2500, met_day(LATE_BLOCK))] * 7)
    check("days are averaged", abs(mixed[32] - 0.25) < 1e-9, mixed[32])  # 12:00: half of the 7, none of the 7
    harder = PB.accrual_curve([(2500, met_day(level=9.0))] * 7)
    check("shares, not kcal: a harder day has the same shape", harder == curve)
    light = PB.accrual_curve([(2500, met_day(TWO_BLOCKS + ((1000, 1400),), level=3.0))] * 7)
    check("control: extra activity moves the curve", light != curve)
    below = json.loads(met_day())
    below["met"]["items"][1000:1400] = [1.9] * 400
    check("minutes under MET 2 don't count",
          PB.accrual_curve([(2500, json.dumps(below))] * 7) == curve)
    check("raw_json already decoded is fine",
          PB.accrual_curve([(2500, json.loads(met_day()))] * 7) == curve)

    def met_with(**changes):
        return json.dumps({"met": {"interval": 60, "items": json.loads(met_day())["met"]["items"], **changes}})

    bad = [None, "", "not json", "[]", "{}", '{"met": null}', '{"met": {}}', '{"met": {"items": "x"}}',
           met_with(items=[1.0] * 1200), met_with(items=[1.0] * 1440), met_with(interval=300),
           met_with(items=["3"] * 1440), met_with(items=[None] * 1440), met_with(items=[True] * 1440)]
    for raw in bad:
        check(f"unusable MET is no curve: {str(raw)[:24]!r}", PB.accrual_curve([(2500, raw)] * 7) is None)
    check("unusable days don't count toward the 7", PB.accrual_curve(GOOD[:6] + [(2500, b) for b in bad]) is None)
    check("unusable days don't move the curve", PB.accrual_curve(GOOD + [(2500, b) for b in bad]) == curve)
    check("an infinite value is unusable",
          PB.accrual_curve([(2500, '{"met": {"interval": 60, "items": [' + ",".join(["1e999"] * 1440) + "]}}")] * 7) is None)
    check("no rows, no curve", PB.accrual_curve([]) is None)
    huge = '{"met": {"interval": 60, "items": [' + ",".join(["1" + "0" * 400] * 1440) + "]}}"
    deep = "[" * 200000
    for name, raw in (("a 401-digit integer", huge), ("deep nesting", deep)):
        check(f"{name} is an unusable day, not a crash", PB._day_shares(raw) is None)
        check(f"{name} doesn't move the curve", PB.accrual_curve(GOOD + [(2500, raw)]) == curve)
    nearly = met_day(((240, 241),))  # one active minute
    check("a near-empty day isn't usable", PB._day_shares(nearly) is None)
    check("a near-empty day doesn't count toward the 7", PB.accrual_curve(GOOD[:6] + [(2500, nearly)]) is None)
    check("a near-empty day doesn't shape the curve", PB.accrual_curve(GOOD + [(2500, nearly)]) == curve)
    check("just enough activity is usable (sum 60, the minimum)",
          PB._day_shares(met_day(((240, 270),))) is not None)
    check("just under isn't", PB._day_shares(met_day(((240, 269),))) is None)
    worn = GOOD + [(500, met_day(LATE_BLOCK))]
    check("an unworn day doesn't shape the curve", PB.accrual_curve(worn) == curve)
    check("a short clock-change day is usable", PB.accrual_curve([(2500, met_day(n=1380))] * 7) == curve)
    check("a long clock-change day is clipped", PB.accrual_curve([(2500, met_day(n=1500))] * 7) == curve)


def test_local_clock():
    """S and the horizon read the person's clock, not UTC's. Every other time
    in this file is in GMT, where the two can't be told apart."""
    curve = PB.accrual_curve(GOOD)
    cases = (("New York, daylight time", {"zone": NEW_YORK}),
             ("New York, the day the clocks go back", {"zone": NEW_YORK, "day": "2026-11-01"}),
             ("New York, standard time", {"zone": NEW_YORK, "day": "2026-12-15"}),
             ("London, summer time", {"zone": LONDON, "day": "2026-07-15"}),
             ("Tokyo, ahead of UTC", {"zone": ZoneInfo("Asia/Tokyo")}))
    raw = json.dumps({"class_5_min": "1" * 72})  # 04:00 + 6 hours
    for name, where in cases:
        check(f"S at 10:00 local: {name}", abs(PB.share_at(curve, at(10, **where)) - 0.25) < 1e-9,
              PB.share_at(curve, at(10, **where)))
        got = PB.sync_horizon(at(21, **where), raw)
        check(f"the horizon is 10:00 local: {name}",
              got == at(10, **where) and (got.hour, got.minute) == (10, 0), got)
        check(f"before 04:00 local nothing has accrued: {name}", PB.share_at(curve, at(3, **where)) == 0.0)


def test_cache():
    PB.reset_curve_cache()
    calls = []

    def loader(name, rows):
        return lambda: calls.append(name) or rows

    early, late = GOOD, [(2500, met_day(LATE_BLOCK))] * 7
    one = PB.cached_accrual_curve(1, TODAY, loader("one", early))
    two = PB.cached_accrual_curve(2, TODAY, loader("two", late))
    check("each person gets their own curve on the same day", one != two and calls == ["one", "two"], calls)
    check("a person's second read doesn't load",
          PB.cached_accrual_curve(1, TODAY, loader("again", late)) == one and calls == ["one", "two"], calls)
    check("the same id as text is the same person, not someone else",
          PB.cached_accrual_curve("2", TODAY, loader("text", early)) == two and len(calls) == 2, calls)
    PB.cached_accrual_curve(1, TOMORROW, loader("tomorrow", late))
    check("a new day loads again", calls[-1] == "tomorrow", calls)
    PB.cached_accrual_curve(3, TODAY, loader("none", []))
    PB.cached_accrual_curve(3, TODAY, loader("none-again", []))
    check("no curve is remembered too", calls[-1] == "none", calls)
    size = len(PB._curves)
    PB.cached_accrual_curve(None, TODAY, loader("nobody", early))
    PB.cached_accrual_curve(None, TODAY, loader("nobody-again", late))
    check("no person is never cached", calls[-2:] == ["nobody", "nobody-again"] and len(PB._curves) == size, calls)
    for i in range(PB.CURVE_CACHE_SIZE + 5):
        PB.cached_accrual_curve(1000 + i, TODAY, lambda: [])
    check("the cache is bounded", len(PB._curves) <= PB.CURVE_CACHE_SIZE, len(PB._curves))
    PB.reset_curve_cache()


def test_estimates():
    sleep = nights() + [LAST_NIGHT]  # awake 08:00 to 23:00
    window_days = [(t, max(0, t - 2025)) for t in TEN]  # 2225 typical, 2025 non-active
    sleep_reads = []

    def e(now, burn, active, typical=2225, days=window_days, met=GOOD, today_raw=None):
        PB.reset_curve_cache()

        def load_sleep():
            sleep_reads.append(1)
            return sleep
        return PB.end_of_day_estimates(1, now, LONDON, TODAY, burn, active, typical, days, DEFICIT,
                                       lambda: met, load_sleep, lambda: today_raw)

    check("shape, start of day: typical", e(at(8), 1900, 0) == (2225, 1725), e(at(8), 1900, 0))
    check("shape, midday (S 0.25)", e(at(10), 1950, 50) == (2225, 1725), e(at(10), 1950, 50))
    check("shape, evening (S 0.75)", e(at(18), 2000, 150) == (2225, 1725), e(at(18), 2000, 150))
    check("shape, after the last active block", e(at(21), 2100, 180) == (2205, 1705), e(at(21), 2100, 180))
    check("non-active above typical", e(at(10), 2150, 50) == (2300, 1800), e(at(10), 2150, 50))
    check("with a curve, sleep isn't read", sleep_reads == [], sleep_reads)
    # At 18:00 S is 0.75; waking hours are 10/15 gone.
    shape, linear = e(at(18), 1950, 150), e(at(18), 1950, 150, met=[])
    check("shape and the waking-hours fallback differ",
          (shape[0], linear[0]) == (2225, 2025 + 150 + round(200 / 3)), (shape, linear))
    check("with no curve, sleep is read once", sleep_reads == [1], sleep_reads)
    check("too few usable days falls back", e(at(18), 1950, 150, met=GOOD[:6]) == linear)
    check("malformed MET falls back", e(at(18), 1950, 150, met=[(2500, "{")] * 10) == linear)
    check("no typical, no estimates, and nothing loaded",
          e(at(18), 1950, 150, typical=None, met=None) == (None, None))
    check("burn 0: typical at any time", e(at(18), 0, 0) == (2225, 1725))
    synced_at_10 = json.dumps({"class_5_min": "1" * 72})  # 04:00 + 72 x 5 minutes
    fresh = e(at(10), 1950, 50, today_raw=synced_at_10)
    check("a stale sync keeps the estimate steady through the day",
          [e(at(h), 1950, 50, today_raw=synced_at_10) for h in (12, 17, 21)] == [fresh] * 3, fresh)
    check("the wall clock would have dropped it", e(at(21), 1950, 50)[0] < fresh[0], e(at(21), 1950, 50))
    linear_fresh = e(at(10), 1950, 50, met=[], today_raw=synced_at_10)
    check("the waking-hours fallback uses the same horizon",
          [e(at(h), 1950, 50, met=[], today_raw=synced_at_10) for h in (12, 21)] == [linear_fresh] * 2, linear_fresh)
    low = [(1500, 0)] * 10
    check("the goal estimate is floored", e(at(8), 900, 0, typical=1500, days=low) == (1500, 1200),
          e(at(8), 900, 0, typical=1500, days=low))


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


def active_of(day, total):
    """Window days: 2025 non-active and the rest active. Today: 125 so far."""
    return 125 if day == TODAY else max(0, total - 2025)


class FakeConn:
    """Answers the reads `_day_goal` makes, for user 1. Anyone else's rows are
    9000 kcal days and 04:00 bedtimes, so a query that drops the user filter
    shows up in the figures."""

    def __init__(self, by_day, sleep=(), met=None, other_met=None):
        self.by_day = by_day
        self.sleep = list(sleep)
        self.met = met or {}
        self.other_met = other_met or {}
        self.window_reads = 0
        self.sleep_reads = 0
        self.met_reads = 0
        self.today_reads = 0

    def _rows(self, uid):
        return self.by_day if uid == 1 else {d: 9000 for d in self.by_day}

    def execute(self, sql, params=()):
        assert "user_id = %s" in sql, sql
        if "oura_sleep_sessions" in sql:
            assert "type = 'long_sleep'" in sql, sql
            self.sleep_reads += 1
            uid, start, end = params
            rows = self.sleep if uid == 1 else [
                (d, f"{d}T04:00:00+00:00", f"{d}T05:00:00+00:00") for d, _, _ in self.sleep]
            return _Result([{"day": d, "bedtime_start": b, "bedtime_end": e}
                            for d, b, e in rows if d and start <= d <= end])
        assert "oura_daily_activity" in sql, sql
        if "day >= %s AND day < %s" in sql:
            uid, start, end = params
            if "raw_json" in sql:
                self.met_reads += 1
            else:
                self.window_reads += 1
            met = self.met if uid == 1 else self.other_met
            return _Result([{"total_calories": t, "active_calories": active_of(d, t), "raw_json": met.get(d)}
                            for d, t in self._rows(uid).items() if start <= d < end])
        uid, day = params
        t = self._rows(uid).get(day)
        if "raw_json" in sql:
            self.today_reads += 1
            met = self.met if uid == 1 else self.other_met
            return _Result([{"raw_json": met.get(day)}] if t is not None else [])
        return _Result([{"total_calories": t, "active_calories": active_of(day, t)}] if t is not None else [])


def sqlite_conn(by_day, sleep=(), naps=(), met=None):
    met = met or {}
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE oura_daily_activity (user_id INTEGER, day TEXT, "
                 "total_calories INTEGER, active_calories INTEGER, raw_json TEXT)")
    # A different person's huge days and late shape must not reach the window.
    # Inserted first, so a read that drops the user filter finds theirs first.
    conn.executemany("INSERT INTO oura_daily_activity VALUES (2, ?, 9000, 300, ?)",
                     [(d, met_day(LATE_BLOCK)) for d in by_day])
    conn.executemany("INSERT INTO oura_daily_activity VALUES (1, ?, ?, ?, ?)",
                     [(d, t, active_of(d, t), met.get(d)) for d, t in by_day.items()])
    conn.execute("CREATE TABLE oura_sleep_sessions (user_id INTEGER, day TEXT, type TEXT, "
                 "bedtime_start TEXT, bedtime_end TEXT)")
    conn.executemany("INSERT INTO oura_sleep_sessions VALUES (1, ?, 'long_sleep', ?, ?)", sleep)
    conn.executemany("INSERT INTO oura_sleep_sessions VALUES (1, ?, 'late_nap', ?, ?)", naps)
    conn.executemany("INSERT INTO oura_sleep_sessions VALUES (2, ?, 'long_sleep', ?, ?)",
                     [(d, f"{d}T04:00:00+00:00", f"{d}T05:00:00+00:00") for d, _, _ in sleep])
    return conn


NOON_ISH = at(15, 30)  # halfway through 08:00 to 23:00


def _freeze(now):
    PB.reset_curve_cache()
    food.today_iso = lambda conn, uid: TODAY  # noqa: E731
    food.zone_now = lambda conn, uid: now.tzinfo  # noqa: E731
    food._now_in = lambda zone: now  # noqa: E731
    D._local_today = lambda: date.fromisoformat(TODAY)  # noqa: E731
    D.current_user_id = lambda: 1  # noqa: E731
    D._zone_now = lambda: now.tzinfo.key  # noqa: E731
    D._now_in = lambda zone: now  # noqa: E731


CFG = {"base_goal": BASE, "goal_mode": "deficit", "calorie_deficit": DEFICIT}
ESTIMATE_KEYS = ("end_of_day_burn_estimate", "end_of_day_goal_estimate")


def both(by_day, day, sleep=(), now=NOON_ISH, met=None):
    """The deficit-mode goal for `day` from REST and from MCP, each with an
    empty curve cache."""
    _freeze(now)
    rest = food._day_goal(FakeConn(by_day, sleep, met), 1, BASE, "deficit", DEFICIT, for_date=day)
    PB.reset_curve_cache()
    mcp = D._mcp_day_goal(sqlite_conn(by_day, sleep, met=met), CFG, day)
    return rest, mcp


def agree(name, rest, mcp):
    keys = ("adjusted_calorie_goal", "burn_basis", "planning_burn", "typical_burn",
            "typical_days") + ESTIMATE_KEYS
    check(f"REST and MCP agree: {name}", all(rest[k] == mcp[k] for k in keys), (rest, mcp))


def test_endpoints():
    # The window ends before yesterday; yesterday is a big day that would move
    # the typical figure if it counted.
    by_day = {**history(TEN, end=YESTERDAY), YESTERDAY: 9000, TODAY: 1825}
    sleep = nights() + [LAST_NIGHT]
    rest, mcp = both(by_day, TODAY, sleep)
    check("REST: today's goal is the burn so far minus the deficit",
          (rest["adjusted_calorie_goal"], rest["burn_basis"], rest["planning_burn"], rest["typical_burn"])
          == (1325, "so_far", 1825, 2225), rest)
    check("REST: the estimates, halfway through waking hours",
          (rest["end_of_day_burn_estimate"], rest["end_of_day_goal_estimate"]) == (2250, 1750), rest)
    agree("halfway through today", rest, mcp)
    check("MCP's window reads only this person's days", mcp["typical_burn"] == 2225, mcp)
    check("yesterday is not in the window", rest["typical_burn"] == 2225, rest)
    check("REST says how many days the typical figure used", rest["typical_days"] == 10, rest)

    for now, label, want in ((at(5), "before wake", 2350), (at(23, 30), "after bed", 2150)):
        rest, mcp = both(by_day, TODAY, sleep, now=now)
        check(f"{label}: burn estimate", rest["end_of_day_burn_estimate"] == want, rest)
        agree(label, rest, mcp)

    _freeze(NOON_ISH)
    nap = (TODAY, f"{TODAY}T05:00:00+00:00", f"{TODAY}T15:00:00+00:00")  # longer than the night
    mcp_nap = D._mcp_day_goal(sqlite_conn(by_day, sleep, naps=[nap]), CFG, TODAY)
    check("a nap ending today doesn't move wake",
          mcp_nap["end_of_day_burn_estimate"] == 2250, mcp_nap)

    rest, mcp = both(by_day, TODAY, [])
    check("no sleep data: 07:00 to 23:00, still an estimate",
          rest["end_of_day_burn_estimate"] == 2244, rest)  # 2025 + 125 + (1 - 8.5/16) x 200
    agree("no sleep data", rest, mcp)

    rest, mcp = both(by_day, YESTERDAY, sleep)
    check("REST: a past day keeps its actual burn, with no estimates",
          (rest["adjusted_calorie_goal"], rest["burn_basis"]) == (9000 - DEFICIT, "actual")
          and all(rest[k] is None for k in ESTIMATE_KEYS), rest)
    check("MCP: a past day keeps its actual burn, with no estimates",
          (mcp["adjusted_calorie_goal"], mcp["burn_basis"]) == (9000 - DEFICIT, "actual")
          and all(mcp[k] is None for k in ESTIMATE_KEYS), mcp)
    agree("a past day", rest, mcp)

    # Today's own burn is never part of its typical day.
    rest, mcp = both({**history(TEN, end=YESTERDAY), TODAY: 9999}, TODAY, sleep)
    check("today is not in its own window",
          (rest["typical_burn"], rest["burn_basis"], rest["end_of_day_burn_estimate"]) == (2225, "so_far", 9874 + 125 + 100), rest)
    agree("non-active past typical", rest, mcp)

    rest, mcp = both(by_day, TOMORROW, sleep)
    check("tomorrow, with no Oura row, plans from typical, with no estimates",
          (rest["adjusted_calorie_goal"], rest["burn_basis"]) == (1725, "typical")
          and all(rest[k] is None for k in ESTIMATE_KEYS), rest)
    agree("tomorrow", rest, mcp)

    no_burn = {**history(TEN, end=YESTERDAY), YESTERDAY: 9000}
    rest, mcp = both(no_burn, TODAY, sleep)
    check("no burn yet today: the base goal, basis none",
          (rest["adjusted_calorie_goal"], rest["burn_basis"], rest["planning_burn"]) == (BASE, "none", None), rest)
    check("no burn yet: the estimates are typical's, though the day is half gone",
          (rest["end_of_day_burn_estimate"], rest["end_of_day_goal_estimate"]) == (2225, 1725), rest)
    agree("no burn yet", rest, mcp)

    few = {**history(TEN[:3], end=YESTERDAY), TODAY: 1825}
    rest, mcp = both(few, TODAY, sleep)
    check("too few days for a typical: goal stands, no estimates",
          (rest["adjusted_calorie_goal"], rest["burn_basis"]) == (1325, "so_far")
          and all(rest[k] is None for k in ESTIMATE_KEYS), rest)
    agree("no typical", rest, mcp)

    rest, mcp = both(by_day, "2026-10-5")
    check("an unpadded past date is a finished day, not today",
          rest["burn_basis"] in ("actual", "none") and mcp["burn_basis"] in ("actual", "none"),
          (rest, mcp))

    low = {**history([1500] * 10, end=YESTERDAY), TODAY: 900}
    rest, mcp = both(low, TODAY, sleep, now=at(8))
    check("the goal and its estimate are floored at 1200",
          (rest["adjusted_calorie_goal"], rest["floored"], rest["end_of_day_goal_estimate"]) == (1200, True, 1200), rest)
    agree("floored", rest, mcp)
    rest, _ = both({**low, YESTERDAY: 1500}, YESTERDAY)
    check("a past floored day is floored too",
          (rest["adjusted_calorie_goal"], rest["floored"]) == (1200, True), rest)

    fake = FakeConn(by_day, sleep)
    _freeze(NOON_ISH)
    food._day_goal(fake, 1, BASE, "activity", DEFICIT, for_date=TODAY)
    food._day_goal(fake, 1, BASE, "deficit", DEFICIT, for_date=YESTERDAY)
    check("no window read outside deficit mode or for a finished day", fake.window_reads == 0)
    check("no sleep read outside deficit mode or for a finished day", fake.sleep_reads == 0)
    for d in (YESTERDAY, TODAY, TOMORROW):
        food._day_goal(fake, 1, BASE, "deficit", DEFICIT, for_date=d, today=TODAY, estimates=False)
    check("a history loop never reads sleep", fake.sleep_reads == 0, fake.sleep_reads)
    food._day_goal(fake, 1, BASE, "deficit", DEFICIT, for_date=TOMORROW)
    check("a later day never reads sleep", fake.sleep_reads == 0, fake.sleep_reads)
    food._day_goal(fake, 1, BASE, "deficit", DEFICIT, for_date=TODAY)
    check("today reads sleep once", fake.sleep_reads == 1, fake.sleep_reads)

    # With MET data: the shape, not waking hours. At 18:00 S is 0.75.
    met = {d: met_day() for d in history(TEN, end=YESTERDAY)}
    # Today's own array, late-shaped and full of future zeros, must not count.
    met_with_today = {**met, TODAY: met_day(LATE_BLOCK)}
    rest, mcp = both(by_day, TODAY, sleep, now=at(18), met=met_with_today)
    check("REST: the shape decides what's still to come",
          (rest["end_of_day_burn_estimate"], rest["end_of_day_goal_estimate"]) == (2200, 1700), rest)
    agree("with MET data", rest, mcp)
    rest_plain, mcp_plain = both(by_day, TODAY, sleep, now=at(18), met=met)
    check("today's own array isn't in the shape",
          rest_plain["end_of_day_burn_estimate"] == 2200 and mcp_plain["end_of_day_burn_estimate"] == 2200,
          (rest_plain, mcp_plain))

    # Synced at 10:00, read at 21:00: S is 0.25, not the wall clock's 1.
    stale = {**met, TODAY: json.dumps({"class_5_min": "1" * 72})}
    rest, mcp = both(by_day, TODAY, sleep, now=at(21), met=stale)
    check("a stale sync: S at the last sync, not the wall clock",
          rest["end_of_day_burn_estimate"] == 2025 + 125 + 150, rest)
    agree("a stale sync", rest, mcp)
    rest, mcp = both(by_day, TODAY, sleep, now=at(21), met={TODAY: json.dumps({"class_5_min": "1" * 72})})
    check("a stale sync on the waking-hours fallback",  # 08:00 to 23:00, good to 10:00
          rest["end_of_day_burn_estimate"] == 2025 + 125 + round(200 * 13 / 15), rest)
    agree("a stale sync on the fallback", rest, mcp)

    # 18:00 in New York is 22:00 UTC, where S would be 1.
    rest, mcp = both(by_day, TODAY, sleep, now=at(18, zone=NEW_YORK), met=met)
    check("in New York, S is read on the local clock",
          rest["end_of_day_burn_estimate"] == 2025 + 125 + 50, rest)
    agree("in New York", rest, mcp)
    rest, mcp = both(by_day, TODAY, sleep, now=at(21, zone=NEW_YORK), met=stale)
    check("in New York, the horizon is on the local clock",
          rest["end_of_day_burn_estimate"] == 2025 + 125 + 150, rest)
    agree("a stale sync in New York", rest, mcp)

    _freeze(at(18))
    late = {d: met_day(LATE_BLOCK) for d in met}
    shaped = FakeConn(by_day, sleep, met, other_met=late)
    food._day_goal(shaped, 1, BASE, "deficit", DEFICIT, for_date=TODAY)
    food._day_goal(shaped, 1, BASE, "deficit", DEFICIT, for_date=TODAY)
    check("with a curve: MET parsed once, sleep never read, today's row read each poll",
          (shaped.met_reads, shaped.sleep_reads, shaped.today_reads) == (1, 0, 2),
          (shaped.met_reads, shaped.sleep_reads, shaped.today_reads))
    other = food._day_goal(shaped, 2, BASE, "deficit", DEFICIT, for_date=TODAY)
    check("another person on the same day gets their own curve (S is 0 at 18:00 for them)",
          (shaped.met_reads, other["end_of_day_burn_estimate"]) == (2, 8875 + 125 + 6975),
          (shaped.met_reads, other))
    for d in (YESTERDAY, TODAY, TOMORROW):
        food._day_goal(shaped, 1, BASE, "deficit", DEFICIT, for_date=d, today=TODAY, estimates=False)
    check("a history loop never reads MET", shaped.met_reads == 2, shaped.met_reads)

    calls = []
    food.today_iso = lambda conn, uid: calls.append(1) or TODAY  # noqa: E731
    for d in (YESTERDAY, TODAY, TOMORROW):
        food._day_goal(fake, 1, BASE, "deficit", DEFICIT, for_date=d, today=TODAY)
    check("a loop that passes today never looks it up again", calls == [], calls)

    _freeze(NOON_ISH)
    for mode in ("activity", "fixed"):
        r = food._day_goal(FakeConn(by_day, sleep), 1, BASE, mode, DEFICIT, for_date=TODAY)
        m = D._mcp_day_goal(sqlite_conn(by_day, sleep), {**CFG, "goal_mode": mode}, TODAY)
        check(f"{mode} mode has both keys, null",
              all(k in r and r[k] is None and k in m and m[k] is None for k in ESTIMATE_KEYS), (r, m))


class EnergyConn(FakeConn):
    """FakeConn plus the other reads /energy-balance makes, each of which has
    to be filtered on the person."""

    def execute(self, sql, params=()):
        if "oura_sleep_sessions" in sql or "oura_daily_activity" in sql:
            return super().execute(sql, params)
        assert 1 in params, sql
        if "FROM food_goals" in sql:
            return _Result([{"calorie_goal": BASE, "activity_adjustment": False,
                             "goal_mode": "deficit", "calorie_deficit": DEFICIT}])
        if "FROM food_log" in sql:
            return _Result([{"kcal": 1000, "entries": 2}])
        if "withings_measurements" in sql or "nutrition_imported_daily" in sql or "manual_workouts" in sql:
            return _Result([])
        raise AssertionError(sql)


def energy_balance(conn, log_date=None):
    @contextmanager
    def context():
        yield conn
    original = food.get_db_context
    food.get_db_context = context
    try:
        return food.get_energy_balance(log_date=log_date, user=SimpleNamespace(user_id=1))
    finally:
        food.get_db_context = original


def test_energy_balance():
    """The goal block the food log card reads, by value."""
    by_day = {**history(TEN, end=YESTERDAY), YESTERDAY: 9000, TODAY: 1825}
    _freeze(NOON_ISH)
    got = energy_balance(EnergyConn(by_day, nights() + [LAST_NIGHT]))
    want = {
        "mode": "deficit", "base_goal": BASE, "calorie_deficit": DEFICIT,
        "adjusted_calorie_goal": 1325, "floored": False,
        "planning_burn": 1825, "typical_burn": 2225, "burn_basis": "so_far", "typical_days": 10,
        "min_deficit_goal": 1200,
        "end_of_day_burn_estimate": 2250, "end_of_day_goal_estimate": 1750,
    }
    check("/energy-balance: today's goal block, every field", got["goal"] == want, got["goal"])
    check("/energy-balance: burn and remaining use the actual burn",
          (got["burn"]["total_calories"], got["burn"]["active_calories"], got["intake"]["remaining"])
          == (1825, 125, 325), got)
    past = energy_balance(EnergyConn(by_day, nights() + [LAST_NIGHT]), log_date=YESTERDAY)["goal"]
    check("/energy-balance: a past day keeps the keys, with null estimates",
          (past["burn_basis"], past["typical_days"], past["end_of_day_burn_estimate"], past["end_of_day_goal_estimate"])
          == ("actual", 0, None, None), past)


def test_surfaces():
    """Each place the estimates are exposed, and each loop that must not read."""
    from backend.routers import food_reports
    body = inspect.getsource(food_reports)
    check("REST's history loop opts out of sleep reads",
          "for_date=key, today=today_s, estimates=False" in body)
    src = inspect.getsource(D)
    check("MCP's two day loops opt out of sleep reads",
          "_mcp_day_goal(conn, goal_cfg, day_str, estimates=False)" in src
          and "_mcp_day_goal(conn, cfg, key, estimates=False)" in src)

    by_day = {**history(TEN, end=YESTERDAY), TODAY: 1825}
    _freeze(NOON_ISH)
    conn = sqlite_conn(by_day, nights() + [LAST_NIGHT])
    orig_db, orig_cfg = D.get_db, D._load_food_goal_config

    class NoClose:  # get_food_goals closes what get_db gives it
        def __getattr__(self, name):
            return getattr(conn, name)

        def close(self):
            pass

    D.get_db = lambda: NoClose()  # noqa: E731
    D._load_food_goal_config = lambda c: {**CFG, "protein_goal": 150, "carbs_goal": 200, "fat_goal": 65,  # noqa: E731
                                          "fiber_goal": 30, "configured": True}
    try:
        got = json.loads(D.get_food_goals(target_date=TODAY))["calorie_goals"]
    finally:
        D.get_db, D._load_food_goal_config = orig_db, orig_cfg
    check("get_food_goals returns the estimates",
          (got["end_of_day_burn_estimate"], got["end_of_day_goal_estimate"]) == (2250, 1750), got)


def _run():
    test_typical()
    test_rule()
    test_sync_horizon()
    test_waking_fraction()
    test_end_of_day_burn()
    test_curve()
    test_local_clock()
    test_cache()
    test_median_clock()
    test_waking_window()
    test_estimates()
    test_endpoints()
    test_energy_balance()
    test_surfaces()
    print(f"\n{'FAIL' if failures else 'ok'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
