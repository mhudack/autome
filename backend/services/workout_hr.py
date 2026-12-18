"""The heart-rate summary of an imported workout (HUD-318).

Two sources can describe the same minutes: the series the phone uploads from
Apple Health, and Oura's own `workout` series that the server already holds.
Oura writes into Apple Health after the fact, so a pull made right after a
ride can see six samples where Oura has three hundred. A summary taken from
the sparse series is wrong, and the old rule (any samples at all means done)
froze it that way.

* A series is *sparse* when it has fewer than one sample per minute of the
  workout. Sparse workouts keep being listed in `need_heart_rate`, for
  `REFRESH_DAYS` after they end, so the phone re-sends once Health has caught up.
* Oura's series replaces the summary (the writing app's numbers included) only
  when it covers the window: samples in at least `COVERAGE` of its minutes, and
  more of them than the device's. A dense burst over the last ten minutes of a
  ride does not qualify. Otherwise the numbers stand.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .zone2 import _instant

REFRESH_DAYS = 2
# An empty series from Health is re-asked once, after this long, then trusted
# (HUD-408): Oura can write into Health late, but not forever.
MAX_EMPTY_CHECKS = 2
EMPTY_RECHECK = timedelta(hours=24)
COVERAGE = 0.8
SKEW = timedelta(minutes=1)


def window(start, end, duration_seconds) -> tuple[datetime, datetime] | None:
    s = _instant(start)
    if s is None:
        return None
    e = _instant(end)
    if e is None:
        if not duration_seconds:
            return None
        e = s + timedelta(seconds=duration_seconds)
    return (s, e) if e > s else None


def is_sparse(sample_count: int, start, end, duration_seconds) -> bool:
    """Under one sample per minute over the workout (zero counts)."""
    w = window(start, end, duration_seconds)
    if w is None:
        return sample_count == 0
    minutes = (w[1] - w[0]).total_seconds() / 60
    return sample_count < max(1, minutes)


def pick_summary(oura: list[tuple[datetime, int]],
                 device: list[tuple[datetime, int]],
                 start, end, duration_seconds) -> tuple[int, int] | None:
    """(average, max) from Oura's series when it covers the window (see the
    module docstring) better than the device's, else None."""
    w = window(start, end, duration_seconds)
    if w is None:
        return None
    lo, hi = w[0] - SKEW, w[1] + SKEW
    inside = [(t, b) for t, b in oura if lo <= t <= hi]
    o = [b for _, b in inside]
    d = [b for t, b in device if lo <= t <= hi]
    if not o or len(o) <= len(d):
        return None
    minutes = (w[1] - w[0]).total_seconds() / 60
    populated = len({int((t - w[0]).total_seconds() // 60) for t, _ in inside
                     if w[0] <= t <= w[1]})
    if populated < COVERAGE * max(1, int(minutes)):
        return None
    return round(sum(o) / len(o)), max(o)


def refresh_summary(conn, user_id: int, workout_id: int) -> bool:
    """Replace one workout's average and max with Oura's when its series
    covers the workout better than the device's. Returns whether it wrote."""
    w = conn.execute(
        "SELECT start_time, end_time, duration_seconds FROM manual_workouts "
        "WHERE id = %s AND user_id = %s", (workout_id, user_id)).fetchone()
    if not w:
        return False
    span = window(w["start_time"], w["end_time"], w["duration_seconds"])
    if span is None:
        return False
    lo, hi = span[0] - SKEW, span[1] + SKEW
    device = []
    for r in conn.execute(
            "SELECT ts_utc, bpm FROM workout_hr_samples "
            "WHERE workout_id = %s AND user_id = %s", (workout_id, user_id)).fetchall():
        t = _instant(r["ts_utc"])
        if t is not None:
            device.append((t, int(r["bpm"])))
    # Oura's `day` is a local-date label, so pad it a day each side; the
    # instant filter in pick_summary does the real work.
    oura = []
    for r in conn.execute(
            "SELECT timestamp, bpm FROM oura_heart_rate "
            "WHERE user_id = %s AND source = 'workout' AND day BETWEEN %s AND %s",
            (user_id, (lo - timedelta(days=1)).date().isoformat(),
             (hi + timedelta(days=1)).date().isoformat())).fetchall():
        t = _instant(r["timestamp"])
        if t is not None and r["bpm"] is not None:
            oura.append((t, int(r["bpm"])))
    picked = pick_summary(oura, device, w["start_time"], w["end_time"],
                          w["duration_seconds"])
    if picked is None:
        return False
    conn.execute(
        "UPDATE manual_workouts SET average_heart_rate = %s, max_heart_rate = %s "
        "WHERE id = %s AND user_id = %s",
        (picked[0], picked[1], workout_id, user_id))
    return True


def should_ask_again(empty_checks, checked_at, now: datetime | None = None) -> bool:
    """Whether a workout with no stored samples is listed in `need_heart_rate`.

    Never answered: yes. Answered empty once: yes, but only after EMPTY_RECHECK.
    Answered empty twice: no.
    """
    n = int(empty_checks or 0)
    if n == 0:
        return True
    if n >= MAX_EMPTY_CHECKS:
        return False
    when = _instant(checked_at)
    if when is None:
        return True
    return (now or datetime.now(when.tzinfo)) - when >= EMPTY_RECHECK
