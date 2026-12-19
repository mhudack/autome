"""Deterministic matching between Peloton workouts, Apple HealthKit imports,
and Oura workouts (HUD-572).

Why this module exists:
  A single Peloton ride often arrives in Autome from up to three sources:
    1. Peloton API (`peloton_workouts`) — rich class title, instructor, output
       (kJ / W), cadence, resistance, speed, leaderboard rank, PR badge, and
       time-series performance graph.
    2. Apple Health (`manual_workouts` with `source = 'healthkit'`) — often
       written by Peloton (`com.onepeloton.*`) or Apple Watch, paired with
       dense Apple Watch `workout_hr_samples`.
    3. Oura Ring (`oura_workouts`) — Oura's detected activity, calories,
       intensity, HR summary, and `oura_heart_rate (source = 'workout')`.

All matching rules here are pure functions over plain dicts so they are fast,
deterministic, and unit-tested without a database.

Matching contract:
  - Peloton matches ONLY imported Apple Health (`source == 'healthkit'`) and
    Oura (`source == 'oura'`) workouts — never user-logged manual/Strong
    strength sessions.
  - Each Peloton workout absorbs at most ONE HealthKit workout and at most ONE
    Oura workout (1-to-1 greedy best-score per partner source).
  - Primary signal: time overlap with ±3 min tolerance, covering >= 50% of the
    shorter session (or start times within 5 min), and duration within
    max(5 min, 25% of longer session), plus compatible activity family.
  - HealthKit rows whose `source_bundle_id` starts with `com.onepeloton.` or
    whose `source_name` / `name` mentions Peloton get priority and relax
    activity mismatch (e.g. Peloton bootcamp/stretch mapped to "Other" or
    "Fitness Class" by HealthKit).
  - Fallback when an Oura row has only `day` + `duration` (no start instant):
    same local day + compatible activity + duration within max(5 min, 20%) +
    unique candidate on that day.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from .workout_home import activity_key
from .workout_log import safe_zone

OVERLAP_PAD_SECONDS = 180        # ±3 min start/end clock skew
START_CLOSE_SECONDS = 300        # 5 min start delta
DURATION_MIN_DIFF_SECONDS = 300  # 5 min floor
DURATION_MAX_FRACTION = 0.25     # 25% duration tolerance
MIN_OVERLAP_RATIO = 0.50         # overlap must cover >= 50% of shorter workout

_PELOTON_NAME_RE = re.compile(r"\bpeloton\b", re.I)

# Normalized activity_key -> compatible activity_key set (symmetric by lookup)
_COMPAT_FAMILIES: dict[str, frozenset[str]] = {
    "cycling": frozenset({
        "cycling", "indoorcycling", "biking", "spinning", "bike", "peloton",
        "cardio", "cardiovascularexercise", "fitnessclass", "mixedcardio",
    }),
    "running": frozenset({
        "running", "indoorrunning", "treadmill", "jogging",
        "cardio", "cardiovascularexercise", "fitnessclass",
    }),
    "walking": frozenset({
        "walking", "indoorwalking", "treadmillwalking", "hiking",
    }),
    "rowing": frozenset({
        "rowing", "indoorrowing", "caesar", "row",
        "cardio", "cardiovascularexercise", "fitnessclass",
    }),
    "strength": frozenset({
        "strength", "strengthtraining", "traditionalstrengthtraining",
        "functionalstrengthtraining", "weightlifting", "weighttraining",
        "coretraining", "fitnessclass", "hiit", "circuit",
    }),
    "hiit": frozenset({
        "hiit", "highintensityintervaltraining", "circuit", "bootcamp",
        "bikebootcamp", "treadbootcamp", "caesarbootcamp",
        "cardio", "cardiovascularexercise", "mixedcardio", "fitnessclass",
        "cycling", "running", "strength", "rowing",
    }),
    "yoga": frozenset({
        "yoga", "flexibility", "mindandbody", "stretching", "pilates", "cooldown",
    }),
    "stretching": frozenset({
        "stretching", "flexibility", "cooldown", "recovery", "yoga",
        "mindandbody", "other", "fitnessclass",
    }),
    "pilates": frozenset({
        "pilates", "coretraining", "barre", "yoga", "flexibility", "fitnessclass",
    }),
    "meditation": frozenset({
        "meditation", "mindfulness", "mindandbody", "other", "recovery",
    }),
    "cardio": frozenset({
        "cardio", "cardiovascularexercise", "hiit", "mixedcardio",
        "fitnessclass", "cycling", "running", "rowing", "boxing", "other",
    }),
}


def _parse_dt(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _window(row: dict[str, Any]) -> tuple[Optional[datetime], Optional[datetime], Optional[int]]:
    start = _parse_dt(row.get("start_time") or row.get("start_datetime"))
    end = _parse_dt(row.get("end_time") or row.get("end_datetime"))
    dur = row.get("duration_seconds")
    if dur is None:
        dur = row.get("duration")
    dur_i: Optional[int] = None
    if dur is not None and dur != "":
        try:
            dur_i = int(round(float(dur)))
        except (TypeError, ValueError):
            dur_i = None
    if start and end and end > start:
        if not dur_i:
            dur_i = int(round((end - start).total_seconds()))
    elif start and dur_i and dur_i > 0:
        end = start + timedelta(seconds=dur_i)
    return start, end, dur_i


def _row_day(row: dict[str, Any]) -> Optional[str]:
    d = row.get("day") or row.get("date")
    if d:
        return str(d)[:10]
    start = _parse_dt(row.get("start_time") or row.get("start_datetime"))
    if not start:
        return None
    tz = safe_zone(row.get("timezone"))
    return start.astimezone(tz).date().isoformat()


def is_healthkit_peloton_source(row: dict[str, Any]) -> bool:
    """True when an Apple Health row was written by the Peloton app itself."""
    bundle = str(row.get("source_bundle_id") or "").strip().lower()
    if bundle.startswith("com.onepeloton."):
        return True
    src_name = str(row.get("source_name") or row.get("source_app") or "").strip()
    if src_name and _PELOTON_NAME_RE.search(src_name):
        return True
    name = str(row.get("name") or "").strip()
    if name and _PELOTON_NAME_RE.search(name):
        return True
    return False


def _compatible_activity_keys(a: str, b: str) -> bool:
    if a == b:
        return True
    fam_a = _COMPAT_FAMILIES.get(a)
    if fam_a and b in fam_a:
        return True
    fam_b = _COMPAT_FAMILIES.get(b)
    if fam_b and a in fam_b:
        return True
    return False


def compatible_activities(peloton_activity: Optional[str], other_activity: Optional[str]) -> bool:
    return _compatible_activity_keys(activity_key(peloton_activity), activity_key(other_activity))


_MAX_BUCKET_SPAN_DAYS = 14


def _iso_day_ord(day_str: Optional[str]) -> Optional[int]:
    if not day_str:
        return None
    try:
        return date.fromisoformat(day_str).toordinal()
    except ValueError:
        return None


class _PreparedRow:
    __slots__ = (
        "row",
        "row_id",
        "start_ts",
        "end_ts",
        "dur",
        "act_key",
        "day_str",
        "hk_peloton",
        "bucket_ords",
        "lookup_ords",
        "unbucketed",
    )

    def __init__(self, row: dict[str, Any], *, is_peloton: bool, other_kind: Optional[str]) -> None:
        self.row = row
        self.row_id = str(row.get("peloton_workout_id", "")) if is_peloton else str(row.get("id", ""))
        start, end, dur = _window(row)
        self.start_ts: Optional[float] = start.timestamp() if start else None
        self.end_ts: Optional[float] = end.timestamp() if end else None
        self.dur = dur
        if is_peloton:
            act = row.get("activity_type") or row.get("fitness_discipline")
        else:
            act = row.get("activity_type") or row.get("activity")
        self.act_key = activity_key(act)
        # Only parse/compute local day string eagerly when needed (or cheaply from day/date field).
        raw_day = row.get("day") or row.get("date")
        if raw_day:
            self.day_str: Optional[str] = str(raw_day)[:10]
        elif start:
            tz = safe_zone(row.get("timezone"))
            self.day_str = start.astimezone(tz).date().isoformat()
        else:
            self.day_str = None
        self.hk_peloton = (other_kind == "healthkit") and is_healthkit_peloton_source(row)

        # Build date-ordinal sets for O(1) day-bucketed candidate lookup while
        # guaranteeing zero missed matches across midnight/timezone boundaries.
        ords: set[int] = set()
        unbucketed = False
        day_ord = _iso_day_ord(self.day_str)
        if day_ord is not None:
            ords.add(day_ord)
        elif self.day_str:
            unbucketed = True

        if start is not None:
            s_ord = start.date().toordinal()
            e_ord = end.date().toordinal() if end is not None else s_ord
            if e_ord < s_ord:
                e_ord = s_ord
            if e_ord - s_ord > _MAX_BUCKET_SPAN_DAYS:
                unbucketed = True
            else:
                for o in range(s_ord, e_ord + 1):
                    ords.add(o)

        if not ords:
            unbucketed = True

        self.unbucketed = unbucketed
        self.bucket_ords: tuple[int, ...] = tuple(ords)
        if is_peloton and not unbucketed:
            # ±1 day covers OVERLAP_PAD_SECONDS (180 s) across midnight UTC and
            # any local-day offset relative to UTC.
            expanded: set[int] = set()
            for o in ords:
                expanded.add(o - 1)
                expanded.add(o)
                expanded.add(o + 1)
            self.lookup_ords: tuple[int, ...] = tuple(expanded)
        else:
            self.lookup_ords = ()


def _score_prepared(p: _PreparedRow, o: _PreparedRow) -> Optional[tuple]:
    act_ok = _compatible_activity_keys(p.act_key, o.act_key)
    if not act_ok and not o.hk_peloton:
        return None

    # Duration tolerance
    p_dur = p.dur
    o_dur = o.dur
    if p_dur and o_dur:
        dur_diff = abs(p_dur - o_dur)
        max_dur = p_dur if p_dur >= o_dur else o_dur
        tol = DURATION_MAX_FRACTION * max_dur
        if tol < DURATION_MIN_DIFF_SECONDS:
            tol = DURATION_MIN_DIFF_SECONDS
        if dur_diff > tol:
            return None
    else:
        dur_diff = 0

    # Primary: exact timestamp overlap
    p_start = p.start_ts
    p_end = p.end_ts
    o_start = o.start_ts
    o_end = o.end_ts
    if p_start is not None and p_end is not None and o_start is not None and o_end is not None:
        padded_end = (p_end if p_end <= o_end else o_end) + OVERLAP_PAD_SECONDS
        padded_start = (p_start if p_start >= o_start else o_start) - OVERLAP_PAD_SECONDS
        if padded_end - padded_start <= 0.0:
            return None

        raw_ov = (p_end if p_end <= o_end else o_end) - (p_start if p_start >= o_start else o_start)
        start_diff = abs(p_start - o_start)
        p_len = p_end - p_start
        o_len = o_end - o_start
        shorter = p_len if p_len <= o_len else o_len
        if shorter < 1.0:
            shorter = 1.0
        ov_ratio = (raw_ov if raw_ov > 0.0 else 0.0) / shorter

        if ov_ratio < MIN_OVERLAP_RATIO and start_diff > START_CLOSE_SECONDS:
            return None

        # Exact-activity matches rank ahead of relaxed matches; HealthKit Peloton
        # bundle matches rank first for HealthKit.
        exact_act = p.act_key == o.act_key
        return (
            0 if o.hk_peloton else 1,
            0 if exact_act else 1,
            round(1.0 - (1.0 if ov_ratio > 1.0 else ov_ratio), 4),
            int(round(start_diff)),
            int(round(dur_diff)),
        )

    # Fallback: same day + compatible activity + tight duration (when one side lacks timestamps)
    if p.day_str and o.day_str and p.day_str == o.day_str and act_ok and p_dur and o_dur:
        max_dur = p_dur if p_dur >= o_dur else o_dur
        if abs(p_dur - o_dur) <= max(DURATION_MIN_DIFF_SECONDS, 0.20 * max_dur):
            return (2, 1, 1.0, 999999, int(round(dur_diff)))

    return None


def match_score(
    peloton_row: dict[str, Any],
    other_row: dict[str, Any],
    *,
    other_kind: str,  # 'healthkit' or 'oura'
) -> Optional[tuple]:
    """Return a sortable score tuple (lower is better) if `other_row` matches
    `peloton_row`, or None if they do not match."""
    return _score_prepared(
        _PreparedRow(peloton_row, is_peloton=True, other_kind=None),
        _PreparedRow(other_row, is_peloton=False, other_kind=other_kind),
    )


def match_peloton_workouts(
    peloton_rows: Iterable[dict[str, Any]],
    healthkit_rows: Iterable[dict[str, Any]],
    oura_rows: Iterable[dict[str, Any]],
) -> dict[str, dict[str, Optional[dict[str, Any]]]]:
    """Compute greedy 1-to-1 best matches from each Peloton workout to at most
    one HealthKit row and at most one Oura row.

    Returns `{peloton_workout_id: {"healthkit": hk_row | None, "oura": oura_row | None}}`.
    """
    p_list = list(peloton_rows)
    hk_list = list(healthkit_rows)
    oura_list = list(oura_rows)

    out: dict[str, dict[str, Optional[dict[str, Any]]]] = {
        str(p["peloton_workout_id"]): {"healthkit": None, "oura": None}
        for p in p_list
    }
    if not p_list:
        return out

    p_prepared = [_PreparedRow(p, is_peloton=True, other_kind=None) for p in p_list]

    def _pair(other_list: list[dict[str, Any]], kind: str) -> None:
        if not other_list:
            return
        o_prepared = [_PreparedRow(o, is_peloton=False, other_kind=kind) for o in other_list]
        by_ord: dict[int, list[int]] = {}
        unbucketed_o: list[int] = []
        for idx, o in enumerate(o_prepared):
            if o.unbucketed:
                unbucketed_o.append(idx)
            else:
                for d_ord in o.bucket_ords:
                    by_ord.setdefault(d_ord, []).append(idx)

        all_o_indices = range(len(o_prepared))
        candidates: list[tuple[tuple, str, str, dict[str, Any]]] = []
        fallback_by_p: dict[str, list[tuple[tuple, str, str, dict[str, Any]]]] = {}
        fallback_by_o: dict[str, list[tuple[tuple, str, str, dict[str, Any]]]] = {}

        for p in p_prepared:
            pid = p.row_id
            if p.unbucketed:
                cand_indices: Iterable[int] = all_o_indices
            else:
                seen_idx: set[int] = set()
                for d_ord in p.lookup_ords:
                    bucket = by_ord.get(d_ord)
                    if bucket:
                        seen_idx.update(bucket)
                if unbucketed_o:
                    seen_idx.update(unbucketed_o)
                if not seen_idx:
                    continue
                cand_indices = sorted(seen_idx)

            for idx in cand_indices:
                o = o_prepared[idx]
                sc = _score_prepared(p, o)
                if sc is None:
                    continue
                oid = o.row_id
                if sc[0] == 2:
                    # Same-day timestamp-less fallback: keep only if unique on both sides
                    fallback_by_p.setdefault(pid, []).append((sc, pid, oid, o.row))
                    fallback_by_o.setdefault(oid, []).append((sc, pid, oid, o.row))
                else:
                    candidates.append((sc, pid, oid, o.row))

        for pid, items in fallback_by_p.items():
            if len(items) == 1:
                sc, _pid, oid, o_row = items[0]
                if len(fallback_by_o.get(oid, ())) == 1:
                    candidates.append((sc, pid, oid, o_row))
        candidates.sort(key=lambda item: item[0])
        used_p: set[str] = set()
        used_o: set[str] = set()
        for _sc, pid, oid, o_row in candidates:
            if pid in used_p or oid in used_o:
                continue
            out[pid][kind] = o_row
            used_p.add(pid)
            used_o.add(oid)

    _pair(hk_list, "healthkit")
    _pair(oura_list, "oura")
    return out


def peloton_display_name(row: dict[str, Any]) -> str:
    """Human title for list rows: e.g. '30 min Power Zone Ride · Matt Wilpers'."""
    title = (row.get("title") or "").strip() or "Peloton Workout"
    instructor = (row.get("instructor_name") or "").strip()
    if instructor and instructor.lower() not in title.lower():
        return f"{title} · {instructor}"
    return title


def peloton_summary_block(row: dict[str, Any]) -> dict[str, Any]:
    """Compact Peloton metadata attached to a unified workout row."""
    return {
        "peloton_workout_id": str(row["peloton_workout_id"]),
        "title": row.get("title"),
        "instructor_name": row.get("instructor_name"),
        "fitness_discipline": row.get("fitness_discipline"),
        "workout_type": row.get("workout_type"),
        "is_total_work_personal_record": bool(row.get("is_total_work_personal_record")),
        "is_outdoor": bool(row.get("is_outdoor")),
        "total_work_kj": row.get("total_work_kj"),
        "avg_output_watts": row.get("avg_output_watts"),
        "max_output_watts": row.get("max_output_watts"),
        "avg_cadence": row.get("avg_cadence"),
        "max_cadence": row.get("max_cadence"),
        "avg_resistance": row.get("avg_resistance"),
        "max_resistance": row.get("max_resistance"),
        "avg_speed_kmh": row.get("avg_speed_kmh"),
        "max_speed_kmh": row.get("max_speed_kmh"),
        "calories": row.get("calories"),
        "average_heart_rate": row.get("average_heart_rate"),
        "max_heart_rate": row.get("max_heart_rate"),
        "leaderboard_rank": row.get("leaderboard_rank"),
        "total_leaderboard_users": row.get("total_leaderboard_users"),
        "strive_score": row.get("strive_score"),
    }


def extract_peloton_hr_samples(row: dict[str, Any]) -> list[tuple[datetime, int]]:
    """Convert a `peloton_workouts` row's `performance_graph_json` heart_rate
    array into `(aware_utc_datetime, bpm)` samples for Zone 2 fallback."""
    raw_graph = row.get("performance_graph_json")
    if not raw_graph:
        return []
    start = _parse_dt(row.get("start_time"))
    if not start:
        return []
    try:
        data = json.loads(raw_graph) if isinstance(raw_graph, str) else raw_graph
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    secs = data.get("seconds")
    hrs = data.get("heart_rate")
    if not isinstance(secs, list) or not isinstance(hrs, list):
        return []
    out: list[tuple[datetime, int]] = []
    for s, bpm in zip(secs, hrs):
        if s is None or bpm is None:
            continue
        try:
            s_f = float(s)
            b_i = int(round(float(bpm)))
        except (TypeError, ValueError):
            continue
        if b_i <= 0 or s_f < 0:
            continue
        out.append((start + timedelta(seconds=s_f), b_i))
    return out


def build_unified_peloton_row(
    p_row: dict[str, Any],
    *,
    matched_hk: Optional[dict[str, Any]] = None,
    matched_oura: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Merge a Peloton workout with its matched Apple Health and/or Oura rows
    into one UnifiedWorkout dict."""
    matched_sources = ["peloton"]
    if matched_hk is not None:
        matched_sources.append("healthkit")
    if matched_oura is not None:
        matched_sources.append("oura")

    # HR hierarchy follows sensor accuracy during handlebar/oar grip:
    # Peloton paired HRM (chest strap / GymKit Watch) > Apple Watch (HealthKit) > Oura PPG ring.
    if p_row.get("average_heart_rate") is not None:
        avg_hr = p_row.get("average_heart_rate")
        max_hr = p_row.get("max_heart_rate") or (matched_hk.get("max_heart_rate") if matched_hk else None) or (matched_oura.get("max_heart_rate") if matched_oura else None)
    elif matched_hk and matched_hk.get("average_heart_rate") is not None:
        avg_hr = matched_hk.get("average_heart_rate")
        max_hr = matched_hk.get("max_heart_rate") or (matched_oura.get("max_heart_rate") if matched_oura else None)
    elif matched_oura and matched_oura.get("average_heart_rate") is not None:
        avg_hr = matched_oura.get("average_heart_rate")
        max_hr = matched_oura.get("max_heart_rate")
    else:
        avg_hr = None
        max_hr = (
            p_row.get("max_heart_rate")
            or (matched_hk.get("max_heart_rate") if matched_hk else None)
            or (matched_oura.get("max_heart_rate") if matched_oura else None)
        )
    calories = (
        p_row.get("calories")
        if p_row.get("calories") is not None
        else (
            (matched_hk.get("calories") if matched_hk else None)
            or (matched_oura.get("calories") if matched_oura else None)
        )
    )
    distance = (
        p_row.get("distance_meters")
        if p_row.get("distance_meters") is not None
        else (matched_oura.get("distance") if matched_oura else None)
    )

    return {
        "id": str(p_row["peloton_workout_id"]),
        "source": "peloton",
        "date": str(p_row["day"])[:10],
        "start_time": p_row.get("start_time"),
        "end_time": p_row.get("end_time"),
        "timezone": p_row.get("timezone"),
        "name": peloton_display_name(p_row),
        "duration_seconds": p_row.get("duration_seconds"),
        "activity_type": p_row.get("activity_type") or p_row.get("fitness_discipline"),
        "calories": calories,
        "distance": distance,
        "exercise_count": None,
        "set_count": None,
        "total_volume": None,
        "intensity": matched_oura.get("intensity") if matched_oura else None,
        "average_heart_rate": avg_hr,
        "max_heart_rate": int(round(max_hr)) if max_hr is not None else None,
        "status": "completed",
        "matched_sources": matched_sources,
        "matched_healthkit_id": int(matched_hk["id"]) if matched_hk and str(matched_hk["id"]).isdigit() else None,
        "matched_oura_id": str(matched_oura["id"]) if matched_oura else None,
        "peloton": peloton_summary_block(p_row),
    }


ON_DEMAND_LOOKBACK_DAYS = 7
_ON_DEMAND_ACTIVITY_KEYS = frozenset({
    "cycling", "indoorcycling", "biking", "spinning", "bike",
    "running", "indoorrunning", "treadmill",
    "rowing", "indoorrowing", "caesar",
})


def should_trigger_peloton_enrichment(
    workouts: Iterable[dict[str, Any]],
    *,
    today: Optional[date] = None,
) -> bool:
    """True when at least one newly imported Oura/HealthKit workout is a recent
    cycling/running/rowing session or a Peloton-authored Apple Health workout
    that an on-demand Peloton sync could enrich."""
    ref_today = today or date.today()
    cutoff = ref_today - timedelta(days=ON_DEMAND_LOOKBACK_DAYS)

    for w in workouts:
        if not isinstance(w, dict):
            continue
        raw_day = w.get("day") or w.get("date") or w.get("start_time") or w.get("start_datetime")
        if raw_day:
            try:
                w_day = date.fromisoformat(str(raw_day)[:10])
                if w_day < cutoff:
                    continue
            except ValueError:
                pass
        act = activity_key(w.get("activity_type") or w.get("activity"))
        if act in _ON_DEMAND_ACTIVITY_KEYS or is_healthkit_peloton_source(w):
            return True
    return False
