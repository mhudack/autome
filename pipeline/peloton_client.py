"""
Peloton API client with Auth0 token authentication (HUD-572).

Authentication:
  - Primary: exchanges email/username + password against Peloton's Auth0
    endpoint (`https://auth.onepeloton.com/oauth/token`) for an `access_token`
    + `refresh_token`. Passwords are NEVER stored or logged.
  - Fallback: accepts a pasted `access_token` (Bearer JWT) and/or
    `refresh_token` in case Peloton/Auth0 triggers MFA or bot checks.

Tokens are stored in `oauth_tokens` under `service = 'peloton'` (user-scoped).
All outbound requests strictly target `https://auth.onepeloton.com` and
`https://api.onepeloton.com` with explicit timeouts and redirects disabled.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from .database import get_connection

env_path = Path(__file__).parent.parent / ".env"
load_dotenv(env_path)

logger = logging.getLogger(__name__)

PELOTON_AUTH_URL = "https://auth.onepeloton.com/oauth/token"
PELOTON_API_BASE = "https://api.onepeloton.com"
PELOTON_API_HOST = "api.onepeloton.com"
PELOTON_DEFAULT_CLIENT_ID = "mgsmWCD0A8Qn6uz6mmqI6qeBNHH9IPwS"
PELOTON_DEFAULT_SCOPE = "openid offline_access"
PELOTON_USER_AGENT = "autome-peloton/1.0"
PELOTON_PLATFORM = "web"

_PELOTON_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

MI_TO_METERS = 1609.344
KM_TO_METERS = 1000.0
MPH_TO_KMH = 1.609344

MAX_GRAPH_POINTS = 360
MAX_BACKFILL_PAGES = 200
PAGE_LIMIT = 50
INCREMENTAL_OVERLAP_SECONDS = 86400  # 24h overlap for late-finalized workouts

# Peloton fitness_discipline -> canonical Autome activity_type
DISCIPLINE_TO_ACTIVITY: dict[str, str] = {
    "cycling": "cycling",
    "running": "running",
    "walking": "walking",
    "strength": "strength_training",
    "stretching": "stretching",
    "yoga": "yoga",
    "meditation": "meditation",
    "cardio": "cardio",
    "circuit": "HIIT",
    "bike_bootcamp": "HIIT",
    "tread_bootcamp": "HIIT",
    "caesar": "rowing",
    "rowing": "rowing",
    "caesar_bootcamp": "HIIT",
    "pilates": "pilates",
    "barre": "pilates",
    "boxing": "boxing",
}


def validate_peloton_id(value: Any, label: str = "Peloton ID") -> str:
    """Strictly validate an upstream Peloton identifier before interpolating it
    into any URL path or storing it (prevents path traversal / query injection)."""
    s = str(value or "").strip()
    if not _PELOTON_ID_RE.match(s):
        raise PelotonAuthError(f"Invalid {label} returned by Peloton.")
    return s


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PelotonError(Exception):
    """Base error for Peloton API operations."""


class PelotonAuthError(PelotonError):
    """Authentication or authorization error (never embeds tokens/passwords)."""


class PelotonRateLimitError(PelotonError):
    """Rate limit exceeded (HTTP 429)."""


def _client_id() -> str:
    return (os.getenv("PELOTON_CLIENT_ID") or "").strip() or PELOTON_DEFAULT_CLIENT_ID


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if f == f else None  # reject NaN
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    return int(round(f)) if f is not None else None


def _epoch_to_utc_iso(ts: Any) -> Optional[str]:
    f = _safe_float(ts)
    if f is None or f <= 0:
        return None
    return datetime.fromtimestamp(f, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_zone(tz_name: Optional[str]) -> ZoneInfo:
    if tz_name:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    return ZoneInfo("Europe/London")


def _epoch_to_local_day(ts: Any, tz_name: Optional[str]) -> Optional[str]:
    f = _safe_float(ts)
    if f is None or f <= 0:
        return None
    dt = datetime.fromtimestamp(f, tz=timezone.utc).astimezone(_safe_zone(tz_name))
    return dt.date().isoformat()


def _jwt_expiry(token: str) -> Optional[datetime]:
    """Best-effort read of `exp` claim from an unverified JWT payload (naive UTC)."""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        exp = _safe_float(payload.get("exp"))
        if exp and exp > 0:
            return datetime.fromtimestamp(exp, tz=timezone.utc).replace(tzinfo=None)
    except Exception:
        return None
    return None


def _normalize_activity(discipline: Optional[str]) -> str:
    d = (discipline or "").strip().lower()
    if not d:
        return "cardio"
    return DISCIPLINE_TO_ACTIVITY.get(d, d)


def _to_meters(value: Any, unit: Optional[str]) -> Optional[float]:
    v = _safe_float(value)
    if v is None or v < 0:
        return None
    u = (unit or "").strip().lower()
    if u in ("m", "meter", "meters"):
        return round(v, 1)
    if u in ("km", "kilometer", "kilometers"):
        return round(v * KM_TO_METERS, 1)
    # Peloton's default distance display_unit is miles ("mi")
    return round(v * MI_TO_METERS, 1)


def _to_kmh(value: Any, unit: Optional[str]) -> Optional[float]:
    v = _safe_float(value)
    if v is None or v < 0:
        return None
    u = (unit or "").strip().lower()
    if u in ("km/h", "kph", "kmh"):
        return round(v, 2)
    if u in ("m/s", "mps"):
        return round(v * 3.6, 2)
    # Peloton's default speed display_unit is "mph"
    return round(v * MPH_TO_KMH, 2)


def _downsample_series(values: list[Any], step: int) -> list[Any]:
    if step <= 1 or len(values) <= 1:
        return values
    return values[::step]


def parse_performance_graph(graph: Optional[dict]) -> dict[str, Any]:
    """Extract normalized summary metrics + compact time-series JSON from
    Peloton's `/api/workout/{id}/performance_graph` response."""
    if not isinstance(graph, dict):
        return {}

    out: dict[str, Any] = {}

    # 1. Cumulative summaries (total_output, distance, calories)
    for item in graph.get("summaries") or []:
        if not isinstance(item, dict):
            continue
        slug = (item.get("slug") or "").strip().lower()
        val = item.get("value")
        unit = item.get("display_unit")
        if slug in ("total_output", "total_work"):
            kj = _safe_float(val)
            if kj is not None:
                # Summaries report kJ; if unit says joules/j, convert
                if (unit or "").strip().lower() in ("j", "joules"):
                    kj = kj / 1000.0
                out["total_work_kj"] = round(kj, 2)
        elif slug == "distance":
            m = _to_meters(val, unit)
            if m is not None:
                out["distance_meters"] = m
        elif slug == "calories":
            cal = _safe_float(val)
            if cal is not None:
                out["calories"] = round(cal, 1)

    # 2. Average summaries (avg_output, avg_cadence, avg_resistance, avg_speed)
    for item in graph.get("average_summaries") or []:
        if not isinstance(item, dict):
            continue
        slug = (item.get("slug") or "").strip().lower()
        val = item.get("value")
        unit = item.get("display_unit")
        if slug == "avg_output":
            out["avg_output_watts"] = _safe_float(val)
        elif slug == "avg_cadence":
            out["avg_cadence"] = _safe_float(val)
        elif slug == "avg_resistance":
            out["avg_resistance"] = _safe_float(val)
        elif slug == "avg_speed":
            out["avg_speed_kmh"] = _to_kmh(val, unit)

    # 3. Time-series metrics + max values + HR zones
    raw_seconds = graph.get("seconds_since_pedaling_start")
    if not isinstance(raw_seconds, list):
        raw_seconds = []

    # Build a single valid-second index mask so parallel series stay aligned
    # and string-float seconds (e.g. "10.5") never crash int().
    valid_indices: list[int] = []
    parsed_seconds: list[int] = []
    for idx, raw_s in enumerate(raw_seconds):
        si = _safe_int(raw_s)
        if si is not None and si >= 0:
            valid_indices.append(idx)
            parsed_seconds.append(si)

    step = max(1, (len(valid_indices) + MAX_GRAPH_POINTS - 1) // MAX_GRAPH_POINTS) if valid_indices else 1
    sampled_indices = valid_indices[::step]

    def _align_series(vals: list[Any], conv) -> list[Any]:
        if sampled_indices:
            return [conv(vals[i]) if i < len(vals) else None for i in sampled_indices]
        s_step = max(1, (len(vals) + MAX_GRAPH_POINTS - 1) // MAX_GRAPH_POINTS)
        return [conv(v) for v in _downsample_series(vals, s_step)]

    series: dict[str, Any] = {}
    if parsed_seconds:
        series["seconds"] = parsed_seconds[::step]

    for m in graph.get("metrics") or []:
        if not isinstance(m, dict):
            continue
        slug = (m.get("slug") or "").strip().lower()
        avg_v = _safe_float(m.get("average_value"))
        max_v = _safe_float(m.get("max_value"))
        unit = m.get("display_unit")
        vals = m.get("values") if isinstance(m.get("values"), list) else None

        if slug == "output":
            if out.get("avg_output_watts") is None and avg_v is not None:
                out["avg_output_watts"] = round(avg_v, 1)
            if max_v is not None:
                out["max_output_watts"] = round(max_v, 1)
            if vals:
                series["output"] = _align_series(vals, _safe_int)
        elif slug == "cadence":
            if out.get("avg_cadence") is None and avg_v is not None:
                out["avg_cadence"] = round(avg_v, 1)
            if max_v is not None:
                out["max_cadence"] = round(max_v, 1)
            if vals:
                series["cadence"] = _align_series(vals, _safe_int)
        elif slug == "resistance":
            if out.get("avg_resistance") is None and avg_v is not None:
                out["avg_resistance"] = round(avg_v, 1)
            if max_v is not None:
                out["max_resistance"] = round(max_v, 1)
            if vals:
                series["resistance"] = _align_series(vals, _safe_int)
        elif slug == "speed":
            if out.get("avg_speed_kmh") is None and avg_v is not None:
                out["avg_speed_kmh"] = _to_kmh(avg_v, unit)
            if max_v is not None:
                out["max_speed_kmh"] = _to_kmh(max_v, unit)
            if vals:
                series["speed_kmh"] = _align_series(vals, lambda v, u=unit: _to_kmh(v, u))
        elif slug == "heart_rate":
            if avg_v is not None:
                out["average_heart_rate"] = round(avg_v, 1)
            if max_v is not None:
                out["max_heart_rate"] = _safe_int(max_v)
            if vals:
                series["heart_rate"] = _align_series(vals, _safe_int)
            zones = m.get("zones")
            if isinstance(zones, list) and zones:
                series["hr_zones"] = [
                    {
                        "name": z.get("display_name") or z.get("slug"),
                        "slug": z.get("slug"),
                        "min_bpm": _safe_int(z.get("min_value")),
                        "max_bpm": _safe_int(z.get("max_value")),
                        "duration": _safe_int(z.get("duration")),
                    }
                    for z in zones
                    if isinstance(z, dict)
                ]

    if series:
        out["performance_graph_json"] = json.dumps(series, separators=(",", ":"))
    return out


def normalize_peloton_workout(
    raw: dict[str, Any],
    graph: Optional[dict[str, Any]] = None,
    *,
    default_tz: str = "Europe/London",
) -> Optional[dict[str, Any]]:
    """Convert raw Peloton workout + optional performance_graph into a
    normalized row dict ready for `peloton_workouts`."""
    wid = str(raw.get("id") or "").strip()
    if not wid or not _PELOTON_ID_RE.match(wid):
        return None

    status = str(raw.get("status") or "").strip().upper()
    if status and status != "COMPLETE":
        return None

    start_epoch = _safe_float(raw.get("start_time")) or _safe_float(raw.get("created_at"))
    end_epoch = _safe_float(raw.get("end_time"))
    if start_epoch is None or start_epoch <= 0:
        return None

    tz_name = (raw.get("timezone") or "").strip() or default_tz
    start_iso = _epoch_to_utc_iso(start_epoch)
    end_iso = _epoch_to_utc_iso(end_epoch) if end_epoch and end_epoch > start_epoch else None
    day = _epoch_to_local_day(start_epoch, tz_name)
    if not start_iso or not day:
        return None

    ride = raw.get("ride") if isinstance(raw.get("ride"), dict) else {}
    instructor = ride.get("instructor") if isinstance(ride.get("instructor"), dict) else {}
    instructor_name = (instructor.get("name") or "").strip() or None

    # Prefer graph.duration (actual active pedaling time — excludes pause time
    # and reflects early exits), falling back to wall-clock elapsed / ride duration.
    graph_dur = _safe_int(graph.get("duration")) if isinstance(graph, dict) else None
    duration = graph_dur if graph_dur and graph_dur > 0 else None
    if duration is None and end_epoch and end_epoch > start_epoch:
        actual_dur = int(round(end_epoch - start_epoch))
        if actual_dur > 0:
            duration = actual_dur
    if duration is None:
        duration = _safe_int(ride.get("duration"))

    discipline = (raw.get("fitness_discipline") or ride.get("fitness_discipline") or "cardio").strip().lower()
    activity_type = _normalize_activity(discipline)

    title = (ride.get("title") or raw.get("title") or raw.get("name") or "").strip()
    if not title:
        title = f"Peloton {discipline.replace('_', ' ').title()}"

    total_work_j = _safe_float(raw.get("total_work"))
    total_work_kj = round(total_work_j / 1000.0, 2) if total_work_j is not None and total_work_j > 0 else None

    effort = raw.get("effort_zones") if isinstance(raw.get("effort_zones"), dict) else {}
    strive_score = _safe_float(effort.get("total_effort_points"))

    parsed_graph = parse_performance_graph(graph)
    if parsed_graph.get("total_work_kj") is not None and total_work_kj is None:
        total_work_kj = parsed_graph["total_work_kj"]

    # Trim raw_json to safe non-sensitive workout metadata
    trimmed_raw = {
        "id": wid,
        "created_at": raw.get("created_at"),
        "start_time": raw.get("start_time"),
        "end_time": raw.get("end_time"),
        "fitness_discipline": discipline,
        "workout_type": raw.get("workout_type"),
        "status": status or "COMPLETE",
        "is_outdoor": bool(raw.get("is_outdoor")),
        "is_total_work_personal_record": bool(raw.get("is_total_work_personal_record")),
        "leaderboard_rank": _safe_int(raw.get("leaderboard_rank")),
        "total_leaderboard_users": _safe_int(raw.get("total_leaderboard_users")),
        "ride_title": ride.get("title"),
        "ride_id": ride.get("id"),
        "instructor_name": instructor_name,
    }

    return {
        "peloton_workout_id": wid,
        "day": day,
        "start_time": start_iso,
        "end_time": end_iso,
        "timezone": tz_name,
        "duration_seconds": duration,
        "fitness_discipline": discipline,
        "activity_type": activity_type,
        "title": title,
        "instructor_name": instructor_name,
        "ride_id": str(ride.get("id")) if ride.get("id") else None,
        "workout_type": (raw.get("workout_type") or "").strip() or None,
        "status": status or "COMPLETE",
        "is_total_work_personal_record": bool(raw.get("is_total_work_personal_record")),
        "is_outdoor": bool(raw.get("is_outdoor")),
        "total_work_kj": total_work_kj,
        "avg_output_watts": parsed_graph.get("avg_output_watts"),
        "max_output_watts": parsed_graph.get("max_output_watts"),
        "avg_cadence": parsed_graph.get("avg_cadence"),
        "max_cadence": parsed_graph.get("max_cadence"),
        "avg_resistance": parsed_graph.get("avg_resistance"),
        "max_resistance": parsed_graph.get("max_resistance"),
        "avg_speed_kmh": parsed_graph.get("avg_speed_kmh"),
        "max_speed_kmh": parsed_graph.get("max_speed_kmh"),
        "distance_meters": parsed_graph.get("distance_meters"),
        "calories": parsed_graph.get("calories"),
        "average_heart_rate": parsed_graph.get("average_heart_rate"),
        "max_heart_rate": parsed_graph.get("max_heart_rate"),
        "leaderboard_rank": _safe_int(raw.get("leaderboard_rank")),
        "total_leaderboard_users": _safe_int(raw.get("total_leaderboard_users")),
        "strive_score": round(strive_score, 1) if strive_score is not None else None,
        "performance_graph_json": parsed_graph.get("performance_graph_json"),
        "raw_json": json.dumps(trimmed_raw, separators=(",", ":")),
        "created_at_epoch": _safe_int(raw.get("created_at")) or _safe_int(start_epoch),
    }


def exchange_password_for_tokens(username: str, password: str) -> dict[str, Any]:
    """Exchange Peloton username/email + password via Auth0 password grant.

    Never stores or logs the password. Raises PelotonAuthError with a clear
    message on failure (including MFA / Auth0 challenge guidance).
    """
    if not username.strip() or not password:
        raise PelotonAuthError("Email/username and password are required.")

    payload = {
        "grant_type": "password",
        "client_id": _client_id(),
        "scope": PELOTON_DEFAULT_SCOPE,
        "username": username.strip(),
        "password": password,
    }
    try:
        resp = requests.post(
            PELOTON_AUTH_URL,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": PELOTON_USER_AGENT,
            },
            timeout=(10, 20),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise PelotonAuthError(f"Could not reach Peloton auth service ({type(exc).__name__}).") from exc

    if resp.status_code == 200:
        try:
            data = resp.json()
        except ValueError as exc:
            raise PelotonAuthError("Peloton auth returned a non-JSON response (possible bot check).") from exc
        if not isinstance(data, dict) or not data.get("access_token"):
            raise PelotonAuthError("Peloton auth did not return an access token.")
        return data

    err_code = ""
    err_desc = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            err_code = str(body.get("error") or "")
            err_desc = str(body.get("error_description") or "")
    except Exception:
        pass

    if err_code in ("invalid_grant", "access_denied") and "mfa" not in err_desc.lower():
        raise PelotonAuthError(
            "Peloton rejected that email/username or password. Check your credentials, "
            "or use the Bearer / refresh token option if your account uses MFA or SSO."
        )
    if "mfa" in err_code.lower() or "mfa" in err_desc.lower():
        raise PelotonAuthError(
            "Your Peloton account requires MFA. Connect using the Bearer / refresh token fallback instead."
        )
    if resp.status_code in (401, 403):
        raise PelotonAuthError(
            "Peloton blocked direct password sign-in (Auth0/bot check or MFA). "
            "Use the Bearer / refresh token fallback below."
        )
    raise PelotonAuthError(f"Peloton sign-in failed (HTTP {resp.status_code}).")


def refresh_peloton_tokens(refresh_token: str) -> dict[str, Any]:
    """Exchange a Peloton Auth0 refresh_token for a new access_token."""
    if not refresh_token or not refresh_token.strip():
        raise PelotonAuthError("No Peloton refresh token available.")

    payload = {
        "grant_type": "refresh_token",
        "client_id": _client_id(),
        "refresh_token": refresh_token.strip(),
    }
    try:
        resp = requests.post(
            PELOTON_AUTH_URL,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": PELOTON_USER_AGENT,
            },
            timeout=(10, 20),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise PelotonAuthError(f"Could not reach Peloton auth service ({type(exc).__name__}).") from exc

    if resp.status_code != 200:
        raise PelotonAuthError(f"Peloton token refresh failed (HTTP {resp.status_code}). Reconnect Peloton in Settings.")
    try:
        data = resp.json()
    except ValueError as exc:
        raise PelotonAuthError("Peloton token refresh returned a non-JSON response.") from exc
    if not isinstance(data, dict) or not data.get("access_token"):
        raise PelotonAuthError("Peloton token refresh returned no access token.")
    return data


def fetch_peloton_me(access_token: str) -> dict[str, Any]:
    """Verify a Peloton access token and return user profile (`id`, `username`)."""
    token = access_token.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise PelotonAuthError("Access token is empty.")

    try:
        resp = requests.get(
            f"{PELOTON_API_BASE}/api/me",
            headers={
                "Authorization": f"Bearer {token}",
                "Peloton-Platform": PELOTON_PLATFORM,
                "User-Agent": PELOTON_USER_AGENT,
                "Accept": "application/json",
            },
            timeout=(10, 20),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise PelotonAuthError(f"Could not reach Peloton API ({type(exc).__name__}).") from exc

    if resp.status_code in (401, 403):
        raise PelotonAuthError("Peloton rejected the access token. Check that it is valid and unexpired.")
    if resp.status_code != 200:
        raise PelotonAuthError(f"Peloton profile check failed (HTTP {resp.status_code}).")
    try:
        data = resp.json()
    except ValueError as exc:
        raise PelotonAuthError("Peloton /api/me returned a non-JSON response.") from exc
    if not isinstance(data, dict) or not data.get("id"):
        raise PelotonAuthError("Peloton /api/me returned an unexpected payload.")
    validate_peloton_id(data["id"], "Peloton user ID")
    return data


class PelotonClient:
    """User-scoped Peloton API client with automatic token refresh and DB sync."""

    def __init__(self, user_id: int):
        if user_id is None:
            raise ValueError("PelotonClient requires a non-null user_id")
        self.user_id = int(user_id)
        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.expires_at: Optional[datetime] = None
        self.peloton_user_id: Optional[str] = None
        self.peloton_username: Optional[str] = None
        self.session = requests.Session()
        self.session.headers.update({
            "Peloton-Platform": PELOTON_PLATFORM,
            "User-Agent": PELOTON_USER_AGENT,
            "Accept": "application/json",
        })
        self._load_tokens()

    def _load_tokens(self) -> None:
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT access_token, refresh_token, expires_at "
                "FROM oauth_tokens WHERE service = 'peloton' AND user_id = ?",
                (self.user_id,),
            ).fetchone()
            if row:
                self.access_token = row["access_token"]
                self.refresh_token = row["refresh_token"]
                self.expires_at = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
            else:
                self.access_token = None
                self.refresh_token = None
                self.expires_at = None

            state = conn.execute(
                "SELECT peloton_user_id, peloton_username "
                "FROM peloton_sync_state WHERE user_id = ? AND data_type = 'workouts'",
                (self.user_id,),
            ).fetchone()
            if state:
                self.peloton_user_id = state["peloton_user_id"]
                self.peloton_username = state["peloton_username"]
        finally:
            conn.close()

    def save_tokens(
        self,
        token_data: dict[str, Any],
        *,
        peloton_user_id: Optional[str] = None,
        peloton_username: Optional[str] = None,
        preserve_refresh_token: bool = True,
        conn=None,
    ) -> None:
        if peloton_user_id is not None:
            peloton_user_id = validate_peloton_id(peloton_user_id, "Peloton user ID")
        own = conn is None
        conn = conn or get_connection()
        try:
            access_token = str(token_data["access_token"]).strip()
            if access_token.lower().startswith("bearer "):
                access_token = access_token[7:].strip()

            refresh_token = token_data.get("refresh_token")
            if refresh_token is None and preserve_refresh_token:
                refresh_token = self.refresh_token

            expires_at: Optional[datetime] = None
            if token_data.get("expires_in"):
                expires_at = _utc_now_naive() + timedelta(seconds=int(token_data["expires_in"]))
            else:
                expires_at = _jwt_expiry(access_token)

            conn.execute(
                """
                INSERT OR REPLACE INTO oauth_tokens
                (user_id, service, access_token, refresh_token, token_type, expires_at, scope, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.user_id,
                    "peloton",
                    access_token,
                    refresh_token,
                    token_data.get("token_type", "Bearer"),
                    expires_at.isoformat() if expires_at else None,
                    token_data.get("scope", PELOTON_DEFAULT_SCOPE),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

            if peloton_user_id or peloton_username:
                conn.execute(
                    """
                    INSERT INTO peloton_sync_state (user_id, data_type, peloton_user_id, peloton_username)
                    VALUES (?, 'workouts', ?, ?)
                    ON CONFLICT (user_id, data_type) DO UPDATE SET
                        peloton_user_id = COALESCE(EXCLUDED.peloton_user_id, peloton_sync_state.peloton_user_id),
                        peloton_username = COALESCE(EXCLUDED.peloton_username, peloton_sync_state.peloton_username)
                    """,
                    (self.user_id, peloton_user_id, peloton_username),
                )

            if own:
                conn.commit()

            self.access_token = access_token
            self.refresh_token = refresh_token
            self.expires_at = expires_at
            if peloton_user_id:
                self.peloton_user_id = peloton_user_id
            if peloton_username:
                self.peloton_username = peloton_username
        finally:
            if own:
                conn.close()

    def is_authenticated(self) -> bool:
        if not self.access_token and not self.refresh_token:
            return False
        now_utc = _utc_now_naive()
        expired = bool(self.expires_at and now_utc >= self.expires_at - timedelta(minutes=5))
        if not self.access_token or expired:
            if not self.refresh_token:
                # Access-only token: valid only until its actual expiry
                return bool(self.access_token and (self.expires_at is None or now_utc < self.expires_at))
            try:
                self._refresh_access_token()
            except PelotonAuthError:
                return False
        return True

    def _still_connected(self, conn) -> bool:
        row = conn.execute(
            "SELECT 1 FROM oauth_tokens WHERE service = 'peloton' AND user_id = ?",
            (self.user_id,),
        ).fetchone()
        return row is not None

    def _refresh_access_token(self) -> None:
        if not self.refresh_token:
            raise PelotonAuthError("Peloton session expired and no refresh token is stored. Reconnect in Settings.")
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT access_token, refresh_token, expires_at FROM oauth_tokens "
                "WHERE service = 'peloton' AND user_id = ? FOR UPDATE",
                (self.user_id,),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise PelotonAuthError("Peloton was disconnected.")
            if row["refresh_token"] and row["refresh_token"] != self.refresh_token:
                self.access_token = row["access_token"]
                self.refresh_token = row["refresh_token"]
                self.expires_at = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
                conn.rollback()
                return
            token_data = refresh_peloton_tokens(self.refresh_token)
            self.save_tokens(token_data, conn=conn)
            conn.commit()
        finally:
            conn.close()

    def _request(self, path: str, params: Optional[dict] = None) -> dict[str, Any]:
        if not path.startswith("/") or any(tok in path for tok in ("..", "?", "#", "\r", "\n")):
            raise ValueError("Invalid Peloton API path")
        if not self.is_authenticated():
            raise PelotonAuthError("Peloton is not connected.")

        url = f"{PELOTON_API_BASE}{path}"
        if urlsplit(url).hostname != PELOTON_API_HOST:
            raise ValueError("Peloton API URL must target api.onepeloton.com")
        for attempt in range(2):
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    timeout=(10, 30),
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                raise PelotonError(f"Peloton API request failed ({type(exc).__name__}).") from exc

            if resp.status_code == 401 and attempt == 0 and self.refresh_token:
                self._refresh_access_token()
                continue
            if resp.status_code == 429:
                raise PelotonRateLimitError("Peloton API rate limit hit; try again shortly.")
            if resp.status_code in (401, 403):
                raise PelotonAuthError("Peloton rejected the stored token. Reconnect Peloton in Settings.")
            if resp.status_code == 404:
                return {}
            if resp.status_code != 200:
                raise PelotonError(f"Peloton API returned HTTP {resp.status_code}.")
            try:
                data = resp.json()
            except ValueError as exc:
                raise PelotonError("Peloton API returned a non-JSON response.") from exc
            return data if isinstance(data, dict) else {}

        raise PelotonAuthError("Peloton authentication failed after token refresh.")

    def ensure_user_id(self) -> str:
        if self.peloton_user_id:
            return validate_peloton_id(self.peloton_user_id, "Peloton user ID")
        me = self._request("/api/me")
        uid = validate_peloton_id(me.get("id"), "Peloton user ID")
        uname = (me.get("username") or "").strip() or None
        conn = get_connection()
        try:
            if not self._still_connected(conn):
                conn.rollback()
                raise PelotonAuthError("Peloton was disconnected.")
            conn.execute(
                """
                INSERT INTO peloton_sync_state (user_id, data_type, peloton_user_id, peloton_username)
                VALUES (?, 'workouts', ?, ?)
                ON CONFLICT (user_id, data_type) DO UPDATE SET
                    peloton_user_id = EXCLUDED.peloton_user_id,
                    peloton_username = COALESCE(EXCLUDED.peloton_username, peloton_sync_state.peloton_username)
                """,
                (self.user_id, uid, uname),
            )
            conn.commit()
        finally:
            conn.close()
        self.peloton_user_id = uid
        self.peloton_username = uname
        return uid

    def fetch_workouts_page(self, page: int = 0, limit: int = PAGE_LIMIT) -> dict[str, Any]:
        puid = quote(self.ensure_user_id(), safe="")
        return self._request(
            f"/api/user/{puid}/workouts",
            params={
                "joins": "ride,ride.instructor",
                "limit": limit,
                "page": page,
                "sort_by": "-created",
            },
        )

    def fetch_performance_graph(self, peloton_workout_id: str, every_n: int = 5) -> Optional[dict[str, Any]]:
        try:
            safe_wid = quote(validate_peloton_id(peloton_workout_id, "Peloton workout ID"), safe="")
            data = self._request(
                f"/api/workout/{safe_wid}/performance_graph",
                params={"every_n": every_n},
            )
            return data or None
        except PelotonRateLimitError:
            raise
        except PelotonError:
            logger.warning("peloton: performance_graph fetch skipped for a workout")
            return None

    def sync_workouts(
        self,
        *,
        full_history: bool = False,
        default_tz: str = "Europe/London",
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> dict[str, Any]:
        """Sync completed Peloton workouts + performance graphs into Postgres.

        Returns {"synced": int, "new_workouts": list[dict], "pages": int}.
        """
        conn = get_connection()
        try:
            state = conn.execute(
                "SELECT last_workout_created_at, history_complete, peloton_user_id, peloton_username "
                "FROM peloton_sync_state WHERE user_id = ? AND data_type = 'workouts'",
                (self.user_id,),
            ).fetchone()
            last_created = int(state["last_workout_created_at"]) if state and state["last_workout_created_at"] else None
            history_complete = bool(state["history_complete"]) if state else False
            incremental = (not full_history) and history_complete and (last_created is not None)
            cutoff_epoch = (last_created - INCREMENTAL_OVERLAP_SECONDS) if incremental and last_created else None

            existing_rows = conn.execute(
                "SELECT peloton_workout_id, performance_graph_json FROM peloton_workouts WHERE user_id = ?",
                (self.user_id,),
            ).fetchall()
            existing_ids = {r["peloton_workout_id"] for r in existing_rows}
            has_graph_ids = {r["peloton_workout_id"] for r in existing_rows if r["performance_graph_json"]}
        finally:
            conn.close()

        synced = 0
        pages = 0
        newest_created: Optional[int] = last_created
        new_workouts: list[dict[str, Any]] = []
        reached_end = False

        for page in range(MAX_BACKFILL_PAGES):
            if on_progress:
                on_progress(f"Fetching workouts (page {page + 1})")
            resp = self.fetch_workouts_page(page=page, limit=PAGE_LIMIT)
            items = resp.get("data") or []
            pages += 1
            if not items:
                reached_end = True
                break

            page_rows: list[dict[str, Any]] = []
            all_older_than_cutoff = incremental and cutoff_epoch is not None

            for raw in items:
                if not isinstance(raw, dict):
                    continue
                created_ep = _safe_int(raw.get("created_at")) or _safe_int(raw.get("start_time"))
                if created_ep and (newest_created is None or created_ep > newest_created):
                    newest_created = created_ep
                if cutoff_epoch is not None and created_ep is not None and created_ep >= cutoff_epoch:
                    all_older_than_cutoff = False

                wid = str(raw.get("id") or "").strip()
                if not wid:
                    continue
                status = str(raw.get("status") or "").strip().upper()
                if status and status != "COMPLETE":
                    continue

                graph = None
                if wid not in has_graph_ids:
                    try:
                        graph = self.fetch_performance_graph(wid)
                    except PelotonRateLimitError:
                        # Pause briefly and continue without losing the page
                        time.sleep(2.0)
                        graph = None

                norm = normalize_peloton_workout(raw, graph, default_tz=default_tz)
                if norm:
                    page_rows.append(norm)

            if page_rows:
                now_iso = datetime.now(timezone.utc).isoformat()
                conn = get_connection()
                try:
                    # Abort cleanly if user disconnected mid-sync so deleted rows
                    # can never be resurrected (HUD-572 security review).
                    if not self._still_connected(conn):
                        conn.rollback()
                        return {
                            "synced": synced,
                            "new_workouts": [],
                            "pages": pages,
                            "history_complete": False,
                            "aborted": True,
                        }
                    for row in page_rows:
                        is_new = row["peloton_workout_id"] not in existing_ids
                        conn.execute(
                            """
                            INSERT INTO peloton_workouts (
                                user_id, peloton_workout_id, day, start_time, end_time, timezone,
                                duration_seconds, fitness_discipline, activity_type, title,
                                instructor_name, ride_id, workout_type, status,
                                is_total_work_personal_record, is_outdoor,
                                total_work_kj, avg_output_watts, max_output_watts,
                                avg_cadence, max_cadence, avg_resistance, max_resistance,
                                avg_speed_kmh, max_speed_kmh, distance_meters, calories,
                                average_heart_rate, max_heart_rate,
                                leaderboard_rank, total_leaderboard_users, strive_score,
                                performance_graph_json, raw_json, synced_at
                            ) VALUES (
                                ?, ?, ?, ?, ?, ?,
                                ?, ?, ?, ?,
                                ?, ?, ?, ?,
                                ?, ?,
                                ?, ?, ?,
                                ?, ?, ?, ?,
                                ?, ?, ?, ?,
                                ?, ?,
                                ?, ?, ?,
                                ?, ?, ?
                            )
                            ON CONFLICT (user_id, peloton_workout_id) DO UPDATE SET
                                day = EXCLUDED.day,
                                start_time = EXCLUDED.start_time,
                                end_time = EXCLUDED.end_time,
                                timezone = EXCLUDED.timezone,
                                duration_seconds = EXCLUDED.duration_seconds,
                                fitness_discipline = EXCLUDED.fitness_discipline,
                                activity_type = EXCLUDED.activity_type,
                                title = EXCLUDED.title,
                                instructor_name = EXCLUDED.instructor_name,
                                ride_id = EXCLUDED.ride_id,
                                workout_type = EXCLUDED.workout_type,
                                status = EXCLUDED.status,
                                is_total_work_personal_record = EXCLUDED.is_total_work_personal_record,
                                is_outdoor = EXCLUDED.is_outdoor,
                                total_work_kj = COALESCE(EXCLUDED.total_work_kj, peloton_workouts.total_work_kj),
                                avg_output_watts = COALESCE(EXCLUDED.avg_output_watts, peloton_workouts.avg_output_watts),
                                max_output_watts = COALESCE(EXCLUDED.max_output_watts, peloton_workouts.max_output_watts),
                                avg_cadence = COALESCE(EXCLUDED.avg_cadence, peloton_workouts.avg_cadence),
                                max_cadence = COALESCE(EXCLUDED.max_cadence, peloton_workouts.max_cadence),
                                avg_resistance = COALESCE(EXCLUDED.avg_resistance, peloton_workouts.avg_resistance),
                                max_resistance = COALESCE(EXCLUDED.max_resistance, peloton_workouts.max_resistance),
                                avg_speed_kmh = COALESCE(EXCLUDED.avg_speed_kmh, peloton_workouts.avg_speed_kmh),
                                max_speed_kmh = COALESCE(EXCLUDED.max_speed_kmh, peloton_workouts.max_speed_kmh),
                                distance_meters = COALESCE(EXCLUDED.distance_meters, peloton_workouts.distance_meters),
                                calories = COALESCE(EXCLUDED.calories, peloton_workouts.calories),
                                average_heart_rate = COALESCE(EXCLUDED.average_heart_rate, peloton_workouts.average_heart_rate),
                                max_heart_rate = COALESCE(EXCLUDED.max_heart_rate, peloton_workouts.max_heart_rate),
                                leaderboard_rank = COALESCE(EXCLUDED.leaderboard_rank, peloton_workouts.leaderboard_rank),
                                total_leaderboard_users = COALESCE(EXCLUDED.total_leaderboard_users, peloton_workouts.total_leaderboard_users),
                                strive_score = COALESCE(EXCLUDED.strive_score, peloton_workouts.strive_score),
                                performance_graph_json = COALESCE(EXCLUDED.performance_graph_json, peloton_workouts.performance_graph_json),
                                raw_json = EXCLUDED.raw_json,
                                synced_at = EXCLUDED.synced_at
                            """,
                            (
                                self.user_id,
                                row["peloton_workout_id"],
                                row["day"],
                                row["start_time"],
                                row["end_time"],
                                row["timezone"],
                                row["duration_seconds"],
                                row["fitness_discipline"],
                                row["activity_type"],
                                row["title"],
                                row["instructor_name"],
                                row["ride_id"],
                                row["workout_type"],
                                row["status"],
                                row["is_total_work_personal_record"],
                                row["is_outdoor"],
                                row["total_work_kj"],
                                row["avg_output_watts"],
                                row["max_output_watts"],
                                row["avg_cadence"],
                                row["max_cadence"],
                                row["avg_resistance"],
                                row["max_resistance"],
                                row["avg_speed_kmh"],
                                row["max_speed_kmh"],
                                row["distance_meters"],
                                row["calories"],
                                row["average_heart_rate"],
                                row["max_heart_rate"],
                                row["leaderboard_rank"],
                                row["total_leaderboard_users"],
                                row["strive_score"],
                                row["performance_graph_json"],
                                row["raw_json"],
                                now_iso,
                            ),
                        )
                        synced += 1
                        if is_new:
                            existing_ids.add(row["peloton_workout_id"])
                            new_workouts.append(row)
                        if row["performance_graph_json"]:
                            has_graph_ids.add(row["peloton_workout_id"])
                    conn.commit()
                finally:
                    conn.close()

            if all_older_than_cutoff:
                reached_end = True
                break

            page_count = _safe_int(resp.get("page_count"))
            if page_count is not None and (page + 1) >= page_count:
                reached_end = True
                break
            if len(items) < PAGE_LIMIT:
                reached_end = True
                break

        now_iso = datetime.now(timezone.utc).isoformat()
        conn = get_connection()
        try:
            if not self._still_connected(conn):
                conn.rollback()
                return {
                    "synced": synced,
                    "new_workouts": [],
                    "pages": pages,
                    "history_complete": False,
                    "aborted": True,
                }
            conn.execute(
                """
                INSERT INTO peloton_sync_state (
                    user_id, data_type, last_sync_at, peloton_user_id, peloton_username,
                    last_workout_created_at, history_complete
                ) VALUES (?, 'workouts', ?, ?, ?, ?, ?)
                ON CONFLICT (user_id, data_type) DO UPDATE SET
                    last_sync_at = EXCLUDED.last_sync_at,
                    peloton_user_id = COALESCE(EXCLUDED.peloton_user_id, peloton_sync_state.peloton_user_id),
                    peloton_username = COALESCE(EXCLUDED.peloton_username, peloton_sync_state.peloton_username),
                    last_workout_created_at = COALESCE(EXCLUDED.last_workout_created_at, peloton_sync_state.last_workout_created_at),
                    history_complete = peloton_sync_state.history_complete OR EXCLUDED.history_complete
                """,
                (
                    self.user_id,
                    now_iso,
                    self.peloton_user_id,
                    self.peloton_username,
                    newest_created,
                    bool(reached_end or history_complete),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "synced": synced,
            "new_workouts": new_workouts,
            "pages": pages,
            "history_complete": bool(reached_end or history_complete),
        }
