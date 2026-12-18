"""Oura Ring API endpoints."""

import json
import logging
import os
import secrets
import threading
import time
from fastapi import APIRouter, HTTPException, Query, BackgroundTasks, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from typing import Optional
from datetime import date, timedelta
from urllib.parse import urlencode
import requests

from ..database import get_db, get_db_context, purge_expired_oauth_states
from ..auth.dependencies import require_auth, require_operator, User
# "Today" is the user's, not the server's. Oura labels each day in the ring's
# own local zone while the server runs in UTC, so a UTC end_date silently
# drops today's row for the whole evening he spends east of London.
from ..utils import oauth_binding
from ..utils.day import today_for, today_iso, zone_now

logger = logging.getLogger(__name__)

# OAuth configuration
OURA_AUTH_URL = "https://cloud.ouraring.com/oauth/authorize"
OURA_TOKEN_URL = "https://api.ouraring.com/oauth/token"

# Every scope Oura offers. The docs list eight (email, personal, daily,
# heartrate, workout, tag, session, spo2); `heart_health` is a ninth that the
# docs page doesn't mention but the API names explicitly — asking for
# daily_cardiovascular_age without it returns
# "Token is not authorized access heart_health scope".
#
# Ask for all of them: a scope grant is fixed at authorisation, so anything
# omitted here means reconnecting the ring later to get it, and the failure
# mode is silent — the sync succeeds and one collection stays empty.
OURA_SCOPES = "email personal daily heartrate workout tag session spo2 heart_health"
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")

# Sync status per person — shared tracker: atomic claim, stall detection,
# step/steps (utils/sync_status.py).
from ..utils.sync_status import SyncTracker
from ..services import db_context
from ..services import device_connect as dc
from ..services import zone2 as _zone2
from ..services.device_sync import run_claimed_sync, sync_state as _sync_state

_tracker = SyncTracker("Oura")


def _get_sync_status(user_id: int) -> dict:
    """Get sync status for a specific user."""
    return _tracker.get(user_id)


def _set_sync_status(user_id: int, status: dict):
    """Set sync status for a specific user."""
    _tracker.set(user_id, **status)


def _store_oauth_state(state: str, user_id: int, return_to: Optional[str] = None, native: bool = False):
    """Store OAuth state, bound to the person who started it and where from."""
    dc.store_state(state, "oura", user_id, return_to=return_to, native=native)


def _peek_native_state(state: Optional[str]) -> bool:
    """Whether `state` is an unexpired connect started from the iOS app.
    Fails closed: anything unreadable is not native."""
    if not state:
        return False
    try:
        with db_context.auth_bound(key=("oauth_states", state), source="presented"), get_db_context() as conn:
            row = conn.execute("SELECT native FROM oauth_states WHERE state = ? AND flow = 'oura'",
                               (state,)).fetchone()
        return bool(row and row["native"])
    except Exception:
        return False


router = APIRouter(prefix="/api/oura", tags=["oura"])


class OuraSummary(BaseModel):
    total_days: int
    first_date: Optional[str]
    last_date: Optional[str]
    avg_sleep_score: Optional[float]
    avg_activity_score: Optional[float]
    avg_readiness_score: Optional[float]
    avg_steps: Optional[int]
    avg_active_calories: Optional[int]
    total_heart_rate_records: int
    avg_stress_high: Optional[float] = None
    avg_recovery_high: Optional[float] = None
    avg_spo2: Optional[float] = None
    avg_bdi: Optional[float] = None


@router.get("/summary", response_model=OuraSummary)
def get_oura_summary(days: Optional[int] = Query(default=None, le=9999), user: User = Depends(require_auth)):
    """Get Oura data summary statistics. If days is provided, only include data from the last N days."""
    with get_db_context() as conn:
        owner_id = user.user_id

        # Build date filter
        date_filter = ""
        date_params: list = []
        if days is not None:
            start_date = (today_for(conn, user.user_id) - timedelta(days=days)).isoformat()
            date_filter = " AND day >= ?"
            date_params = [start_date]

        sleep_stats = conn.execute(
            "SELECT COUNT(*) AS total_days, MIN(day) AS first_date, MAX(day) AS last_date, "
            "AVG(score) AS avg_sleep "
            "FROM oura_daily_sleep WHERE user_id = ?" + date_filter,
            (owner_id, *date_params),
        ).fetchone()

        total_days = (sleep_stats["total_days"] or 0) if sleep_stats else 0
        if total_days == 0:
            return {
                "total_days": 0, "first_date": None, "last_date": None,
                "avg_sleep_score": None, "avg_activity_score": None, "avg_readiness_score": None,
                "avg_steps": None, "avg_active_calories": None, "total_heart_rate_records": 0,
                "avg_stress_high": None, "avg_recovery_high": None,
                "avg_spo2": None, "avg_bdi": None,
            }

        # Single combined aggregate across the remaining 5 Oura tables (12 -> 2 RTTs, HUD-524).
        # Ungrouped aggregate subqueries always return exactly 1 row, so CROSS JOIN is safe
        # even when any individual table is empty.
        p = (owner_id, *date_params)
        agg = conn.execute(
            f"""
            SELECT a.avg_activity, a.avg_steps, a.avg_active_calories,
                   r.avg_readiness,
                   hr.hr_count,
                   st.avg_stress, st.avg_recovery,
                   sp.avg_spo2, sp.avg_bdi
            FROM (
                SELECT AVG(score) AS avg_activity,
                       AVG(steps) AS avg_steps,
                       AVG(active_calories) AS avg_active_calories
                FROM oura_daily_activity WHERE user_id = ?{date_filter}
            ) a
            CROSS JOIN (
                SELECT AVG(score) AS avg_readiness
                FROM oura_daily_readiness WHERE user_id = ?{date_filter}
            ) r
            CROSS JOIN (
                SELECT COUNT(*) AS hr_count
                FROM oura_heart_rate WHERE user_id = ?{date_filter}
            ) hr
            CROSS JOIN (
                SELECT AVG(stress_high) AS avg_stress,
                       AVG(recovery_high) AS avg_recovery
                FROM oura_daily_stress WHERE user_id = ?{date_filter}
            ) st
            CROSS JOIN (
                SELECT AVG(spo2_day_avg) AS avg_spo2,
                       AVG(bdi_day_avg) AS avg_bdi
                FROM (
                    SELECT AVG(spo2_average) AS spo2_day_avg,
                           AVG(breathing_disturbance_index) AS bdi_day_avg
                    FROM oura_daily_spo2
                    WHERE user_id = ?{date_filter}
                    GROUP BY day
                ) d
            ) sp
            """,
            p * 5,
        ).fetchone()

        avg_sleep = sleep_stats["avg_sleep"]
        avg_activity = agg["avg_activity"]
        avg_readiness = agg["avg_readiness"]
        avg_steps = agg["avg_steps"]
        avg_active_calories = agg["avg_active_calories"]
        hr_count = agg["hr_count"] or 0
        avg_stress = agg["avg_stress"]
        avg_recovery = agg["avg_recovery"]
        avg_spo2 = agg["avg_spo2"]
        avg_bdi = agg["avg_bdi"]

        return {
            "total_days": total_days,
            "first_date": sleep_stats["first_date"],
            "last_date": sleep_stats["last_date"],
            "avg_sleep_score": round(avg_sleep, 1) if avg_sleep else None,
            "avg_activity_score": round(avg_activity, 1) if avg_activity else None,
            "avg_readiness_score": round(avg_readiness, 1) if avg_readiness else None,
            "avg_steps": int(avg_steps) if avg_steps else None,
            "avg_active_calories": int(avg_active_calories) if avg_active_calories else None,
            "total_heart_rate_records": hr_count,
            "avg_stress_high": round(avg_stress, 1) if avg_stress else None,
            "avg_recovery_high": round(avg_recovery, 1) if avg_recovery else None,
            "avg_spo2": round(avg_spo2, 1) if avg_spo2 is not None else None,
            "avg_bdi": round(avg_bdi, 1) if avg_bdi is not None else None,
        }


@router.get("/widget")
def get_oura_widget(user: User = Depends(require_auth)):
    """Compact recovery payload for the home-screen widget: the most recent
    night's sleep score, readiness score, resting heart rate and HRV, plus the
    prior day's values so the widget can show trend arrows. One light call."""
    with get_db_context() as conn:
        owner_id = user.user_id

        # Fetch the 2 most recent days and all 4 metrics in a single query (7 -> 1 RTT, HUD-524).
        rows = conn.execute(
            """
            WITH recent_days AS (
                SELECT day FROM (
                    SELECT day FROM oura_daily_sleep WHERE user_id = ? AND score IS NOT NULL
                    UNION SELECT day FROM oura_daily_readiness WHERE user_id = ? AND score IS NOT NULL
                    UNION SELECT day FROM oura_sleep_sessions WHERE user_id = ?
                ) d
                ORDER BY day DESC
                LIMIT 2
            )
            SELECT
                rd.day,
                (SELECT s.score FROM oura_daily_sleep s
                 WHERE s.day = rd.day AND s.user_id = ? LIMIT 1) AS sleep_score,
                (SELECT r.score FROM oura_daily_readiness r
                 WHERE r.day = rd.day AND r.user_id = ? LIMIT 1) AS readiness_score,
                ss.lowest_heart_rate,
                ss.average_hrv
            FROM recent_days rd
            LEFT JOIN LATERAL (
                SELECT lowest_heart_rate, average_hrv
                FROM oura_sleep_sessions
                WHERE day = rd.day AND user_id = ?
                ORDER BY (type = 'long_sleep') DESC, total_sleep_duration DESC
                LIMIT 1
            ) ss ON TRUE
            ORDER BY rd.day DESC
            """,
            (owner_id,) * 6,
        ).fetchall()

        if not rows:
            return {"day": None, "sleep_score": None, "readiness_score": None,
                    "resting_heart_rate": None, "hrv": None, "prev": None}

        def _fmt(row) -> dict:
            rhr = row["lowest_heart_rate"]
            hrv = row["average_hrv"]
            return {
                "day": row["day"],
                "sleep_score": row["sleep_score"],
                "readiness_score": row["readiness_score"],
                "resting_heart_rate": int(rhr) if rhr is not None else None,
                "hrv": round(hrv) if hrv is not None else None,
            }

        latest = _fmt(rows[0])
        prev = _fmt(rows[1]) if len(rows) > 1 else None
        return {**latest, "prev": prev}


@router.get("/sleep")
def get_sleep_data(start_date: Optional[str] = None, end_date: Optional[str] = None,
                   days: int = Query(default=30, le=9999), user: User = Depends(require_auth)):
    """Get daily sleep data."""
    with get_db_context() as conn:
        if not end_date:
            end_date = today_iso(conn, user.user_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()
        results = conn.execute("""
            SELECT id, day, score, contributors_deep_sleep, contributors_efficiency,
                   contributors_latency, contributors_rem_sleep, contributors_restfulness,
                   contributors_timing, contributors_total_sleep
            FROM oura_daily_sleep WHERE day >= ? AND day <= ? AND user_id = ?
            ORDER BY day DESC
        """, (start_date, end_date, user.user_id)).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/activity")
def get_activity_data(start_date: Optional[str] = None, end_date: Optional[str] = None,
                      days: int = Query(default=30, le=9999), user: User = Depends(require_auth)):
    """Get daily activity data."""
    with get_db_context() as conn:
        if not end_date:
            end_date = today_iso(conn, user.user_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()
        results = conn.execute("""
            SELECT id, day, score, active_calories, steps, total_calories,
                   high_activity_time, medium_activity_time, low_activity_time,
                   sedentary_time, equivalent_walking_distance
            FROM oura_daily_activity WHERE day >= ? AND day <= ? AND user_id = ?
            ORDER BY day DESC
        """, (start_date, end_date, user.user_id)).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/readiness")
def get_readiness_data(start_date: Optional[str] = None, end_date: Optional[str] = None,
                       days: int = Query(default=30, le=9999), user: User = Depends(require_auth)):
    """Get daily readiness data."""
    with get_db_context() as conn:
        if not end_date:
            end_date = today_iso(conn, user.user_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()
        results = conn.execute("""
            SELECT id, day, score, temperature_deviation, temperature_trend_deviation,
                   contributors_activity_balance, contributors_body_temperature,
                   contributors_hrv_balance, contributors_previous_day_activity,
                   contributors_previous_night, contributors_recovery_index,
                   contributors_resting_heart_rate, contributors_sleep_balance
            FROM oura_daily_readiness WHERE day >= ? AND day <= ? AND user_id = ?
            ORDER BY day DESC
        """, (start_date, end_date, user.user_id)).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/stress")
def get_stress_data(start_date: Optional[str] = None, end_date: Optional[str] = None,
                    days: int = Query(default=30, le=9999), user: User = Depends(require_auth)):
    """Get daily stress data."""
    with get_db_context() as conn:
        if not end_date:
            end_date = today_iso(conn, user.user_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()
        results = conn.execute("""
            SELECT id, day, stress_high, recovery_high, day_summary
            FROM oura_daily_stress WHERE day >= ? AND day <= ? AND user_id = ?
            ORDER BY day DESC
        """, (start_date, end_date, user.user_id)).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/spo2")
def get_spo2_data(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    days: int = Query(default=30, ge=1, le=9999),
    user: User = Depends(require_auth),
):
    """Get daily overnight peripheral blood oxygen (SpO2 %) and Oura's
    proprietary breathing disturbance index (0–100, unitless)."""
    with get_db_context() as conn:
        if end_date is not None:
            try:
                end_d = date.fromisoformat(end_date)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid end_date format; expected YYYY-MM-DD")
            end_date = end_d.isoformat()
        else:
            end_d = today_for(conn, user.user_id)
            end_date = end_d.isoformat()

        if start_date is not None:
            try:
                start_date = date.fromisoformat(start_date).isoformat()
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid start_date format; expected YYYY-MM-DD")
        else:
            start_date = (end_d - timedelta(days=days)).isoformat()

        rows = conn.execute("""
            SELECT day,
                   AVG(spo2_average) AS spo2_average,
                   AVG(breathing_disturbance_index) AS breathing_disturbance_index
            FROM oura_daily_spo2
            WHERE day >= ? AND day <= ? AND user_id = ?
            GROUP BY day
            ORDER BY day ASC
        """, (start_date, end_date, user.user_id)).fetchall()

        raw_spo2: list[float] = []
        raw_bdi: list[float] = []
        series = []
        for r in rows:
            s_val = float(r["spo2_average"]) if r["spo2_average"] is not None else None
            b_val = float(r["breathing_disturbance_index"]) if r["breathing_disturbance_index"] is not None else None
            if s_val is not None:
                raw_spo2.append(s_val)
            if b_val is not None:
                raw_bdi.append(b_val)
            series.append({
                "day": str(r["day"])[:10],
                "spo2_average": round(s_val, 1) if s_val is not None else None,
                "breathing_disturbance_index": round(b_val, 1) if b_val is not None else None,
            })

        return {
            "data": series,
            "total": len(series),
            "latest": series[-1] if series else None,
            "avg_spo2": round(sum(raw_spo2) / len(raw_spo2), 1) if raw_spo2 else None,
            "min_spo2": round(min(raw_spo2), 1) if raw_spo2 else None,
            "avg_bdi": round(sum(raw_bdi) / len(raw_bdi), 1) if raw_bdi else None,
            "max_bdi": round(max(raw_bdi), 1) if raw_bdi else None,
        }


@router.get("/heart-rate")
def get_heart_rate_data(date_param: str = Query(alias="date"), user: User = Depends(require_auth)):
    """Get heart rate data for a specific day."""
    with get_db_context() as conn:
        results = conn.execute("""
            SELECT timestamp, bpm, source FROM oura_heart_rate
            WHERE day = ? AND user_id = ? ORDER BY timestamp
        """, (date_param, user.user_id)).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/workouts")
def get_workouts(start_date: Optional[str] = None, end_date: Optional[str] = None,
                 days: int = Query(default=30, le=9999), activity: Optional[str] = None,
                 user: User = Depends(require_auth)):
    """Get workout data."""
    with get_db_context() as conn:
        if not end_date:
            end_date = today_iso(conn, user.user_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()
        query = """
            SELECT id, day, activity, start_datetime, end_datetime, duration, distance,
                   calories, average_heart_rate, max_heart_rate, source, intensity, label
            FROM oura_workouts WHERE day >= ? AND day <= ? AND user_id = ?
        """
        params = [start_date, end_date, user.user_id]
        if activity:
            query += " AND activity = ?"
            params.append(activity)
        query += " ORDER BY start_datetime DESC"
        results = conn.execute(query, params).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/workouts/summary")
def get_workouts_summary(days: int = Query(default=30, le=9999), user: User = Depends(require_auth)):
    """Get workout summary stats."""
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()
        totals = conn.execute("""
            SELECT COUNT(*) as count, SUM(duration) as total_duration,
                   SUM(calories) as total_calories, SUM(distance) as total_distance
            FROM oura_workouts WHERE day >= ? AND day <= ? AND user_id = ?
        """, (start_date, end_date, user.user_id)).fetchone()
        by_activity = conn.execute("""
            SELECT activity, COUNT(*) as count, SUM(duration) as total_duration, AVG(average_heart_rate) as avg_hr
            FROM oura_workouts WHERE day >= ? AND day <= ? AND activity IS NOT NULL AND user_id = ?
            GROUP BY activity ORDER BY count DESC
        """, (start_date, end_date, user.user_id)).fetchall()
        return {
            "total_workouts": totals['count'],
            "total_duration_seconds": totals['total_duration'],
            "total_calories": totals['total_calories'],
            "total_distance_meters": totals['total_distance'],
            "by_activity": [dict(r) for r in by_activity],
        }


AGGREGATION_PERIODS = {
    'day': {'days': 1, 'sql_group': 'day', 'label': 'day'},
    'week': {'days': 7, 'sql_group': "strftime('%Y-W%W', day)", 'label': 'week'},
    'month': {'days': 30, 'sql_group': "strftime('%Y-%m', day)", 'label': 'month'},
    'quarter': {'days': 91, 'sql_group': "strftime('%Y', day) || '-Q' || ((cast(strftime('%m', day) as integer) - 1) / 3 + 1)", 'label': 'quarter'},
    'semester': {'days': 182, 'sql_group': "strftime('%Y', day) || '-H' || ((cast(strftime('%m', day) as integer) - 1) / 6 + 1)", 'label': 'semester'},
    'year': {'days': 365, 'sql_group': "strftime('%Y', day)", 'label': 'year'},
}


@router.get("/workouts/aggregated")
def get_workouts_aggregated(period: str = Query(default="month"), periods_back: int = Query(default=6, le=100),
                            user: User = Depends(require_auth)):
    """Get aggregated workout data by time period."""
    if period not in AGGREGATION_PERIODS:
        raise HTTPException(status_code=400, detail=f"Invalid period. Valid: {list(AGGREGATION_PERIODS.keys())}")
    with get_db_context() as conn:
        period_config = AGGREGATION_PERIODS[period]
        days = period_config['days'] * periods_back
        group_expr = period_config['sql_group']
        today = today_for(conn, user.user_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()

        period_results = conn.execute(f"""
            SELECT {group_expr} as period, COUNT(*) as workout_count, SUM(duration) as total_duration_seconds,
                   SUM(calories) as total_calories, SUM(distance) as total_distance_meters,
                   AVG(average_heart_rate) as avg_heart_rate, MIN(day) as period_start, MAX(day) as period_end
            FROM oura_workouts WHERE day >= ? AND day <= ? AND user_id = ?
            GROUP BY {group_expr} ORDER BY period DESC
        """, (start_date, end_date, user.user_id)).fetchall()

        activity_results = conn.execute(f"""
            SELECT {group_expr} as period, activity, COUNT(*) as count, SUM(duration) as total_duration, SUM(calories) as total_calories
            FROM oura_workouts WHERE day >= ? AND day <= ? AND activity IS NOT NULL AND user_id = ?
            GROUP BY {group_expr}, activity ORDER BY period DESC, count DESC
        """, (start_date, end_date, user.user_id)).fetchall()

        activity_by_period = {}
        for r in activity_results:
            p = r['period']
            if p not in activity_by_period:
                activity_by_period[p] = []
            activity_by_period[p].append({"activity": r['activity'], "count": r['count'],
                                          "duration_seconds": r['total_duration'], "calories": r['total_calories']})

        periods_data = []
        for r in period_results:
            periods_data.append({
                "period": r['period'], "period_start": r['period_start'], "period_end": r['period_end'],
                "workout_count": r['workout_count'], "total_duration_seconds": r['total_duration_seconds'],
                "total_calories": round(r['total_calories'], 0) if r['total_calories'] else None,
                "total_distance_meters": r['total_distance_meters'],
                "avg_heart_rate": round(r['avg_heart_rate'], 1) if r['avg_heart_rate'] else None,
                "activities": activity_by_period.get(r['period'], [])
            })
        return {"period_type": period, "periods_back": periods_back, "date_range": {"start": start_date, "end": end_date}, "periods": periods_data}


@router.get("/tags")
def get_tags(start_date: Optional[str] = None, end_date: Optional[str] = None,
             days: int = Query(default=30, le=9999), tag_type: Optional[str] = None,
             user: User = Depends(require_auth)):
    """Get tag data."""
    with get_db_context() as conn:
        if not end_date:
            end_date = today_iso(conn, user.user_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()
        query = """
            SELECT id, day, tag_type_code, text, timestamp, start_date, end_date
            FROM oura_tags WHERE day >= ? AND day <= ? AND user_id = ?
        """
        params = [start_date, end_date, user.user_id]
        if tag_type:
            query += " AND tag_type_code = ?"
            params.append(tag_type)
        query += " ORDER BY day DESC"
        results = conn.execute(query, params).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/daily/{day}")
def get_daily_data(day: str, user: User = Depends(require_auth)):
    """Get all data for a specific day."""
    with get_db_context() as conn:
        sleep = conn.execute("SELECT * FROM oura_daily_sleep WHERE day = ? AND user_id = ?", (day, user.user_id)).fetchone()
        activity = conn.execute("SELECT * FROM oura_daily_activity WHERE day = ? AND user_id = ?", (day, user.user_id)).fetchone()
        readiness = conn.execute("SELECT * FROM oura_daily_readiness WHERE day = ? AND user_id = ?", (day, user.user_id)).fetchone()
        sleep_sessions = conn.execute("""
            SELECT id, bedtime_start, bedtime_end, type, total_sleep_duration, awake_time, deep_sleep_duration,
                   light_sleep_duration, rem_sleep_duration, sleep_efficiency, average_heart_rate,
                   lowest_heart_rate, average_hrv, latency
            FROM oura_sleep_sessions WHERE day = ? AND user_id = ?
        """, (day, user.user_id)).fetchall()
        stress = conn.execute("SELECT * FROM oura_daily_stress WHERE day = ? AND user_id = ?", (day, user.user_id)).fetchone()
        spo2 = conn.execute("""
            SELECT day,
                   AVG(spo2_average) AS spo2_average,
                   AVG(breathing_disturbance_index) AS breathing_disturbance_index
            FROM oura_daily_spo2 WHERE day = ? AND user_id = ? GROUP BY day
        """, (day, user.user_id)).fetchone()
        hr_stats = conn.execute("""
            SELECT MIN(bpm) as min_hr, MAX(bpm) as max_hr, AVG(bpm) as avg_hr, COUNT(*) as data_points
            FROM oura_heart_rate WHERE day = ? AND user_id = ?
        """, (day, user.user_id)).fetchone()
        tags = conn.execute("""
            SELECT id, tag_type_code, text, timestamp FROM oura_tags
            WHERE day = ? AND user_id = ?
        """, (day, user.user_id)).fetchall()
        return {
            "day": day, "sleep": dict(sleep) if sleep else None,
            "activity": dict(activity) if activity else None,
            "readiness": dict(readiness) if readiness else None,
            "stress": dict(stress) if stress else None,
            "spo2": {
                "day": str(spo2["day"])[:10],
                "spo2_average": round(float(spo2["spo2_average"]), 1) if spo2["spo2_average"] is not None else None,
                "breathing_disturbance_index": (
                    round(float(spo2["breathing_disturbance_index"]), 1)
                    if spo2["breathing_disturbance_index"] is not None
                    else None
                ),
            } if spo2 else None,
            "sleep_sessions": [dict(s) for s in sleep_sessions],
            "heart_rate_summary": dict(hr_stats) if hr_stats else None,
            "tags": [dict(t) for t in tags],
        }


@router.get("/trends/{metric}")
def get_metric_trend(metric: str, days: int = Query(default=30, le=9999), user: User = Depends(require_auth)):
    """Get trend data for a specific metric."""
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()

        metric_queries = {
            'sleep_score': ('oura_daily_sleep', 'score'),
            'activity_score': ('oura_daily_activity', 'score'),
            'readiness_score': ('oura_daily_readiness', 'score'),
            'steps': ('oura_daily_activity', 'steps'),
            'active_calories': ('oura_daily_activity', 'active_calories'),
            'total_calories': ('oura_daily_activity', 'total_calories'),
            'resting_hr_score': ('oura_daily_readiness', 'contributors_resting_heart_rate'),
            'hrv_balance': ('oura_daily_readiness', 'contributors_hrv_balance'),
            'deep_sleep': ('oura_daily_sleep', 'contributors_deep_sleep'),
            'rem_sleep': ('oura_daily_sleep', 'contributors_rem_sleep'),
            'sleep_efficiency': ('oura_daily_sleep', 'contributors_efficiency'),
            'stress_high': ('oura_daily_stress', 'stress_high'),
            'recovery_high': ('oura_daily_stress', 'recovery_high'),
            'spo2_average': ('oura_daily_spo2', 'spo2_average'),
            'breathing_disturbance_index': ('oura_daily_spo2', 'breathing_disturbance_index'),
        }
        sleep_session_metrics = {'resting_hr': 'average_heart_rate', 'lowest_hr': 'lowest_heart_rate', 'avg_hrv': 'average_hrv'}

        all_metrics = list(metric_queries.keys()) + list(sleep_session_metrics.keys())
        if metric not in all_metrics:
            raise HTTPException(status_code=400, detail=f"Unknown metric: {metric}. Available: {all_metrics}")

        if metric in metric_queries:
            table, column = metric_queries[metric]
            if table == 'oura_daily_spo2':
                results = conn.execute(f"""
                    SELECT day, AVG({column}) as value FROM {table}
                    WHERE day >= ? AND day <= ? AND {column} IS NOT NULL AND user_id = ?
                    GROUP BY day
                    ORDER BY day
                """, (start_date, end_date, user.user_id)).fetchall()
            else:
                results = conn.execute(f"""
                    SELECT day, {column} as value FROM {table}
                    WHERE day >= ? AND day <= ? AND {column} IS NOT NULL AND user_id = ?
                    ORDER BY day
                """, (start_date, end_date, user.user_id)).fetchall()
        else:
            column = sleep_session_metrics[metric]
            results = conn.execute(f"""
                SELECT day, {column} as value FROM oura_sleep_sessions
                WHERE day >= ? AND day <= ? AND {column} IS NOT NULL AND type = 'long_sleep' AND user_id = ?
                ORDER BY day
            """, (start_date, end_date, user.user_id)).fetchall()

        return {"metric": metric, "data": [{"day": r['day'], "value": r['value']} for r in results], "total": len(results)}


@router.get("/scores")
def get_all_scores(days: int = Query(default=7, le=9999), user: User = Depends(require_auth)):
    """Get sleep, activity, and readiness scores together."""
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()
        # total_sleep_duration / average_hrv come from the night's main sleep
        # session, not a sum over the day: a nap would inflate the duration
        # while the sleep score beside it still describes only the long sleep.
        # Same ordering rule as /daily — prefer long_sleep, then the longest.
        results = conn.execute("""
            SELECT COALESCE(s.day, a.day, r.day) as day, s.score as sleep_score, a.score as activity_score,
                   r.score as readiness_score, a.steps, a.active_calories,
                   st.stress_high, st.recovery_high, st.day_summary as stress_summary,
                   (SELECT ss.total_sleep_duration FROM oura_sleep_sessions ss
                     WHERE ss.user_id = s.user_id AND ss.day = s.day
                     ORDER BY (ss.type = 'long_sleep') DESC, ss.total_sleep_duration DESC
                     LIMIT 1) as total_sleep_duration,
                   (SELECT ss.average_hrv FROM oura_sleep_sessions ss
                     WHERE ss.user_id = s.user_id AND ss.day = s.day
                     ORDER BY (ss.type = 'long_sleep') DESC, ss.total_sleep_duration DESC
                     LIMIT 1) as average_hrv
            FROM oura_daily_sleep s
            LEFT JOIN oura_daily_activity a ON s.day = a.day AND a.user_id = s.user_id
            LEFT JOIN oura_daily_readiness r ON s.day = r.day AND r.user_id = s.user_id
            LEFT JOIN oura_daily_stress st ON s.day = st.day AND st.user_id = s.user_id
            WHERE s.user_id = ? AND s.day >= ? AND s.day <= ? ORDER BY day DESC
        """, (user.user_id, start_date, end_date)).fetchall()
        return {"data": [dict(r) for r in results], "total": len(results)}


# =============================================================================
# OAuth and Sync Endpoints
# =============================================================================

# When a grant has died, the only way to find out is to ask Oura, so this
# endpoint asks — but not on every poll. The frontend re-queries this on a
# timer, and a dead refresh token is dead for good: hammering the token
# endpoint with it teaches us nothing we did not learn the first time.
_REAUTH_RECHECK_SECONDS = 600
_auth_probe: dict[int, tuple[float, Optional[str]]] = {}


def _token_health(row) -> dict:
    """Whether the stored grant can still be used, and how we know.

    `connected` used to mean "a row exists in oauth_tokens", which is a
    different claim and the reason a broken connection looked healthy for a
    day. A green dot and no Connect button meant the only route back to an
    authorisation flow was the Disconnect button — and that deletes every Oura
    row in the database, 1,452 days of sleep and 335,000 heart-rate samples,
    to fix an expired token. Nobody should ever be offered that trade.
    """
    import time
    from datetime import datetime

    health = {
        "expires_at": row["expires_at"],
        "expired": False,
        "needs_reauth": False,
        "auth_error": None,
    }

    expires_at = row["expires_at"]
    if expires_at:
        try:
            parsed = datetime.fromisoformat(str(expires_at))
            health["expired"] = datetime.now() >= parsed
        except (ValueError, TypeError):
            # An unreadable expiry is not a working one.
            health["expired"] = True

    if not health["expired"]:
        return health

    # Expired is normal — an access token lasts a day and the refresh renews
    # it silently. What matters is whether the refresh still works.
    user_id = row["user_id"]
    cached = _auth_probe.get(user_id)
    if cached and time.time() - cached[0] < _REAUTH_RECHECK_SECONDS:
        error = cached[1]
    else:
        error = None
        try:
            from pipeline.oura_client import OuraClient, OuraAuthError
            client = OuraClient(user_id=user_id)
            try:
                # Refreshes and SAVES on success, so a status check that finds
                # a renewable token also renews it. This is the same call the
                # next sync would make.
                client._refresh_access_token()
            except OuraAuthError as e:
                error = str(e)
        except Exception as e:
            logger.warning("oura: could not probe the token: %s", e)
            error = f"Could not reach Oura to check the connection: {e}"
        _auth_probe[user_id] = (time.time(), error)

    if error:
        health["needs_reauth"] = True
        health["auth_error"] = error
    else:
        # The refresh worked, so the row we were handed is stale by a second.
        health["expired"] = False
    return health


@router.get("/auth/status")
def get_auth_status(user: User = Depends(require_auth)):
    """Check if Oura is connected and get connection details."""
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT user_id, access_token, expires_at, scope, updated_at "
            "FROM oauth_tokens WHERE service = 'oura' AND user_id = ?",
            (user.user_id,)
        ).fetchone()
        has_credentials = bool(os.getenv("OURA_CLIENT_ID") and os.getenv("OURA_CLIENT_SECRET"))
        if not row or not row["access_token"]:
            return {"connected": False, "has_token": False, "expired": False,
                    "needs_reauth": False, "auth_error": None,
                    "has_credentials": has_credentials}

        health = _token_health(row)
        sync_state = conn.execute(
            "SELECT data_type, last_sync_date, last_sync_time, total_records "
            "FROM oura_sync_state WHERE user_id = ?", (user.user_id,)).fetchall()
        sync_state = [dict(s) for s in sync_state] if sync_state else []
        # The most recent sync of anything, which is what "when did this last
        # work" means to the person reading it.
        last_sync = max((s["last_sync_time"] for s in sync_state
                         if s.get("last_sync_time")), default=None)

        return {
            # A live grant, or one that can still be renewed.
            "connected": not health["needs_reauth"],
            "has_token": True,
            "has_credentials": has_credentials,
            "last_token_update": row["updated_at"],
            "scope": row["scope"],
            "last_sync": last_sync,
            "sync_state": sync_state,
            "sync_status": _status_payload(user.user_id),
            **health,
        }


def _authorize_url(user_id: int, return_to: Optional[str], native: bool) -> tuple[str, str]:
    client_id = os.getenv("OURA_CLIENT_ID")
    client_secret = os.getenv("OURA_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(status_code=400, detail="OURA_CLIENT_ID and OURA_CLIENT_SECRET environment variables not set")
    state = secrets.token_urlsafe(32)
    _store_oauth_state(state, user_id, return_to=return_to, native=native)
    redirect_uri = os.getenv("OURA_REDIRECT_URI", "http://localhost:8000/api/oura/auth/callback")
    # `heart_health` gates daily_cardiovascular_age. Without it that collection
    # answers 401 "Token is not authorized access heart_health scope" while every
    # other collection syncs normally — so the sync reports success and one table
    # silently stays empty. Adding a scope only takes effect on re-authorisation;
    # an existing token keeps whatever it was granted.
    params = {'response_type': 'code', 'client_id': client_id, 'redirect_uri': redirect_uri,
              'scope': OURA_SCOPES, 'state': state}
    return f"{OURA_AUTH_URL}?{urlencode(params)}", state


@router.get("/auth/connect")
def initiate_oauth(user: User = Depends(require_auth), return_to: Optional[str] = Query(default=None)):
    """Start the OAuth flow (web). `return_to` is where to land afterwards —
    one of services/device_connect.RETURN_TO_ALLOWED, else the Oura page."""
    auth_url, state = _authorize_url(user.user_id, return_to, native=False)
    return oauth_binding.bind(RedirectResponse(auth_url), "oura", state)


class ConnectUrlBody(BaseModel):
    return_to: Optional[str] = None


@router.post("/auth/connect-url")
def connect_url(body: ConnectUrlBody = None, user: User = Depends(require_auth)):
    """Start the OAuth flow from the iOS app: the authorize URL to open in the
    system browser. There's no binding cookie there, so the connect is
    finished by the app calling /auth/confirm with the code the callback
    puts in the deep link (services/device_connect.py)."""
    auth_url, _ = _authorize_url(user.user_id, (body.return_to if body else None), native=True)
    return {"authorize_url": auth_url}


class ConfirmBody(BaseModel):
    confirm: str


@router.post("/auth/confirm")
def confirm_connect(body: ConfirmBody, user: User = Depends(require_auth)):
    """Finish an app-started connect. 404 for a wrong, stale or someone
    else's code; 409 already_linked."""
    payload = dc.take_pending("oura", user.user_id, body.confirm)
    if not payload:
        dc.track(user.user_id, "device_connect_refused", device="oura", reason="confirm_failed")
        raise HTTPException(status_code=404, detail="That Oura connection request expired. Connect again.")
    try:
        _finish_connect(user.user_id, payload["token_data"], payload.get("oura_id"))
    except dc.AlreadyLinked:
        raise HTTPException(status_code=409, detail="already_linked")
    return {"connected": True, "sync": _status_payload(user.user_id)}


def _oura_account_id(access_token: str) -> Optional[str]:
    try:
        info = requests.get("https://api.ouraring.com/v2/usercollection/personal_info",
                            headers={"Authorization": f"Bearer {access_token}"}, timeout=20)
        if info.status_code == 200:
            return str((info.json() or {}).get("id") or "") or None
    except requests.RequestException:
        pass
    return None


def _finish_connect(owner_id: int, token_data: dict, oura_id: Optional[str]) -> None:
    """Store the grant and start the first sync. Raises dc.AlreadyLinked —
    with nothing stored — if another person holds this Oura account.

    One Oura account, one Autome account: Oura's records are keyed on Oura's
    ids, so a second account on the same ring syncs the first person's data
    into itself (Oct 9 2026: a test account connected the user's ring). The
    mapping is claimed in the same transaction as the token, on a UNIQUE
    index, so two connects racing can't both win. If the account id couldn't
    be learned here, the sync learns and claims it before writing anything.
    """
    from datetime import datetime, timedelta as td
    expires_at = None
    if 'expires_in' in token_data:
        expires_at = datetime.now() + td(seconds=token_data['expires_in'])
    with get_db_context() as conn:
        first_time = not conn.execute(
            "SELECT 1 FROM oura_daily_sleep WHERE user_id = ? LIMIT 1", (owner_id,)).fetchone()
        if oura_id:
            try:
                dc.claim_account(conn, "oura", owner_id, oura_id)
            except dc.AlreadyLinked:
                conn.rollback()
                dc.track(owner_id, "device_connect_refused", device="oura", reason="already_linked")
                raise
        conn.execute("""
            INSERT OR REPLACE INTO oauth_tokens
            (user_id, service, access_token, refresh_token, token_type, expires_at, scope, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (owner_id, 'oura', token_data['access_token'], token_data.get('refresh_token'),
              token_data.get('token_type', 'Bearer'), expires_at.isoformat() if expires_at else None,
              token_data.get('scope', ''), datetime.now().isoformat()))
        # The old grant may have lacked a scope this one has, and what it was
        # refused is recorded as loaded.
        from pipeline.oura_client import reset_scope_gated_history
        reset_scope_gated_history(conn, owner_id)
        conn.commit()
    _auth_probe.pop(owner_id, None)
    dc.track(owner_id, "device_connected", device="oura", first_time=bool(first_time))

    # Start the first sync now, before the redirect, so the page lands on a
    # sync already running. The account mapping rides along in the thread:
    # it calls Oura too, and the redirect shouldn't wait on it.
    if _tracker.claim(owner_id, first_sync=bool(first_time), progress="Connecting to Oura…"):
        def first_sync():
            try:
                # Learn their Oura user id, so webhook events route to them.
                # The subscriptions themselves are the app's, not per person.
                _record_oura_account(owner_id)
            except Exception as e:
                logger.warning("oura: account mapping failed (non-fatal): %s", e)
            _run_sync(owner_id, None, False)
        db_context.spawn(first_sync, as_user_id=owner_id, name=f"oura-first-sync-{owner_id}")


@router.get("/auth/callback")
def oauth_callback(request: Request, code: str = None, state: str = None, error: str = None):
    """Handle OAuth callback from Oura.

    Lands on /<return_to>?connected=oura, or ?error=<code>&device=oura with
    an allowlisted code; an app-started connect lands on
    fulldna://<path>?device=oura&confirm=<code> instead (see /auth/confirm).
    """
    native = _peek_native_state(state)
    if error:
        # Oura's own ?error= is never reflected: access_denied or provider_error.
        info = dc.consume_state(state, "oura") if (native or oauth_binding.matches(request, "oura", state)) else None
        code_ = dc.provider_error_code(error)
        if info:
            dc.track(info["user_id"], "device_connect_refused", device="oura", reason=code_)
        return oauth_binding.clear(RedirectResponse(dc.landing_url(
            "oura", info and info["return_to"], native=native, error=code_)), "oura")
    # Only the browser that started this connect may finish it (utils/
    # oauth_binding.py) — a forwarded authorize link arrives without the
    # cookie. An app-started connect has no cookie; it's bound by /auth/confirm.
    if not state or (not native and not oauth_binding.matches(request, "oura", state)):
        return RedirectResponse(dc.landing_url("oura", error="invalid_state"))
    info = dc.consume_state(state, "oura")
    if not info:
        return RedirectResponse(dc.landing_url("oura", native=native, error="invalid_state"))
    owner_id, return_to = info["user_id"], info["return_to"]

    def land(**kw):
        return oauth_binding.clear(RedirectResponse(dc.landing_url("oura", return_to, native=native, **kw)), "oura")

    if not code:
        return land(error="no_code")
    response = requests.post(OURA_TOKEN_URL, timeout=20, data={
        'grant_type': 'authorization_code', 'code': code,
        'redirect_uri': os.getenv("OURA_REDIRECT_URI", "http://localhost:8000/api/oura/auth/callback"),
        'client_id': os.getenv("OURA_CLIENT_ID"), 'client_secret': os.getenv("OURA_CLIENT_SECRET"),
    })
    if response.status_code != 200:
        dc.track(owner_id, "device_connect_refused", device="oura", reason="token_exchange_failed")
        return land(error="token_exchange_failed")
    token_data = response.json()
    oura_id = _oura_account_id(token_data['access_token'])

    if native:
        confirm = dc.hold_pending("oura", owner_id, {"token_data": token_data, "oura_id": oura_id})
        return land(confirm=confirm)
    try:
        _finish_connect(owner_id, token_data, oura_id)
    except dc.AlreadyLinked:
        logger.warning("oura: user %s tried to connect an Oura account another person holds", owner_id)
        return land(error="already_linked")
    return land(connected=True)


@router.post("/auth/disconnect")
def disconnect_oura(user: User = Depends(require_auth)):
    """Disconnect Oura by removing stored tokens and all Oura data."""
    with get_db_context() as conn:
        conn.execute("DELETE FROM oauth_tokens WHERE service = 'oura' AND user_id = ?", (user.user_id,))
        # Every Oura table, and the account mapping — a mapping left behind
        # made the next person to connect that ring look "already linked".
        oura_tables = ['oura_daily_sleep', 'oura_daily_activity', 'oura_daily_readiness',
                       'oura_daily_stress', 'oura_daily_spo2', 'oura_heart_rate', 'oura_sleep_sessions',
                       'oura_workouts', 'oura_tags', 'oura_daily_cardiovascular_age',
                       'oura_vo2_max', 'oura_sync_state', 'oura_webhook_subscriptions', 'oura_accounts']
        for table in oura_tables:
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user.user_id,))
        conn.commit()
    return {"success": True, "message": "Oura disconnected and all data removed"}


def _ensure_account(user_id: int) -> Optional[str]:
    """Before writing anything: this person must hold the Oura account the
    token belongs to. Learns and claims the mapping if the connect couldn't.
    Returns a problem to show, or None."""
    with get_db_context() as conn:
        if dc.has_mapping(conn, "oura", user_id):
            return None
        row = conn.execute("SELECT access_token FROM oauth_tokens WHERE service = 'oura' AND user_id = ?",
                           (user_id,)).fetchone()
    if not row or not row["access_token"]:
        return "Oura isn't connected. Connect Oura."
    oura_id = _oura_account_id(row["access_token"])
    if not oura_id:
        return "Couldn't confirm which Oura account this is. Sync again in a minute."
    with get_db_context() as conn:
        try:
            dc.claim_account(conn, "oura", user_id, oura_id)
            conn.commit()
            return None
        except dc.AlreadyLinked:
            conn.execute("DELETE FROM oauth_tokens WHERE service = 'oura' AND user_id = ?", (user_id,))
            conn.commit()
    dc.track(user_id, "device_connect_refused", device="oura", reason="already_linked")
    return "That Oura account is already connected to another Autome account."


def _run_sync_inner(user_id: int, days: int = None, full_sync: bool = False):
    """Background sync for one person. The caller has claimed _tracker."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent.parent.parent))
    from pipeline.oura_client import sync_oura_data, history_complete, TokenRefreshError
    run_claimed_sync("oura", _tracker, user_id, sync_oura_data, history_complete,
                     days=days, full_sync=full_sync, ensure_account=_ensure_account,
                     refresh_error_types=(TokenRefreshError,), connecting="Connecting to Oura…")


def _start_sync(user_id: int, days: int = None, full_sync: bool = False,
                background_tasks: Optional[BackgroundTasks] = None) -> bool:
    """Claim and start a sync; False if one is already running."""
    if not _tracker.claim(user_id, progress="Connecting to Oura…"):
        return False
    if background_tasks is not None:
        background_tasks.add_task(_run_sync, user_id, days, full_sync)
    else:
        db_context.spawn(_run_sync, user_id, days, full_sync, as_user_id=user_id)
    return True


def _status_payload(user_id: int) -> dict:
    """The in-memory status plus what survives a reload: `state` is running |
    complete | interrupted | failed | idle, and history_complete whether
    every collection's history is in."""
    from pipeline.oura_client import history_complete
    st = _tracker.get(user_id)
    with get_db_context() as conn:
        connected = bool(conn.execute(
            "SELECT 1 FROM oauth_tokens WHERE service = 'oura' AND user_id = ?", (user_id,)).fetchone())
    done = history_complete(user_id) if connected else False
    return {**st, "state": _sync_state(st, connected, done), "history_complete": done}


def _run_sync(user_id: int, days: int = None, full_sync: bool = False):
    """The sync, then the prior-versus-phenotype stage: the observed side
    (resting heart rate, weight, blood pressure) has changed."""
    try:
        return _run_sync_inner(user_id, days, full_sync)
    finally:
        try:
            from ..database import get_db_context
            from ..services.prior_phenotype import run_stage
            with get_db_context() as conn:
                run_stage(conn, user_id)
        except Exception as e:
            # Non-critical; the stage also runs on demand. Logged, not dropped (HUD-492).
            logger.warning("oura: prior-phenotype stage skipped for user %s (%s)",
                           user_id, type(e).__name__)

@router.post("/sync")
def trigger_sync(background_tasks: BackgroundTasks, days: int = Query(default=None),
                 full: bool = Query(default=False), user: User = Depends(require_auth)):
    """Trigger a data sync from Oura API."""
    with get_db_context() as conn:
        row = conn.execute("SELECT access_token FROM oauth_tokens WHERE service = 'oura' AND user_id = ?", (user.user_id,)).fetchone()
        if not row or not row.get('access_token'):
            raise HTTPException(status_code=401, detail="Oura not connected. Please connect first.")
    if not _start_sync(user.user_id, days, full, background_tasks):
        raise HTTPException(status_code=409, detail="Sync already in progress")
    return {"message": "Sync started", "mode": "full" if full else f"last {days} days" if days else "incremental"}


@router.get("/sync/status")
def get_sync_status(user: User = Depends(require_auth)):
    """Sync status: running, progress, step/steps, error, last_sync,
    first_sync, plus the durable `state` and `history_complete`."""
    return _status_payload(user.user_id)


@router.post("/sync/auto")
def auto_sync(background_tasks: BackgroundTasks, user: User = Depends(require_auth)):
    """Automatically sync if data is stale."""
    from datetime import datetime
    status = _get_sync_status(user.user_id)
    if status.get("running"):
        return {"triggered": False, "reason": "sync_in_progress", "status": status}

    with get_db_context() as conn:
        row = conn.execute("SELECT access_token FROM oauth_tokens WHERE service = 'oura' AND user_id = ?", (user.user_id,)).fetchone()
        if not row or not row.get('access_token'):
            return {"triggered": False, "reason": "not_connected"}

        sync_state = conn.execute("SELECT MAX(last_sync_time) as last_sync FROM oura_sync_state WHERE user_id = ?", (user.user_id,)).fetchone()
        last_sync = sync_state['last_sync'] if sync_state else None
        hours_since_sync = None

        if last_sync:
            try:
                last_sync_dt = datetime.fromisoformat(last_sync.replace('Z', '+00:00'))
                hours_since_sync = (datetime.now(last_sync_dt.tzinfo) - last_sync_dt).total_seconds() / 3600
            except:
                hours_since_sync = 999

        SYNC_THRESHOLD_HOURS = 6
        if last_sync is None or hours_since_sync > SYNC_THRESHOLD_HOURS:
            # Incremental per collection; resumes any history that's unfinished.
            if not _start_sync(user.user_id, None, False, background_tasks):
                return {"triggered": False, "reason": "sync_in_progress", "status": _get_sync_status(user.user_id)}
            return {"triggered": True, "reason": "data_stale", "hours_since_sync": hours_since_sync}

        return {"triggered": False, "reason": "data_fresh", "hours_since_sync": round(hours_since_sync, 1) if hours_since_sync else None, "threshold_hours": SYNC_THRESHOLD_HOURS}


# =============================================================================
# Webhook Endpoints
# =============================================================================

# Subscriptions are app-level and live in services/oura_webhooks.py (HUD-58).
from ..services import oura_webhooks  # noqa: E402


def _record_oura_account(user_id: int) -> None:
    """Learn Oura's own id for this person, so their events can be routed.

    Called at registration because that is the moment we hold their token and
    know they want webhooks. Best-effort: failing to learn it costs routing,
    not the subscription.
    """
    try:
        with get_db_context() as conn:
            row = conn.execute(
                "SELECT access_token FROM oauth_tokens "
                "WHERE service = 'oura' AND user_id = ?", (user_id,)
            ).fetchone()
        if not row or not row["access_token"]:
            return
        r = requests.get("https://api.ouraring.com/v2/usercollection/personal_info",
                         headers={"Authorization": f"Bearer {row['access_token']}"},
                         timeout=20)
        if r.status_code != 200:
            logger.warning("oura: personal_info %s for user %s", r.status_code, user_id)
            return
        oura_id = (r.json() or {}).get("id")
        if not oura_id:
            return
        with get_db_context() as conn:
            try:
                dc.claim_account(conn, "oura", user_id, str(oura_id))
                conn.commit()
            except dc.AlreadyLinked:
                # ON CONFLICT (user_id) used to die here on the oura_user_id
                # unique index; another person holding the account is a refusal,
                # handled by the sync (_ensure_account), not a crash.
                conn.rollback()
                logger.warning("oura: user %s's Oura account is held by another person", user_id)
                return
        logger.info("oura: mapped account for user %s", user_id)
    except Exception:
        logger.exception("oura: could not record the account id for user %s", user_id)


def _run_targeted_sync(user_id: int, data_type: str):
    """Run a targeted sync for a specific data type (called from webhook)."""
    from datetime import datetime
    import sys
    from pathlib import Path
    backend_dir = Path(__file__).parent.parent.parent
    sys.path.insert(0, str(backend_dir))
    from pipeline.oura_client import (
        OuraAPIError, OuraClient, is_transient, _upsert_daily_sleep, _upsert_daily_activity,
        _upsert_daily_readiness, _upsert_daily_stress, _upsert_daily_spo2,
        _upsert_workout, _upsert_sleep_session, _upsert_tag,
        existing_oura_workout_ids, oura_workout_refresh_entry,
    )
    from pipeline.database import get_connection

    try:
        client = OuraClient(user_id=user_id)
        if not client.is_authenticated():
            return

        # Not a day boundary: this is the window handed to Oura's API on a
        # webhook, with slack on both sides (Oura's end_date is exclusive, and
        # users east of UTC can already have day = server_today + 1).
        # It also runs outside a request, on the pipeline connection, so there
        # is no user session to resolve a zone against.
        end_date = (datetime.now().date() + timedelta(days=2)).isoformat()
        start_date = (datetime.now().date() - timedelta(days=2)).isoformat()

        new_workouts: list[dict] = []
        db_conn = get_connection()
        try:
            if data_type == 'daily_sleep':
                for item in client.get_daily_sleep(start_date, end_date):
                    _upsert_daily_sleep(db_conn, item, user_id)
            elif data_type == 'daily_activity':
                for item in client.get_daily_activity(start_date, end_date):
                    _upsert_daily_activity(db_conn, item, user_id)
            elif data_type == 'daily_readiness':
                for item in client.get_daily_readiness(start_date, end_date):
                    _upsert_daily_readiness(db_conn, item, user_id)
            elif data_type == 'daily_stress':
                for item in client.get_daily_stress(start_date, end_date):
                    _upsert_daily_stress(db_conn, item, user_id)
            elif data_type == 'daily_spo2':
                try:
                    for item in client.get_daily_spo2(start_date, end_date):
                        _upsert_daily_spo2(db_conn, item, user_id)
                except OuraAPIError as e:
                    if not is_transient(e):
                        logger.info("oura: webhook daily_spo2 unavailable (status %s); skipping", e.status)
                        return
                    raise
            elif data_type == 'workout':
                items = list(client.get_workouts(start_date, end_date))
                existing_ids = existing_oura_workout_ids(db_conn, user_id, items)
                for item in items:
                    _upsert_workout(db_conn, item, user_id)
                for item in items:
                    wid = item.get("id") if isinstance(item, dict) else None
                    if wid and str(wid) not in existing_ids:
                        new_workouts.append(oura_workout_refresh_entry(item))
            elif data_type == 'sleep':
                for item in client.get_sleep_sessions(start_date, end_date):
                    _upsert_sleep_session(db_conn, item, user_id)
            elif data_type == 'tag':
                for item in client.get_tags(start_date, end_date):
                    _upsert_tag(db_conn, item, user_id)
            db_conn.commit()
        finally:
            db_conn.close()

        if new_workouts:
            from ..services.fitness_insights_brief import maybe_refresh_fitness_brief_after_workout
            maybe_refresh_fitness_brief_after_workout(
                user_id,
                workouts=new_workouts,
                trigger="oura_webhook",
            )
            from .peloton import maybe_trigger_peloton_sync_for_workouts
            maybe_trigger_peloton_sync_for_workouts(
                user_id,
                workouts=new_workouts,
                trigger="oura_webhook",
            )
    except (db_context.PrincipalChanged, db_context.PrincipalConflict):
        raise
    except Exception as e:
        logger.warning(
            "oura: webhook targeted sync failed for %s (%s, status %s)",
            data_type, type(e).__name__, getattr(e, "status", None),
        )


# Signed deliveries, so the debounce is about load, not abuse: one targeted
# sync per person and data type a minute (a create and an update for the same
# night arrive together).
WEBHOOK_DEBOUNCE_S = 60
_webhook_last: dict[tuple, float] = {}


@router.get("/webhook")
def verify_webhook(verification_token: str = Query(default=None), challenge: str = Query(default=None)):
    """Oura's endpoint check, on create (and possibly renew).

    It sends the verification_token we registered with and a random
    challenge, and wants the challenge back. This used to answer with the
    token, so no subscription could ever complete.
    """
    if not verification_token or not challenge:
        raise HTTPException(status_code=400, detail="missing verification_token or challenge")
    try:
        expected = oura_webhooks.verification_token()
    except oura_webhooks.NotConfigured:
        raise HTTPException(status_code=503, detail="not configured")
    if not secrets.compare_digest(verification_token, expected):
        logger.warning("oura: webhook verification with an unexpected token")
        raise HTTPException(status_code=403, detail="unrecognized verification_token")
    return {"challenge": challenge}


def _webhook_owner(oura_user_id: str | None) -> int | None:
    if not oura_user_id:
        return None
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT user_id FROM oura_accounts WHERE oura_user_id = ?",
            (str(oura_user_id),)
        ).fetchone()
    return row["user_id"] if row else None


@router.post("/webhook")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    """An Oura event: verify Oura signed it, then sync that person's data type.

    Answers fast (Oura wants a 2xx within 10s); the sync runs afterwards.
    """
    import asyncio
    body = await request.body()
    why = oura_webhooks.verify_signature(
        body, request.headers.get("x-oura-signature"), request.headers.get("x-oura-timestamp"))
    if why:
        logger.warning("oura: webhook refused: %s", why)
        raise HTTPException(status_code=401, detail="invalid signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad json")
    data_type = payload.get("data_type")
    event_type = payload.get("event_type")

    # The event names the Oura account it belongs to; it routes only to the
    # person holding that account (tenancy audit II, finding 6).
    # Bound only here, after verify_signature above: the account id is Oura's word.
    with db_context.auth_bound(key=("oura_accounts", payload.get("user_id")), source="oura_signature"):
        owner = await asyncio.to_thread(_webhook_owner, payload.get("user_id"))
    if owner is None:
        # The id is Oura's opaque account id, not health data; logged so an
        # unroutable event can be matched to whoever holds the account.
        logger.warning("oura: webhook for an unmapped account %r (%s); ignoring",
                       payload.get("user_id"), data_type)
        return {"status": "ignored", "data_type": data_type}
    if data_type not in oura_webhooks.DATA_TYPES:
        return {"status": "ignored", "data_type": data_type}

    # None while a full sync is running: that sync covers it, and two writers
    # would race.
    key = (owner, data_type)
    now = time.time()
    if _tracker.get(owner).get("running") or now - _webhook_last.get(key, 0) < WEBHOOK_DEBOUNCE_S:
        return {"status": "debounced", "data_type": data_type}
    _webhook_last[key] = now
    logger.info("oura: webhook %s/%s for user %s", data_type, event_type, owner)
    db_context.spawn(
        _run_targeted_sync, owner, data_type,
        as_user_id=owner, name=f"oura-webhook-{owner}-{data_type}",
    )
    return {"status": "ok", "data_type": data_type, "event_type": event_type}


def _ensure_webhooks() -> dict:
    try:
        return oura_webhooks.ensure()
    except oura_webhooks.NotConfigured as e:
        raise HTTPException(status_code=400, detail=str(e))
    except requests.RequestException as e:
        raise HTTPException(status_code=502, detail=f"Oura: {e}")


@router.post("/webhooks/subscribe")
def subscribe_webhooks(user: User = Depends(require_operator)):
    """Bring the app's subscriptions in line now, rather than at the daily run."""
    return _ensure_webhooks()


@router.post("/webhooks/renew")
def renew_webhooks(user: User = Depends(require_operator)):
    return _ensure_webhooks()


@router.get("/webhooks/status")
def get_webhook_status(user: User = Depends(require_operator)):
    """The app's subscriptions as of the last sync with Oura."""
    subs = oura_webhooks.stored()
    return {"active": len(subs) > 0, "count": len(subs), "subscriptions": subs}


@router.delete("/webhooks/unsubscribe")
def unsubscribe_webhooks(user: User = Depends(require_operator)):
    """Remove every subscription at Oura. The daily run recreates them."""
    try:
        return {"results": oura_webhooks.delete_all()}
    except oura_webhooks.NotConfigured as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/cardiovascular-age")
def get_cardiovascular_age(
    days: int = Query(default=180, le=1000),
    user: User = Depends(require_auth),
):
    """Oura's daily vascular-age estimate, with the user's chronological age
    to read it against.

    Empty until the Oura token carries the `heart_health` scope — see the
    comment on the authorise URL. The endpoint reports that state rather than
    just returning nothing, so the UI can say why it is blank.
    """
    with get_db_context() as conn:
        end = today_for(conn, user.user_id)
        start = end - timedelta(days=days - 1)
        rows = conn.execute("""
            SELECT day, vascular_age
            FROM oura_daily_cardiovascular_age
            WHERE user_id = %s AND vascular_age IS NOT NULL
              AND day BETWEEN %s AND %s
            ORDER BY day
        """, (user.user_id, start.isoformat(), end.isoformat())).fetchall()

        prof = conn.execute(
            "SELECT date_of_birth FROM user_profile WHERE user_id = %s", (user.user_id,)
        ).fetchone()

        chronological = None
        if prof and prof["date_of_birth"]:
            dob = prof["date_of_birth"]
            if isinstance(dob, str):
                dob = date.fromisoformat(dob[:10])
            # Left on the server date deliberately: this is an age in years to
            # one decimal, where a day is 0.003 — a duration, not a day boundary.
            chronological = round(
                (date.today() - dob).days / 365.2425, 1
            )

        series = [
            {"day": str(r["day"])[:10], "value": float(r["vascular_age"])} for r in rows
        ]
        return {
            "data": series,
            "latest": series[-1] if series else None,
            "chronological_age": chronological,
        }


@router.get("/vo2-max")
def get_vo2_max(
    days: int = Query(default=365, ge=1, le=3650),
    user: User = Depends(require_auth),
):
    """Unified VO2 max series (Oura > Apple Health, Lab/CPET overrides; HUD-489).

    Returns readings within the requested window plus the all-time latest
    reading and same-method change so Biometrics, Dashboard, Workouts, and
    Biological Age all read one consistent VO2 max source of truth.
    """
    from ..services.fitness_brief import load_age_and_sex, load_vo2_max_series
    from ..services.freshness import describe as describe_freshness

    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        start_iso = (today - timedelta(days=days - 1)).isoformat()
        all_points = load_vo2_max_series(conn, user.user_id, limit=365)
        age_years, sex = load_age_and_sex(conn, user.user_id, today)

        def _fmt(p: dict) -> dict:
            return {
                "day": p["date"],
                "value": p["value"],
                "source": p["source"],
                "method": p["method"],
            }

        window_points = [_fmt(p) for p in all_points if p["date"] >= start_iso]
        all_series = [_fmt(p) for p in all_points]
        latest = window_points[-1] if window_points else (all_series[-1] if all_series else None)
        freshness = describe_freshness("vo2_max", latest["day"], today) if latest else None

        # Change strictly between readings made the same way (HUD-489).
        # Only compute a trend delta when the requested window actually contains
        # a reading (HUD-503: don't report a delta for an out-of-window stale
        # series). When the window holds a single recent reading (common on
        # Oura's 30D default view), look back up to 365 days for a same-method
        # comparison point.
        delta = None
        if latest is not None and window_points and freshness is not None and not freshness["out_of_date"]:
            same_method = [p for p in window_points if p["method"] == latest["method"]]
            if len(same_method) < 2:
                year_ago = (today - timedelta(days=365)).isoformat()
                same_method = [
                    p for p in all_series
                    if p["method"] == latest["method"] and p["day"] >= year_ago
                ]
            if len(same_method) >= 2:
                delta = round(latest["value"] - same_method[0]["value"], 1)

        return {
            "data": window_points,
            "all_time_data": all_series[-60:],
            "latest": latest,
            "delta": delta,
            "source": latest["source"] if latest else None,
            "age_years": age_years,
            "sex": sex,
            "freshness": freshness,
        }


# ─── Zone 2 ───────────────────────────────────────────────────────────────

# The band, the goal and the minutes are computed in services/zone2.py, which
# the dashboard Workouts card (HUD-141) reads too.
DEFAULT_ZONE2 = _zone2.DEFAULT_ZONE2


@router.get("/zone2")
def get_zone2(
    days: int = Query(default=56, le=400),
    user: User = Depends(require_auth),
):
    """Minutes spent in heart-rate zone 2 and above (zone 2+) per day, against the weekly goal (HUD-361).

    Duration is summed from the gap between consecutive samples rather than
    counting samples: Oura's series switches between 10-second and 5-second
    intervals (it samples faster once the heart rate climbs), so a sample count
    would silently double-weight hard efforts. Gaps are capped at 60s so the
    space between two separate sessions isn't counted as time in zone.

    Only `workout`-sourced samples count. The awake series would fold in stairs
    and hurrying for a train, which isn't what a training goal is asking about.

    Two sources, with Oura preferred wherever it has anything to say. A ride
    the ring recognised is dense and authoritative and wins outright. A ride it
    did not — Peloton writes the workout, the watch writes the heart rate, and
    Oura files the ring's readings as `awake` — is scored from the phone's
    series instead. That case is not hypothetical: a 30-minute ride at 107-115
    bpm was scoring roughly zero, because three `awake` samples across half an
    hour is what the sparse series gives you and gaps are capped at 60s.

    Preference is decided per WORKOUT, not per sample. If Oura logged workout
    samples inside an imported ride's window it owns that window entirely; the
    imported series is dropped for it. That makes double-counting impossible by
    construction rather than by a rule someone has to remember.
    """
    with get_db_context() as conn:
        zone2, goal = _zone2.settings(conn, user.user_id)
        end = today_for(conn, user.user_id)
        start = end - timedelta(days=days - 1)
        tz_name = str(zone_now(conn, user.user_id))
        by_day = _zone2.minutes_by_day(conn, user.user_id, start, end, tz_name, zone2)
        daily = _zone2.daily(by_day, start, end)
        weeks = _zone2.weekly_minutes(daily)

        weekly = [
            {"week_start": k, "minutes": v, "goal": goal, "pct": round(100 * v / goal) if goal else 0}
            for k, v in sorted(weeks.items())
        ]
        this_week = weekly[-1] if weekly else {"minutes": 0, "goal": goal, "pct": 0}

        return {
            "zone2": {"min_bpm": zone2["min_bpm"], "max_bpm": zone2["max_bpm"]},
            "weekly_goal_minutes": goal,
            "daily": daily,
            "weekly": weekly,
            "this_week": this_week,
        }


class HRZone(BaseModel):
    zone: int
    name: str
    pct_min: Optional[float] = None
    pct_max: Optional[float] = None
    min_bpm: int
    max_bpm: int


class HRZonesUpdate(BaseModel):
    max_hr: Optional[int] = None
    hr_zones: Optional[list[HRZone]] = None
    zone2_weekly_goal_minutes: Optional[int] = None


@router.get("/hr-zones")
def get_hr_zones(user: User = Depends(require_auth)):
    """The stored heart-rate zone table, max HR and zone-2 weekly goal."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT max_hr, hr_zones, zone2_weekly_goal_minutes
            FROM user_profile WHERE user_id = %s
        """, (user.user_id,)).fetchone()
    if not row:
        return {"max_hr": None, "hr_zones": [], "zone2_weekly_goal_minutes": 180}
    zones = row["hr_zones"] or []
    if isinstance(zones, str):
        zones = json.loads(zones)
    return {
        "max_hr": row["max_hr"],
        "hr_zones": zones,
        "zone2_weekly_goal_minutes": row["zone2_weekly_goal_minutes"] or 180,
    }


@router.put("/hr-zones")
def update_hr_zones(payload: HRZonesUpdate, user: User = Depends(require_auth)):
    """Update the zone table. Boundaries are stored as given and never
    re-derived from max_hr — a lactate test or a coach's numbers won't be round
    percentages, and recomputing would quietly overwrite them."""
    fields, params = [], []
    if payload.max_hr is not None:
        fields.append("max_hr = %s")
        params.append(payload.max_hr)
    if payload.hr_zones is not None:
        fields.append("hr_zones = %s::jsonb")
        params.append(json.dumps([z.model_dump() for z in payload.hr_zones]))
    if payload.zone2_weekly_goal_minutes is not None:
        fields.append("zone2_weekly_goal_minutes = %s")
        params.append(payload.zone2_weekly_goal_minutes)
    if not fields:
        return {"ok": True}

    with get_db_context() as conn:
        conn.execute(
            f"UPDATE user_profile SET {', '.join(fields)} WHERE user_id = %s",
            (*params, user.user_id),
        )
        conn.commit()
    return {"ok": True}
