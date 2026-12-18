"""5-day half-life EWMA body composition trend — Python mirror of frontend/src/lib/bodyTrend.ts.

Used by /api/food/energy-balance so Food's "The Math" (Katch-McArdle BMR,
weight, lean mass, and body fat %) always matches Dashboard, Food Goals, and
Body Composition (/scales) to the tenth.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Iterable, Mapping, Optional

GAP_DAYS = 10
HALF_LIFE_DAYS = 5


def clean_daily(points: Iterable[tuple[str, float | None]]) -> list[tuple[str, float]]:
    """Average multiple readings on the same calendar day and sort ascending."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for d, v in points:
        if v is None or not d:
            continue
        by_day[str(d)[:10]].append(float(v))
    return sorted((day, sum(vals) / len(vals)) for day, vals in by_day.items())


OUTLIER_SD_MULT = 4.0
OUTLIER_REL_FLOOR = 0.0375
OUTLIER_MIN_FLOOR = 1.5
OUTLIER_MIN_RESIDUALS = 5


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2.0


def _ewma_series(
    points: list[tuple[str, float]],
    half_life: float = HALF_LIFE_DAYS,
    gap_days: int = GAP_DAYS,
) -> tuple[list[float], list[bool]]:
    """Run the time-aware EWMA and return (trends, outliers).

    alpha = 1 - 0.5^(min(gap, half_life) / half_life), restarting at any gap > gap_days.
    Extreme (>4 robust SD) single-reading outliers hold the prior trend and do not
    advance `last_valid_day` (so a guest mid-vacation cannot prevent a real restart).
    """
    if not points:
        return [], []
    last_valid_day = date.fromisoformat(points[0][0])
    trend = points[0][1]
    trends = [trend]
    outliers = [False]
    seg_residuals: list[float] = []
    for day_str, val in points[1:]:
        cur_day = date.fromisoformat(day_str)
        gap = (cur_day - last_valid_day).days
        if gap > gap_days:
            trend = val
            seg_residuals = []
            last_valid_day = cur_day
            trends.append(trend)
            outliers.append(False)
        else:
            diff = val - trend
            is_outlier = False
            if len(seg_residuals) >= OUTLIER_MIN_RESIDUALS:
                recent = seg_residuals[-60:]
                med = _median(recent)
                mad = _median([abs(r - med) for r in recent])
                robust_sd = max(1.4826 * mad, abs(trend) * OUTLIER_REL_FLOOR, OUTLIER_MIN_FLOOR)
                is_outlier = abs(diff) > OUTLIER_SD_MULT * robust_sd
            if is_outlier:
                trends.append(trend)
                outliers.append(True)
            else:
                alpha = 1.0 - (0.5 ** (min(gap, half_life) / half_life))
                trend = trend + alpha * diff
                seg_residuals.append(diff)
                last_valid_day = cur_day
                trends.append(trend)
                outliers.append(False)
    return trends, outliers


def ewma_latest(
    points: list[tuple[str, float]],
    half_life: float = HALF_LIFE_DAYS,
    gap_days: int = GAP_DAYS,
) -> Optional[float]:
    """Latest value of the time-aware EWMA (matching frontend/src/lib/bodyTrend.ts)."""
    trends, _ = _ewma_series(points, half_life, gap_days)
    return trends[-1] if trends else None


def body_composition_trend(rows: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """Compute EWMA weight_kg, fat_ratio, lean_mass_kg, and measured_on from
    withings_measurements rows (already filtered to date <= target day)."""
    weight_raw: list[tuple[str, float | None]] = []
    fat_raw: list[tuple[str, float | None]] = []
    ffm_raw: list[tuple[str, float | None]] = []

    for r in rows:
        if r.get("is_outlier"):
            continue
        d = r.get("measured_on") or r.get("date")
        if not d:
            continue
        ds = str(d)[:10]
        if r.get("weight") is not None:
            weight_raw.append((ds, float(r["weight"])))
        if r.get("fat_ratio") is not None:
            fat_raw.append((ds, float(r["fat_ratio"])))
        if r.get("fat_free_mass") is not None:
            ffm_raw.append((ds, float(r["fat_free_mass"])))

    weight_pts = clean_daily(weight_raw)
    weight_trends, weight_outliers = _ewma_series(weight_pts)
    outlier_days = {
        weight_pts[i][0]
        for i, is_out in enumerate(weight_outliers)
        if is_out
    }
    # Drop fat_ratio / derived lean mass on any day whose weight was flagged as a guest outlier.
    fat_pts = [p for p in clean_daily(fat_raw) if p[0] not in outlier_days]
    pct_by_day = dict(fat_pts)
    # Exact same lean-mass derivation as frontend/src/lib/bodyTrend.ts:composition().
    lean_pts = [
        (d, w * (100.0 - pct_by_day[d]) / 100.0)
        for d, w in weight_pts
        if d in pct_by_day and d not in outlier_days
    ]
    if not lean_pts:
        lean_pts = [p for p in clean_daily(ffm_raw) if p[0] not in outlier_days]

    measured_on = (
        lean_pts[-1][0]
        if lean_pts
        else (weight_pts[-1][0] if weight_pts else None)
    )
    return {
        "measured_on": measured_on,
        "weight_kg": weight_trends[-1] if weight_trends else None,
        "fat_ratio": ewma_latest(fat_pts),
        "lean_mass_kg": ewma_latest(lean_pts),
    }
