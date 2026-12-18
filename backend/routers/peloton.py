"""Peloton API endpoints (HUD-572).

Supports connecting via:
  1. Email/username + password exchanged once against Peloton's Auth0 endpoint
     (`https://auth.onepeloton.com/oauth/token`) — passwords are NEVER stored
     or logged.
  2. Pasted Bearer access token and/or refresh token fallback (works with MFA
     or Auth0 bot checks).

Every route requires authentication (`require_auth`) and scopes all reads and
writes strictly to `user.user_id`.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ..auth.dependencies import User, require_auth
from ..database import get_db_context
from ..middleware.rate_limit import hit_user
from ..services import db_context
from ..services.device_sync import sync_state as _sync_state
from ..utils.day import zone_now
from ..utils.sync_status import SyncTracker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/peloton", tags=["peloton"])

_tracker = SyncTracker("Peloton")
ON_DEMAND_COOLDOWN_SECONDS = 300  # 5 minutes per user
_on_demand_lock = threading.Lock()
_on_demand_last: dict[int, float] = {}


def maybe_trigger_peloton_sync_for_workouts(
    user_id: Optional[int],
    *,
    workouts: Iterable[dict],
    trigger: str = "workout_import",
    today: Optional[date] = None,
) -> bool:
    """Best-effort on-demand incremental Peloton sync when a new cycling or
    Peloton-authored workout arrives from Oura or Apple Health (HUD-572).

    Respects `PELOTON_SYNC_ENABLED=0`, a 5-minute per-user cooldown, and
    atomic `_tracker.claim`. Only fires if the user has Peloton connected.
    """
    from ..services.peloton_matching import should_trigger_peloton_enrichment

    if user_id is None or os.getenv("PELOTON_SYNC_ENABLED", "1") == "0":
        return False
    if not should_trigger_peloton_enrichment(workouts, today=today):
        return False

    now = time.monotonic()
    with _on_demand_lock:
        last = _on_demand_last.get(user_id)
        if last is not None and (now - last) < ON_DEMAND_COOLDOWN_SECONDS:
            return False

    try:
        with get_db_context() as conn:
            tok = conn.execute(
                "SELECT 1 FROM oauth_tokens WHERE service = 'peloton' AND user_id = %s",
                (user_id,),
            ).fetchone()
        if not tok:
            return False

        started = _start_sync(user_id, full_history=False)
        if started:
            with _on_demand_lock:
                _on_demand_last[user_id] = now
            logger.info("peloton: on-demand enrichment sync started for user %s (%s)", user_id, trigger)
        return started
    except (db_context.PrincipalChanged, db_context.PrincipalConflict):
        raise
    except Exception:
        logger.warning("peloton: on-demand sync check skipped for user %s (%s)", user_id, trigger)
        return False


def _import_peloton_client():
    root = str(Path(__file__).parent.parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from pipeline import peloton_client
    return peloton_client


class PelotonConnectRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    method: Literal["password", "token"] = "password"
    username: Optional[str] = Field(default=None, max_length=254)
    password: Optional[SecretStr] = Field(default=None, max_length=256)
    access_token: Optional[SecretStr] = Field(default=None, max_length=8192)
    refresh_token: Optional[SecretStr] = Field(default=None, max_length=8192)


def _history_complete(user_id: int) -> bool:
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT history_complete FROM peloton_sync_state WHERE user_id = %s AND data_type = 'workouts'",
            (user_id,),
        ).fetchone()
    return bool(row and row["history_complete"])


def _run_sync(user_id: int, full_history: bool = False) -> None:
    """Background sync for one person. Caller has already claimed `_tracker`."""
    pc = _import_peloton_client()
    try:
        tz_name = "Europe/London"
        with get_db_context() as conn:
            try:
                tz_name = str(zone_now(conn, user_id))
            except Exception:
                tz_name = "Europe/London"

        client = pc.PelotonClient(user_id=user_id)
        if not client.is_authenticated():
            _tracker.finish(
                user_id,
                error="Peloton session expired. Reconnect Peloton in Settings.",
                progress="Disconnected",
            )
            return

        was_complete = _history_complete(user_id)
        result = client.sync_workouts(
            full_history=full_history,
            default_tz=tz_name,
            on_progress=lambda msg: _tracker.set(user_id, progress=msg),
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        synced = int(result.get("synced") or 0)
        _tracker.finish(
            user_id,
            last_sync=now_iso,
            progress=f"Synced {synced} workout{'s' if synced != 1 else ''}",
            error=None,
        )

        # Trigger Fitness Brief auto-refresh on newly synced qualifying cardio
        # rides during incremental sync (never on initial connect / full backfill).
        new_workouts = result.get("new_workouts") or []
        if new_workouts and was_complete and not full_history:
            try:
                from ..services.fitness_insights_brief import maybe_refresh_fitness_brief_after_workout
                payload = [
                    {
                        "source": "peloton",
                        "activity_type": w.get("activity_type"),
                        "name": w.get("title"),
                        "duration_seconds": w.get("duration_seconds"),
                        "day": w.get("day"),
                    }
                    for w in new_workouts
                ]
                maybe_refresh_fitness_brief_after_workout(
                    user_id,
                    workouts=payload,
                    trigger="peloton_sync",
                )
            except db_context.PrincipalConflict:
                raise
            except Exception:
                logger.warning("peloton: fitness brief auto-refresh skipped (%s)", user_id)
    except pc.PelotonAuthError as exc:
        logger.warning("peloton: auth error during sync for user %s", user_id)
        _tracker.finish(user_id, error=str(exc), progress="Auth error")
    except pc.PelotonRateLimitError as exc:
        logger.warning("peloton: rate limit during sync for user %s", user_id)
        _tracker.finish(user_id, error=str(exc), progress="Rate limited")
    except Exception as exc:
        logger.exception("peloton: sync failed for user %s", user_id)
        _tracker.finish(user_id, error=f"Sync failed ({type(exc).__name__})", progress="Failed")


def _start_sync(
    user_id: int,
    *,
    full_history: bool = False,
    background_tasks: Optional[BackgroundTasks] = None,
) -> bool:
    if not _tracker.claim(user_id, progress="Connecting to Peloton…"):
        return False
    if background_tasks is not None:
        background_tasks.add_task(_run_sync, user_id, full_history)
    else:
        db_context.spawn(_run_sync, user_id, full_history, as_user_id=user_id)
    return True


@router.get("/auth/status")
def get_peloton_auth_status(user: User = Depends(require_auth)):
    """Check whether the current user has Peloton connected."""
    with get_db_context() as conn:
        tok = conn.execute(
            "SELECT refresh_token, expires_at, updated_at FROM oauth_tokens "
            "WHERE service = 'peloton' AND user_id = %s",
            (user.user_id,),
        ).fetchone()
        state = conn.execute(
            "SELECT last_sync_at, peloton_user_id, peloton_username, history_complete "
            "FROM peloton_sync_state WHERE user_id = %s AND data_type = 'workouts'",
            (user.user_id,),
        ).fetchone()
        count = conn.execute(
            "SELECT COUNT(*) FROM peloton_workouts WHERE user_id = %s",
            (user.user_id,),
        ).scalar(0)

    return {
        "connected": tok is not None,
        "has_refresh_token": bool(tok and tok["refresh_token"]),
        "username": state["peloton_username"] if state else None,
        "peloton_user_id": state["peloton_user_id"] if state else None,
        "last_sync": state["last_sync_at"] if state else None,
        "history_complete": bool(state["history_complete"]) if state else False,
        "workout_count": int(count or 0),
        "sync_enabled": os.getenv("PELOTON_SYNC_ENABLED", "1") != "0",
    }


@router.post("/auth/connect")
def connect_peloton(
    body: PelotonConnectRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_auth),
):
    """Connect a Peloton account via password-grant exchange or pasted tokens.

    Passwords are exchanged immediately with `auth.onepeloton.com` and NEVER
    stored or logged.
    """
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/peloton/auth/connect")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many Peloton connect attempts. Try again in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    pc = _import_peloton_client()
    token_data: dict = {}

    try:
        if body.method == "password":
            raw_pw = body.password.get_secret_value() if body.password is not None else ""
            if not (body.username and body.username.strip()) or not raw_pw:
                raise HTTPException(status_code=400, detail="Peloton email/username and password are required.")
            token_data = pc.exchange_password_for_tokens(body.username, raw_pw)
        else:
            access_tok = (body.access_token.get_secret_value() if body.access_token is not None else "").strip()
            refresh_tok = (body.refresh_token.get_secret_value() if body.refresh_token is not None else "").strip()
            if not access_tok and not refresh_tok:
                raise HTTPException(
                    status_code=400,
                    detail="Paste either a Peloton Bearer access token or a refresh token.",
                )
            if access_tok:
                token_data = {
                    "access_token": access_tok,
                    "refresh_token": refresh_tok or None,
                    "token_type": "Bearer",
                }
            else:
                token_data = pc.refresh_peloton_tokens(refresh_tok)
                if not token_data.get("refresh_token"):
                    token_data["refresh_token"] = refresh_tok

        # Verify token against /api/me (if access token is expired but we have a refresh token, refresh once)
        try:
            me = pc.fetch_peloton_me(token_data["access_token"])
        except pc.PelotonAuthError:
            if token_data.get("refresh_token") and body.method == "token":
                refreshed = pc.refresh_peloton_tokens(token_data["refresh_token"])
                if not refreshed.get("refresh_token"):
                    refreshed["refresh_token"] = token_data["refresh_token"]
                token_data = refreshed
                me = pc.fetch_peloton_me(token_data["access_token"])
            else:
                raise
    except pc.PelotonAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))

    puid = pc.validate_peloton_id(me.get("id"), "Peloton user ID")
    uname = (me.get("username") or "").strip() or None

    client = pc.PelotonClient(user_id=user.user_id)
    with get_db_context() as conn:
        client.save_tokens(
            token_data,
            peloton_user_id=puid,
            peloton_username=uname,
            preserve_refresh_token=False,
            conn=conn,
        )
        conn.commit()

    started = _start_sync(user.user_id, full_history=True, background_tasks=background_tasks)
    return {
        "connected": True,
        "username": uname,
        "peloton_user_id": puid,
        "has_refresh_token": bool(token_data.get("refresh_token")),
        "sync_started": started,
    }


@router.post("/sync")
def sync_peloton(
    background_tasks: BackgroundTasks,
    full_history: bool = Query(default=False),
    user: User = Depends(require_auth),
):
    """Trigger an incremental (or full-history) Peloton workout sync."""
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/peloton/sync")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many Peloton sync requests. Try again in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    with get_db_context() as conn:
        tok = conn.execute(
            "SELECT 1 FROM oauth_tokens WHERE service = 'peloton' AND user_id = %s",
            (user.user_id,),
        ).fetchone()
    if not tok:
        raise HTTPException(status_code=400, detail="Peloton is not connected.")

    started = _start_sync(user.user_id, full_history=full_history, background_tasks=background_tasks)
    return {"started": started, "status": _tracker.get(user.user_id)}


@router.get("/sync/status")
def get_peloton_sync_status(user: User = Depends(require_auth)):
    """Return current sync progress and durable sync state."""
    st = _tracker.get(user.user_id)
    with get_db_context() as conn:
        connected = bool(
            conn.execute(
                "SELECT 1 FROM oauth_tokens WHERE service = 'peloton' AND user_id = %s",
                (user.user_id,),
            ).fetchone()
        )
        row = conn.execute(
            "SELECT last_sync_at, history_complete FROM peloton_sync_state "
            "WHERE user_id = %s AND data_type = 'workouts'",
            (user.user_id,),
        ).fetchone()
    done = bool(row and row["history_complete"]) if connected else False
    last_sync = st.get("last_sync") or (row["last_sync_at"] if row else None)
    return {
        **st,
        "last_sync": last_sync,
        "state": _sync_state(st, connected, done),
        "history_complete": done,
    }


@router.post("/auth/disconnect")
@router.delete("/auth/disconnect")
def disconnect_peloton(user: User = Depends(require_auth)):
    """Disconnect Peloton and delete all stored Peloton tokens and workouts for this user."""
    with get_db_context() as conn:
        conn.execute(
            "DELETE FROM oauth_tokens WHERE service = 'peloton' AND user_id = %s",
            (user.user_id,),
        )
        conn.execute("DELETE FROM peloton_workouts WHERE user_id = %s", (user.user_id,))
        conn.execute("DELETE FROM peloton_sync_state WHERE user_id = %s", (user.user_id,))
        conn.commit()
    _tracker.set(user.user_id, running=False, progress=None, error=None, last_sync=None)
    return {"success": True, "message": "Peloton disconnected and all Peloton data removed"}


@router.get("/workouts")
def list_peloton_workouts(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    discipline: Optional[str] = None,
    user: User = Depends(require_auth),
):
    """List raw synced Peloton workouts for the signed-in user."""
    with get_db_context() as conn:
        where = "WHERE user_id = %s"
        params: list = [user.user_id]
        if start_date:
            where += " AND day >= %s"
            params.append(start_date)
        if end_date:
            where += " AND day <= %s"
            params.append(end_date)
        if discipline:
            where += " AND fitness_discipline = %s"
            params.append(discipline.strip().lower())

        total = conn.execute(f"SELECT COUNT(*) FROM peloton_workouts {where}", params).scalar(0)
        sql = f"""
            SELECT peloton_workout_id, day, start_time, end_time, timezone,
                   duration_seconds, fitness_discipline, activity_type, title,
                   instructor_name, ride_id, workout_type, status,
                   is_total_work_personal_record, is_outdoor,
                   total_work_kj, avg_output_watts, max_output_watts,
                   avg_cadence, max_cadence, avg_resistance, max_resistance,
                   avg_speed_kmh, max_speed_kmh, distance_meters, calories,
                   average_heart_rate, max_heart_rate,
                   leaderboard_rank, total_leaderboard_users, strive_score, synced_at
            FROM peloton_workouts
            {where}
            ORDER BY start_time DESC LIMIT %s OFFSET %s
        """
        rows = [dict(r) for r in conn.execute(sql, [*params, limit, offset]).fetchall()]
    return {"data": rows, "total": int(total or 0)}
