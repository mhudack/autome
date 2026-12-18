"""Deficit mode's calorie goal, and where an unfinished day will end up.

Deficit mode sets the day's goal to Oura's total burn minus a programmed
deficit. Today that is the burn *so far*, so the goal rises through the day as
Oura counts it. A finished day keeps its actual burn. Future days use a
typical day for planning.

The separate end of day estimate is

    max(non-active so far, typical non-active) + active so far
        + max(0, typical active) x (1 - S(now))

Measured on real days, the two halves of the burn behave differently.
Non-active burn (total minus active) is mostly on the board by morning and
hardly moves during the day, and most of the rest arrives overnight. Blending
that gap away over the day is what made an earlier estimate sag at midday, so
non-active is held at its typical level unless today is already above it. Active
burn accrues in a personal, non-linear shape, and a person's own shape predicts
the rest of the day with less error than a straight line, which also runs high
all afternoon. S(now) is that shape: the person's average share of a day's
active burn accrued by this clock time since 04:00, from Oura's minute-by-minute
MET values. The sum of (MET - 1) over minutes at 2 or more tracks Oura's active
calories closely but not one to one, so each day is taken as shares of its own
total rather than as kcal. With too few days of usable MET data, S is the
fraction of today's waking hours elapsed.

S is read at the time the data is good to, not the wall clock. Active burn so
far is only as fresh as the last Oura sync, so reading S at the wall clock after
a morning sync would count the afternoon's activity as both done and missing,
and the estimate would sag until the next sync.

Typical non-active is the median of (total - active) over the same days as the
typical burn, and typical active is the typical burn minus that, so at wake the
estimate equals typical. A burn of zero means Oura hasn't synced today, not that
nothing was burned, so the estimate is typical until the first burn arrives. It
is never below the burn so far. The End of Day Goal Estimate is the estimate
minus the deficit, floored like the goal. No typical figure, no estimate. The
estimate need not meet the rising goal at bedtime, because Oura adds the last of
the non-active burn overnight.

"Typical" is the 25th percentile of the last 28 complete days, not the median:
half of all days burn less than the median, and planning from it would quietly
give up most of the deficit on a quiet day. The 25th percentile is the margin.
(Nutritionist, Oct 31.)

The window is the 28 days ending the day before yesterday. Yesterday is left
out because Oura can still be finishing it in the morning, and a late sync
would move the typical figure partway through the day. Days that look unworn
or half-synced (under 60% of the window's median, or under 1200 kcal) are left
out of the typical figure, and it needs at least 7 days to say anything at all.

Waking hours, for that fallback, run from the end of today's main sleep to the person's typical
bedtime, both from Oura's long sleeps. A typical bedtime is a median of clock
times read as written: Oura stamps each session with the offset where it
happened, so a 23:00 bedtime in London is still 23:00 after a flight to New
York, which is what a person's bedtime is. Today's wake-up is compared in the
zone they are in now.

No database here. The REST layer and the MCP server run the queries themselves
(`window`, `sleep_range`) and hand them in, since they use different connection
wrappers and placeholder styles. Parsing a month of MET arrays on every poll
would be wasteful, and the window only changes when the day does, so each
person's curve is cached per day (`cached_accrual_curve`). The key always names
the person.
"""

from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Callable, Iterable, Optional, Union

WINDOW_DAYS = 28
MIN_DAYS = 7
PERCENTILE = 0.25
LOW_WEAR_FRACTION = 0.6
# Deficit mode never recommends an intake below this.
MIN_DEFICIT_GOAL = 1200
# When today's sleep or a typical bedtime is missing.
DEFAULT_WAKE_MINUTES = 7 * 60
DEFAULT_WAKING_HOURS = 16
MINUTES_PER_DAY = 24 * 60
# Oura's day, and its MET array, start at 04:00 on its own local clock.
MET_DAY_START_MINUTES = 4 * 60
MET_ACTIVE_FROM = 2
# Short of a full day (23 hours covers the spring-forward day) a day's shares
# can't be trusted.
MET_MIN_MINUTES = 23 * 60
# The least (MET - 1) a day must sum to for its shape to count: half an hour of
# easy walking at MET 3. Below that, a handful of minutes would be a whole
# day's shape, at the full weight of a real one.
MET_MIN_ACTIVE_SUM = 60
# What a malformed raw_json can raise: 401-digit integers overflow a float and
# deep nesting exhausts the parser.
_BAD_ROW = (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError)
CURVE_STEP_MINUTES = 15
CURVE_CACHE_SIZE = 512


def window(today: str) -> tuple[str, str]:
    """The typical figure's days as [start, end): 28 days, ending before
    yesterday."""
    end = date.fromisoformat(today) - timedelta(days=1)
    return (end - timedelta(days=WINDOW_DAYS)).isoformat(), end.isoformat()


def normalize_day(day: Optional[str]) -> Optional[str]:
    """`day` as zero-padded YYYY-MM-DD, or None if it isn't a date. Days are
    compared as strings, and Postgres accepts "2026-10-5", which sorts after
    "2026-10-31"."""
    try:
        y, m, d = (int(p) for p in str(day).strip().split('-'))
        return date(y, m, d).isoformat()
    except (TypeError, ValueError):
        return None


def typical_full_day_burn(totals: Iterable[Optional[int]]) -> Optional[int]:
    """The 25th percentile of the complete days' total burn, or None when
    there aren't enough plausible days to say."""
    return typical_with_count(totals)[0]


def _median(values: list) -> float:
    values = sorted(values)
    n = len(values)
    return values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2


def _wear_floor(totals: Iterable[Optional[int]]) -> Optional[float]:
    """The lowest total burn that counts as a worn, fully synced day, or None
    when no day could."""
    days = [int(t) for t in totals if t and int(t) >= MIN_DEFICIT_GOAL]
    return max(MIN_DEFICIT_GOAL, LOW_WEAR_FRACTION * _median(days)) if days else None


def typical_with_count(totals: Iterable[Optional[int]]) -> tuple[Optional[int], int]:
    """The typical burn and how many days it was taken over."""
    totals = list(totals)
    floor = _wear_floor(totals)
    if floor is None:
        return None, 0
    days = sorted(int(t) for t in totals if t and int(t) >= floor)
    if len(days) < MIN_DAYS:
        return None, len(days)
    # Linear interpolation between closest ranks.
    pos = PERCENTILE * (len(days) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(days) - 1)
    return round(days[lo] + (days[hi] - days[lo]) * (pos - lo)), len(days)


def typical_non_active(days: Iterable[tuple]) -> Optional[int]:
    """The median of (total - active) over rows of (total, active), on the same
    days as the typical burn, or None when there aren't enough. An unknown
    active figure counts as zero, as it does for today's."""
    days = list(days)
    floor = _wear_floor(t for t, _ in days)
    if floor is None:
        return None
    kept = [int(t) - int(a or 0) for t, a in days if t and int(t) >= floor]
    return round(_median(kept)) if len(kept) >= MIN_DAYS else None


def day_phase(day: Optional[str], today: str) -> str:
    """'past', 'today' or 'future' for a normalized day. A day that won't parse
    is treated as finished: its actual burn."""
    if day is None or day < today:
        return 'past'
    return 'today' if day == today else 'future'


def deficit_goal(burn_so_far: int, typical: Optional[int], deficit: int,
                 base_goal: int, phase: str) -> dict:
    """The deficit-mode goal and the burn it was built on.

    `basis` is 'actual' (a finished day's burn), 'so_far' (today's burn so
    far), 'typical' (a day not yet reached, planned from a typical day) or
    'none' (no burn to build on: the base goal).
    """
    if phase == 'future' and typical and typical > burn_so_far:
        burn, basis = typical, 'typical'
    elif burn_so_far > 0:
        burn, basis = burn_so_far, ('actual' if phase == 'past' else 'so_far')
    else:
        return {'goal': base_goal, 'planning_burn': None, 'basis': 'none',
                'floored': False}
    raw = burn - max(0, deficit)
    return {'goal': max(MIN_DEFICIT_GOAL, raw), 'planning_burn': burn, 'basis': basis,
            'floored': raw < MIN_DEFICIT_GOAL}


def sleep_range(today: str) -> tuple[str, str]:
    """The `day` values to read long sleeps for, inclusive: the typical window
    through tomorrow. Oura labels a session by its own day, which can sit a day
    either side of the local date its wake-up falls on after a flight."""
    tomorrow = date.fromisoformat(today) + timedelta(days=1)
    return window(today)[0], tomorrow.isoformat()


def _parse(value: Union[str, datetime, None]) -> Optional[datetime]:
    """A stored bedtime as a datetime, keeping the offset it was written with.
    None if it can't be read."""
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None


def _clock(dt: datetime) -> float:
    """Minutes past midnight on the clock the timestamp was written with."""
    return dt.hour * 60 + dt.minute + dt.second / 60


def _instant(dt: datetime) -> datetime:
    """`dt` in UTC. Python subtracts two datetimes sharing a tzinfo by wall
    clock, which is an hour out across a DST change."""
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def median_clock(minutes: Iterable[float]) -> Optional[int]:
    """The median of clock times, in minutes past midnight, or None for none.

    A clock is a circle: 23:30 and 00:30 are an hour apart, and their plain
    median is noon. So each time is measured from the circular mean, which puts
    the cut opposite where the times cluster, wherever in the day that is.
    """
    values = [m % MINUTES_PER_DAY for m in minutes]
    if not values:
        return None
    angles = [2 * math.pi * m / MINUTES_PER_DAY for m in values]
    center = math.atan2(sum(map(math.sin, angles)), sum(map(math.cos, angles)))
    center = center * MINUTES_PER_DAY / (2 * math.pi)
    half = MINUTES_PER_DAY / 2
    offsets = sorted((m - center + half) % MINUTES_PER_DAY - half for m in values)
    n = len(offsets)
    mid = offsets[n // 2] if n % 2 else (offsets[n // 2 - 1] + offsets[n // 2]) / 2
    return round(center + mid) % MINUTES_PER_DAY


def _at_clock(day: date, minutes: int, zone: tzinfo) -> datetime:
    return datetime.combine(day, time(minutes // 60, minutes % 60), tzinfo=zone)


def waking_window(today: str, zone: tzinfo, sessions: Iterable[tuple]) -> tuple[datetime, datetime]:
    """Today's (wake, bed) from long-sleep rows of (day, bedtime_start,
    bedtime_end) over `sleep_range`.

    Wake is the end of the longest session whose wake-up falls today in `zone`,
    else the typical wake time, else 07:00. Bed is the typical bedtime, tonight
    or, for one before noon, after midnight tomorrow; else wake + 16 hours.
    """
    today_date = date.fromisoformat(today)
    start, end = window(today)
    bedtimes, wakes = [], []
    wake, longest = None, None
    for day, began_at, woke_at in sessions:
        d = normalize_day(str(day)[:10])
        began, woke = _parse(began_at), _parse(woke_at)
        if d is not None and start <= d < end:
            if began is not None:
                bedtimes.append(_clock(began))
            if woke is not None:
                wakes.append(_clock(woke))
        if woke is None:
            continue
        local = woke.astimezone(zone) if woke.tzinfo else woke.replace(tzinfo=zone)
        if local.date() != today_date:
            continue
        span = (_instant(woke) - _instant(began)).total_seconds() if began is not None else 0
        if longest is None or span > longest:
            wake, longest = local, span

    if wake is None:
        typical_wake = median_clock(wakes)
        wake = _at_clock(today_date, DEFAULT_WAKE_MINUTES if typical_wake is None else typical_wake, zone)
    bed_clock = median_clock(bedtimes)
    latest = (_instant(wake) + timedelta(hours=DEFAULT_WAKING_HOURS)).astimezone(zone)
    if bed_clock is None:
        return wake, latest
    bed_day = today_date if bed_clock >= MINUTES_PER_DAY / 2 else today_date + timedelta(days=1)
    bed = _at_clock(bed_day, bed_clock, zone)
    return wake, (bed if _instant(bed) > _instant(wake) else latest)


def waking_fraction(now: datetime, wake: datetime, bed: datetime) -> float:
    """How much of the waking day has gone, 0 before wake and 1 after bed. If
    bed isn't after wake, the day is taken to run 16 hours from wake."""
    now, wake, bed = _instant(now), _instant(wake), _instant(bed)
    if bed <= wake:
        bed = wake + timedelta(hours=DEFAULT_WAKING_HOURS)
    return min(1.0, max(0.0, (now - wake) / (bed - wake)))


def _read_day_shares(raw_json) -> Optional[list[float]]:
    raw = json.loads(raw_json) if isinstance(raw_json, (str, bytes)) else raw_json
    met = raw['met']
    items, interval = met['items'], met.get('interval', 60)
    if interval != 60 or not isinstance(items, list) or len(items) < MET_MIN_MINUTES:
        return None
    items = items[:MINUTES_PER_DAY]
    if not all(isinstance(m, (int, float)) and not isinstance(m, bool) for m in items):
        return None
    total = sum(m - 1 for m in items if m >= MET_ACTIVE_FROM)
    if total < MET_MIN_ACTIVE_SUM or not math.isfinite(total):
        return None
    shares, running = [0.0], 0.0
    for i in range(0, MINUTES_PER_DAY, CURVE_STEP_MINUTES):
        running += sum(m - 1 for m in items[i:i + CURVE_STEP_MINUTES] if m >= MET_ACTIVE_FROM)
        shares.append(running / total)
    return shares


def _day_shares(raw_json) -> Optional[list[float]]:
    """One day's cumulative share of its active burn at each curve step since
    04:00, from its `raw_json`, or None when its MET data isn't usable. The
    array's position is the day's own Oura-local clock, so a day spent
    elsewhere still lines up by the clock. A bad row only loses its day; it
    can't fail the person's goal for the 28 days it stays in the window."""
    try:
        return _read_day_shares(raw_json)
    except _BAD_ROW:
        return None


def sync_horizon(now: datetime, today_raw_json) -> datetime:
    """The time today's Oura figures are good to: 04:00 plus five minutes per
    character of `class_5_min`, which stops at the last sync (today's MET array
    is padded to a full day, so its length says nothing), and never after
    `now`. `now` itself when that can't be told."""
    try:
        raw = json.loads(today_raw_json) if isinstance(today_raw_json, (str, bytes)) else today_raw_json
        classes = raw['class_5_min']
    except _BAD_ROW:
        return now
    if not isinstance(classes, str) or not classes:
        return now
    start = now.replace(hour=MET_DAY_START_MINUTES // 60, minute=0, second=0, microsecond=0)
    return min(now, start + timedelta(minutes=5 * min(len(classes), MINUTES_PER_DAY // 5)))


def accrual_curve(days: Iterable[tuple]) -> Optional[list[float]]:
    """The person's average share of a day's active burn at each curve step
    since 04:00, from rows of (total, raw_json) over the window. Monotonic, 0
    to 1. None with fewer than MIN_DAYS worn days of usable MET data."""
    days = list(days)
    floor = _wear_floor(t for t, _ in days)
    if floor is None:
        return None
    usable = [s for s in (_day_shares(raw) for t, raw in days if t and int(t) >= floor) if s]
    if len(usable) < MIN_DAYS:
        return None
    curve, highest = [], 0.0
    for step in zip(*usable):
        highest = max(highest, min(1.0, sum(step) / len(usable)))
        curve.append(highest)
    return curve


def share_at(curve: list[float], now: datetime) -> float:
    """S(now): the curve, interpolated, at `now`'s clock. Before 04:00 today's
    Oura day hasn't started, so nothing has accrued."""
    minutes = max(0.0, _clock(now) - MET_DAY_START_MINUTES)
    pos = minutes / CURVE_STEP_MINUTES
    lo = min(int(pos), len(curve) - 2)
    return min(1.0, max(0.0, curve[lo] + (curve[lo + 1] - curve[lo]) * (pos - lo)))


_curves: 'OrderedDict[tuple[str, str], Optional[list[float]]]' = OrderedDict()
_curves_lock = threading.Lock()


def cached_accrual_curve(person, today: str, load: Callable[[], Iterable[tuple]]) -> Optional[list[float]]:
    """`accrual_curve(load())` for this person on this day, loading only once.
    A person with no curve is remembered too, so they don't re-read every poll.
    No person, no caching."""
    if person is None:
        return accrual_curve(load())  # never a shared key
    key = (str(person), today)
    with _curves_lock:
        if key in _curves:
            _curves.move_to_end(key)
            return _curves[key]
    curve = accrual_curve(load())
    with _curves_lock:
        _curves[key] = curve
        _curves.move_to_end(key)
        while len(_curves) > CURVE_CACHE_SIZE:
            _curves.popitem(last=False)
    return curve


def reset_curve_cache() -> None:
    with _curves_lock:
        _curves.clear()


def end_of_day_burn(burn_so_far: int, active_so_far: int, typical: Optional[int],
                    non_active: Optional[int], share: float) -> Optional[int]:
    """The day's estimated final burn, or None with no typical figure.
    `non_active` is the typical non-active burn; `share` is S(now)."""
    if not typical or non_active is None:
        return None
    if burn_so_far <= 0:
        return typical  # no data yet, not "burned nothing"
    s = min(1.0, max(0.0, share))
    estimate = (max(burn_so_far - active_so_far, non_active) + active_so_far
                + max(0, typical - non_active) * (1 - s))
    return max(burn_so_far, round(estimate))


def end_of_day_estimates(person, now: datetime, zone: tzinfo, today: str,
                         burn_so_far: int, active_so_far: int, typical: Optional[int],
                         window_days: Iterable[tuple], deficit: int,
                         load_met: Callable[[], Iterable[tuple]],
                         load_sleep: Callable[[], Iterable[tuple]],
                         load_today_raw: Callable[[], object]) -> tuple[Optional[int], Optional[int]]:
    """(end of day burn estimate, End of Day Goal Estimate) for today.

    `window_days` is (total, active) over `window`, `load_met` returns (total,
    raw_json) over the same days, `load_sleep` returns the `waking_window`
    rows and `load_today_raw` today's raw_json. No loader runs when it isn't
    needed: with no burn yet the estimate is typical, whatever the time.
    """
    if not typical:
        return None, None
    share = 0.0
    if burn_so_far > 0:
        horizon = sync_horizon(now, load_today_raw())
        curve = cached_accrual_curve(person, today, load_met)
        if curve is not None:
            share = share_at(curve, horizon)
        else:
            share = waking_fraction(horizon, *waking_window(today, zone, load_sleep()))
    burn = end_of_day_burn(burn_so_far, active_so_far, typical, typical_non_active(window_days), share)
    if burn is None:
        return None, None
    return burn, max(MIN_DEFICIT_GOAL, burn - max(0, deficit))
