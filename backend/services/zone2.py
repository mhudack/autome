"""Minutes in heart-rate zone 2+ (zone 2 and above): the one definition (HUD-141, HUD-361).

`GET /api/oura/zone2` and the dashboard Workouts card (`GET
/api/workouts/home`, `weeks[].zone2_minutes`) both read through here, so the
two can't disagree. The reasoning behind each rule is on `get_zone2` in
routers/oura.py, where it was first written.

Every statement filters on the person.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

# Anchored to the 220-age estimate (~177) rather than the measured peak of
# 195, so the band matches Oura's — see m066. Only a fallback; the stored
# zone table wins when there is one.
DEFAULT_ZONE2 = {"min_bpm": 106, "max_bpm": 124}
DEFAULT_GOAL = 180


def settings(conn, user_id: int) -> tuple[dict, int]:
    """(zone 2 band {min_bpm, max_bpm, ...}, weekly goal in minutes)."""
    prof = conn.execute("""
        SELECT hr_zones, zone2_weekly_goal_minutes
        FROM user_profile WHERE user_id = %s
    """, (user_id,)).fetchone()

    zone2 = DEFAULT_ZONE2
    goal = DEFAULT_GOAL
    if prof:
        zones = prof["hr_zones"] or []
        if isinstance(zones, str):
            zones = json.loads(zones)
        match = next((z for z in zones if z.get("zone") == 2), None)
        if match:
            zone2 = match
        goal = prof["zone2_weekly_goal_minutes"] or goal
    return zone2, goal


def minutes_by_day(conn, user_id: int, start: date, end: date, tz_name: str, zone2: dict) -> dict[str, int]:
    """{ "YYYY-MM-DD": whole minutes at or above the zone 2 floor } for days in [start, end] with
    any; a day with none is absent."""
    # ±1 day UTC buffer around [start, end] covers every IANA timezone offset
    # (UTC-12..UTC+14) and preserves the next sample for LEAD(ts) at window
    # boundaries while bounding scans to the indexed window (HUD-526).
    lo_day = (start - timedelta(days=1)).isoformat()
    hi_day = (end + timedelta(days=1)).isoformat()
    lo_ts = f"{lo_day} 00:00:00"
    hi_ts = f"{(end + timedelta(days=2)).isoformat()} 00:00:00"
    # Positional placeholders, like the rest of this codebase. Named ones
    # (%(uid)s) do not survive the connection wrapper: it escapes every `%`
    # not followed by `s`, so `%(uid)s` arrives as `%%(uid)s` and Postgres
    # reports a syntax error at `%`.
    rows = conn.execute("""
        WITH oura AS (
            -- timestamp/day are TEXT in this table, so the interval
            -- arithmetic needs an explicit cast.
            SELECT timestamp::timestamptz AS ts, bpm
            FROM oura_heart_rate
            WHERE user_id = %s AND source = 'workout'
              AND day BETWEEN %s AND %s
        ),
        -- Imported workouts Oura already covered. Its series is denser and
        -- it is the reference for every other number on this page, so it
        -- wins the whole window and the phone's copy is dropped.
        covered AS (
            SELECT w.id
            FROM manual_workouts w
            WHERE w.user_id = %s AND w.source = 'healthkit' AND w.status <> 'planned'
              AND w.start_time >= %s::timestamp
              AND w.start_time < %s::timestamp
              AND EXISTS (
                SELECT 1 FROM oura o
                WHERE o.ts >= w.start_time AT TIME ZONE 'UTC'
                  AND o.ts <= COALESCE(w.end_time, w.start_time) AT TIME ZONE 'UTC'
              )
        ),
        merged AS (
            SELECT ts, bpm FROM oura
            UNION ALL
            SELECT s.ts_utc AT TIME ZONE 'UTC' AS ts, s.bpm
            FROM workout_hr_samples s
            WHERE s.user_id = %s
              AND s.ts_utc >= %s::timestamp
              AND s.ts_utc < %s::timestamp
              AND NOT EXISTS (SELECT 1 FROM covered c WHERE c.id = s.workout_id)
        ),
        spans AS (
            SELECT ts, bpm, LEAD(ts) OVER (ORDER BY ts) AS next_ts
            FROM merged
        )
        SELECT (ts AT TIME ZONE %s)::date::text AS day,
               SUM(LEAST(EXTRACT(EPOCH FROM (next_ts - ts)), 60)) AS seconds
        FROM spans
        WHERE next_ts IS NOT NULL
          AND bpm >= %s
          AND (ts AT TIME ZONE %s)::date BETWEEN %s::date AND %s::date
        GROUP BY 1
    """, (user_id, lo_day, hi_day,
          user_id, lo_ts, hi_ts,
          user_id, lo_ts, hi_ts,
          # The day a sample belongs to is the day where he was, not UTC —
          # an evening ride in New York is not tomorrow's zone 2.
          tz_name,
          zone2["min_bpm"],
          tz_name, start.isoformat(), end.isoformat())).fetchall()

    out = {str(r["day"]): round(float(r["seconds"] or 0) / 60) for r in rows}

    # Peloton HR fallback (HUD-572): if a Peloton workout carries HR samples in
    # its performance graph and neither Oura nor HealthKit covered that window,
    # count its zone 2+ minutes too without double-counting covered rides.
    try:
        from zoneinfo import ZoneInfo
        from .peloton_matching import extract_peloton_hr_samples
        conn.execute("SAVEPOINT zone2_peloton_fallback")
        try:
            p_rows = conn.execute(
                """
                SELECT peloton_workout_id, day, start_time, end_time, duration_seconds, performance_graph_json
                FROM peloton_workouts
                WHERE user_id = %s AND day BETWEEN %s AND %s AND performance_graph_json IS NOT NULL
                """,
                (user_id, lo_day, hi_day),
            ).fetchall()
            if p_rows:
                tz = ZoneInfo(tz_name)
                oura_ts = [
                    _instant(r["timestamp"])
                    for r in conn.execute(
                        "SELECT timestamp FROM oura_heart_rate WHERE user_id = %s AND source = 'workout' AND day BETWEEN %s AND %s",
                        (user_id, lo_day, hi_day),
                    ).fetchall()
                ]
                oura_ts = [t for t in oura_ts if t is not None]
                hk_ts = [
                    _instant(r["ts_utc"])
                    for r in conn.execute(
                        "SELECT ts_utc FROM workout_hr_samples WHERE user_id = %s AND ts_utc >= %s::timestamp AND ts_utc < %s::timestamp",
                        (user_id, lo_ts, hi_ts),
                    ).fetchall()
                ]
                hk_ts = [t for t in hk_ts if t is not None]
                extra_by_day: dict[str, float] = {}
                for pr in p_rows:
                    p_samples = sorted(extract_peloton_hr_samples(dict(pr)), key=lambda x: x[0])
                    if len(p_samples) < 2:
                        continue
                    s_t = p_samples[0][0]
                    e_t = p_samples[-1][0]
                    if any(s_t <= t <= e_t for t in oura_ts) or any(s_t <= t <= e_t for t in hk_ts):
                        continue
                    for (t1, bpm), (t2, _) in zip(p_samples, p_samples[1:]):
                        if bpm >= zone2["min_bpm"]:
                            d_key = t1.astimezone(tz).date().isoformat()
                            if start.isoformat() <= d_key <= end.isoformat():
                                extra_by_day[d_key] = extra_by_day.get(d_key, 0.0) + min((t2 - t1).total_seconds(), 60.0)
                for d_key, secs in extra_by_day.items():
                    mins = round(secs / 60.0)
                    if mins > 0:
                        out[d_key] = out.get(d_key, 0) + mins
            conn.execute("RELEASE SAVEPOINT zone2_peloton_fallback")
        except Exception:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT zone2_peloton_fallback")
                conn.execute("RELEASE SAVEPOINT zone2_peloton_fallback")
            except Exception:
                pass
    except Exception:
        pass

    return out


def daily(by_day: dict[str, int], start: date, end: date) -> list[dict]:
    """Every day in the window, so a gap reads as zero rather than absent."""
    out = []
    cursor = start
    while cursor <= end:
        key = cursor.isoformat()
        out.append({"date": key, "minutes": by_day.get(key, 0)})
        cursor += timedelta(days=1)
    return out


def weekly_minutes(days: list[dict]) -> dict[str, int]:
    """{ Monday ISO date: minutes } summed from `daily`'s rows. Weeks run
    Monday-to-Sunday, which is what "per week" means here."""
    weeks: dict[str, int] = {}
    for d in days:
        day_date = date.fromisoformat(d["date"])
        ws = (day_date - timedelta(days=day_date.weekday())).isoformat()
        weeks[ws] = weeks.get(ws, 0) + d["minutes"]
    return weeks


# ── Per workout (HUD-227) ────────────────────────────────────────────────

def _instant(value) -> datetime | None:
    """A stored timestamp as an aware UTC instant. Oura's are ISO text with
    an offset; workout_hr_samples' are naive UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _seconds_in_zone(samples: list[tuple[datetime, int]], zone2: dict) -> float:
    """The same counting rule as `minutes_by_day`: each sample holds until the
    next one, capped at 60 s, and counts when its bpm is at or above the zone 2 floor (zone 2+, HUD-361)."""
    samples = sorted(samples)
    total = 0.0
    for (ts, bpm), (nxt, _) in zip(samples, samples[1:]):
        if bpm >= zone2["min_bpm"]:
            total += min((nxt - ts).total_seconds(), 60)
    return total


def minutes_per_workout(conn, user_id: int, windows: dict, zone2: dict,
                        peloton_hr: dict | None = None) -> dict:
    """{ key: whole minutes in zone 2+, or None without heart-rate data }.

    `windows` maps a workout key to a list of (start, end, manual_workout_id
    or None) intervals: one for a session, several for a day of walks. Oura's
    workout series wins a window it has samples in, as in `minutes_by_day`;
    otherwise the session's own imported HealthKit samples count, and finally
    `peloton_hr[key]` (list of (aware_utc_dt, bpm)) if provided. Two queries
    for the whole page, both filtered on the person."""
    spans = {}
    for key, ivs in windows.items():
        parsed = []
        for start, end, wid in ivs:
            s, e = _instant(start), _instant(end)
            if s and e and e > s:
                parsed.append((s, e, wid))
        spans[key] = parsed
    every = [iv for ivs in spans.values() for iv in ivs]
    if not every:
        return {key: None for key in windows}

    lo = min(s for s, _, _ in every) - timedelta(days=1)
    hi = max(e for _, e, _ in every) + timedelta(days=1)
    oura = []
    for r in conn.execute("""
        SELECT timestamp, bpm FROM oura_heart_rate
        WHERE user_id = %s AND source = 'workout' AND day BETWEEN %s AND %s
    """, (user_id, lo.date().isoformat(), hi.date().isoformat())).fetchall():
        ts = _instant(r["timestamp"])
        if ts is not None and r["bpm"] is not None:
            oura.append((ts, int(r["bpm"])))

    ids = sorted({wid for _, _, wid in every if wid is not None})
    device: dict[int, list[tuple[datetime, int]]] = {}
    if ids:
        marks = ", ".join(["%s"] * len(ids))
        for r in conn.execute(f"""
            SELECT workout_id, ts_utc, bpm FROM workout_hr_samples
            WHERE user_id = %s AND workout_id IN ({marks})
        """, (user_id, *ids)).fetchall():
            ts = _instant(r["ts_utc"])
            if ts is not None:
                device.setdefault(int(r["workout_id"]), []).append((ts, int(r["bpm"])))

    out = {}
    for key, ivs in spans.items():
        per_iv = [[x for x in oura if s <= x[0] <= e] for s, e, _ in ivs]
        if not any(per_iv):
            per_iv = [[x for x in device.get(wid, []) if s <= x[0] <= e]
                      for s, e, wid in ivs if wid is not None]
        if not any(per_iv) and peloton_hr and key in peloton_hr:
            p_samples = peloton_hr.get(key) or []
            per_iv = [[x for x in p_samples if s <= x[0] <= e] for s, e, _ in ivs]
        if not any(per_iv):
            out[key] = None
            continue
        out[key] = round(sum(_seconds_in_zone(p, zone2) for p in per_iv) / 60)
    return out
