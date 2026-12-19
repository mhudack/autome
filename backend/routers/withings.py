"""Withings API endpoints."""

import os
import secrets
from fastapi import APIRouter, HTTPException, Query, BackgroundTasks, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from typing import Optional
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode
import requests

from ..database import get_db, get_db_context, purge_expired_oauth_states
from ..services.renpho import SCALE_READINGS
from ..auth.dependencies import require_auth, User
# "Today" is the user's, not the server's UTC. A window ending on the UTC date
# is a day short anywhere east of London, which drops this morning's weigh-in
# out of the trend that is supposed to end on it.
from ..utils import oauth_binding
from ..utils.day import today_for, today_iso

# OAuth configuration
WITHINGS_AUTH_URL = "https://account.withings.com/oauth2_user/authorize2"
WITHINGS_TOKEN_URL = "https://wbsapi.withings.net/v2/oauth2"
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")

# Sync status per person — shared tracker: atomic claim, stall detection,
# step/steps (utils/sync_status.py).
import logging
import threading
from ..utils.sync_status import SyncTracker
from ..services import db_context
from ..services import device_connect as dc
from ..services.device_sync import run_claimed_sync, sync_state as _sync_state

logger = logging.getLogger(__name__)
_tracker = SyncTracker("Withings")


def _get_sync_status(user_id: int) -> dict:
    """Get sync status for a specific user."""
    return _tracker.get(user_id)


def _set_sync_status(user_id: int, status: dict):
    """Set sync status for a specific user."""
    _tracker.set(user_id, **status)


def _store_oauth_state(state: str, user_id: int, return_to: Optional[str] = None, native: bool = False):
    """Store OAuth state, bound to the person who started it and where from."""
    dc.store_state(state, "withings", user_id, return_to=return_to, native=native)


def _peek_native_state(state: Optional[str]) -> bool:
    """Whether `state` is an unexpired app-started connect. Fails closed."""
    if not state:
        return False
    try:
        with db_context.auth_bound(key=("oauth_states", state), source="presented"), get_db_context() as conn:
            row = conn.execute("SELECT native FROM oauth_states WHERE state = ? AND flow = 'withings'",
                               (state,)).fetchone()
        return bool(row and row["native"])
    except Exception:
        return False


router = APIRouter(prefix="/api/withings", tags=["withings"])


class WithingsSummary(BaseModel):
    total_measurements: int
    first_date: Optional[str]
    last_date: Optional[str]
    mixed_scales: bool = False
    latest_source: Optional[str] = None
    latest_weight: Optional[float]
    latest_fat_ratio: Optional[float]
    latest_muscle_mass: Optional[float]
    latest_fat_free_mass: Optional[float]
    weight_change_30d: Optional[float]
    fat_ratio_change_30d: Optional[float]
    muscle_mass_change_30d: Optional[float]
    fat_free_mass_change_30d: Optional[float]


class Measurement(BaseModel):
    id: int
    date: str
    timestamp: str
    weight: Optional[float]
    fat_mass: Optional[float]
    fat_free_mass: Optional[float]
    fat_ratio: Optional[float]
    muscle_mass: Optional[float]
    bone_mass: Optional[float]
    hydration: Optional[float]


class TrendPoint(BaseModel):
    date: str
    value: Optional[float]


@router.get("/summary", response_model=WithingsSummary)
def get_withings_summary(user: User = Depends(require_auth)):
    """Get Withings data summary statistics."""
    with get_db_context() as conn:
        owner_id = user.user_id

        # Count total measurements (excluding flagged outliers)
        total = conn.execute(
            f"SELECT COUNT(*) FROM {SCALE_READINGS} "
            "WHERE user_id = ? AND COALESCE(is_outlier, FALSE) = FALSE", (owner_id,)
        ).scalar(0)

        if total == 0:
            return {
                "total_measurements": 0,
                "first_date": None,
                "last_date": None,
                "latest_weight": None,
                "latest_fat_ratio": None,
                "latest_muscle_mass": None,
                "latest_fat_free_mass": None,
                "weight_change_30d": None,
                "fat_ratio_change_30d": None,
                "muscle_mass_change_30d": None,
                "fat_free_mass_change_30d": None,
            }

        # Date range
        date_range = conn.execute(f"""
            SELECT MIN(date) as first_date, MAX(date) as last_date,
                   COUNT(DISTINCT CASE WHEN source = 'withings' THEN 'withings' ELSE 'renpho' END) as brands
            FROM {SCALE_READINGS}
            WHERE user_id = ? AND COALESCE(is_outlier, FALSE) = FALSE
        """, (owner_id,)).fetchone()

        # Latest measurement with all body composition data
        latest = conn.execute(f"""
            SELECT source, weight, fat_ratio, muscle_mass, fat_free_mass
            FROM {SCALE_READINGS}
            WHERE weight IS NOT NULL AND user_id = ? AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY timestamp DESC
            LIMIT 1
        """, (owner_id,)).fetchone()

        # 30 days ago for comparison
        thirty_days_ago = (today_for(conn, owner_id) - timedelta(days=30)).isoformat()

        # Get measurements from around 30 days ago for each metric
        past_weight = conn.execute(f"""
            SELECT weight
            FROM {SCALE_READINGS}
            WHERE weight IS NOT NULL AND date <= ? AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date DESC
            LIMIT 1
        """, (thirty_days_ago, owner_id)).fetchone()

        past_fat = conn.execute(f"""
            SELECT fat_ratio
            FROM {SCALE_READINGS}
            WHERE fat_ratio IS NOT NULL AND date <= ? AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date DESC
            LIMIT 1
        """, (thirty_days_ago, owner_id)).fetchone()

        past_muscle = conn.execute(f"""
            SELECT muscle_mass
            FROM {SCALE_READINGS}
            WHERE muscle_mass IS NOT NULL AND date <= ? AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date DESC
            LIMIT 1
        """, (thirty_days_ago, owner_id)).fetchone()

        past_fat_free = conn.execute(f"""
            SELECT fat_free_mass
            FROM {SCALE_READINGS}
            WHERE fat_free_mass IS NOT NULL AND date <= ? AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date DESC
            LIMIT 1
        """, (thirty_days_ago, owner_id)).fetchone()

        # Calculate changes
        weight_change = None
        if latest and past_weight and latest['weight'] and past_weight['weight']:
            weight_change = round(latest['weight'] - past_weight['weight'], 2)

        fat_ratio_change = None
        if latest and past_fat and latest['fat_ratio'] and past_fat['fat_ratio']:
            fat_ratio_change = round(latest['fat_ratio'] - past_fat['fat_ratio'], 1)

        muscle_mass_change = None
        if latest and past_muscle and latest['muscle_mass'] and past_muscle['muscle_mass']:
            muscle_mass_change = round(latest['muscle_mass'] - past_muscle['muscle_mass'], 2)

        fat_free_mass_change = None
        if latest and past_fat_free and latest['fat_free_mass'] and past_fat_free['fat_free_mass']:
            fat_free_mass_change = round(latest['fat_free_mass'] - past_fat_free['fat_free_mass'], 2)

        return {
            "total_measurements": total,
            "first_date": date_range['first_date'],
            "last_date": date_range['last_date'],
            "mixed_scales": date_range["brands"] > 1,
            "latest_source": latest["source"] if latest else None,
            "latest_weight": round(latest['weight'], 2) if latest and latest['weight'] else None,
            "latest_fat_ratio": round(latest['fat_ratio'], 1) if latest and latest['fat_ratio'] else None,
            "latest_muscle_mass": round(latest['muscle_mass'], 2) if latest and latest['muscle_mass'] else None,
            "latest_fat_free_mass": round(latest['fat_free_mass'], 2) if latest and latest['fat_free_mass'] else None,
            "weight_change_30d": weight_change,
            "fat_ratio_change_30d": fat_ratio_change,
            "muscle_mass_change_30d": muscle_mass_change,
            "fat_free_mass_change_30d": fat_free_mass_change,
        }


@router.get("/measurements")
def get_measurements(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    days: int = Query(default=90, le=9999),
    user: User = Depends(require_auth)
):
    """Get body measurements (weight, body composition)."""
    with get_db_context() as conn:
        owner_id = user.user_id

        if not end_date:
            end_date = today_iso(conn, owner_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()

        results = conn.execute(f"""
            SELECT id, source, date, timestamp, weight, fat_mass, fat_free_mass, fat_ratio,
                   muscle_mass, bone_mass, hydration, pulse_wave_velocity
            FROM {SCALE_READINGS}
            WHERE date >= ? AND date <= ? AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY timestamp DESC
        """, (start_date, end_date, owner_id)).fetchall()

        return {"data": [dict(r) for r in results], "total": len(results)}


@router.get("/weight/trend")
def get_weight_trend(days: int = Query(default=365, le=9999), user: User = Depends(require_auth)):
    """Get weight trend data."""
    with get_db_context() as conn:
        owner_id = user.user_id

        today = today_for(conn, owner_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()

        results = conn.execute(f"""
            SELECT date, weight as value
            FROM {SCALE_READINGS}
            WHERE date >= ? AND date <= ? AND weight IS NOT NULL AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date
        """, (start_date, end_date, owner_id)).fetchall()

        return {
            "metric": "weight",
            "data": [{"date": r['date'], "value": r['value']} for r in results],
            "total": len(results),
        }


@router.get("/fat-ratio/trend")
def get_fat_ratio_trend(days: int = Query(default=365, le=9999), user: User = Depends(require_auth)):
    """Get body fat percentage trend data."""
    with get_db_context() as conn:
        owner_id = user.user_id

        today = today_for(conn, owner_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()

        results = conn.execute(f"""
            SELECT date, fat_ratio as value
            FROM {SCALE_READINGS}
            WHERE date >= ? AND date <= ? AND fat_ratio IS NOT NULL AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date
        """, (start_date, end_date, owner_id)).fetchall()

        return {
            "metric": "fat_ratio",
            "data": [{"date": r['date'], "value": r['value']} for r in results],
            "total": len(results),
        }


@router.get("/muscle-mass/trend")
def get_muscle_mass_trend(days: int = Query(default=365, le=9999), user: User = Depends(require_auth)):
    """Get muscle mass trend data."""
    with get_db_context() as conn:
        owner_id = user.user_id

        today = today_for(conn, owner_id)
        end_date = today.isoformat()
        start_date = (today - timedelta(days=days)).isoformat()

        results = conn.execute(f"""
            SELECT date, muscle_mass as value
            FROM {SCALE_READINGS}
            WHERE date >= ? AND date <= ? AND muscle_mass IS NOT NULL AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY date
        """, (start_date, end_date, owner_id)).fetchall()

        return {
            "metric": "muscle_mass",
            "data": [{"date": r['date'], "value": r['value']} for r in results],
            "total": len(results),
        }


@router.get("/latest")
def get_latest_measurement(user: User = Depends(require_auth)):
    """Get the most recent measurement."""
    with get_db_context() as conn:
        owner_id = user.user_id

        result = conn.execute(f"""
            SELECT id, source, date, timestamp, weight, fat_mass, fat_free_mass, fat_ratio,
                   muscle_mass, bone_mass, hydration, pulse_wave_velocity
            FROM {SCALE_READINGS}
            WHERE weight IS NOT NULL AND user_id = ?
              AND COALESCE(is_outlier, FALSE) = FALSE
            ORDER BY timestamp DESC
            LIMIT 1
        """, (owner_id,)).fetchone()

        if not result:
            return None

        return dict(result)


class AveragesResponse(BaseModel):
    weight_7d_avg: Optional[float]
    weight_4w_ago_7d_avg: Optional[float]
    weight_change_4w: Optional[float]
    fat_ratio_7d_avg: Optional[float]
    fat_ratio_4w_ago_7d_avg: Optional[float]
    fat_ratio_change_4w: Optional[float]
    muscle_mass_7d_avg: Optional[float]
    muscle_mass_4w_ago_7d_avg: Optional[float]
    muscle_mass_change_4w: Optional[float]
    fat_free_mass_7d_avg: Optional[float]
    fat_free_mass_4w_ago_7d_avg: Optional[float]
    fat_free_mass_change_4w: Optional[float]


@router.get("/averages", response_model=AveragesResponse)
def get_averages(user: User = Depends(require_auth)):
    """Get 7-day averages for body composition metrics, with 4-week-ago comparison."""
    with get_db_context() as conn:
        owner_id = user.user_id
        today = today_for(conn, owner_id)

        # Current 7-day window (today and 6 days prior)
        current_end = today.isoformat()
        current_start = (today - timedelta(days=6)).isoformat()

        # 4 weeks ago 7-day window
        four_weeks_ago = today - timedelta(weeks=4)
        past_end = four_weeks_ago.isoformat()
        past_start = (four_weeks_ago - timedelta(days=6)).isoformat()

        # Current 7-day averages
        current_avgs = conn.execute(f"""
            SELECT AVG(weight) as weight_avg, AVG(fat_ratio) as fat_ratio_avg,
                   AVG(muscle_mass) as muscle_mass_avg, AVG(fat_free_mass) as fat_free_mass_avg
            FROM {SCALE_READINGS}
            WHERE date >= %s AND date <= %s AND user_id = %s
              AND COALESCE(is_outlier, FALSE) = FALSE
        """, (current_start, current_end, owner_id)).fetchone()

        # 4-weeks-ago 7-day averages
        past_avgs = conn.execute(f"""
            SELECT AVG(weight) as weight_avg, AVG(fat_ratio) as fat_ratio_avg,
                   AVG(muscle_mass) as muscle_mass_avg, AVG(fat_free_mass) as fat_free_mass_avg
            FROM {SCALE_READINGS}
            WHERE date >= %s AND date <= %s AND user_id = %s
              AND COALESCE(is_outlier, FALSE) = FALSE
        """, (past_start, past_end, owner_id)).fetchone()

        weight_7d = round(current_avgs['weight_avg'], 1) if current_avgs and current_avgs['weight_avg'] else None
        weight_4w = round(past_avgs['weight_avg'], 1) if past_avgs and past_avgs['weight_avg'] else None
        fat_7d = round(current_avgs['fat_ratio_avg'], 1) if current_avgs and current_avgs['fat_ratio_avg'] else None
        fat_4w = round(past_avgs['fat_ratio_avg'], 1) if past_avgs and past_avgs['fat_ratio_avg'] else None
        muscle_7d = round(current_avgs['muscle_mass_avg'], 1) if current_avgs and current_avgs['muscle_mass_avg'] else None
        muscle_4w = round(past_avgs['muscle_mass_avg'], 1) if past_avgs and past_avgs['muscle_mass_avg'] else None
        ffm_7d = round(current_avgs['fat_free_mass_avg'], 1) if current_avgs and current_avgs['fat_free_mass_avg'] else None
        ffm_4w = round(past_avgs['fat_free_mass_avg'], 1) if past_avgs and past_avgs['fat_free_mass_avg'] else None

        weight_change = round(weight_7d - weight_4w, 1) if weight_7d and weight_4w else None
        fat_change = round(fat_7d - fat_4w, 1) if fat_7d and fat_4w else None
        muscle_change = round(muscle_7d - muscle_4w, 1) if muscle_7d and muscle_4w else None
        ffm_change = round(ffm_7d - ffm_4w, 1) if ffm_7d and ffm_4w else None

        return {
            "weight_7d_avg": weight_7d,
            "weight_4w_ago_7d_avg": weight_4w,
            "weight_change_4w": weight_change,
            "fat_ratio_7d_avg": fat_7d,
            "fat_ratio_4w_ago_7d_avg": fat_4w,
            "fat_ratio_change_4w": fat_change,
            "muscle_mass_7d_avg": muscle_7d,
            "muscle_mass_4w_ago_7d_avg": muscle_4w,
            "muscle_mass_change_4w": muscle_change,
            "fat_free_mass_7d_avg": ffm_7d,
            "fat_free_mass_4w_ago_7d_avg": ffm_4w,
            "fat_free_mass_change_4w": ffm_change,
        }


@router.get("/segmental")
def get_segmental_measurements(
    days: int = Query(default=3650, ge=1, le=9999),
    user: User = Depends(require_auth),
):
    """Get segmental body composition (torso, left/right arm, left/right leg)
    and Body Scan whole-body extras for the authenticated user."""
    from ..services.withings_segmental import get_segmental_body_comp
    with get_db_context() as conn:
        return get_segmental_body_comp(conn, user.user_id, days=days)


@router.get("/blood-pressure")
def get_blood_pressure(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    days: int = Query(default=90, le=9999),
    user: User = Depends(require_auth)
):
    """Get blood pressure measurements."""
    with get_db_context() as conn:
        owner_id = user.user_id

        if not end_date:
            end_date = today_iso(conn, owner_id)
        if not start_date:
            start_date = (date.fromisoformat(end_date) - timedelta(days=days)).isoformat()

        results = conn.execute("""
            SELECT id, date, timestamp, systolic, diastolic, heart_rate
            FROM withings_blood_pressure
            WHERE date >= ? AND date <= ? AND user_id = ?
            ORDER BY timestamp DESC
        """, (start_date, end_date, owner_id)).fetchall()

        rows = [dict(r) for r in results]
        # Protocol view alongside the raw readings: sittings with the first
        # reading of each discarded (alerting artifact), per ESH/NICE home
        # monitoring guidance. Consumers should chart and average sessions,
        # not raw rows — see backend/services/blood_pressure.py.
        from ..services.blood_pressure import sessionize, summarize
        return {
            "data": rows,
            "total": len(rows),
            "sessions": sessionize(rows),
            "protocol_summary": summarize(rows),
        }


# =============================================================================
# OAuth and Sync Endpoints
# =============================================================================

@router.get("/auth/status")
def get_auth_status(user: User = Depends(require_auth)):
    """Check if Withings is connected and get connection details."""
    with get_db_context() as conn:
        owner_id = user.user_id

        row = conn.execute(
            "SELECT access_token, expires_at, updated_at FROM oauth_tokens WHERE service = 'withings' AND user_id = ?",
            (owner_id,)
        ).fetchone()

        if not row or not row.get('access_token'):
            return {
                "connected": False,
                "has_credentials": bool(os.getenv("WITHINGS_CLIENT_ID") and os.getenv("WITHINGS_CLIENT_SECRET"))
            }

        # Get sync state for this user
        sync_state = conn.execute("""
            SELECT data_type, last_sync_date, total_records
            FROM withings_sync_state
            WHERE user_id = ?
        """, (owner_id,)).fetchall()

        return {
            "connected": True,
            "has_credentials": True,
            "last_token_update": row['updated_at'],
            "sync_state": [dict(s) for s in sync_state] if sync_state else [],
            "sync_status": _status_payload(owner_id)
        }


def _authorize_url(user_id: int, return_to: Optional[str], native: bool) -> tuple[str, str]:
    client_id = os.getenv("WITHINGS_CLIENT_ID")
    client_secret = os.getenv("WITHINGS_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=400,
            detail="WITHINGS_CLIENT_ID and WITHINGS_CLIENT_SECRET environment variables not set"
        )
    state = secrets.token_urlsafe(32)
    _store_oauth_state(state, user_id, return_to=return_to, native=native)
    params = {
        'response_type': 'code',
        'client_id': client_id,
        'redirect_uri': os.getenv("WITHINGS_REDIRECT_URI", "http://localhost:8000/api/withings/auth/callback"),
        'scope': 'user.metrics,user.activity',
        'state': state,
    }
    return f"{WITHINGS_AUTH_URL}?{urlencode(params)}", state


@router.get("/auth/connect")
def initiate_oauth(user: User = Depends(require_auth), return_to: Optional[str] = Query(default=None)):
    """Start the OAuth flow (web). `return_to`: where to land afterwards —
    one of services/device_connect.RETURN_TO_ALLOWED, else /scales."""
    auth_url, state = _authorize_url(user.user_id, return_to, native=False)
    return oauth_binding.bind(RedirectResponse(auth_url), "withings", state)


class ConnectUrlBody(BaseModel):
    return_to: Optional[str] = None


@router.post("/auth/connect-url")
def connect_url(body: ConnectUrlBody = None, user: User = Depends(require_auth)):
    """Start the OAuth flow from the iOS app; finished by /auth/confirm (see
    routers/oura.py's twin and services/device_connect.py)."""
    auth_url, _ = _authorize_url(user.user_id, (body.return_to if body else None), native=True)
    return {"authorize_url": auth_url}


class ConfirmBody(BaseModel):
    confirm: str


@router.post("/auth/confirm")
def confirm_connect(body: ConfirmBody, user: User = Depends(require_auth)):
    payload = dc.take_pending("withings", user.user_id, body.confirm)
    if not payload:
        dc.track(user.user_id, "device_connect_refused", device="withings", reason="confirm_failed")
        raise HTTPException(status_code=404, detail="That Withings connection request expired. Connect again.")
    try:
        _finish_connect(user.user_id, payload["token_data"])
    except dc.AlreadyLinked:
        raise HTTPException(status_code=409, detail="already_linked")
    return {"connected": True, "sync": _status_payload(user.user_id)}


def _finish_connect(owner_id: int, token_data: dict) -> None:
    """Store the grant and start the first sync. Raises dc.AlreadyLinked —
    with nothing stored — if another person holds this Withings account.
    The token response carries the account's `userid`; it's claimed on a
    UNIQUE index in the same transaction as the token (withings_accounts,
    m150), so a second person can't connect the same scale."""
    expires_at = None
    if 'expires_in' in token_data:
        expires_at = datetime.now() + timedelta(seconds=token_data['expires_in'])
    with get_db_context() as conn:
        first_time = not conn.execute(
            "SELECT 1 FROM withings_measurements WHERE user_id = ? LIMIT 1", (owner_id,)).fetchone()
        if token_data.get('userid'):
            try:
                dc.claim_account(conn, "withings", owner_id, str(token_data['userid']))
            except dc.AlreadyLinked:
                conn.rollback()
                dc.track(owner_id, "device_connect_refused", device="withings", reason="already_linked")
                raise
        conn.execute("""
            INSERT OR REPLACE INTO oauth_tokens
            (user_id, service, access_token, refresh_token, token_type, expires_at, scope, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (owner_id, 'withings', token_data['access_token'], token_data.get('refresh_token'),
              token_data.get('token_type', 'Bearer'), expires_at.isoformat() if expires_at else None,
              token_data.get('scope', ''), datetime.now().isoformat()))
        conn.commit()
    dc.track(owner_id, "device_connected", device="withings", first_time=bool(first_time))
    # The first sync starts now, so the page lands on it running.
    if _tracker.claim(owner_id, first_sync=bool(first_time), progress="Connecting to Withings…"):
        db_context.spawn(_run_sync, owner_id, None, False, as_user_id=owner_id, name=f"withings-first-sync-{owner_id}")


@router.get("/auth/callback")
def oauth_callback(request: Request, code: str = None, state: str = None, error: str = None):
    """Handle OAuth callback from Withings.

    Lands on /<return_to>?connected=withings (default /scales — not
    /withings, whose redirect to /scales drops the query string), or
    ?error=<code>&device=withings with an allowlisted code; an app-started
    connect lands on fulldna://<path>?device=withings&confirm=<code>.
    """
    native = _peek_native_state(state)
    if error:
        info = dc.consume_state(state, "withings") if (native or oauth_binding.matches(request, "withings", state)) else None
        code_ = dc.provider_error_code(error)
        if info:
            dc.track(info["user_id"], "device_connect_refused", device="withings", reason=code_)
        return oauth_binding.clear(RedirectResponse(dc.landing_url(
            "withings", info and info["return_to"], native=native, error=code_)), "withings")
    # Only the browser that started this connect may finish it — see
    # utils/oauth_binding.py. An app-started connect is bound by /auth/confirm.
    if not state or (not native and not oauth_binding.matches(request, "withings", state)):
        return RedirectResponse(dc.landing_url("withings", error="invalid_state"))
    info = dc.consume_state(state, "withings")
    if not info:
        return RedirectResponse(dc.landing_url("withings", native=native, error="invalid_state"))
    owner_id, return_to = info["user_id"], info["return_to"]

    def land(**kw):
        return oauth_binding.clear(RedirectResponse(dc.landing_url("withings", return_to, native=native, **kw)), "withings")

    if not code:
        return land(error="no_code")
    response = requests.post(WITHINGS_TOKEN_URL, timeout=20, data={
        'action': 'requesttoken',
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': os.getenv("WITHINGS_REDIRECT_URI", "http://localhost:8000/api/withings/auth/callback"),
        'client_id': os.getenv("WITHINGS_CLIENT_ID"),
        'client_secret': os.getenv("WITHINGS_CLIENT_SECRET"),
    })
    data = response.json() if response.status_code == 200 else {}
    if response.status_code != 200 or data.get('status') != 0:
        # Withings' own status codes stay in the log, not the URL.
        logger.warning("withings: token exchange failed (%s, status %s)", response.status_code, data.get('status'))
        dc.track(owner_id, "device_connect_refused", device="withings", reason="token_exchange_failed")
        return land(error="token_exchange_failed")
    token_data = data['body']

    if native:
        return land(confirm=dc.hold_pending("withings", owner_id, {"token_data": token_data}))
    try:
        _finish_connect(owner_id, token_data)
    except dc.AlreadyLinked:
        logger.warning("withings: user %s tried to connect a Withings account another person holds", owner_id)
        return land(error="already_linked")
    return land(connected=True)


@router.post("/auth/disconnect")
def disconnect_withings(user: User = Depends(require_auth)):
    """Disconnect Withings by removing stored tokens and all Withings data for this user."""
    with get_db_context() as conn:
        # Delete OAuth token
        conn.execute("DELETE FROM oauth_tokens WHERE service = 'withings' AND user_id = ?", (user.user_id,))

        # Delete all Withings data for this user
        withings_tables = [
            'withings_measurements',
            'withings_segmental_measurements',
            'withings_blood_pressure',
            'withings_sleep',
            'withings_sync_state',
            # The account mapping: left behind, it made the next person to
            # connect that scale look "already linked".
            'withings_accounts',
        ]
        for table in withings_tables:
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user.user_id,))

        conn.commit()
        return {"success": True, "message": "Withings disconnected and all data removed"}


def _run_sync_inner(user_id: int, days: int = None, full_sync: bool = False):
    """Background sync for one person. The caller has claimed _tracker."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent.parent.parent))
    from pipeline.withings_client import sync_withings_data, history_complete, TokenRefreshError
    run_claimed_sync("withings", _tracker, user_id, sync_withings_data, history_complete,
                     days=days, full_sync=full_sync, ensure_account=_ensure_account,
                     refresh_error_types=(TokenRefreshError,), connecting="Connecting to Withings…")


def _ensure_account(user_id: int) -> Optional[str]:
    """The Withings account must not be held by someone else. A connection
    from before m150 has no mapping yet; it gets one at its next token
    refresh (pipeline/withings_client.py), so its absence isn't a refusal."""
    with get_db_context() as conn:
        row = conn.execute("SELECT 1 FROM oauth_tokens WHERE service = 'withings' AND user_id = ?",
                           (user_id,)).fetchone()
    return None if row else "Withings isn't connected. Connect Withings."


def _start_sync(user_id: int, days: int = None, full_sync: bool = False,
                background_tasks: Optional[BackgroundTasks] = None) -> bool:
    if not _tracker.claim(user_id, progress="Connecting to Withings…"):
        return False
    if background_tasks is not None:
        background_tasks.add_task(_run_sync, user_id, days, full_sync)
    else:
        db_context.spawn(_run_sync, user_id, days, full_sync, as_user_id=user_id)
    return True


def _status_payload(user_id: int) -> dict:
    """In-memory status plus the durable `state` (running | complete |
    interrupted | failed | idle) and `history_complete`."""
    from pipeline.withings_client import history_complete
    st = _tracker.get(user_id)
    with get_db_context() as conn:
        connected = bool(conn.execute(
            "SELECT 1 FROM oauth_tokens WHERE service = 'withings' AND user_id = ?", (user_id,)).fetchone())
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
            logger.warning("withings: prior-phenotype stage skipped for user %s (%s)",
                           user_id, type(e).__name__)

@router.post("/sync")
def trigger_sync(
    background_tasks: BackgroundTasks,
    days: Optional[int] = Query(default=None, ge=1, le=3650, description="Number of days to sync"),
    full: bool = Query(default=False, description="Full historical sync"),
    user: User = Depends(require_auth)
):
    """Trigger a data sync from Withings API."""
    owner_id = user.user_id

    with get_db_context() as conn:
        row = conn.execute(
            "SELECT access_token FROM oauth_tokens WHERE service = 'withings' AND user_id = ?",
            (owner_id,)
        ).fetchone()
        if not row or not row.get('access_token'):
            raise HTTPException(status_code=401, detail="Withings not connected. Please connect first.")

    if not _start_sync(owner_id, days, full, background_tasks):
        raise HTTPException(status_code=409, detail="Sync already in progress")

    return {
        "message": "Sync started",
        "mode": "full" if full else f"last {days} days" if days else "incremental"
    }


@router.get("/sync/status")
def get_sync_status(user: User = Depends(require_auth)):
    """Sync status: running, progress, step/steps, error, last_sync,
    first_sync, plus the durable `state` and `history_complete`."""
    return _status_payload(user.user_id)


@router.post("/sync/auto")
def auto_sync(background_tasks: BackgroundTasks, user: User = Depends(require_auth)):
    """
    Automatically sync if data is stale.
    Checks if the last sync was more than 6 hours ago and triggers an incremental sync.
    Returns immediately - sync runs in background.
    Used by frontend to keep data fresh on page load.
    """
    owner_id = user.user_id
    status = _get_sync_status(owner_id)

    # If already syncing, just return current status
    if status.get("running"):
        return {"triggered": False, "reason": "sync_in_progress", "status": status}

    # Check if authenticated
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT access_token FROM oauth_tokens WHERE service = 'withings' AND user_id = ?",
            (owner_id,)
        ).fetchone()
        if not row or not row.get('access_token'):
            return {"triggered": False, "reason": "not_connected"}

        # Check last sync time for this user
        sync_state = conn.execute("""
            SELECT MAX(last_sync_time) as last_sync
            FROM withings_sync_state
            WHERE user_id = ?
        """, (owner_id,)).fetchone()

        last_sync = sync_state['last_sync'] if sync_state else None
        hours_since_sync = None

        if last_sync:
            try:
                last_sync_dt = datetime.fromisoformat(last_sync.replace('Z', '+00:00'))
                hours_since_sync = (datetime.now(last_sync_dt.tzinfo) - last_sync_dt).total_seconds() / 3600
            except:
                # If we can't parse, assume stale
                hours_since_sync = 999

        # Trigger sync if no sync ever or more than 6 hours since last sync
        SYNC_THRESHOLD_HOURS = 6
        if last_sync is None or hours_since_sync > SYNC_THRESHOLD_HOURS:
            # Incremental per collection; resumes any history that's unfinished.
            if not _start_sync(owner_id, None, False, background_tasks):
                return {"triggered": False, "reason": "sync_in_progress", "status": _get_sync_status(owner_id)}
            return {"triggered": True, "reason": "data_stale", "hours_since_sync": hours_since_sync}

        return {
            "triggered": False,
            "reason": "data_fresh",
            "hours_since_sync": round(hours_since_sync, 1) if hours_since_sync else None,
            "threshold_hours": SYNC_THRESHOLD_HOURS
        }
