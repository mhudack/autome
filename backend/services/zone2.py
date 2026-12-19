"""Minutes in heart-rate zone 2+ (zone 2 and above): the one definition (HUD-141, HUD-361).

`GET /api/oura/zone2` and the dashboard Workouts card (`GET
/api/workouts/home`, `weeks[].zone2_minutes`) both read through here, so the
two can't disagree. The reasoning behind each rule is on `get_zone2` in
routers/oura.py, where it was first written.

Every statement filters on the person.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import json
from datetime import date, datetime, timedelta, timezone
from typing import Callable

# Anchored to the 220-age estimate (~177) rather than the measured peak of
# 195, so the band matches Oura's — see m066. Only a fallback; the stored
# zone table wins when there is one.
DEFAULT_ZONE2 = {"min_bpm": 106, "max_bpm": 124}
DEFAULT_GOAL = 180


def _is_postgres(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def _utc_iso_bounds(start: datetime, end: datetime) -> tuple[str, str]:
    """Conservative ±15h lexicographic ISO-8601 bounds for `(user_id, timestamp)` index.

    Every IANA offset lies within UTC-12..UTC+14, so a ±15h digit-only window
    is guaranteed to contain every matching instant (including fractional
    seconds and `+14:00` suffixes) under every PostgreSQL collation (`C`,
    `en_US.UTF-8`, ICU) while allowing index range scans on `(user_id, timestamp)`.
    """
    s_iso = (start - timedelta(hours=15)).strftime("%Y-%m-%dT%H:%M:%S")
    e_iso = (end + timedelta(hours=15)).strftime("%Y-%m-%dT%H:%M:%S")
    return s_iso, e_iso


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
                candidates: list[tuple[int, list[tuple[datetime, int]], datetime, datetime]] = []
                for idx, pr in enumerate(p_rows):
                    p_samples = sorted(extract_peloton_hr_samples(dict(pr)), key=lambda x: x[0])
                    if len(p_samples) < 2:
                        continue
                    candidates.append((idx, p_samples, p_samples[0][0], p_samples[-1][0]))

                if candidates:
                    # Check coverage in Postgres instead of downloading every
                    # Oura/HealthKit timestamp in the multi-month window into Python.
                    c_idxs = [c[0] for c in candidates]
                    c_starts = [c[2] for c in candidates]
                    c_ends = [c[3] for c in candidates]
                    c_bounds = [_utc_iso_bounds(c[2], c[3]) for c in candidates]
                    c_s_iso = [b[0] for b in c_bounds]
                    c_e_iso = [b[1] for b in c_bounds]
                    covered_rows = conn.execute(
                        """
                        SELECT w.idx
                        FROM UNNEST(%s::int[], %s::timestamptz[], %s::timestamptz[], %s::text[], %s::text[])
                             AS w(idx, s_t, e_t, s_iso, e_iso)
                        WHERE EXISTS (
                            SELECT 1 FROM oura_heart_rate o
                            WHERE o.user_id = %s AND o.source = 'workout'
                              AND o.timestamp >= w.s_iso
                              AND o.timestamp <= w.e_iso
                              AND o.timestamp::timestamptz BETWEEN w.s_t AND w.e_t
                        ) OR EXISTS (
                            SELECT 1 FROM workout_hr_samples s
                            WHERE s.user_id = %s
                              AND s.ts_utc >= (w.s_t AT TIME ZONE 'UTC')
                              AND s.ts_utc <= (w.e_t AT TIME ZONE 'UTC')
                        )
                        """,
                        (c_idxs, c_starts, c_ends, c_s_iso, c_e_iso, user_id, user_id),
                    ).fetchall()
                    covered_idxs = {int(r["idx"]) for r in covered_rows}

                    start_iso = start.isoformat()
                    end_iso = end.isoformat()
                    extra_by_day: dict[str, float] = {}
                    for idx, p_samples, _s_t, _e_t in candidates:
                        if idx in covered_idxs:
                            continue
                        for (t1, bpm), (t2, _) in zip(p_samples, p_samples[1:]):
                            if bpm >= zone2["min_bpm"]:
                                d_key = t1.astimezone(tz).date().isoformat()
                                if start_iso <= d_key <= end_iso:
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


def _slice_by_time(
    samples: list[tuple[datetime, int]],
    ts_index: list[datetime],
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, int]]:
    if not samples:
        return []
    lo = bisect_left(ts_index, start)
    hi = bisect_right(ts_index, end)
    return samples[lo:hi] if lo < hi else []


def _needed_oura_days(every: list[tuple[datetime, datetime, int | None]], max_days: int = 400) -> list[str] | None:
    """Exact ±1 day calendar dates touched by `every`, or None to fall back to BETWEEN."""
    days: set[date] = set()
    for s, e, _ in every:
        d_start = s.date() - timedelta(days=1)
        d_end = e.date() + timedelta(days=1)
        span = (d_end - d_start).days
        if span > 30:
            return None
        for offset in range(span + 1):
            days.add(d_start + timedelta(days=offset))
        if len(days) > max_days:
            return None
    return sorted(d.isoformat() for d in days)


def minutes_per_workout(
    conn,
    user_id: int,
    windows: dict,
    zone2: dict,
    peloton_hr: dict | None = None,
    peloton_hr_loader: Callable[[list], dict] | None = None,
) -> dict:
    """{ key: whole minutes in zone 2+, or None without heart-rate data }.

    `windows` maps a workout key to a list of (start, end, manual_workout_id
    or None) intervals: one for a session, several for a day of walks. Oura's
    workout series wins a window it has samples in, as in `minutes_by_day`;
    otherwise the session's own imported HealthKit samples count, and finally
    `peloton_hr[key]` (or lazy `peloton_hr_loader(missing_keys)`) if provided.
    Queries are batched for the whole page, filtered on the person, and matched
    via binary search in O((W + H) log H)."""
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

    # First pass: Oura samples win any workout key where Oura has samples.
    # On Postgres, aggregate Zone 2+ seconds directly in SQL via UNNEST so we
    # never ship hundreds of thousands of 5-second HR rows into Python.
    resolved_secs: dict = {}
    missing_keys: list = []
    if _is_postgres(conn):
        iv_ids: list[int] = []
        iv_starts: list[datetime] = []
        iv_ends: list[datetime] = []
        iv_s_iso: list[str] = []
        iv_e_iso: list[str] = []
        key_to_iv_ids: dict = {}
        next_iv = 0
        for key, ivs in spans.items():
            ids_for_key: list[int] = []
            for s, e, _ in ivs:
                s_iso, e_iso = _utc_iso_bounds(s, e)
                iv_ids.append(next_iv)
                iv_starts.append(s)
                iv_ends.append(e)
                iv_s_iso.append(s_iso)
                iv_e_iso.append(e_iso)
                ids_for_key.append(next_iv)
                next_iv += 1
            key_to_iv_ids[key] = ids_for_key

        oura_by_iv: dict[int, float] = {}
        for r in conn.execute(
            """
            WITH req AS (
                SELECT * FROM UNNEST(%s::int[], %s::timestamptz[], %s::timestamptz[], %s::text[], %s::text[])
                     AS r(iv_id, s_t, e_t, s_iso, e_iso)
            ),
            matched AS (
                SELECT r.iv_id, o.timestamp::timestamptz AS ts, o.bpm
                FROM req r
                JOIN oura_heart_rate o
                  ON o.user_id = %s
                 AND o.source = 'workout'
                 AND o.timestamp >= r.s_iso
                 AND o.timestamp <= r.e_iso
                 AND o.timestamp::timestamptz BETWEEN r.s_t AND r.e_t
                 AND o.bpm IS NOT NULL
            ),
            spans AS (
                SELECT iv_id, ts, bpm, LEAD(ts) OVER (PARTITION BY iv_id ORDER BY ts, bpm) AS next_ts
                FROM matched
            )
            SELECT iv_id,
                   COALESCE(
                       SUM(CASE WHEN next_ts IS NOT NULL AND bpm >= %s
                                THEN LEAST(EXTRACT(EPOCH FROM (next_ts - ts)), 60)
                                ELSE 0 END),
                       0
                   ) AS seconds
            FROM spans
            GROUP BY iv_id
            """,
            (iv_ids, iv_starts, iv_ends, iv_s_iso, iv_e_iso, user_id, zone2["min_bpm"]),
        ).fetchall():
            oura_by_iv[int(r["iv_id"])] = float(r["seconds"] or 0.0)

        for key in spans:
            ids_for_key = key_to_iv_ids[key]
            if any(iv_id in oura_by_iv for iv_id in ids_for_key):
                resolved_secs[key] = sum(oura_by_iv.get(iv_id, 0.0) for iv_id in ids_for_key)
            else:
                missing_keys.append(key)
    else:
        needed_days = _needed_oura_days(every)
        if needed_days:
            marks = ", ".join(["%s"] * len(needed_days))
            oura_rows = conn.execute(
                f"""
                SELECT timestamp, bpm FROM oura_heart_rate
                WHERE user_id = %s AND source = 'workout' AND day IN ({marks})
                """,
                (user_id, *needed_days),
            ).fetchall()
        else:
            lo = min(s for s, _, _ in every) - timedelta(days=1)
            hi = max(e for _, e, _ in every) + timedelta(days=1)
            oura_rows = conn.execute(
                """
                SELECT timestamp, bpm FROM oura_heart_rate
                WHERE user_id = %s AND source = 'workout' AND day BETWEEN %s AND %s
                """,
                (user_id, lo.date().isoformat(), hi.date().isoformat()),
            ).fetchall()

        oura: list[tuple[datetime, int]] = []
        for r in oura_rows:
            ts = _instant(r["timestamp"])
            if ts is not None and r["bpm"] is not None:
                oura.append((ts, int(r["bpm"])))
        oura.sort(key=lambda x: x[0])
        oura_ts = [x[0] for x in oura]

        for key, ivs in spans.items():
            per_iv = [_slice_by_time(oura, oura_ts, s, e) for s, e, _ in ivs]
            if any(per_iv):
                resolved_secs[key] = sum(_seconds_in_zone(p, zone2) for p in per_iv)
            else:
                missing_keys.append(key)

    # Second pass: query workout_hr_samples only for workouts Oura didn't cover.
    missing_wids = sorted({
        wid
        for key in missing_keys
        for _, _, wid in spans[key]
        if wid is not None
    })
    device: dict[int, tuple[list[tuple[datetime, int]], list[datetime]]] = {}
    if missing_wids:
        raw_device: dict[int, list[tuple[datetime, int]]] = {}
        marks = ", ".join(["%s"] * len(missing_wids))
        for r in conn.execute(f"""
            SELECT workout_id, ts_utc, bpm FROM workout_hr_samples
            WHERE user_id = %s AND workout_id IN ({marks})
        """, (user_id, *missing_wids)).fetchall():
            ts = _instant(r["ts_utc"])
            if ts is not None:
                raw_device.setdefault(int(r["workout_id"]), []).append((ts, int(r["bpm"])))
        for wid, samples in raw_device.items():
            samples.sort(key=lambda x: x[0])
            device[wid] = (samples, [x[0] for x in samples])

    still_missing: list = []
    for key in missing_keys:
        ivs = spans[key]
        per_iv = []
        for s, e, wid in ivs:
            if wid is not None and wid in device:
                d_samples, d_ts = device[wid]
                per_iv.append(_slice_by_time(d_samples, d_ts, s, e))
        if any(per_iv):
            resolved_secs[key] = sum(_seconds_in_zone(p, zone2) for p in per_iv)
        else:
            still_missing.append(key)

    # Third pass: Peloton HR fallback (eager dict or lazy loader for uncovered keys only).
    if still_missing:
        fallback_hr = dict(peloton_hr) if peloton_hr else {}
        if peloton_hr_loader is not None:
            to_load = [k for k in still_missing if k not in fallback_hr and spans[k]]
            if to_load:
                loaded = peloton_hr_loader(to_load) or {}
                fallback_hr.update(loaded)
        for key in still_missing:
            p_samples = fallback_hr.get(key)
            if not p_samples:
                continue
            p_sorted = sorted(p_samples, key=lambda x: x[0])
            p_ts = [x[0] for x in p_sorted]
            per_iv = [_slice_by_time(p_sorted, p_ts, s, e) for s, e, _ in spans[key]]
            if any(per_iv):
                resolved_secs[key] = sum(_seconds_in_zone(p, zone2) for p in per_iv)

    out = {}
    for key in spans:
        if key not in resolved_secs:
            out[key] = None
            continue
        out[key] = round(resolved_secs[key] / 60)
    return out
