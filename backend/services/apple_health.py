"""Apple Health readings (HUD-25): what is stored, and which source a summary uses.

The phone reads eight types from HealthKit and sends them here in four shapes:

* **Samples** (`apple_health_samples`) — resting heart rate, HRV (SDNN), VO2
  max and body mass. Low-frequency, so each HealthKit sample is kept as it
  is, keyed on its UUID, with the app and device that wrote it.
* **Daily totals** (`apple_health_daily_totals`) — steps and active energy.
  Summed ON THE PHONE by HealthKit's statistics query, because that is the
  only place the iPhone's and the Watch's overlapping step counts are merged.
  Adding the raw samples here would count a walk twice. The per-source sums
  ride along for attribution; they are not deduplicated and do not add up to
  the total.
* **Hourly heart rate** (`apple_health_heart_rate_hourly`) — min/avg/max per
  hour. An Apple Watch writes a sample every few minutes and every second
  during a workout; storing each is hundreds of thousands of rows a quarter
  for a figure nobody reads at that grain. Workouts keep their own per-sample
  series (workout_hr_samples), which is where zone 2 needs it.
* **Sleep segments** (`apple_health_sleep_segments`) — every stage sample,
  keyed on UUID. Sessions (`apple_health_sleep_sessions`) are derived from
  them here, per source, and rebuilt whenever a segment in range changes.

Deletions arrive from the phone's anchored queries as UUIDs and remove the
row; totals and hourly buckets are recomputed on the phone and replaced for
the whole range it recomputed, so a deleted sample's contribution goes too.

PRIMARY SOURCE PER METRIC
-------------------------
A person can have Oura, Withings and an Apple Watch all at once, and they
measure overlapping things. Nothing is deleted: every source's rows stay in
their own tables. A summary picks one source per metric per day, in this
order, and names it:

  sleep               Oura → Apple Health
  hrv                 Oura (RMSSD) → Apple Health (SDNN)
  resting_heart_rate  Oura → Apple Health
  steps               Apple Health → Oura
  active_energy       Apple Health → Oura
  body_mass           Withings → Apple Health
  vo2_max             Oura → Apple Health

Why: Oura measures sleep and overnight HRV from the finger all night and is
the reason someone wears it; the phone and Watch are carried all day, so they
count steps and movement better than a ring. A Withings scale is the scale,
and its readings usually reach Health only as a copy.

HRV and resting heart rate are not the same quantity across sources, so for
those two the source is picked ONCE PER REQUESTED WINDOW — the one with the
most days in it, ties to the order above — never per day. A week where Oura
missed one night shows six RMSSD values and a gap, not six RMSSD values and
one SDNN. Oura's HRV is RMSSD and Apple's is SDNN (different statistics on
different windows); Oura's resting HR is the lowest heart rate of the main
sleep, Apple's is its own daytime resting estimate. Every HRV figure carries
`measure`, every resting HR figure `definition`, and `by_source` keys name
them (`oura_rmssd`, `apple_health_sdnn`, `oura_lowest_overnight`,
`apple_health_daytime_estimate`) so no two different statistics share a key.

VO2 max carries `method` to distinguish Oura estimates, Apple Watch estimates
and other HealthKit tests. To avoid mixing different models, VO2
max also uses ONE SOURCE PER WINDOW, and by rank rather than by count: Oura
if it has any estimate in the window, otherwise Apple Health. Oura
publishes few estimates, so "most days wins" would hand the window back to
the Watch. A day the window's source has no estimate for is null; Apple
Health's own readings stay in get_apple_health_daily. Oura reports whole
numbers.

Within Apple Health, a day's resting HR / HRV comes from Apple's own devices
(`com.apple.*`) when they wrote any that day, otherwise from every source.
The sleep session used for a night prefers one with stages, then Apple's
devices, then the longest asleep time.

Everything below the loaders is pure: no database, no network.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# metric -> (unit, lowest plausible, highest plausible). Out-of-range values
# are refused rather than stored: they come off a phone, and one stray 0 kg
# lands in a chart axis and flattens every real reading.
SAMPLE_METRICS: dict[str, tuple[str, float, float]] = {
    "resting_heart_rate": ("count/min", 20, 250),
    "hrv_sdnn": ("ms", 1, 600),
    "vo2_max": ("mL/kg/min", 5, 100),
    "body_mass": ("kg", 10, 500),
}
TOTAL_METRICS: dict[str, tuple[str, float, float]] = {
    "steps": ("count", 0, 300_000),
    "active_energy": ("kcal", 0, 30_000),
}
SLEEP_STAGES = ("in_bed", "asleep_unspecified", "awake", "asleep_core", "asleep_deep", "asleep_rem")
ASLEEP = ("asleep_unspecified", "asleep_core", "asleep_deep", "asleep_rem")

# Two segments from the same source belong to one night unless this far apart.
# A night's stages abut; an hour's gap with nothing written is a nap and a
# night, or two nights.
SESSION_GAP = timedelta(minutes=60)
# A session longer than this is a source writing nonsense, not sleep.
MAX_SESSION = timedelta(hours=24)

PRIMARY_ORDER: dict[str, tuple[str, ...]] = {
    "sleep": ("oura", "apple_health"),
    "hrv": ("oura", "apple_health"),
    "resting_heart_rate": ("oura", "apple_health"),
    "steps": ("apple_health", "oura"),
    "active_energy": ("apple_health", "oura"),
    "body_mass": ("withings", "apple_health"),
    "vo2_max": ("oura", "apple_health"),
}
OURA_VO2_METHOD = "Oura estimate"
HRV_MEASURE = {"oura": "rmssd", "apple_health": "sdnn"}
RHR_DEFINITION = {"oura": "lowest_overnight", "apple_health": "daytime_estimate"}
# Picked once per window, not per day: the sources measure different things.
WINDOW_PICKED = ("hrv", "resting_heart_rate", "vo2_max")
# Of those, the ones whose window goes to the first source in PRIMARY_ORDER
# with any value in it, however few, instead of to the source with most days.
WINDOW_BY_RANK = ("vo2_max",)
VO2_TEST_TYPES = ("max_exercise", "predicted_submax", "predicted_non_exercise")


def by_source_key(metric: str, src: str) -> str:
    """`by_source` keys that can't be read as the same statistic."""
    if metric == "hrv":
        return f"{src}_{HRV_MEASURE[src]}"
    if metric == "resting_heart_rate":
        return f"{src}_{RHR_DEFINITION[src]}"
    return src


def vo2_method(test_type: Optional[str], bundle_id: Optional[str]) -> str:
    if test_type == "max_exercise":
        return "maximal exercise test"
    if is_apple_device(bundle_id) and test_type in (None, "predicted_submax", "predicted_non_exercise"):
        return "Apple Watch estimate"
    if test_type == "predicted_submax":
        return "estimate from submaximal exercise"
    if test_type == "predicted_non_exercise":
        return "estimate without exercise"
    return "test type not recorded"

DATA_TYPES = ("samples", "daily_totals", "heart_rate", "sleep")


# ─── Pure ────────────────────────────────────────────────────────────────

def zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name) if name else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def aware(dt: datetime) -> datetime:
    """Postgres TIMESTAMPTZ comes back aware; tests hand in naive UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local_day(dt: datetime, tz: Optional[str]) -> date:
    return aware(dt).astimezone(zone(tz)).date()


def is_apple_device(bundle_id: Optional[str]) -> bool:
    return (bundle_id or "").lower().startswith("com.apple.")


def _union_seconds(intervals: Iterable[tuple[datetime, datetime]]) -> int:
    """Length of the union of intervals. Sources write in_bed over asleep, and
    some write the same stage twice; a plain sum would count both."""
    total = 0.0
    cur_s = cur_e = None
    for s, e in sorted(intervals):
        if e <= s:
            continue
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
        elif e > cur_e:
            cur_e = e
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    return int(round(total))


def build_sessions(segments: list[dict]) -> list[dict]:
    """Group sleep segments into sessions, per source.

    Sources are never merged: the iPhone's "in bed" from a sleep schedule and
    the Watch's staged sleep for the same night are two sessions, one of which
    is picked for the night by `mark_primary`. Merging them would make an
    in-bed window look like time asleep.
    """
    by_source: dict[str, list[dict]] = {}
    for seg in segments:
        if seg.get("stage") not in SLEEP_STAGES:
            continue
        key = seg.get("source_bundle_id") or seg.get("source_name") or ""
        by_source.setdefault(key, []).append(seg)

    sessions = []
    for key, segs in by_source.items():
        segs.sort(key=lambda s: (aware(s["start_at"]), aware(s["end_at"])))
        cluster: list[dict] = []
        cluster_end = None
        for seg in segs:
            s, e = aware(seg["start_at"]), aware(seg["end_at"])
            if cluster and s - cluster_end > SESSION_GAP:
                sessions.append(_session(key, cluster))
                cluster, cluster_end = [], None
            cluster.append(seg)
            cluster_end = e if cluster_end is None else max(cluster_end, e)
        if cluster:
            sessions.append(_session(key, cluster))
    sessions = [s for s in sessions if s["end_at"] - s["start_at"] <= MAX_SESSION]
    sessions.sort(key=lambda s: (s["day"], s["start_at"]))
    return sessions


def _session(key: str, segs: list[dict]) -> dict:
    def spans(stages):
        return [(aware(x["start_at"]), aware(x["end_at"])) for x in segs if x["stage"] in stages]

    start = min(aware(x["start_at"]) for x in segs)
    end = max(aware(x["end_at"]) for x in segs)
    last = max(segs, key=lambda x: aware(x["end_at"]))
    in_bed = _union_seconds(spans(("in_bed",)))
    stage_s = {st: _union_seconds(spans((st,))) for st in ASLEEP}
    asleep = _union_seconds(spans(ASLEEP))
    awake = _union_seconds(spans(("awake",)))
    has_stages = any(stage_s[st] for st in ("asleep_core", "asleep_deep", "asleep_rem"))
    first = segs[0]
    return {
        # The night is filed under the morning it ended, where the phone was.
        "day": local_day(end, last.get("timezone")),
        "source_bundle_id": key,
        "source_name": first.get("source_name"),
        "device_name": next((x.get("device_name") for x in segs if x.get("device_name")), None),
        "start_at": start,
        "end_at": end,
        "in_bed_seconds": in_bed or int((end - start).total_seconds()),
        "asleep_seconds": asleep,
        "awake_seconds": awake,
        "core_seconds": stage_s["asleep_core"],
        "deep_seconds": stage_s["asleep_deep"],
        "rem_seconds": stage_s["asleep_rem"],
        "unspecified_seconds": stage_s["asleep_unspecified"],
        "has_stages": has_stages,
        "segment_count": len(segs),
        "is_primary": False,
    }


def mark_primary(sessions: list[dict]) -> list[dict]:
    """Pick one session per day for Apple Health's own figure.

    Only a session with time asleep qualifies: an iPhone sleep schedule writes
    "in bed" and nothing else, and that is not a measurement of sleep. Among
    the rest, staged beats unstaged, Apple's devices beat other apps writing
    into Health (often a copy of a ring's or a mat's own data), and then the
    longest sleep — which also makes the main night beat a nap.
    """
    best: dict[date, dict] = {}
    for s in sessions:
        s["is_primary"] = False
        if s["asleep_seconds"] <= 0:
            continue
        rank = (s["has_stages"], is_apple_device(s["source_bundle_id"]), s["asleep_seconds"])
        cur = best.get(s["day"])
        if cur is None or rank > (cur["has_stages"], is_apple_device(cur["source_bundle_id"]),
                                  cur["asleep_seconds"]):
            best[s["day"]] = s
    for s in best.values():
        s["is_primary"] = True
    return sessions


def daily_sample_value(metric: str, rows: list[dict]) -> Optional[dict]:
    """One day's figure for a sampled metric, from that day's samples.

    Resting HR and HRV: the mean, from Apple's own devices when they wrote any
    that day. VO2 max and body mass: the last reading of the day.
    """
    if not rows:
        return None
    apple = [r for r in rows if is_apple_device(r.get("source_bundle_id"))]
    use = apple or rows
    last = max(use, key=lambda r: aware(r["start_at"]))
    if metric in ("vo2_max", "body_mass"):
        value = float(last["value"])
    else:
        value = sum(float(r["value"]) for r in use) / len(use)
    sources = sorted({r.get("source_name") or r.get("source_bundle_id") or "" for r in use} - {""})
    out = {"value": round(value, 1), "samples": len(use), "sources": sources}
    if metric == "hrv_sdnn":
        out["measure"] = "sdnn"
    elif metric == "resting_heart_rate":
        out["definition"] = RHR_DEFINITION["apple_health"]
    elif metric == "vo2_max":
        out["method"] = vo2_method(last.get("test_type"), last.get("source_bundle_id"))
    return out


def pick(metric: str, candidates: dict[str, Optional[dict]],
         only: Optional[str] = None) -> Optional[dict]:
    """The figure a summary shows for one metric on one day.

    `candidates` maps a source to `{"value": ..., ...}` or None. Returns the
    first source in PRIMARY_ORDER with a value — or, with `only`, that source
    or nothing — and every source's value under `by_source`, keyed by
    `by_source_key` so different statistics never share a name.
    """
    order = PRIMARY_ORDER[metric]
    present = {src: c for src, c in candidates.items() if c and c.get("value") is not None}
    chosen = only if only else next((src for src in order if src in present), None)
    if chosen is None or chosen not in present:
        return None
    out = {"value": present[chosen]["value"], "source": chosen}
    if metric == "hrv":
        out["measure"] = HRV_MEASURE[chosen]
    elif metric == "resting_heart_rate":
        out["definition"] = RHR_DEFINITION[chosen]
    extra = {k: v for k, v in present[chosen].items()
             if k not in ("value", "measure", "definition")}
    if extra:
        out["detail"] = extra
    out["by_source"] = {by_source_key(metric, src): present[src]["value"]
                        for src in order if src in present}
    return out


WINDOW_PICK_DAYS = 90


def window_source(metric: str, days: list[str], by_src: dict[str, dict]) -> Optional[str]:
    """The one source a window's series uses for `metric`. For WINDOW_BY_RANK,
    the first in PRIMARY_ORDER with any value in the window. Otherwise: most days with a
    value, ties to PRIMARY_ORDER. Only the newest WINDOW_PICK_DAYS count (days
    run newest first), so years of Apple Health history from before a ring
    can't outvote the ring on a long window; a window with nothing in those
    days counts them all."""
    order = PRIMARY_ORDER[metric]
    if metric in WINDOW_BY_RANK:
        return next((src for src in order
                     if any((by_src[src].get(d, {}).get(metric) or {}).get("value") is not None for d in days)),
                    None)

    def counts_over(span: list[str]) -> dict[str, int]:
        return {src: sum(1 for d in span if (by_src[src].get(d, {}).get(metric) or {}).get("value") is not None)
                for src in order}

    counts = counts_over(days[:WINDOW_PICK_DAYS])
    if not any(counts.values()):
        counts = counts_over(days)
    best = max(order, key=lambda s: (counts[s], -order.index(s)))
    return best if counts[best] else None


def summarize(days: list[str], oura: dict, apple: dict, withings: dict) -> list[dict]:
    """Per day, the picked figure for each metric. Days with nothing at all
    are left out. Each source dict maps day -> {metric: candidate}.
    HRV, resting HR and VO2 max use one source for the whole window
    (WINDOW_PICKED)."""
    by_src = {"oura": oura, "apple_health": apple, "withings": withings}
    fixed = {m: window_source(m, days, by_src) for m in WINDOW_PICKED}
    out = []
    for d in days:
        row = {"day": d}
        for metric in PRIMARY_ORDER:
            cands = {src: by_src[src].get(d, {}).get(metric) for src in by_src}
            if metric in WINDOW_PICKED:
                row[metric] = pick(metric, cands, only=fixed[metric]) if fixed[metric] else None
            else:
                row[metric] = pick(metric, cands)
        if any(row[m] for m in PRIMARY_ORDER):
            out.append(row)
    return out


def day_range(start: date, end: date) -> list[str]:
    n = (end - start).days
    return [(end - timedelta(days=i)).isoformat() for i in range(n + 1)]


# ─── Loaders ─────────────────────────────────────────────────────────────
#
# `?` placeholders: both the backend's ConnectionWrapper and the MCP server's
# rewrite them for psycopg2, so these run unchanged from either. Every
# statement filters on user_id first (test_apple_health checks).

def apple_daily(conn, user_id: int, start: date, end: date) -> dict[str, dict]:
    """day -> {metric: candidate} from Apple Health alone."""
    s, e = start.isoformat(), end.isoformat()
    out: dict[str, dict] = {}

    for r in conn.execute(
        "SELECT day, metric, value, sources FROM apple_health_daily_totals "
        "WHERE user_id = ? AND day >= ? AND day <= ?", (user_id, s, e)).fetchall():
        d = str(r["day"])
        srcs = r["sources"]
        if isinstance(srcs, str):   # SQLite, or a driver without jsonb parsing
            import json
            srcs = json.loads(srcs or "[]")
        names = [x.get("source_name") or x.get("source_bundle_id") for x in (srcs or []) if isinstance(x, dict)]
        out.setdefault(d, {})[r["metric"]] = {"value": round(float(r["value"])),
                                              "sources": [n for n in names if n]}

    samples: dict[tuple[str, str], list[dict]] = {}
    for r in conn.execute(
        "SELECT day, metric, value, start_at, source_bundle_id, source_name, test_type "
        "FROM apple_health_samples WHERE user_id = ? AND day >= ? AND day <= ?",
        (user_id, s, e)).fetchall():
        samples.setdefault((str(r["day"]), r["metric"]), []).append(dict(r))
    for (d, metric), rows in samples.items():
        v = daily_sample_value(metric, rows)
        if v:
            key = "hrv" if metric == "hrv_sdnn" else metric
            out.setdefault(d, {})[key] = v

    for r in conn.execute(
        "SELECT day, source_name, device_name, start_at, end_at, asleep_seconds, in_bed_seconds, "
        "awake_seconds, core_seconds, deep_seconds, rem_seconds, has_stages "
        "FROM apple_health_sleep_sessions WHERE user_id = ? AND day >= ? AND day <= ? "
        "AND is_primary", (user_id, s, e)).fetchall():
        out.setdefault(str(r["day"]), {})["sleep"] = {
            "value": int(r["asleep_seconds"]),
            "in_bed_seconds": r["in_bed_seconds"],
            "deep_seconds": r["deep_seconds"] if r["has_stages"] else None,
            "rem_seconds": r["rem_seconds"] if r["has_stages"] else None,
            "core_seconds": r["core_seconds"] if r["has_stages"] else None,
            "awake_seconds": r["awake_seconds"],
            "source_name": r["source_name"],
            "device_name": r["device_name"],
        }
    return out


def oura_daily(conn, user_id: int, start: date, end: date) -> dict[str, dict]:
    s, e = start.isoformat(), end.isoformat()
    out: dict[str, dict] = {}
    # The night's main sleep, chosen as the Oura scores endpoint chooses it.
    for r in conn.execute(
        "SELECT DISTINCT ON (day) day, total_sleep_duration, deep_sleep_duration, "
        "rem_sleep_duration, light_sleep_duration, awake_time, time_in_bed, "
        "average_hrv, lowest_heart_rate FROM oura_sleep_sessions "
        "WHERE user_id = ? AND day >= ? AND day <= ? "
        "ORDER BY day, (type = 'long_sleep') DESC, total_sleep_duration DESC NULLS LAST",
        (user_id, s, e)).fetchall():
        d = str(r["day"])
        o = out.setdefault(d, {})
        if r["total_sleep_duration"]:
            o["sleep"] = {
                "value": int(r["total_sleep_duration"]),
                "in_bed_seconds": r["time_in_bed"],
                "deep_seconds": r["deep_sleep_duration"],
                "rem_seconds": r["rem_sleep_duration"],
                "core_seconds": r["light_sleep_duration"],
                "awake_seconds": r["awake_time"],
            }
        if r["average_hrv"]:
            o["hrv"] = {"value": round(float(r["average_hrv"]), 1), "measure": "rmssd"}
        # Oura's resting heart rate is the night's lowest, as oura.py has it.
        if r["lowest_heart_rate"]:
            o["resting_heart_rate"] = {"value": round(float(r["lowest_heart_rate"]), 1),
                                       "definition": RHR_DEFINITION["oura"]}
    for r in conn.execute(
        "SELECT day, steps, active_calories FROM oura_daily_activity "
        "WHERE user_id = ? AND day >= ? AND day <= ?", (user_id, s, e)).fetchall():
        o = out.setdefault(str(r["day"]), {})
        if r["steps"] is not None:
            o["steps"] = {"value": int(r["steps"])}
        if r["active_calories"] is not None:
            o["active_energy"] = {"value": int(r["active_calories"])}
    return out


def oura_vo2_daily(conn, user_id: int, start: date, end: date) -> dict[str, dict]:
    """Oura's VO2 max per day: the day's latest estimate. On its own, apart
    from oura_daily, so a database without the table (m248) still gets the
    rest of Oura."""
    out: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT DISTINCT ON (day) day, vo2_max FROM oura_vo2_max "
        "WHERE user_id = ? AND day >= ? AND day <= ? "
        "ORDER BY day, timestamp DESC NULLS LAST, id DESC",
        (user_id, start.isoformat(), end.isoformat())).fetchall():
        out[str(r["day"])] = {"vo2_max": {"value": round(float(r["vo2_max"]), 1),
                                          "method": OURA_VO2_METHOD}}
    return out


def merge_days(*sources: dict[str, dict]) -> dict[str, dict]:
    """One source's per-day metrics, from loaders that each cover different
    metrics. A metric two loaders both give keeps the later one's."""
    out: dict[str, dict] = {}
    for src in sources:
        for d, metrics in src.items():
            out.setdefault(d, {}).update(metrics)
    return out


def withings_daily(conn, user_id: int, start: date, end: date) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT DISTINCT ON (date) date, weight FROM withings_measurements "
        "WHERE user_id = ? AND date >= ? AND date <= ? AND weight IS NOT NULL "
        "AND COALESCE(is_outlier, FALSE) = FALSE "
        "ORDER BY date, timestamp DESC", (user_id, start.isoformat(), end.isoformat())).fetchall():
        out.setdefault(str(r["date"]), {})["body_mass"] = {"value": round(float(r["weight"]), 2)}
    return out


def _safe(fn, conn, *args) -> dict:
    """A source whose tables are missing (a fresh install, the SQLite
    fixture) contributes nothing rather than failing the summary."""
    try:
        return fn(conn, *args)
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return {}


def load_summary(conn, user_id: int, start: date, end: date) -> list[dict]:
    """The picked figures per day, newest first."""
    return summarize(
        day_range(start, end),
        merge_days(_safe(oura_daily, conn, user_id, start, end),
                   _safe(oura_vo2_daily, conn, user_id, start, end)),
        _safe(apple_daily, conn, user_id, start, end),
        _safe(withings_daily, conn, user_id, start, end),
    )


def load_sleep_sessions(conn, user_id: int, start: date, end: date) -> list[dict]:
    rows = conn.execute(
        "SELECT day, start_at, end_at, source_bundle_id, source_name, device_name, "
        "in_bed_seconds, asleep_seconds, awake_seconds, core_seconds, deep_seconds, "
        "rem_seconds, unspecified_seconds, has_stages, segment_count, is_primary "
        "FROM apple_health_sleep_sessions WHERE user_id = ? AND day >= ? AND day <= ? "
        "ORDER BY day DESC, start_at DESC", (user_id, start.isoformat(), end.isoformat())).fetchall()
    return [_jsonable(dict(r)) for r in rows]


def load_heart_rate(conn, user_id: int, start: date, end: date) -> list[dict]:
    rows = conn.execute(
        "SELECT day, hour_start, bpm_min, bpm_avg, bpm_max, sources "
        "FROM apple_health_heart_rate_hourly WHERE user_id = ? AND day >= ? AND day <= ? "
        "ORDER BY hour_start", (user_id, start.isoformat(), end.isoformat())).fetchall()
    return [_jsonable(dict(r)) for r in rows]


def load_status(conn, user_id: int) -> dict:
    rows = conn.execute(
        "SELECT data_type, last_upload_at, last_sample_at, rows_received "
        "FROM apple_health_sync_state WHERE user_id = ?", (user_id,)).fetchall()
    types = {r["data_type"]: _jsonable(dict(r)) for r in rows}
    last = max((r["last_upload_at"] for r in rows if r["last_upload_at"]), default=None)
    return {"connected": bool(rows), "last_sync": last.isoformat() if last else None,
            "types": types}


def _jsonable(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        if isinstance(v, (datetime, date)):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


# ─── Writers (backend only) ──────────────────────────────────────────────

def recompute_sleep_sessions(conn, user_id: int, lo: datetime, hi: datetime) -> int:
    """Rebuild the derived sessions for every night touching [lo, hi].

    Segments are loaded a day wider than the nights replaced, so a session
    straddling the edge of the window is rebuilt whole rather than cut.
    """
    lo, hi = aware(lo), aware(hi)
    load_lo, load_hi = lo - timedelta(hours=36), hi + timedelta(hours=36)
    segs = [dict(r) for r in conn.execute(
        "SELECT stage, start_at, end_at, timezone, source_bundle_id, source_name, device_name "
        "FROM apple_health_sleep_segments WHERE user_id = ? AND end_at >= ? AND start_at <= ?",
        (user_id, load_lo, load_hi)).fetchall()]
    sessions = mark_primary(build_sessions(segs))
    # Nights replaced: the local days of lo and hi, a day either side (a zone
    # change can move a night by one).
    first = (lo - timedelta(days=1)).date()
    last = (hi + timedelta(days=1)).date()
    conn.execute("DELETE FROM apple_health_sleep_sessions WHERE user_id = ? AND day >= ? AND day <= ?",
                 (user_id, first.isoformat(), last.isoformat()))
    kept = [s for s in sessions if first <= s["day"] <= last]
    for s in kept:
        conn.execute("""
            INSERT INTO apple_health_sleep_sessions
                (user_id, day, source_bundle_id, source_name, device_name, start_at, end_at,
                 in_bed_seconds, asleep_seconds, awake_seconds, core_seconds, deep_seconds,
                 rem_seconds, unspecified_seconds, has_stages, segment_count, is_primary)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id, source_bundle_id, start_at) DO UPDATE SET
                day = EXCLUDED.day, end_at = EXCLUDED.end_at,
                in_bed_seconds = EXCLUDED.in_bed_seconds, asleep_seconds = EXCLUDED.asleep_seconds,
                awake_seconds = EXCLUDED.awake_seconds, core_seconds = EXCLUDED.core_seconds,
                deep_seconds = EXCLUDED.deep_seconds, rem_seconds = EXCLUDED.rem_seconds,
                unspecified_seconds = EXCLUDED.unspecified_seconds, has_stages = EXCLUDED.has_stages,
                segment_count = EXCLUDED.segment_count, is_primary = EXCLUDED.is_primary,
                updated_at = now()
        """, (user_id, s["day"].isoformat(), s["source_bundle_id"], s["source_name"], s["device_name"],
              s["start_at"], s["end_at"], s["in_bed_seconds"], s["asleep_seconds"],
              s["awake_seconds"], s["core_seconds"], s["deep_seconds"], s["rem_seconds"],
              s["unspecified_seconds"], s["has_stages"], s["segment_count"], s["is_primary"]))
    return len(kept)


def note_sync(conn, user_id: int, data_type: str, received: int,
              last_sample_at: Optional[datetime] = None) -> None:
    conn.execute("""
        INSERT INTO apple_health_sync_state (user_id, data_type, last_upload_at, last_sample_at, rows_received)
        VALUES (?, ?, now(), ?, ?)
        ON CONFLICT (user_id, data_type) DO UPDATE SET
            last_upload_at = now(),
            last_sample_at = GREATEST(apple_health_sync_state.last_sample_at, EXCLUDED.last_sample_at),
            rows_received = apple_health_sync_state.rows_received + EXCLUDED.rows_received
    """, (user_id, data_type, last_sample_at, received))


# The one list of Apple Health tables. Account export and deletion (HUD-34,
# services/account_data.py) read these rather than keeping their own.
# Data: what came from HealthKit — erased and exported.
APPLE_DATA_TABLES = (
    "apple_health_samples", "apple_health_daily_totals", "apple_health_heart_rate_hourly",
    "apple_health_sleep_segments",
)
# Derived or bookkeeping — erased, not exported (reason -> manifest).
APPLE_DERIVED_TABLES = {
    "apple_health_sleep_sessions": "derived from tables/apple_health_sleep_segments.csv, which is exported",
    "apple_health_sync_state": "sync bookkeeping (when each type last arrived), no readings",
}
APPLE_TABLES = APPLE_DATA_TABLES + tuple(APPLE_DERIVED_TABLES)


def delete_all(conn, user_id: int) -> dict:
    """Everything that came from this person's Apple Health, gone."""
    counts = {}
    for t in APPLE_TABLES:
        cur = conn.execute(f"DELETE FROM {t} WHERE user_id = ?", (user_id,))
        counts[t] = getattr(cur, "rowcount", None)
    return counts
