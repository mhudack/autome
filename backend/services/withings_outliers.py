"""Automatic weight outlier detection for Withings scale measurements (HUD-573).

Smart scales occasionally misattribute a child, pet, suitcase, or household
guest to the wrong user profile. This module classifies each user's
`withings_measurements` rows chronologically and flags massive outliers with
`is_outlier = TRUE` + a human-readable `outlier_reason` so every insight,
summary, trend, average, chart, and MCP tool excludes them automatically while
preserving the raw row for auditability and re-evaluation if a genuine baseline
shift is later confirmed.

Pure classification logic (`classify_weight_outliers`) has no DB dependency.
`refresh_withings_outliers(conn, user_id)` applies only changed flags in place.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Optional, Sequence

from .protein_goal import MAX_PLAUSIBLE_WEIGHT_KG, MIN_PLAUSIBLE_WEIGHT_KG

# Shared SQL predicate for excluding flagged outliers across PostgreSQL & SQLite.
NOT_OUTLIER_SQL = "COALESCE(is_outlier, FALSE) = FALSE"

# Physiological / statistical thresholds:
# - Within SHORT_GAP_DAYS (14d), a >15% symmetric jump from the user's rolling
#   baseline is a wrong-person or scale-artifact reading (matches body_trend.py's
#   4 * 3.75% floor).
# - Over longer gaps without weigh-ins, allow gradual drift (0.25%/day ≈ 1.75%/wk,
#   capped at 50%), while still rejecting post-gap guest spikes whenever the user
#   returns to their prior baseline.
SHORT_GAP_DAYS = 14
BASE_MAX_REL_CHANGE = 0.15
DAILY_DRIFT_REL = 0.0025
MAX_LONG_GAP_REL_CHANGE = 0.50

# Lookahead confirmation window (counted in distinct future calendar days so
# same-day retries cannot hijack a baseline).
CONFIRM_WINDOW_DAYS = 30
CONFIRM_MIN_DAYS = 2
CONFIRM_TOLERANCE_REL = 0.10
SHORT_GAP_CONFIRM_MIN_DAYS = 2  # candidate day + 2 distinct future days = 3 days total
SHORT_GAP_CONFIRM_MAX_REL = 0.25

# Rolling baseline parameters.
# Because `accepted` contains only validated (non-outlier) readings, a compact
# trailing window tracks legitimate rapid weight loss/gain without lag while
# remaining immune to day-to-day hydration noise.
BASELINE_WINDOW_SIZE = 7
BASELINE_SPARSE_SIZE = 3
BASELINE_RECENT_DAYS = 30
SEED_WINDOW_DAYS = 21
SEED_MAX_DAYS = 7
MIN_BASELINE_READINGS = 3


@dataclass(frozen=True)
class _PlausibleReading:
    row_id: Any
    day: date
    weight: float


def _median(vals: Sequence[float]) -> float:
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2.0


def _sym_rel_diff(a: float, b: float) -> float:
    """Symmetric relative difference: max(a/b, b/a) - 1.0 (always >= 0)."""
    if a <= 0 or b <= 0:
        return float("inf")
    return max(a / b, b / a) - 1.0


def _format_kg(w: float) -> str:
    return f"{w:.3g}" if abs(w) >= 1e5 else f"{w:.1f}"


def _parse_day(date_val: Any, ts_val: Any) -> Optional[date]:
    for raw in (date_val, ts_val):
        if raw is None:
            continue
        s = str(raw).strip()
        if len(s) >= 10:
            try:
                return date.fromisoformat(s[:10])
            except ValueError:
                pass
    return None


def classify_weight_outliers(
    rows: Sequence[Mapping[str, Any]],
) -> dict[Any, Optional[str]]:
    """Classify each row's weight as valid (`None`) or outlier (reason string).

    Each row mapping must contain `id` (unique row identifier), `date`,
    `timestamp`, and `weight`. Rows with `weight is None` (e.g. non-weight Body
    Scan extras) are never flagged.
    """
    if not rows:
        return {}

    ordered = sorted(
        rows,
        key=lambda r: (
            str(r.get("timestamp") or r.get("date") or ""),
            str(r.get("date") or ""),
            r.get("id"),
        ),
    )

    reasons: dict[Any, Optional[str]] = {}
    plausible: list[_PlausibleReading] = []

    for r in ordered:
        row_id = r["id"]
        raw_w = r.get("weight")
        if raw_w is None:
            reasons[row_id] = None
            continue
        if isinstance(raw_w, bool):
            reasons[row_id] = "weight_invalid"
            continue
        try:
            w = float(raw_w)
        except (TypeError, ValueError):
            reasons[row_id] = "weight_invalid"
            continue
        if not math.isfinite(w):
            reasons[row_id] = "weight_invalid"
            continue
        if w < MIN_PLAUSIBLE_WEIGHT_KG or w > MAX_PLAUSIBLE_WEIGHT_KG:
            reasons[row_id] = f"weight_out_of_range: {_format_kg(w)} kg"
            continue
        day = _parse_day(r.get("date"), r.get("timestamp"))
        if day is None:
            reasons[row_id] = None
            continue
        reasons[row_id] = None
        plausible.append(_PlausibleReading(row_id=row_id, day=day, weight=w))

    if len(plausible) < MIN_BASELINE_READINGS:
        return reasons

    # Cold-start seed: aggregate per distinct calendar day within SEED_WINDOW_DAYS
    # (up to SEED_MAX_DAYS) so same-day retries cannot outvote multiple real days
    # and an isolated early reading years before the rest is not judged against
    # future years. Require a strict majority of seed days to agree with seed_ref
    # so a bimodal 2-vs-2 split (e.g. 50 kg vs 100 kg -> midpoint 75 kg) never
    # locks out the series.
    first_day = plausible[0].day
    seed_by_day: dict[date, list[float]] = defaultdict(list)
    for p in plausible:
        if (p.day - first_day).days > SEED_WINDOW_DAYS:
            break
        if p.day not in seed_by_day and len(seed_by_day) >= SEED_MAX_DAYS:
            break
        seed_by_day[p.day].append(p.weight)

    seed_ref: Optional[float] = None
    if len(seed_by_day) >= MIN_BASELINE_READINGS:
        day_medians = [_median(ws) for ws in seed_by_day.values()]
        cand_seed = _median(day_medians)
        agreeing = sum(
            1 for m in day_medians if _sym_rel_diff(m, cand_seed) <= BASE_MAX_REL_CHANGE
        )
        if agreeing >= 2 and agreeing > len(day_medians) / 2.0:
            seed_ref = cand_seed

    accepted: list[tuple[date, float]] = []

    for idx, cur in enumerate(plausible):
        day_i = cur.day
        w_i = cur.weight

        if not accepted:
            if seed_ref is None:
                accepted.append((day_i, w_i))
                continue
            ref = seed_ref
            gap_days = max(0, (day_i - first_day).days)
            recent_weights: list[float] = []
        else:
            last_day = accepted[-1][0]
            gap_days = max(0, (day_i - last_day).days)
            # `accepted` is chronologically ordered and MIN_BASELINE_READINGS <= BASELINE_WINDOW_SIZE,
            # so slicing the tail keeps rolling baseline computation O(1) per reading.
            tail = accepted[-BASELINE_WINDOW_SIZE:]
            recent_weights = [
                w for d, w in tail if (day_i - d).days <= BASELINE_RECENT_DAYS
            ]
            if len(recent_weights) >= MIN_BASELINE_READINGS:
                ref = _median(recent_weights)
            else:
                ref = _median([w for _, w in tail[-BASELINE_SPARSE_SIZE:]])

        sym_rel = _sym_rel_diff(w_i, ref)
        if sym_rel <= BASE_MAX_REL_CHANGE:
            # After a long gap with no recent baseline readings, start a fresh
            # segment so year-old readings cannot censor normal dips near -15%.
            if accepted and (gap_days > BASELINE_RECENT_DAYS or (not recent_weights and gap_days > SHORT_GAP_DAYS)):
                accepted = [(day_i, w_i)]
            else:
                accepted.append((day_i, w_i))
            continue

        # Look ahead across distinct *future* calendar days within CONFIRM_WINDOW_DAYS
        # so multiple same-day retries can never fake a multi-day baseline shift.
        future_by_day: dict[date, list[float]] = defaultdict(list)
        for nxt in plausible[idx + 1 :]:
            if (nxt.day - day_i).days > CONFIRM_WINDOW_DAYS:
                break
            if nxt.day > day_i:
                future_by_day[nxt.day].append(nxt.weight)

        near_candidate_days = sum(
            1
            for ws in future_by_day.values()
            if any(_sym_rel_diff(w, w_i) <= CONFIRM_TOLERANCE_REL for w in ws)
        )
        near_ref_days = sum(
            1
            for ws in future_by_day.values()
            if any(_sym_rel_diff(w, ref) <= BASE_MAX_REL_CHANGE for w in ws)
        )

        is_accepted = False
        if gap_days <= SHORT_GAP_DAYS:
            if (
                near_candidate_days >= SHORT_GAP_CONFIRM_MIN_DAYS
                and near_ref_days == 0
                and sym_rel <= SHORT_GAP_CONFIRM_MAX_REL
            ):
                is_accepted = True
        else:
            allowed_rel = min(
                MAX_LONG_GAP_REL_CHANGE,
                BASE_MAX_REL_CHANGE + DAILY_DRIFT_REL * (gap_days - SHORT_GAP_DAYS),
            )
            if near_ref_days >= 1 and near_ref_days >= near_candidate_days:
                # Returning to the prior baseline within 30d proves the jump was
                # a transient guest/artifact excursion (even if the guest stepped
                # on multiple times).
                is_accepted = False
            elif near_candidate_days >= CONFIRM_MIN_DAYS and near_ref_days == 0:
                # Confirmed sustained post-gap baseline shift (covers >50% shifts).
                is_accepted = True
            elif sym_rel <= allowed_rel:
                is_accepted = True

        if is_accepted:
            accepted = [(day_i, w_i)]
        else:
            signed_pct = ((w_i - ref) / ref) * 100.0
            reasons[cur.row_id] = (
                f"weight_outlier: {_format_kg(w_i)} kg vs {ref:.1f} kg baseline ({signed_pct:+.1f}%)"
            )

    return reasons


def refresh_withings_outliers(conn, user_id: int) -> dict[str, int]:
    """Re-evaluate outlier flags for one user's `withings_measurements`.

    Updates only rows whose `(is_outlier, outlier_reason)` actually changed.
    Leaves commit to the caller so sync and migrations stay atomic.
    """
    rows = conn.execute(
        """
        SELECT id, date, timestamp, weight, is_outlier, outlier_reason
        FROM withings_measurements
        WHERE user_id = ?
        ORDER BY timestamp ASC, id ASC
        """,
        (user_id,),
    ).fetchall()

    if not rows:
        return {"checked": 0, "flagged": 0, "cleared": 0}

    row_dicts = [dict(r) for r in rows]
    classified = classify_weight_outliers(row_dicts)

    flagged = 0
    cleared = 0
    for r in row_dicts:
        row_id = r["id"]
        new_reason = classified.get(row_id)
        new_flag = new_reason is not None
        old_flag = bool(r.get("is_outlier"))
        old_reason = r.get("outlier_reason")
        if new_flag != old_flag or new_reason != old_reason:
            conn.execute(
                """
                UPDATE withings_measurements
                SET is_outlier = ?, outlier_reason = ?
                WHERE id = ? AND user_id = ?
                """,
                (new_flag, new_reason, row_id, user_id),
            )
            if new_flag and not old_flag:
                flagged += 1
            elif not new_flag and old_flag:
                cleared += 1

    return {"checked": len(row_dicts), "flagged": flagged, "cleared": cleared}


def refresh_all_users_outliers(conn) -> dict[str, int]:
    """Re-evaluate outlier flags across every user in `withings_measurements`.

    Used by migration m271 (runs with table-owner privileges outside RLS).
    """
    user_rows = conn.execute(
        "SELECT DISTINCT user_id FROM withings_measurements WHERE user_id IS NOT NULL ORDER BY user_id"
    ).fetchall()

    totals = {"users": 0, "checked": 0, "flagged": 0, "cleared": 0}
    for ur in user_rows:
        uid = ur["user_id"] if isinstance(ur, Mapping) else ur[0]
        res = refresh_withings_outliers(conn, int(uid))
        totals["users"] += 1
        totals["checked"] += res["checked"]
        totals["flagged"] += res["flagged"]
        totals["cleared"] += res["cleared"]
    return totals
