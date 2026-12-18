"""Apple Health readings in and out (HUD-25).

The phone does the reading (frontend/ios/App/App/HealthKitPlugin.swift) and
the web layer does the sending (frontend/src/lib/healthVitals.ts). Every
upload is idempotent — keyed on the HealthKit UUID, or on (metric, day) and
(hour) for what the phone aggregates — so a sync that died half way is simply
sent again. The phone advances its anchor only after one of these returns 2xx.

Which source a summary shows when Oura or Withings measured the same thing is
documented in services/apple_health.py.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..middleware.rate_limit import hit_user
from ..services import apple_health as ah
from ..utils.day import today_for
from ..utils.request_tz import normalize as normalize_tz

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/apple-health", tags=["apple-health"])

Uuid = Field(..., min_length=1, max_length=64)
Text = Field(None, max_length=200)
# A HealthKit UUID is 36 characters; each deletion is capped, not just the list.
DeletedUuid = Annotated[str, Field(min_length=1, max_length=64)]


def _limited(user: User, path: str) -> None:
    allowed, retry_after = hit_user(user.user_id, "POST", path)
    if not allowed:
        raise HTTPException(429, "Too many uploads", headers={"Retry-After": str(retry_after)})


class Source(BaseModel):
    source_bundle_id: Optional[str] = Text
    source_name: Optional[str] = Text
    device_name: Optional[str] = Text
    device_model: Optional[str] = Text


class Sample(Source):
    uuid: str = Uuid
    metric: Literal["resting_heart_rate", "hrv_sdnn", "vo2_max", "body_mass"]
    # Seconds since the epoch. Instants, not strings: the phone has them as
    # Dates and a formatted string is only a chance to lose the zone.
    start: float
    end: float
    value: float
    # VO2 max only: HKMetadataKeyVO2MaxTestType. An Apple Watch value is a
    # prediction, not a measured test, and must be said as one.
    vo2_test_type: Optional[Literal["max_exercise", "predicted_submax", "predicted_non_exercise"]] = None


class SamplesBody(BaseModel):
    timezone: Optional[str] = Field(None, max_length=64)
    samples: List[Sample] = Field(default_factory=list, max_length=5000)
    deleted: List[DeletedUuid] = Field(default_factory=list, max_length=20000)


class SleepSegment(Source):
    uuid: str = Uuid
    stage: Literal["in_bed", "asleep_unspecified", "awake", "asleep_core", "asleep_deep", "asleep_rem"]
    start: float
    end: float


class SleepBody(BaseModel):
    timezone: Optional[str] = Field(None, max_length=64)
    segments: List[SleepSegment] = Field(default_factory=list, max_length=5000)
    deleted: List[DeletedUuid] = Field(default_factory=list, max_length=20000)


class SourceValue(BaseModel):
    source_bundle_id: Optional[str] = Text
    source_name: Optional[str] = Text
    value: float = Field(..., ge=0)


class DayTotal(BaseModel):
    day: date
    value: float = Field(..., ge=0)
    sources: List[SourceValue] = Field(default_factory=list, max_length=50)


class DailyTotalsBody(BaseModel):
    metric: Literal["steps", "active_energy"]
    timezone: Optional[str] = Field(None, max_length=64)
    # The days the phone recomputed. A day in range and absent from `days`
    # had nothing — its samples were deleted — and its row goes.
    from_day: date
    to_day: date
    days: List[DayTotal] = Field(default_factory=list, max_length=400)


class SourceName(BaseModel):
    source_bundle_id: Optional[str] = Text
    source_name: Optional[str] = Text


class HourStat(BaseModel):
    start: float
    # Bounded loosely here and filtered to 20–260 per hour below, so one
    # glitch skips one hour rather than refusing the batch.
    min: float = Field(..., ge=0, le=1000)
    avg: float = Field(..., ge=0, le=1000)
    max: float = Field(..., ge=0, le=1000)
    sources: List[SourceName] = Field(default_factory=list, max_length=20)


class HeartRateBody(BaseModel):
    timezone: Optional[str] = Field(None, max_length=64)
    # Epoch seconds, the hours recomputed; same replace-the-range rule.
    from_ts: float
    to_ts: float
    hours: List[HourStat] = Field(default_factory=list, max_length=12000)


def _instant(ts: float) -> Optional[datetime]:
    """An epoch instant, or None when it can't be one.

    None, not a 422: a person can type a weight into Health for 1998, and one
    such row refusing the whole batch would stop the phone's anchor from ever
    advancing — every later sync would send the same batch and be refused
    again. The row is skipped and counted instead."""
    try:
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    if dt.year < 1990 or dt > datetime.now(timezone.utc) + timedelta(days=2):
        return None
    return dt


def _range(a: float, b: float, longest: timedelta) -> tuple[datetime, datetime]:
    lo, hi = _instant(a), _instant(b)
    if lo is None or hi is None or hi < lo or hi - lo > longest:
        raise HTTPException(422, "bad time range")
    return lo, hi


def _tz(name: Optional[str]) -> str:
    return normalize_tz(name) or "UTC"


@router.post("/samples")
def upload_samples(body: SamplesBody, user: User = Depends(require_auth)) -> dict:
    """Resting HR, HRV (SDNN), VO2 max and body mass, plus deletions."""
    _limited(user, "/api/apple-health/samples")
    tz = _tz(body.timezone)
    stored, refused = 0, {}
    latest = None
    # Deduplicate by conflict key (user_id, hk_uuid) keeping last-write-wins so
    # a single batched ON CONFLICT DO UPDATE never hits CardinalityViolation (HUD-524).
    rows_by_uuid: dict[str, tuple] = {}
    for s in body.samples:
        unit, lo, hi = ah.SAMPLE_METRICS[s.metric]
        start, end = _instant(s.start), _instant(s.end)
        if not (lo <= s.value <= hi) or start is None or end is None:
            refused[s.metric] = refused.get(s.metric, 0) + 1
            continue
        latest = max(latest, end) if latest else end
        rows_by_uuid[s.uuid] = (
            user.user_id, s.uuid, s.metric, start, end, ah.local_day(start, tz).isoformat(), tz,
            s.value, unit, s.source_bundle_id, s.source_name, s.device_name, s.device_model,
            s.vo2_test_type if s.metric == "vo2_max" else None,
        )
        stored += 1

    with get_db_context() as conn:
        if rows_by_uuid:
            conn.execute_values("""
                INSERT INTO apple_health_samples
                    (user_id, hk_uuid, metric, start_at, end_at, day, timezone, value, unit,
                     source_bundle_id, source_name, device_name, device_model, test_type)
                VALUES %s
                ON CONFLICT (user_id, hk_uuid) DO UPDATE SET
                    test_type = EXCLUDED.test_type, metric = EXCLUDED.metric, start_at = EXCLUDED.start_at, end_at = EXCLUDED.end_at,
                    day = EXCLUDED.day, timezone = EXCLUDED.timezone, value = EXCLUDED.value,
                    unit = EXCLUDED.unit, source_bundle_id = EXCLUDED.source_bundle_id,
                    source_name = EXCLUDED.source_name, device_name = EXCLUDED.device_name,
                    device_model = EXCLUDED.device_model, updated_at = now()
            """, list(rows_by_uuid.values()))
        deleted = 0
        if body.deleted:
            cur = conn.execute("DELETE FROM apple_health_samples WHERE user_id = ? AND hk_uuid = ANY(?)",
                               (user.user_id, list(body.deleted)))
            deleted = getattr(cur, "rowcount", 0) or 0
        ah.note_sync(conn, user.user_id, "samples", stored, latest)
        conn.commit()
    return {"stored": stored, "deleted": deleted, "refused": refused}


@router.post("/sleep")
def upload_sleep(body: SleepBody, user: User = Depends(require_auth)) -> dict:
    """Sleep-stage segments and deletions; the nights they touch are rebuilt."""
    _limited(user, "/api/apple-health/sleep")
    tz = _tz(body.timezone)
    lo = hi = None

    def widen(a: datetime, b: datetime):
        nonlocal lo, hi
        lo = a if lo is None else min(lo, a)
        hi = b if hi is None else max(hi, b)

    stored = skipped = 0
    rows_by_uuid: dict[str, tuple] = {}
    for seg in body.segments:
        start, end = _instant(seg.start), _instant(seg.end)
        if start is None or end is None or end <= start or end - start > ah.MAX_SESSION:
            skipped += 1
            continue
        widen(start, end)
        rows_by_uuid[seg.uuid] = (
            user.user_id, seg.uuid, seg.stage, start, end, tz, seg.source_bundle_id,
            seg.source_name, seg.device_name, seg.device_model,
        )
        stored += 1

    with get_db_context() as conn:
        if body.deleted:
            # Where the deleted ones were, before they go: those nights change.
            for r in conn.execute(
                    "SELECT start_at, end_at FROM apple_health_sleep_segments "
                    "WHERE user_id = ? AND hk_uuid = ANY(?)",
                    (user.user_id, list(body.deleted))).fetchall():
                widen(ah.aware(r["start_at"]), ah.aware(r["end_at"]))
            conn.execute("DELETE FROM apple_health_sleep_segments WHERE user_id = ? AND hk_uuid = ANY(?)",
                         (user.user_id, list(body.deleted)))
        if rows_by_uuid:
            conn.execute_values("""
                INSERT INTO apple_health_sleep_segments
                    (user_id, hk_uuid, stage, start_at, end_at, timezone,
                     source_bundle_id, source_name, device_name, device_model)
                VALUES %s
                ON CONFLICT (user_id, hk_uuid) DO UPDATE SET
                    stage = EXCLUDED.stage, start_at = EXCLUDED.start_at, end_at = EXCLUDED.end_at,
                    timezone = EXCLUDED.timezone, source_bundle_id = EXCLUDED.source_bundle_id,
                    source_name = EXCLUDED.source_name, device_name = EXCLUDED.device_name,
                    device_model = EXCLUDED.device_model
            """, list(rows_by_uuid.values()))
        nights = ah.recompute_sleep_sessions(conn, user.user_id, lo, hi) if lo else 0
        ah.note_sync(conn, user.user_id, "sleep", stored, hi)
        conn.commit()
    return {"stored": stored, "skipped": skipped, "deleted": len(body.deleted), "sessions": nights}


@router.post("/daily-totals")
def upload_daily_totals(body: DailyTotalsBody, user: User = Depends(require_auth)) -> dict:
    """Steps or active energy per local day, as HealthKit summed them."""
    _limited(user, "/api/apple-health/daily-totals")
    if body.to_day < body.from_day or (body.to_day - body.from_day).days > 400:
        raise HTTPException(422, "bad day range")
    unit, lo, hi = ah.TOTAL_METRICS[body.metric]
    tz = _tz(body.timezone)
    stored = 0
    rows_by_day: dict[str, tuple] = {}
    for d in body.days:
        if not (body.from_day <= d.day <= body.to_day) or not (lo <= d.value <= hi):
            continue
        day_iso = d.day.isoformat()
        sources = [s.model_dump() for s in d.sources]
        rows_by_day[day_iso] = (
            user.user_id, body.metric, day_iso, d.value, unit, tz, json.dumps(sources),
        )
        stored += 1

    with get_db_context() as conn:
        conn.execute("DELETE FROM apple_health_daily_totals WHERE user_id = ? AND metric = ? "
                     "AND day >= ? AND day <= ?",
                     (user.user_id, body.metric, body.from_day.isoformat(), body.to_day.isoformat()))
        if rows_by_day:
            conn.execute_values("""
                INSERT INTO apple_health_daily_totals (user_id, metric, day, value, unit, timezone, sources)
                VALUES %s
                ON CONFLICT (user_id, metric, day) DO UPDATE SET
                    value = EXCLUDED.value, unit = EXCLUDED.unit, timezone = EXCLUDED.timezone,
                    sources = EXCLUDED.sources, updated_at = now()
            """, list(rows_by_day.values()), template="(%s, %s, %s, %s, %s, %s, %s::jsonb)")
        ah.note_sync(conn, user.user_id, "daily_totals", stored)
        conn.commit()
    return {"metric": body.metric, "stored": stored}


@router.post("/heart-rate")
def upload_heart_rate(body: HeartRateBody, user: User = Depends(require_auth)) -> dict:
    """Hourly min/avg/max heart rate, as HealthKit computed it."""
    _limited(user, "/api/apple-health/heart-rate")
    lo, hi = _range(body.from_ts, body.to_ts, timedelta(days=400))
    tz = _tz(body.timezone)
    stored = 0
    latest = None
    rows_by_hour: dict[datetime, tuple] = {}
    for h in body.hours:
        start = _instant(h.start)
        # A sensor glitch (12 bpm, 300 bpm) skips its hour, not the batch.
        if (start is None or not (lo <= start < hi) or not (h.min <= h.avg <= h.max)
                or h.min < 20 or h.max > 260):
            continue
        latest = max(latest, start) if latest else start
        rows_by_hour[start] = (
            user.user_id, start, ah.local_day(start, tz).isoformat(), tz,
            round(h.min, 1), round(h.avg, 1), round(h.max, 1),
            json.dumps([s.model_dump() for s in h.sources]),
        )
        stored += 1

    with get_db_context() as conn:
        conn.execute("DELETE FROM apple_health_heart_rate_hourly WHERE user_id = ? "
                     "AND hour_start >= ? AND hour_start < ?", (user.user_id, lo, hi))
        if rows_by_hour:
            conn.execute_values("""
                INSERT INTO apple_health_heart_rate_hourly
                    (user_id, hour_start, day, timezone, bpm_min, bpm_avg, bpm_max, sources)
                VALUES %s
                ON CONFLICT (user_id, hour_start) DO UPDATE SET
                    day = EXCLUDED.day, timezone = EXCLUDED.timezone, bpm_min = EXCLUDED.bpm_min,
                    bpm_avg = EXCLUDED.bpm_avg, bpm_max = EXCLUDED.bpm_max,
                    sources = EXCLUDED.sources, updated_at = now()
            """, list(rows_by_hour.values()), template="(%s, %s, %s, %s, %s, %s, %s, %s::jsonb)")
        ah.note_sync(conn, user.user_id, "heart_rate", stored, latest)
        conn.commit()
    return {"stored": stored}


# ─── Reading ─────────────────────────────────────────────────────────────

def _window(conn, user: User, days: int) -> tuple[date, date]:
    end = today_for(conn, user.user_id)
    return end - timedelta(days=days - 1), end


@router.get("/status")
def status(user: User = Depends(require_auth)) -> dict:
    """Whether anything has arrived from Apple Health, and when."""
    with get_db_context() as conn:
        return ah.load_status(conn, user.user_id)


@router.get("/summary")
def summary(days: int = Query(7, ge=1, le=366), user: User = Depends(require_auth)) -> dict:
    """Per day, one figure per metric across Oura, Withings and Apple Health,
    each naming its source (rule: services/apple_health.py), plus every
    source's value under `by_source`."""
    with get_db_context() as conn:
        start, end = _window(conn, user, days)
        rows = ah.load_summary(conn, user.user_id, start, end)
    return {"days": days, "primary_order": ah.PRIMARY_ORDER, "data": rows}


@router.get("/daily")
def daily(days: int = Query(30, ge=1, le=366), user: User = Depends(require_auth)) -> dict:
    """Apple Health alone, per day."""
    with get_db_context() as conn:
        start, end = _window(conn, user, days)
        by_day = ah.apple_daily(conn, user.user_id, start, end)
    data = [{"day": d, **by_day[d]} for d in ah.day_range(start, end) if d in by_day]
    return {"days": days, "data": data}


@router.get("/sleep")
def sleep(days: int = Query(30, ge=1, le=366), user: User = Depends(require_auth)) -> dict:
    """Sleep sessions with stage durations, every source; `is_primary` marks
    the one per night Apple Health's own figure uses."""
    with get_db_context() as conn:
        start, end = _window(conn, user, days)
        return {"days": days, "data": ah.load_sleep_sessions(conn, user.user_id, start, end)}


@router.get("/heart-rate")
def heart_rate(day: Optional[date] = None, days: int = Query(1, ge=1, le=31),
               user: User = Depends(require_auth)) -> dict:
    """Hourly min/avg/max heart rate."""
    with get_db_context() as conn:
        end = day or today_for(conn, user.user_id)
        start = end - timedelta(days=days - 1)
        return {"data": ah.load_heart_rate(conn, user.user_id, start, end)}


@router.delete("/data")
def delete_data(user: User = Depends(require_auth)) -> dict:
    """Delete everything imported from this person's Apple Health. Health
    itself is untouched; the next sync from the phone starts over."""
    with get_db_context() as conn:
        counts = ah.delete_all(conn, user.user_id)
        conn.commit()
    return {"deleted": counts}
