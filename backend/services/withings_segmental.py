"""Withings segmental body composition aggregation service (HUD-565, HUD-566).

Reads per-user rows from `withings_segmental_measurements` (meastypes 173/174/175
keyed by Withings `position` code: torso=12, left_arm=3, right_arm=2,
left_leg=10, right_leg=11), latest Body Scan whole-body extras from
`withings_measurements` (168/169/170/226/227), and owner-scoped regional
resistance training load from `manual_workouts` / `manual_sets` mapped through
the shared `muscle_heatmap` biomechanics taxonomy.
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

from . import db_context
from .fitness_brief import canonical_exercise_name
from .muscle_heatmap import (
    MUSCLE_DEFINITIONS,
    SECONDARY_WEIGHT,
    _is_hard_set_row,
    classify_cardio_activity,
    load_user_anatomy,
    map_exercise_muscles,
    score_muscle_load,
)
from .workout_log import HARD_SET_TYPES, SET_DATA_FIELDS
from ..utils.day import today_iso

logger = logging.getLogger(__name__)

CANONICAL_SEGMENTS: tuple[str, ...] = (
    "torso",
    "left_arm",
    "right_arm",
    "left_leg",
    "right_leg",
)

SEGMENT_POSITIONS: dict[str, int] = {
    "torso": 12,
    "left_arm": 3,
    "right_arm": 2,
    "left_leg": 10,
    "right_leg": 11,
}

# Partition all 15 canonical muscles from `muscle_heatmap.py` into the 3
# trainable Withings body regions (lifting logs aren't split left/right).
REGION_MUSCLES: dict[str, tuple[str, ...]] = {
    "torso": ("chest", "shoulders", "abs", "obliques", "traps", "upper_back", "lats", "lower_back"),
    "arms": ("biceps", "triceps", "forearms"),
    "legs": ("quads", "hamstrings", "glutes", "calves"),
}

MUSCLE_TO_REGION: dict[str, str] = {
    m_id: region
    for region, muscles in REGION_MUSCLES.items()
    for m_id in muscles
}

_MUSCLE_LABEL_BY_ID: dict[str, str] = {m["id"]: m["label"] for m in MUSCLE_DEFINITIONS}
_TRAINABLE_REGIONS: tuple[str, ...] = ("torso", "arms", "legs")


def _round_or_none(val: Any, digits: int = 2) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _pair_symmetry(left: Optional[float], right: Optional[float]) -> tuple[Optional[float], Optional[float]]:
    """Return (left - right, pct_diff vs mean) rounded cleanly, or (None, None)."""
    if left is None or right is None:
        return None, None
    diff = left - right
    avg = (left + right) / 2.0
    pct = (diff / avg) * 100.0 if avg > 0 else None
    return round(diff, 2), (round(pct, 1) if pct is not None else None)


def _attach_shares(segments: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Attach segment percentage shares ONLY when all 5 canonical segments have
    positive readings for that metric (partial scans never inflate shares)."""
    def _complete_total(field: str) -> Optional[float]:
        vals: list[float] = []
        for seg_key in CANONICAL_SEGMENTS:
            s = segments.get(seg_key)
            v = s.get(field) if s else None
            if v is None or float(v) <= 0:
                return None
            vals.append(float(v))
        total = sum(vals)
        return total if total > 0 else None

    total_muscle = _complete_total("muscle_mass")
    total_fat = _complete_total("fat_mass")
    total_ffm = _complete_total("fat_free_mass")

    out: dict[str, dict[str, Any]] = {}
    for seg_key, s in segments.items():
        m = s.get("muscle_mass")
        f = s.get("fat_mass")
        ffm = s.get("fat_free_mass")
        out[seg_key] = {
            **s,
            "muscle_share_pct": round((float(m) / total_muscle) * 100.0, 1) if m is not None and total_muscle else None,
            "fat_share_pct": round((float(f) / total_fat) * 100.0, 1) if f is not None and total_fat else None,
            "fat_free_share_pct": round((float(ffm) / total_ffm) * 100.0, 1) if ffm is not None and total_ffm else None,
        }
    return out


def _compute_symmetry(segments: dict[str, dict[str, Any]]) -> dict[str, Optional[float]]:
    la = segments.get("left_arm") or {}
    ra = segments.get("right_arm") or {}
    ll = segments.get("left_leg") or {}
    rl = segments.get("right_leg") or {}

    arms_m_diff, arms_m_pct = _pair_symmetry(la.get("muscle_mass"), ra.get("muscle_mass"))
    legs_m_diff, legs_m_pct = _pair_symmetry(ll.get("muscle_mass"), rl.get("muscle_mass"))
    arms_f_diff, arms_f_pct = _pair_symmetry(la.get("fat_mass"), ra.get("fat_mass"))
    legs_f_diff, legs_f_pct = _pair_symmetry(ll.get("fat_mass"), rl.get("fat_mass"))

    return {
        "arms_muscle_diff_kg": arms_m_diff,
        "arms_muscle_pct_diff": arms_m_pct,
        "legs_muscle_diff_kg": legs_m_diff,
        "legs_muscle_pct_diff": legs_m_pct,
        "arms_fat_diff_kg": arms_f_diff,
        "arms_fat_pct_diff": arms_f_pct,
        "legs_fat_diff_kg": legs_f_diff,
        "legs_fat_pct_diff": legs_f_pct,
    }


def _load_whole_body_extras(conn, user_id: int) -> Optional[dict[str, Any]]:
    """Return latest Body Scan whole-body extras (visceral fat, ICW/ECW, BMR, metabolic age)."""
    row = None
    try:
        conn.execute("SAVEPOINT ws_whole_body")
        row = conn.execute(
            """
            SELECT date, timestamp, device_model,
                   visceral_fat, extracellular_water, intracellular_water,
                   basal_metabolic_rate, metabolic_age
            FROM withings_measurements
            WHERE user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
              AND (visceral_fat IS NOT NULL
                   OR extracellular_water IS NOT NULL
                   OR intracellular_water IS NOT NULL
                   OR basal_metabolic_rate IS NOT NULL
                   OR metabolic_age IS NOT NULL)
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        conn.execute("RELEASE SAVEPOINT ws_whole_body")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT ws_whole_body")
            conn.execute("RELEASE SAVEPOINT ws_whole_body")
        except Exception:
            pass
        return None
    if not row:
        return None
    r = dict(row)
    return {
        "date": r.get("date"),
        "timestamp": r.get("timestamp"),
        "device_model": r.get("device_model"),
        "visceral_fat": _round_or_none(r.get("visceral_fat"), 1),
        "extracellular_water": _round_or_none(r.get("extracellular_water"), 2),
        "intracellular_water": _round_or_none(r.get("intracellular_water"), 2),
        "basal_metabolic_rate": _round_or_none(r.get("basal_metabolic_rate"), 0),
        "metabolic_age": _round_or_none(r.get("metabolic_age"), 0),
    }


def _workout_local_day(start_time: Any, tz_name: Optional[str]) -> Optional[str]:
    """Convert a workout start_time (datetime or ISO string) into its local YYYY-MM-DD."""
    if start_time is None:
        return None
    tz: Optional[ZoneInfo] = None
    try:
        tz = ZoneInfo(tz_name or "Europe/London")
    except Exception:
        try:
            tz = ZoneInfo("UTC")
        except Exception:
            tz = None

    if isinstance(start_time, datetime):
        dt = start_time
        if dt.tzinfo is not None and tz is not None:
            dt = dt.astimezone(tz)
        return dt.date().isoformat()

    raw = str(start_time).strip()
    if not raw:
        return None
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is not None and tz is not None:
            dt = dt.astimezone(tz)
        return dt.date().isoformat()
    except ValueError:
        if len(raw) >= 10:
            try:
                return date.fromisoformat(raw[:10]).isoformat()
            except ValueError:
                return None
        return None


def _empty_training() -> dict[str, Any]:
    return {
        "has_data": False,
        "region_muscles": {r: list(ms) for r, ms in REGION_MUSCLES.items()},
        "daily": [],
        "muscles": {"7": [], "14": []},
    }


def _load_regional_training(
    conn,
    user_id: int,
    today_str: str,
    start_iso: str,
) -> dict[str, Any]:
    """Aggregate owner-scoped strength training volume by day and trainable
    Withings region (`torso`, `arms`, `legs`) plus 7d/14d per-muscle scores
    reusing `muscle_heatmap.py`'s biomechanics attribution rules.
    """
    try:
        today_d = date.fromisoformat(today_str)
    except ValueError:
        today_d = date.today()
        today_str = today_d.isoformat()

    # Pull 28 extra days before `start_iso` so trailing 7d/14d rolling sums have
    # full warm-up at the leftmost edge of the chart.
    try:
        fetch_start_d = date.fromisoformat(start_iso) - timedelta(days=28)
    except ValueError:
        fetch_start_d = date(2009, 1, 1)
    fetch_start_iso = fetch_start_d.isoformat()

    _hard = ", ".join(f"'{t}'" for t in HARD_SET_TYPES)
    _has_data = " OR ".join(f"ms.{c} IS NOT NULL" for c in SET_DATA_FIELDS)

    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]] = {}
    set_rows: list[dict[str, Any]] = []

    try:
        conn.execute("SAVEPOINT ws_training")
        lib_rows = conn.execute(
            "SELECT name, category, muscle_group FROM exercise_library "
            "WHERE user_id IS NULL OR user_id = ?",
            (user_id,),
        ).fetchall()
        for r in lib_rows:
            rd = dict(r)
            if rd.get("name"):
                library_by_lower[str(rd["name"]).strip().lower()] = (
                    rd.get("category"),
                    rd.get("muscle_group"),
                )

        # Coarse SQL lower bound (buffer 2 days for timezones) keeps full-history
        # scans cheap while exact local-day filtering happens in Python below.
        sql_start = (fetch_start_d - timedelta(days=2)).isoformat()
        raw_sets = conn.execute(
            f"""
            SELECT mw.id AS workout_id,
                   mw.start_time,
                   mw.timezone,
                   ms.exercise_name,
                   ms.set_type,
                   ms.is_warmup_exercise,
                   ms.weight_kg,
                   ms.reps,
                   ms.duration_seconds,
                   ms.distance_meters
            FROM manual_sets ms
            JOIN manual_workouts mw
              ON mw.id = ms.workout_id AND mw.user_id = ms.user_id
            WHERE mw.user_id = ?
              AND ms.user_id = ?
              AND mw.status = 'completed'
              AND COALESCE(ms.set_type, 'working') IN ({_hard})
              AND NOT COALESCE(ms.is_warmup_exercise, FALSE)
              AND ({_has_data})
              AND mw.start_time >= ?
            """,
            (user_id, user_id, sql_start),
        ).fetchall()
        set_rows = [dict(r) for r in raw_sets]
        conn.execute("RELEASE SAVEPOINT ws_training")
    except (db_context.NoDbContext, db_context.PrincipalChanged, db_context.PrincipalConflict):
        raise
    except Exception:
        logger.debug("withings_segmental training lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT ws_training")
            conn.execute("RELEASE SAVEPOINT ws_training")
        except Exception:
            pass
        return _empty_training()

    if not set_rows:
        return _empty_training()

    win_cutoffs = {
        7: (today_d - timedelta(days=6)).isoformat(),
        14: (today_d - timedelta(days=13)).isoformat(),
    }

    daily_acc: dict[str, dict[str, Any]] = {}
    muscle_acc: dict[int, dict[str, dict[str, float]]] = {
        w: {
            m["id"]: {"direct_sets": 0.0, "secondary_sets": 0.0, "volume_kg": 0.0}
            for m in MUSCLE_DEFINITIONS
        }
        for w in (7, 14)
    }

    for row in set_rows:
        day_s = _workout_local_day(row.get("start_time"), row.get("timezone"))
        if not day_s or day_s < fetch_start_iso or day_s > today_str:
            continue
        if not _is_hard_set_row(row):
            continue
        raw_name = (row.get("exercise_name") or "").strip()
        if not raw_name:
            continue
        ex_name = canonical_exercise_name(raw_name)
        cat, mg = (
            library_by_lower.get(ex_name.lower())
            or library_by_lower.get(raw_name.lower())
            or (None, None)
        )

        # Skip cardio sets logged inside manual_sets (matching muscle_heatmap.py).
        if (cat or "").strip().lower() == "cardio" or (
            row.get("weight_kg") is None
            and row.get("reps") is None
            and row.get("duration_seconds") is not None
            and classify_cardio_activity(None, ex_name) is not None
        ):
            continue

        primary, secondary = map_exercise_muscles(ex_name, cat, mg)
        if not primary and not secondary:
            continue

        w_val = row.get("weight_kg")
        reps_val = row.get("reps")
        set_vol = 0.0
        if w_val is not None and reps_val is not None:
            try:
                wf = float(w_val)
                ri = int(reps_val)
                if math.isfinite(wf) and wf > 0 and ri > 0:
                    prod = wf * ri
                    if math.isfinite(prod):
                        set_vol = prod
            except (TypeError, ValueError, OverflowError):
                set_vol = 0.0

        day_bucket = daily_acc.setdefault(day_s, {
            "total_sets": 0,
            "total_volume_kg": 0.0,
            "regions": {
                r: {"effective_sets": 0.0, "direct_sets": 0, "volume_kg": 0.0}
                for r in _TRAINABLE_REGIONS
            },
        })
        day_bucket["total_sets"] += 1
        day_bucket["total_volume_kg"] += set_vol

        # Region-level attribution caps each set at 1.0 effective set per region
        # so multi-muscle compounds (e.g. bench -> chest + shoulders) never
        # double-count within the same body region.
        primary_regions = {MUSCLE_TO_REGION[m] for m in primary if m in MUSCLE_TO_REGION}
        secondary_regions = {
            MUSCLE_TO_REGION[m]
            for m in secondary
            if m in MUSCLE_TO_REGION and MUSCLE_TO_REGION[m] not in primary_regions
        }
        for reg in primary_regions:
            rb = day_bucket["regions"][reg]
            rb["effective_sets"] += 1.0
            rb["direct_sets"] += 1
            rb["volume_kg"] += set_vol
        for reg in secondary_regions:
            rb = day_bucket["regions"][reg]
            rb["effective_sets"] += SECONDARY_WEIGHT
            rb["volume_kg"] += set_vol * SECONDARY_WEIGHT

        # Per-muscle 7d and 14d accumulators (exact match to muscle_heatmap.py)
        for win_days, cutoff_iso in win_cutoffs.items():
            if day_s < cutoff_iso:
                continue
            m_map = muscle_acc[win_days]
            for m_id in primary:
                if m_id in m_map:
                    m_map[m_id]["direct_sets"] += 1.0
                    m_map[m_id]["volume_kg"] += set_vol
            for m_id in secondary:
                if m_id in m_map:
                    m_map[m_id]["secondary_sets"] += SECONDARY_WEIGHT
                    m_map[m_id]["volume_kg"] += set_vol * SECONDARY_WEIGHT

    if not daily_acc:
        return _empty_training()

    daily_list = [
        {
            "date": d_s,
            "total_sets": daily_acc[d_s]["total_sets"],
            "total_volume_kg": round(daily_acc[d_s]["total_volume_kg"], 1),
            "regions": {
                reg: {
                    "effective_sets": round(daily_acc[d_s]["regions"][reg]["effective_sets"], 1),
                    "direct_sets": daily_acc[d_s]["regions"][reg]["direct_sets"],
                    "volume_kg": round(daily_acc[d_s]["regions"][reg]["volume_kg"], 1),
                }
                for reg in _TRAINABLE_REGIONS
            },
        }
        for d_s in sorted(daily_acc.keys())
    ]

    muscles_payload: dict[str, list[dict[str, Any]]] = {}
    for win_days in (7, 14):
        items: list[dict[str, Any]] = []
        for m_def in MUSCLE_DEFINITIONS:
            m_id = m_def["id"]
            st = muscle_acc[win_days][m_id]
            eff = round(st["direct_sets"] + st["secondary_sets"], 1)
            intensity, level = score_muscle_load(m_id, eff, 0.0, win_days)
            items.append({
                "id": m_id,
                "label": _MUSCLE_LABEL_BY_ID[m_id],
                "region": MUSCLE_TO_REGION[m_id],
                "direct_sets": int(st["direct_sets"]),
                "effective_sets": eff,
                "volume_kg": round(st["volume_kg"], 1),
                "intensity": intensity,
                "level": level,
            })
        muscles_payload[str(win_days)] = items

    return {
        "has_data": True,
        "region_muscles": {r: list(ms) for r, ms in REGION_MUSCLES.items()},
        "daily": daily_list,
        "muscles": muscles_payload,
    }


def get_segmental_body_comp(conn, user_id: int, days: int = 3650) -> dict[str, Any]:
    """Return segmental body composition summary, latest 5-segment breakdown,
    symmetry deltas, whole-body Body Scan extras, daily time series, and
    aligned regional strength training load."""
    anatomy, anatomy_source = load_user_anatomy(conn, user_id)
    whole_body = _load_whole_body_extras(conn, user_id)

    rows = conn.execute(
        """
        SELECT s.grpid, s.date, s.timestamp, s.position, s.segment,
               s.fat_free_mass, s.fat_mass, s.muscle_mass, s.fat_ratio, s.device_model
        FROM withings_segmental_measurements s
        WHERE s.user_id = ?
          AND s.segment IN ('torso', 'left_arm', 'right_arm', 'left_leg', 'right_leg')
          AND NOT EXISTS (
              SELECT 1 FROM withings_measurements wm
              WHERE wm.user_id = s.user_id AND wm.grpid = s.grpid
                AND COALESCE(wm.is_outlier, FALSE) = TRUE
          )
        ORDER BY s.date ASC, s.timestamp ASC, s.grpid ASC
        """,
        (user_id,),
    ).fetchall()

    if not rows:
        return {
            "has_data": False,
            "anatomy": anatomy,
            "anatomy_source": anatomy_source,
            "first_date": None,
            "latest_date": None,
            "total_scans": 0,
            "latest": None,
            "whole_body": whole_body,
            "series": [],
            "training": _empty_training(),
        }

    # Group by (date, grpid) -> pick latest scan per calendar day.
    scans_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for raw in rows:
        r = dict(raw)
        d_str = str(r["date"])
        grpid = int(r["grpid"])
        ts = str(r["timestamp"])
        seg_name = str(r["segment"])
        key = (d_str, grpid)
        scan = scans_by_key.setdefault(key, {
            "date": d_str,
            "timestamp": ts,
            "grpid": grpid,
            "device_model": r.get("device_model"),
            "segments": {},
        })
        if ts > scan["timestamp"]:
            scan["timestamp"] = ts
        if not scan.get("device_model") and r.get("device_model"):
            scan["device_model"] = r.get("device_model")

        ffm = _round_or_none(r.get("fat_free_mass"), 2)
        fm = _round_or_none(r.get("fat_mass"), 2)
        mm = _round_or_none(r.get("muscle_mass"), 2)
        fr = _round_or_none(r.get("fat_ratio"), 1)
        if fr is None and fm is not None and ffm is not None and (fm + ffm) > 0:
            fr = round((fm / (fm + ffm)) * 100.0, 1)

        scan["segments"][seg_name] = {
            "position": int(r["position"]),
            "muscle_mass": mm,
            "fat_mass": fm,
            "fat_free_mass": ffm,
            "fat_ratio": fr,
        }

    # Keep the latest scan per day (breaking ties by timestamp then grpid).
    daily_best: dict[str, dict[str, Any]] = {}
    for scan in scans_by_key.values():
        d_str = scan["date"]
        prev = daily_best.get(d_str)
        if prev is None or (scan["timestamp"], scan["grpid"]) >= (prev["timestamp"], prev["grpid"]):
            daily_best[d_str] = scan

    ordered_days = sorted(daily_best.keys())
    first_date = ordered_days[0]
    latest_date = ordered_days[-1]
    latest_scan = daily_best[latest_date]
    latest_segments = _attach_shares(latest_scan["segments"])

    # Window filter for series.
    today_str = today_iso(conn, user_id)
    try:
        cutoff = (date.fromisoformat(today_str) - timedelta(days=max(1, int(days)))).isoformat()
    except ValueError:
        cutoff = "1900-01-01"

    series = [
        {
            "date": daily_best[d]["date"],
            "timestamp": daily_best[d]["timestamp"],
            "grpid": daily_best[d]["grpid"],
            "segments": _attach_shares(daily_best[d]["segments"]),
        }
        for d in ordered_days
        if days >= 3650 or d >= cutoff
    ]

    training_start = first_date if days >= 3650 else max(first_date, cutoff)
    training = _load_regional_training(conn, user_id, today_str, training_start)

    return {
        "has_data": True,
        "anatomy": anatomy,
        "anatomy_source": anatomy_source,
        "first_date": first_date,
        "latest_date": latest_date,
        "total_scans": len(scans_by_key),
        "latest": {
            "date": latest_scan["date"],
            "timestamp": latest_scan["timestamp"],
            "grpid": latest_scan["grpid"],
            "device_model": latest_scan.get("device_model"),
            "segments": latest_segments,
            "symmetry": _compute_symmetry(latest_segments),
        },
        "whole_body": whole_body,
        "series": series,
        "training": training,
    }
