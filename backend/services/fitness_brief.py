"""Workouts Fitness Brief aggregation (GET /api/workouts/fitness-brief).

Pure computation helpers over plain rows plus owner-scoped database reads for
the redesigned Workouts page:
  1. Weekly muscle-group / movement-pattern hard-set balance (last 28 days)
  2. Cardio vigorous/peak (Zone 4/5) minutes over the last 12 ISO weeks
  3. Key compound lift e1RM progression (Brzycki, capped at 1–15 reps) + 90-day
     composite strength index & plateau detection
  4. Basic user profile (age in years, sex) for VO2 max aging curves

Every SQL statement filters explicitly on the caller's user_id.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Optional

from .apple_health import OURA_VO2_METHOD, vo2_method
from .exercise_names import ALIAS_GROUPS
from .workout_home import TREND_WEEKS, week_start
from .workout_log import HARD_SET_TYPES, SET_DATA_FIELDS

logger = logging.getLogger(__name__)

# Brzycki becomes unreliable above 12-15 reps; cap at 15 so high-rep pump sets
# never fabricate inflated 1RM spikes.
MAX_E1RM_REPS = 15
BALANCE_DAYS = 28
LIFT_LOOKBACK_DAYS = 365
DEFAULT_VIGOROUS_BPM = 148
DEFAULT_PEAK_BPM = 162

# Canonical exercise name lookup (matches backend/routers/workouts.py)
_CANONICAL_NAME: dict[str, str] = {}
for _grp in ALIAS_GROUPS:
    _canon = _grp[0]
    for _n in _grp:
        _CANONICAL_NAME[_n.lower()] = _canon

MOVEMENT_PATTERNS: list[dict[str, Any]] = [
    {"key": "push", "label": "Push (Chest & Delts)", "target_low": 6, "target_high": 12},
    {"key": "pull", "label": "Pull (Back & Biceps)", "target_low": 6, "target_high": 12},
    {"key": "quads", "label": "Quads (Squat & Lunge)", "target_low": 6, "target_high": 12},
    {"key": "posterior", "label": "Posterior Chain (Hinge)", "target_low": 6, "target_high": 10},
    {"key": "core", "label": "Core & Loaded Carries", "target_low": 4, "target_high": 8},
]

_PATTERN_ROLE: dict[str, str] = {
    "push": "Pressing strength",
    "pull": "Pulling & grip strength",
    "quads": "Quad & axial bone load",
    "posterior": "Hip hinge & posterior chain",
    "core": "Trunk stability & carry",
    "other": "Strength lift",
}

_POSTERIOR_RE = re.compile(
    r"\b(deadlift|rdl|romanian|hip thrust|glute|hamstring|leg curl|good morning|"
    r"back extension|hyperextension|kettlebell swing|kb swing|pull[- ]?through|nordic)\b",
    re.I,
)
_HEX_TRAP_BAR_RE = re.compile(r"\b(?:hex|trap)[- ]?bar\b", re.I)
_PRIMARY_DEADLIFT_RE = re.compile(r"\b(?:deadlift|(?:hex|trap)[- ]?bar)\b", re.I)
_NON_PRIMARY_DEADLIFT_RE = re.compile(
    r"\b(?:romanian|rdl|stiff[- ]?leg|single[- ]?leg|one[- ]?leg|b[- ]?stance|"
    r"dumbbell|kettlebell|carry|farmer|suitcase|shrug|row|press|squat)\b",
    re.I,
)
_HINGE_FALLBACK_RE = re.compile(r"\b(?:romanian|rdl|stiff[- ]?leg|good morning|hip thrust)\b", re.I)
_NON_COMPOUND_RE = re.compile(
    r"\b(?:rotation|rotator|external|internal|band|face pull|big three|mcgill|dead bug|"
    r"bird dog|plank|crunch|sit[- ]?up|leg raise|pallof|woodchop|carry|farmer|suitcase|"
    r"wall sit|stretch|mobility|warmup|warm[- ]?up|prone|ytw|y[- ]?t[- ]?w|scap|kelso|"
    r"shrug|wrist|forearm|calf|calves|bicep|curl|tricep|pushdown|kickback|skullcrusher|"
    r"lateral raise|front raise|rear delt|fly|flye|pec deck|leg extension|leg curl|"
    r"adduct|abduct|clam|monster walk|glute bridge|back extension|hyperextension|"
    r"single[- ]?leg|one[- ]?leg|b[- ]?stance)\b",
    re.I,
)
_COMPOUND_LIFT_RE = re.compile(
    r"\b(?:deadlift|(?:hex|trap)[- ]?bar|rdl|romanian|hip thrust|good morning|"
    r"squat|leg press|lunge|bench|chest press|dip|incline press|decline press|"
    r"overhead press|ohp|military press|shoulder press|arnold press|landmine press|push press|"
    r"pull[- ]?up|chin[- ]?up|lat pull|pulldown|row)\b",
    re.I,
)
MIN_COMPOUND_E1RM_KG = 20.0
FLAT_DELTA_THRESHOLD_PCT = 3.0
_QUADS_RE = re.compile(
    r"\b(squat|lunge|split squat|leg press|leg extension|step[- ]?up|hack squat|wall sit|pistol)\b",
    re.I,
)
_CORE_RE = re.compile(
    r"\b(plank|crunch|sit[- ]?up|leg raise|ab wheel|rollout|pallof|woodchop|dead bug|"
    r"bird dog|farmer|carry|suitcase|mcgill|oblique|russian twist|hollow|v[- ]?up|cable crunch)\b",
    re.I,
)
_PULL_RE = re.compile(
    r"\b(pull[- ]?up|chin[- ]?up|row|lat pull|pulldown|face pull|shrug|bicep|curl|"
    r"rear delt|reverse fly|inverted|meadows|seal row)\b",
    re.I,
)
_PUSH_RE = re.compile(
    r"\b(bench|press|dip|push[- ]?up|fly|flye|pec|chest|tricep|skullcrusher|"
    r"lateral raise|front raise|arnold|overhead|ohp|military|pushdown)\b",
    re.I,
)


def canonical_exercise_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        return ""
    return _CANONICAL_NAME.get(clean.lower(), clean)


def display_lift_name(name: str, all_names: list[str]) -> str:
    base = name.split(" (")[0]
    clashes = any(o != name and o.split(" (")[0] == base for o in all_names)
    return name if clashes else base


def _is_primary_deadlift(name: str) -> bool:
    """True for conventional, sumo, deficit, hex-bar, or trap-bar deadlifts (excluding RDLs/carries/shrugs)."""
    if not name or not _PRIMARY_DEADLIFT_RE.search(name):
        return False
    return not bool(_NON_PRIMARY_DEADLIFT_RE.search(name))


def _is_hinge_fallback(name: str) -> bool:
    """True for secondary hip-hinge compounds (RDL, stiff-leg deadlift, good morning, hip thrust)."""
    return bool(name and _HINGE_FALLBACK_RE.search(name))


def is_compound_strength_lift(name: str, max_e1rm_kg: float) -> bool:
    """True for multi-joint compound strength lifts (excluding light rehab, mobility,
    and small isolation exercises where 1RM trends are noisy or intentionally lowered)."""
    if not name or max_e1rm_kg < MIN_COMPOUND_E1RM_KG:
        return False
    if _NON_COMPOUND_RE.search(name):
        return False
    return bool(_COMPOUND_LIFT_RE.search(name))


def classify_movement_pattern(
    exercise_name: str,
    category: Optional[str] = None,
    muscle_group: Optional[str] = None,
) -> Optional[str]:
    """Map an exercise to one of the 5 longevity movement patterns:
    push | pull | quads | posterior | core, or None for pure cardio/warmup."""
    cat = (category or "").strip().lower()
    mg = (muscle_group or "").strip().lower()
    name = (exercise_name or "").strip()

    if cat in ("cardio", "warmup"):
        return None

    # Name keywords first for compound specificity (e.g., RDL is posterior even if category == 'Legs')
    if _POSTERIOR_RE.search(name):
        return "posterior"
    if _CORE_RE.search(name):
        return "core"
    if _QUADS_RE.search(name):
        return "quads"
    if _PULL_RE.search(name):
        return "pull"
    if _PUSH_RE.search(name):
        return "push"
    if _HEX_TRAP_BAR_RE.search(name):
        return "posterior"

    # Fall back to exercise_library metadata
    if any(k in mg for k in ("hamstring", "glute", "lower back", "erector")):
        return "posterior"
    if any(k in mg for k in ("quad", "calv")):
        return "quads"
    if any(k in mg for k in ("ab", "oblique", "core")):
        return "core"
    if any(k in mg for k in ("lat", "upper back", "rear delt", "bicep", "trap", "forearm")):
        return "pull"
    if any(k in mg for k in ("chest", "tricep", "front delt", "side delt", "shoulder")):
        return "push"

    if cat == "back":
        return "pull"
    if cat in ("chest", "shoulders"):
        return "push"
    if cat == "legs":
        return "quads"
    if cat == "core":
        return "core"
    if cat == "arms":
        return "pull" if "curl" in name.lower() else "push"
    return None


def brzycki_e1rm(weight_kg: Optional[float], reps: Optional[int]) -> Optional[float]:
    """Estimated 1-rep max in kg via Brzycki, capped at 1..15 reps."""
    if weight_kg is None or reps is None:
        return None
    if weight_kg <= 0 or reps <= 0 or reps > MAX_E1RM_REPS:
        return None
    if reps == 1:
        return round(float(weight_kg), 1)
    return round(float(weight_kg) * (36.0 / (37.0 - float(reps))), 1)


def compute_muscle_balance(
    sets_28d: list[dict],
    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]],
) -> list[dict]:
    """Compute weekly average hard sets per movement pattern over the last 28 days."""
    counts: dict[str, int] = {p["key"]: 0 for p in MOVEMENT_PATTERNS}
    ex_counts: dict[str, dict[str, int]] = {p["key"]: {} for p in MOVEMENT_PATTERNS}

    for row in sets_28d:
        ex_name = canonical_exercise_name(row.get("exercise_name") or "")
        if not ex_name:
            continue
        cat, mg = library_by_lower.get(ex_name.lower(), (None, None))
        pattern = classify_movement_pattern(ex_name, cat, mg)
        if pattern not in counts:
            continue
        n_sets = int(row.get("hard_sets") or 0)
        if n_sets <= 0:
            continue
        counts[pattern] += n_sets
        ex_counts[pattern][ex_name] = ex_counts[pattern].get(ex_name, 0) + n_sets

    total_all = sum(counts.values())
    out = []
    for p in MOVEMENT_PATTERNS:
        k = p["key"]
        total_28 = counts[k]
        weekly = round(total_28 / 4.0, 1)
        if total_all == 0:
            status = "none"
        elif weekly < p["target_low"]:
            status = "low"
        elif weekly > p["target_high"] * 1.4:
            status = "high"
        else:
            status = "ok"
        top_ex = [
            name
            for name, _c in sorted(ex_counts[k].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        out.append({
            "key": k,
            "label": p["label"],
            "weekly_sets": weekly,
            "total_sets_28d": total_28,
            "target_low": p["target_low"],
            "target_high": p["target_high"],
            "status": status,
            "top_exercises": top_ex,
        })
    return out


def _short_deadlift_label(name: str) -> str:
    low = (name or "").lower()
    if "deficit" in low and "sumo" in low:
        return "Deficit Sumo"
    if "sumo" in low:
        return "Sumo"
    if "hex" in low:
        return "Hex Bar"
    if "trap" in low:
        return "Trap Bar"
    if "deficit" in low:
        return "Deficit"
    if "dumbbell" in low:
        return "Dumbbell"
    if "kettlebell" in low:
        return "Kettlebell"
    return "Conventional"


def _rolling_peak_capacity(
    pts: list[dict],
    today: date,
) -> tuple[float, Optional[float], Optional[float], list[dict]]:
    """Compute (current_e1rm_kg, baseline_90d_e1rm_kg, delta_90d_pct, recent_90_pts)
    comparing the best session in the last 4–5 weeks against the best session in
    the first 4–5 weeks of the 90-day window (never reaching back 6+ months into
    archived history, and never pinning the change on one light/deload session)."""
    cutoff_35 = (today - timedelta(days=35)).isoformat()
    cutoff_42 = (today - timedelta(days=42)).isoformat()
    cutoff_90 = (today - timedelta(days=90)).isoformat()
    # First ~5 weeks of the 90-day window (days -95 .. -56), widening at most to day -115
    base_primary_start = (today - timedelta(days=95)).isoformat()
    base_primary_end = (today - timedelta(days=56)).isoformat()
    base_max_lookback = (today - timedelta(days=115)).isoformat()

    recent_35 = [p for p in pts if p["date"] >= cutoff_35]
    recent_42 = [p for p in pts if p["date"] >= cutoff_42]
    recent_90 = [p for p in pts if p["date"] >= cutoff_90]

    if recent_35:
        current_e1 = max(float(p["e1rm_kg"]) for p in recent_35)
    elif recent_42:
        current_e1 = max(float(p["e1rm_kg"]) for p in recent_42)
    elif recent_90:
        current_e1 = max(float(p["e1rm_kg"]) for p in recent_90[-2:])
    else:
        current_e1 = float(pts[-1]["e1rm_kg"])

    # No sessions in the last 90 days -> do not compute a stale 90-day delta
    if not recent_90:
        return round(current_e1, 1), None, None, recent_90

    base_primary = [p for p in pts if base_primary_start <= p["date"] <= base_primary_end]
    base_extended = [p for p in pts if base_max_lookback <= p["date"] < base_primary_start]
    prev_90: Optional[float] = None
    if base_primary:
        prev_90 = max(float(p["e1rm_kg"]) for p in base_primary)
    elif base_extended:
        prev_90 = max(float(p["e1rm_kg"]) for p in base_extended)
    elif len(recent_90) >= 2:
        span = (date.fromisoformat(recent_90[-1]["date"]) - date.fromisoformat(recent_90[0]["date"])).days
        if span >= 14:
            early_end = (date.fromisoformat(recent_90[0]["date"]) + timedelta(days=28)).isoformat()
            recent_guard = (date.fromisoformat(recent_90[-1]["date"]) - timedelta(days=14)).isoformat()
            early_cut = min(early_end, recent_guard)
            early_window = [p for p in recent_90 if p["date"] <= early_cut] or [recent_90[0]]
            prev_90 = max(float(p["e1rm_kg"]) for p in early_window)

    if prev_90 is not None and prev_90 > 0:
        prev_90 = round(prev_90, 1)
        delta_90: Optional[float] = round(((current_e1 - prev_90) / prev_90) * 100.0, 1)
    else:
        prev_90 = None
        delta_90 = None

    return round(current_e1, 1), prev_90, delta_90, recent_90


def _merge_deadlift_points(
    valid_ex: dict[str, list[dict]],
    dl_names: list[str],
) -> list[dict]:
    """Merge daily best floor-deadlift sessions across multiple primary deadlift
    variations (Conventional, Sumo, Hex/Trap Bar, Deficit) into one chronological
    series, preserving which variation produced each day's top e1RM."""
    by_day: dict[str, dict[str, Any]] = {}
    for name in dl_names:
        var_label = _short_deadlift_label(name)
        for p in valid_ex.get(name, []):
            d = p["date"]
            cur = by_day.get(d)
            if cur is None:
                by_day[d] = {**p, "variation": var_label}
            else:
                cur["volume_kg"] = round(float(cur["volume_kg"]) + float(p["volume_kg"]), 1)
                if float(p["max_weight_kg"]) > float(cur["max_weight_kg"]):
                    cur["max_weight_kg"] = p["max_weight_kg"]
                if int(p["max_reps"]) > int(cur["max_reps"]):
                    cur["max_reps"] = p["max_reps"]
                if float(p["e1rm_kg"]) > float(cur["e1rm_kg"]):
                    cur["e1rm_kg"] = p["e1rm_kg"]
                    cur["top_set_weight_kg"] = p["top_set_weight_kg"]
                    cur["top_set_reps"] = p["top_set_reps"]
                    cur["variation"] = var_label
    return sorted(by_day.values(), key=lambda x: x["date"])


def compute_lifts_and_index(
    set_rows: list[dict],
    focus_lifts: Optional[list[str]],
    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]],
    today: date,
) -> tuple[list[dict], dict]:
    """Build per-lift e1RM time series and a composite 90-day strength index.

    `set_rows`: working/hard sets from the last 365 days, each containing
    `workout_id`, `day` (YYYY-MM-DD), `exercise_name`, `weight_kg`, `reps`.
    """
    # Group per canonical exercise -> per day session
    by_ex: dict[str, dict[str, dict[str, Any]]] = {}
    for r in set_rows:
        ex_name = canonical_exercise_name(r.get("exercise_name") or "")
        day_s = str(r.get("day") or "")[:10]
        w = r.get("weight_kg")
        reps = r.get("reps")
        if not ex_name or not day_s or w is None or reps is None:
            continue
        w_f = float(w)
        reps_i = int(reps)
        if w_f <= 0 or reps_i <= 0:
            continue
        e1 = brzycki_e1rm(w_f, reps_i)
        sess = by_ex.setdefault(ex_name, {}).setdefault(
            day_s,
            {
                "date": day_s,
                "e1rm_kg": None,
                "max_weight_kg": 0.0,
                "max_reps": 0,
                "volume_kg": 0.0,
                "top_set_weight_kg": 0.0,
                "top_set_reps": 0,
            },
        )
        sess["volume_kg"] += w_f * reps_i
        if w_f > sess["max_weight_kg"]:
            sess["max_weight_kg"] = w_f
        if reps_i > sess["max_reps"]:
            sess["max_reps"] = reps_i
        if e1 is not None and (sess["e1rm_kg"] is None or e1 > sess["e1rm_kg"]):
            sess["e1rm_kg"] = e1
            sess["top_set_weight_kg"] = w_f
            sess["top_set_reps"] = reps_i

    # Filter out exercises with no valid Brzycki e1RM points
    valid_ex: dict[str, list[dict]] = {}
    for ex_name, days_map in by_ex.items():
        pts = [
            {
                **p,
                "volume_kg": round(p["volume_kg"], 1),
                "max_weight_kg": round(p["max_weight_kg"], 1),
                "top_set_weight_kg": round(p["top_set_weight_kg"], 1),
            }
            for p in sorted(days_map.values(), key=lambda x: x["date"])
            if p["e1rm_kg"] is not None
        ]
        if pts:
            valid_ex[ex_name] = pts

    # Rank logged primary deadlift & secondary hinge variations by recency/frequency
    cutoff_180 = (today - timedelta(days=180)).isoformat()
    deadlift_candidates = sorted(
        [(n, pts) for n, pts in valid_ex.items() if _is_primary_deadlift(n)],
        key=lambda kv: (
            1 if (len(kv[1]) >= 2 or kv[1][-1]["date"] >= cutoff_180) else 0,
            kv[1][-1]["date"],
            len(kv[1]),
        ),
        reverse=True,
    )
    hinge_fallback_candidates = sorted(
        [(n, pts) for n, pts in valid_ex.items() if _is_hinge_fallback(n)],
        key=lambda kv: (len(kv[1]), kv[1][-1]["date"]),
        reverse=True,
    )

    # When a lifter rotates across multiple primary deadlift variations (e.g., Sumo,
    # Hex/Trap Bar, Conventional), unify them into one Deadlift progression line so
    # switching stances/bars never creates a phantom drop on an older variation or
    # double-weights deadlifts in the composite strength index.
    canon_focus = [canonical_exercise_name(raw) for raw in (focus_lifts or []) if canonical_exercise_name(raw)]
    focus_wants_unified_dl = (
        not canon_focus
        or "Deadlift (Barbell)" in canon_focus
        or sum(1 for c in canon_focus if _is_primary_deadlift(c)) >= 2
    )
    all_dl_names = [n for n, _pts in deadlift_candidates]
    unified_dl_key: Optional[str] = None
    unified_dl_pts: list[dict] = []
    unified_dl_role: Optional[str] = None
    if len(all_dl_names) >= 2 and focus_wants_unified_dl:
        unified_dl_key = all_dl_names[0]  # most recent active deadlift for exercise link
        unified_dl_pts = _merge_deadlift_points(valid_ex, all_dl_names)
        short_labels: list[str] = []
        for n in all_dl_names:
            lbl = _short_deadlift_label(n)
            if lbl not in short_labels:
                short_labels.append(lbl)
        if len(short_labels) == 1:
            var_text = short_labels[0]
        elif len(short_labels) == 2:
            var_text = f"{short_labels[0]} & {short_labels[1]}"
        else:
            var_text = f"{', '.join(short_labels[:-1])} & {short_labels[-1]}"
        unified_dl_role = f"Hip hinge · {var_text}"

    # Build chosen lift list (each entry is a canonical key in `series_by_key`)
    series_by_key: dict[str, list[dict]] = {k: v for k, v in valid_ex.items()}
    if unified_dl_key is not None:
        series_by_key[unified_dl_key] = unified_dl_pts

    chosen: list[str] = []
    if canon_focus:
        for c in canon_focus:
            if unified_dl_key is not None and _is_primary_deadlift(c):
                if unified_dl_key not in chosen:
                    chosen.append(unified_dl_key)
                continue
            if c in series_by_key and c not in chosen:
                chosen.append(c)
            elif c == "Deadlift (Barbell)":
                # Substitute single logged deadlift variation (e.g. Sumo-only) or top hinge fallback
                if all_dl_names:
                    if all_dl_names[0] not in chosen:
                        chosen.append(all_dl_names[0])
                elif hinge_fallback_candidates and hinge_fallback_candidates[0][0] not in chosen:
                    chosen.append(hinge_fallback_candidates[0][0])
    if not chosen:
        # Auto-pick up to 6 main compound lifts (never light rehab/prehab drills or
        # small isolations), covering primary movement patterns first so Deadlift,
        # Squat, Bench/Press, Pull, and Hip Thrust are represented cleanly.
        cutoff_90_iso = (today - timedelta(days=90)).isoformat()
        excluded = set(all_dl_names) if unified_dl_key is not None else set()
        compound_pool: list[tuple[str, list[dict], str]] = []
        for n, pts in series_by_key.items():
            if unified_dl_key is not None and n in excluded and n != unified_dl_key:
                continue
            max_e1 = max(float(p["e1rm_kg"]) for p in pts)
            is_udl = unified_dl_key is not None and n == unified_dl_key
            if is_udl or is_compound_strength_lift(n, max_e1):
                cat, mg = library_by_lower.get(n.lower(), (None, None))
                pat = "posterior" if is_udl else (classify_movement_pattern(n, cat, mg) or "other")
                compound_pool.append((n, pts, pat))

        # Prefer compounds with recent 90d sessions, then total sessions
        def _rank_key(item: tuple[str, list[dict], str]):
            n, pts, _pat = item
            rec90 = sum(1 for p in pts if p["date"] >= cutoff_90_iso)
            return (1 if rec90 >= 2 else 0, rec90, len(pts), pts[-1]["date"])

        compound_pool.sort(key=_rank_key, reverse=True)

        # Pick 1 representative per major pattern first, then fill up to 6 main compounds
        pattern_order = ("posterior", "quads", "push", "pull")
        for pat in pattern_order:
            match = next((n for n, _pts, p in compound_pool if p == pat and n not in chosen), None)
            if match:
                chosen.append(match)
        for n, _pts, _pat in compound_pool:
            if n not in chosen:
                chosen.append(n)
            if len(chosen) >= 6:
                break

        # Fallback only if user has zero recognized compound lifts logged
        if not chosen:
            fallback = sorted(
                [(n, pts) for n, pts in valid_ex.items()],
                key=lambda kv: (-len(kv[1]), kv[0]),
            )
            chosen = [name for name, _pts in fallback[:6]]
        chosen.sort(
            key=lambda n: (
                -sum(1 for p in series_by_key[n] if p["date"] >= cutoff_90_iso),
                -len(series_by_key[n]),
                n,
            )
        )

    cutoff_42 = (today - timedelta(days=42)).isoformat()

    lifts_out: list[dict] = []
    compound_deltas: list[float] = []
    all_deltas: list[float] = []
    compound_improving = 0
    compound_declining = 0
    all_improving = 0
    all_declining = 0

    for name in chosen:
        pts = series_by_key[name]
        latest = pts[-1]
        is_unified_dl = unified_dl_key is not None and name == unified_dl_key
        current_e1, prev_90, delta_90, recent_90 = _rolling_peak_capacity(pts, today)
        pr_e1 = round(max(float(p["e1rm_kg"]) for p in pts), 1)
        is_comp = is_unified_dl or is_compound_strength_lift(name, pr_e1)

        # Plateau check: >= 4 sessions spanning >= 35 days with <= 1.5% net change
        # and no mid-window peak > 1.5% above the start of the window.
        recent_42 = [p for p in pts if p["date"] >= cutoff_42]
        plateau = False
        if len(recent_42) >= 4:
            first_42 = float(recent_42[0]["e1rm_kg"])
            last_42 = float(recent_42[-1]["e1rm_kg"])
            peak_42 = max(float(p["e1rm_kg"]) for p in recent_42)
            span_days = (date.fromisoformat(recent_42[-1]["date"]) - date.fromisoformat(recent_42[0]["date"])).days
            if (
                span_days >= 35
                and first_42 > 0
                and abs((last_42 - first_42) / first_42) <= 0.015
                and peak_42 <= first_42 * 1.015
            ):
                plateau = True

        if delta_90 is not None:
            all_deltas.append(delta_90)
            if delta_90 >= FLAT_DELTA_THRESHOLD_PCT:
                all_improving += 1
            elif delta_90 <= -FLAT_DELTA_THRESHOLD_PCT:
                all_declining += 1
            if is_comp:
                compound_deltas.append(delta_90)
                if delta_90 >= FLAT_DELTA_THRESHOLD_PCT:
                    compound_improving += 1
                elif delta_90 <= -FLAT_DELTA_THRESHOLD_PCT:
                    compound_declining += 1

        cat, mg = library_by_lower.get(name.lower(), (None, None))
        pat = "posterior" if is_unified_dl else (classify_movement_pattern(name, cat, mg) or "other")

        entry: dict[str, Any] = {
            "exercise_name": name,
            "display_name": "Deadlift" if is_unified_dl else display_lift_name(name, chosen),
            "pattern": pat,
            "role": unified_dl_role if is_unified_dl and unified_dl_role else _PATTERN_ROLE.get(pat, "Strength lift"),
            "current_e1rm_kg": current_e1,
            "prev_90d_e1rm_kg": prev_90,
            "pr_e1rm_kg": pr_e1,
            "is_pr": current_e1 >= pr_e1 and len(pts) >= 2,
            "delta_90d_pct": delta_90,
            "sessions_90d": len(recent_90),
            "total_sessions": len(pts),
            "plateau": plateau,
            "last_date": latest["date"],
            "points": pts[-16:],
            "is_compound": is_comp,
        }
        if is_unified_dl:
            entry["variations"] = all_dl_names
        lifts_out.append(entry)

    # Composite Strength Index uses main compound lifts when available (so manually
    # pinned rehab/isolation exercises never drag down Compound Lifting Power).
    use_compound_only = len(compound_deltas) > 0
    index_deltas = compound_deltas if use_compound_only else all_deltas
    improving_count = compound_improving if use_compound_only else all_improving
    declining_count = compound_declining if use_compound_only else all_declining
    indexed_lifts = [l for l in lifts_out if l["delta_90d_pct"] is not None and (not use_compound_only or l["is_compound"])]

    # Build a 7-point composite index series over the last 90 days using each lift's
    # rolling 35-day peak normalized to 100 at its baseline capacity.
    index_series: list[dict] = []
    if index_deltas:
        avg_delta = round(sum(index_deltas) / len(index_deltas), 1)
        bucket_dates = [today - timedelta(days=90 - i * 15) for i in range(7)]
        for bd in bucket_dates:
            bd_iso = bd.isoformat()
            bd_win_start = (bd - timedelta(days=35)).isoformat()
            ratios: list[float] = []
            for lift in indexed_lifts:
                b_val = lift["prev_90d_e1rm_kg"]
                if not b_val or b_val <= 0:
                    continue
                pts = series_by_key[lift["exercise_name"]]
                win_pts = [p for p in pts if bd_win_start <= p["date"] <= bd_iso]
                if win_pts:
                    c_val = max(float(p["e1rm_kg"]) for p in win_pts)
                else:
                    prior_pts = [p for p in pts if p["date"] <= bd_iso]
                    c_val = float(prior_pts[-1]["e1rm_kg"]) if prior_pts else float(b_val)
                ratios.append((c_val / float(b_val)) * 100.0)
            if ratios:
                index_series.append({"date": bd_iso, "value": round(sum(ratios) / len(ratios), 1)})
    else:
        avg_delta = None

    strength_index = {
        "delta_90d_pct": avg_delta,
        "improving_count": improving_count,
        "declining_count": declining_count,
        "tracked_count": len(indexed_lifts) if indexed_lifts else len(lifts_out),
        "series": index_series,
    }
    return lifts_out, strength_index


def _parse_bpm(raw: Any, low: int = 40, high: int = 240) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = round(float(raw))
    except (TypeError, ValueError):
        return None
    if low <= val <= high:
        return int(val)
    return None


def resolve_vigorous_thresholds(
    hr_zones: Any,
    max_hr: Any = None,
    age_years: Optional[float] = None,
) -> tuple[int, int]:
    """Return (zone4_min_bpm, zone5_min_bpm) from stored hr_zones, max_hr, Tanaka age estimate, or defaults."""
    zones = hr_zones
    if isinstance(zones, str):
        try:
            zones = json.loads(zones)
        except (ValueError, TypeError):
            zones = []
    if not isinstance(zones, list):
        zones = []
    z4 = _parse_bpm(
        next((z.get("min_bpm") for z in zones if isinstance(z, dict) and z.get("zone") == 4), None)
    )
    z5 = _parse_bpm(
        next((z.get("min_bpm") for z in zones if isinstance(z, dict) and z.get("zone") == 5), None)
    )
    if z4 and z5 and z5 >= z4:
        return z4, z5
    parsed_max = _parse_bpm(max_hr, low=101, high=240)
    if parsed_max is None and age_years is not None and 18 <= age_years <= 105:
        # Tanaka formula: 208 - 0.7 * age
        parsed_max = _parse_bpm(round(208 - 0.7 * age_years), low=101, high=240)
    if parsed_max is not None:
        return z4 or round(parsed_max * 0.80), z5 or round(parsed_max * 0.90)
    return z4 or DEFAULT_VIGOROUS_BPM, z5 or DEFAULT_PEAK_BPM


def _years_between(dob_str: Optional[str], today: date) -> Optional[float]:
    if not dob_str:
        return None
    try:
        dob = date.fromisoformat(str(dob_str)[:10])
    except ValueError:
        return None
    days = (today - dob).days
    if days <= 0 or days > 125 * 365:
        return None
    return round(days / 365.2425, 1)


def is_relative_vo2_reading(value: Any, unit: Optional[str]) -> bool:
    """True for plausible relative VO2 max readings (mL/kg/min, 10..95).
    Rejects absolute oxygen uptake units like L/min or mL/min without /kg."""
    if value is None or isinstance(value, bool):
        return False
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    if not (10.0 <= v <= 95.0):
        return False
    u = (unit or "").strip().lower().replace(" ", "")
    if not u:
        return True
    # Every standard relative VO2 unit (mL/kg/min, mL/min/kg, mL·kg-1·min-1) includes "kg";
    # requiring it rejects L/min, mL/min, METs, %, and watts cleanly.
    return "kg" in u and "%" not in u


def merge_vo2_readings(
    ah_rows: list[dict],
    lab_rows: list[dict],
    limit: int = 24,
    oura_rows: Optional[list[dict]] = None,
) -> list[dict]:
    """Merge all-time wearable and lab/CPET VO2 max readings by day (ASC).

    One wearable's estimates, never two (HUD-489): Oura's when Oura has any,
    otherwise Apple Health's. The models differ by more than a season's real
    change, so a series that switches between them reads as a change in
    fitness. A maximal exercise test recorded in Apple Health is a measured
    test, not an estimate, and is kept either way.
    Lab/CPET readings take precedence over wearable estimates on the same day."""
    by_day: dict[str, dict[str, Any]] = {}

    # oura_rows expected newest-first (day DESC, timestamp DESC), as ah_rows
    for r in oura_rows or []:
        day_s = str(r.get("day") or "")[:10]
        val = r.get("vo2_max")
        if not day_s or day_s in by_day or not is_relative_vo2_reading(val, "mL/kg/min"):
            continue
        by_day[day_s] = {
            "date": day_s,
            "value": round(float(val), 1),
            "method": OURA_VO2_METHOD,
            "source": "oura",
        }
    oura_has_any = bool(by_day)

    # ah_rows expected newest-first (day DESC, start_at DESC) so first row per day is latest
    seen_ah: set[str] = set()
    for r in ah_rows:
        day_s = str(r.get("day") or "")[:10]
        val = r.get("value")
        if not day_s or day_s in seen_ah or not is_relative_vo2_reading(val, "mL/kg/min"):
            continue
        seen_ah.add(day_s)
        method = vo2_method(r.get("test_type"), r.get("source_bundle_id"))
        if oura_has_any and method != "maximal exercise test":
            continue
        by_day[day_s] = {
            "date": day_s,
            "value": round(float(val), 1),
            "method": method,
            "source": "lab" if method == "maximal exercise test" else "apple_health",
        }

    # Lab/CPET readings override wearable estimates on the same day
    for r in lab_rows:
        day_s = str(r.get("test_date") or r.get("day") or "")[:10]
        val = r.get("value")
        unit = r.get("unit")
        if not day_s or not is_relative_vo2_reading(val, unit):
            continue
        label = (r.get("biomarker_name") or "").strip() or "Lab / CPET test"
        low_label = label.lower()
        if any(
            k in low_label
            for k in (
                "percentile", "rank", "score", "predicted", "target",
                "vt1", "vt2", "threshold", "anaerobic", "submax",
            )
        ):
            continue
        by_day[day_s] = {
            "date": day_s,
            "value": round(float(val), 1),
            "method": f"Lab ({label})" if "vo2" not in label.lower() else "Lab / CPET test",
            "source": "lab",
        }

    ordered = [by_day[d] for d in sorted(by_day.keys())]
    return ordered[-limit:]


def _vigorous_by_day(
    conn,
    user_id: int,
    start: date,
    end: date,
    tz_name: str,
    z4_bpm: int,
    z5_bpm: int,
) -> dict[str, tuple[int, int]]:
    """Return { 'YYYY-MM-DD': (vigorous_z4_plus_min, peak_z5_min) } using the
    same deduplicated Oura + HealthKit HR sample merge as services/zone2.py."""
    lo_day = (start - timedelta(days=1)).isoformat()
    hi_day = (end + timedelta(days=1)).isoformat()
    lo_ts = f"{lo_day} 00:00:00"
    hi_ts = f"{(end + timedelta(days=2)).isoformat()} 00:00:00"
    rows = conn.execute(
        """
        WITH oura AS (
            SELECT timestamp::timestamptz AS ts, bpm
            FROM oura_heart_rate
            WHERE user_id = %s AND source = 'workout'
              AND day BETWEEN %s AND %s
        ),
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
               SUM(CASE WHEN bpm >= %s THEN LEAST(EXTRACT(EPOCH FROM (next_ts - ts)), 60) ELSE 0 END) AS vig_sec,
               SUM(CASE WHEN bpm >= %s THEN LEAST(EXTRACT(EPOCH FROM (next_ts - ts)), 60) ELSE 0 END) AS peak_sec
        FROM spans
        WHERE next_ts IS NOT NULL
          AND bpm >= %s
          AND (ts AT TIME ZONE %s)::date BETWEEN %s::date AND %s::date
        GROUP BY 1
        """,
        (
            user_id, lo_day, hi_day,
            user_id, lo_ts, hi_ts,
            user_id, lo_ts, hi_ts,
            tz_name,
            z4_bpm,
            z5_bpm,
            z4_bpm,
            tz_name, start.isoformat(), end.isoformat(),
        ),
    ).fetchall()
    return {
        str(r["day"]): (
            round(float(r["vig_sec"] or 0) / 60.0),
            round(float(r["peak_sec"] or 0) / 60.0),
        )
        for r in rows
    }


def load_age_and_sex(conn, user_id: int, today: date) -> tuple[Optional[float], Optional[str]]:
    """Return (age_years, sex) for `user_id` from user_profile + genome_qc_reports."""
    prof = conn.execute(
        "SELECT date_of_birth FROM user_profile WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    age_years = _years_between(prof["date_of_birth"], today) if prof else None

    sex: Optional[str] = None
    conn.execute("SAVEPOINT fb_sex")
    try:
        qs = conn.execute(
            "SELECT sex_profile, sex_inferred FROM genome_qc_reports WHERE user_id = %s ORDER BY created_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        conn.execute("RELEASE SAVEPOINT fb_sex")
        if qs:
            raw_sex = (qs["sex_profile"] or qs["sex_inferred"] or "").strip().lower()
            if raw_sex in ("male", "m", "xy"):
                sex = "male"
            elif raw_sex in ("female", "f", "xx"):
                sex = "female"
    except Exception:
        logger.debug("fitness_brief sex lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fb_sex")
            conn.execute("RELEASE SAVEPOINT fb_sex")
        except Exception:
            pass
    return age_years, sex


def load_vo2_max_series(conn, user_id: int, limit: int = 24) -> list[dict]:
    """Load merged VO2 max readings for `user_id` (Oura > Apple Health + Lab/CPET overrides)."""
    ah_vo2_rows: list[dict] = []
    conn.execute("SAVEPOINT fb_vo2_ah")
    try:
        rows = conn.execute(
            """
            SELECT day, value, start_at, source_bundle_id, test_type
            FROM apple_health_samples
            WHERE user_id = %s AND metric = 'vo2_max' AND value IS NOT NULL
            ORDER BY day DESC, start_at DESC
            LIMIT 365
            """,
            (user_id,),
        ).fetchall()
        conn.execute("RELEASE SAVEPOINT fb_vo2_ah")
        ah_vo2_rows = [dict(r) for r in rows]
    except Exception:
        logger.debug("fitness_brief apple_health vo2 lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fb_vo2_ah")
            conn.execute("RELEASE SAVEPOINT fb_vo2_ah")
        except Exception:
            pass

    oura_vo2_rows: list[dict] = []
    conn.execute("SAVEPOINT fb_vo2_oura")
    try:
        rows = conn.execute(
            """
            SELECT day, vo2_max, timestamp
            FROM oura_vo2_max
            WHERE user_id = %s
            ORDER BY day DESC, timestamp DESC NULLS LAST
            LIMIT 365
            """,
            (user_id,),
        ).fetchall()
        conn.execute("RELEASE SAVEPOINT fb_vo2_oura")
        oura_vo2_rows = [dict(r) for r in rows]
    except Exception:
        logger.debug("fitness_brief oura vo2 lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fb_vo2_oura")
            conn.execute("RELEASE SAVEPOINT fb_vo2_oura")
        except Exception:
            pass

    lab_vo2_rows: list[dict] = []
    conn.execute("SAVEPOINT fb_vo2_lab")
    try:
        rows = conn.execute(
            """
            SELECT r.test_date, b.biomarker_name, b.value, b.unit
            FROM blood_test_results b
            JOIN blood_test_reports r ON b.report_id = r.id
            WHERE r.user_id = %s
              AND b.value IS NOT NULL
              AND b.unresolved IS NULL
              AND (
                LOWER(COALESCE(b.biomarker_name, '')) LIKE '%%vo2%%'
                OR LOWER(COALESCE(b.biomarker_name, '')) LIKE '%%vo₂%%'
                OR LOWER(COALESCE(b.canonical_id, '')) LIKE '%%vo2%%'
              )
            ORDER BY r.test_date ASC
            """,
            (user_id,),
        ).fetchall()
        conn.execute("RELEASE SAVEPOINT fb_vo2_lab")
        lab_vo2_rows = [dict(r) for r in rows]
    except Exception:
        logger.debug("fitness_brief lab vo2 lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fb_vo2_lab")
            conn.execute("RELEASE SAVEPOINT fb_vo2_lab")
        except Exception:
            pass

    return merge_vo2_readings(ah_vo2_rows, lab_vo2_rows, limit=limit, oura_rows=oura_vo2_rows)


def build_fitness_brief(conn, user_id: int, today: date, tz_name: str) -> dict:
    """Assemble the real backend Fitness Brief payload for `user_id`."""
    # 1. Profile (DOB, HR zones, max HR) — user_profile has no sex column; read
    # biological sex from genome_qc_reports (matching absolute_risk.py) when present.
    prof = conn.execute(
        "SELECT date_of_birth, hr_zones, max_hr FROM user_profile WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    age_years, sex = load_age_and_sex(conn, user_id, today)

    z4_bpm, z5_bpm = resolve_vigorous_thresholds(
        prof["hr_zones"] if prof else None,
        prof["max_hr"] if prof else None,
        age_years=age_years,
    )

    # 2. Focus lifts preference
    pref_row = conn.execute(
        "SELECT value FROM user_preferences WHERE user_id = %s AND key = 'workouts.focus_lifts'",
        (user_id,),
    ).fetchone()
    focus_lifts: Optional[list[str]] = None
    if pref_row and pref_row["value"]:
        try:
            parsed = json.loads(pref_row["value"]) if isinstance(pref_row["value"], str) else pref_row["value"]
            if isinstance(parsed, list):
                focus_lifts = [str(x).strip() for x in parsed if isinstance(x, str) and x.strip()]
        except (ValueError, TypeError):
            focus_lifts = None

    # 3. Exercise library lookup (built-in + caller's custom exercises)
    lib_rows = conn.execute(
        "SELECT name, category, muscle_group FROM exercise_library WHERE user_id IS NULL OR user_id = %s",
        (user_id,),
    ).fetchall()
    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]] = {
        str(r["name"]).strip().lower(): (r["category"], r["muscle_group"])
        for r in lib_rows
        if r["name"]
    }

    # 4. Last 28 days hard sets per exercise for muscle-group balance
    _hard = ", ".join(f"'{t}'" for t in HARD_SET_TYPES)
    _has_data = " OR ".join(f"ms.{c} IS NOT NULL" for c in SET_DATA_FIELDS)
    start_28 = today - timedelta(days=BALANCE_DAYS - 1)
    balance_rows = conn.execute(
        f"""
        SELECT ms.exercise_name, COUNT(ms.id) AS hard_sets
        FROM manual_sets ms
        JOIN manual_workouts mw ON mw.id = ms.workout_id AND mw.user_id = ms.user_id
        WHERE mw.user_id = %s AND mw.status = 'completed'
          AND COALESCE(ms.set_type, 'working') IN ({_hard})
          AND NOT COALESCE(ms.is_warmup_exercise, FALSE)
          AND ({_has_data})
          AND (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date >= %s::date
        GROUP BY ms.exercise_name
        """,
        (user_id, start_28.isoformat()),
    ).fetchall()
    muscle_balance = compute_muscle_balance([dict(r) for r in balance_rows], library_by_lower)

    # 5. Last 365 days weighted hard sets for lift e1RM progression + composite strength index
    start_365 = today - timedelta(days=LIFT_LOOKBACK_DAYS)
    lift_rows = conn.execute(
        f"""
        SELECT mw.id AS workout_id,
               (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date::text AS day,
               ms.exercise_name,
               ms.weight_kg,
               ms.reps
        FROM manual_sets ms
        JOIN manual_workouts mw ON mw.id = ms.workout_id AND mw.user_id = ms.user_id
        WHERE mw.user_id = %s AND mw.status = 'completed'
          AND COALESCE(ms.set_type, 'working') IN ({_hard})
          AND NOT COALESCE(ms.is_warmup_exercise, FALSE)
          AND ms.weight_kg IS NOT NULL AND ms.weight_kg > 0
          AND ms.reps IS NOT NULL AND ms.reps > 0 AND ms.reps <= %s
          AND (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date >= %s::date
        ORDER BY mw.start_time ASC
        """,
        (user_id, MAX_E1RM_REPS, start_365.isoformat()),
    ).fetchall()
    lifts, strength_index = compute_lifts_and_index(
        [dict(r) for r in lift_rows],
        focus_lifts,
        library_by_lower,
        today,
    )

    # 6. Vigorous (Zone 4+) & Peak (Zone 5) cardio minutes over the last 12 ISO weeks
    ws = week_start(today)
    first_week = ws - timedelta(weeks=TREND_WEEKS - 1)
    vig_by_day: dict[str, tuple[int, int]] = {}
    hr_available = True
    conn.execute("SAVEPOINT fb_zones")
    try:
        vig_by_day = _vigorous_by_day(conn, user_id, first_week, today, tz_name, z4_bpm, z5_bpm)
        conn.execute("RELEASE SAVEPOINT fb_zones")
    except Exception:
        logger.warning("fitness_brief vigorous zone read failed for user %s", user_id, exc_info=True)
        hr_available = False
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fb_zones")
            conn.execute("RELEASE SAVEPOINT fb_zones")
        except Exception:
            pass

    week_starts = [ws - timedelta(weeks=TREND_WEEKS - 1 - i) for i in range(TREND_WEEKS)]
    vig_weeks = []
    for w_start in week_starts:
        w_end = w_start + timedelta(days=6)
        v_sum = 0
        p_sum = 0
        cursor = w_start
        while cursor <= w_end and cursor <= today:
            v_min, p_min = vig_by_day.get(cursor.isoformat(), (0, 0))
            v_sum += v_min
            p_sum += p_min
            cursor += timedelta(days=1)
        vig_weeks.append({
            "week_start": w_start.isoformat(),
            "vigorous_minutes": v_sum if hr_available else None,
            "peak_minutes": p_sum if hr_available else None,
        })

    vig_28 = 0
    peak_28 = 0
    last_vig_day: Optional[date] = None
    for d_str, (v_min, p_min) in vig_by_day.items():
        d_obj = date.fromisoformat(d_str)
        if d_obj >= start_28:
            vig_28 += v_min
            peak_28 += p_min
        if v_min >= 5 and (last_vig_day is None or d_obj > last_vig_day):
            last_vig_day = d_obj

    days_since_vigorous = (today - last_vig_day).days if last_vig_day is not None else None

    # 7. All-time VO2 max: one wearable (Oura, else Apple Health) + Labs / CPET reports
    vo2_max = load_vo2_max_series(conn, user_id, limit=24)

    return {
        "as_of": today.isoformat(),
        "profile": {
            "age_years": age_years,
            "sex": sex,
        },
        "strength_index": strength_index,
        "lifts": lifts,
        "muscle_balance": muscle_balance,
        "vo2_max": vo2_max,
        "cardio_zones": {
            "available": hr_available,
            "vigorous_threshold_bpm": z4_bpm,
            "peak_threshold_bpm": z5_bpm,
            "vigorous_minutes_28d": vig_28 if hr_available else None,
            "peak_minutes_28d": peak_28 if hr_available else None,
            "days_since_vigorous": days_since_vigorous,
            "weeks": vig_weeks,
        },
    }
