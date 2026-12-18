"""
Oura Ring API client with OAuth2 authentication.
Handles data fetching, token management, and database sync.
"""

import os
import json
import math
import sqlite3
from pathlib import Path
from dotenv import load_dotenv

# Load .env file from project root
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(env_path)
import secrets
import webbrowser
from datetime import date, datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlencode, urlparse, parse_qs
from typing import Optional, Generator
from pathlib import Path

import time

import requests

from .database import get_connection

# Oura API configuration
OURA_AUTH_URL = "https://cloud.ouraring.com/oauth/authorize"
OURA_TOKEN_URL = "https://api.ouraring.com/oauth/token"
OURA_API_BASE = "https://api.ouraring.com/v2/usercollection"

# Default scopes for full data access
DEFAULT_SCOPES = [
    "personal",
    "daily",
    "heartrate",
    "workout",
    "tag",
    "session",
    "spo2",
]


class OuraAuthError(Exception):
    """Raised when authentication fails."""
    pass


class TokenRefreshError(OuraAuthError):
    """Oura refused to renew the sign-in: the person has to reconnect."""


class SyncStepError(Exception):
    """A collection failed during a sync; `step` names which one."""
    def __init__(self, step: str, cause: Exception):
        super().__init__(f"{step}: {cause}")
        self.step = step
        self.cause = cause


# A first sync imports this many recent days first, so last night shows up
# within seconds, then goes back for the history.
RECENT_DAYS = 14


class OuraAPIError(Exception):
    """Raised when API request fails. `status` is Oura's HTTP status, or None
    when there was no answer at all."""
    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


def is_transient(error: Exception) -> bool:
    """Whether a failed fetch says nothing about what Oura holds: no answer
    at all, a 429 or a 5xx. Any other status is Oura's answer for this ring,
    plan or token (404: no such collection; 401/403: the grant doesn't cover
    it; 426: the person's Oura app is too old to share it)."""
    status = getattr(error, "status", None)
    return status is None or status == 429 or status >= 500


class OuraClient:
    """
    Oura Ring API client with OAuth2 authentication.

    Usage:
        client = OuraClient(user_id=1)

        # First time: authorize
        if not client.is_authenticated():
            client.authorize()

        # Fetch data
        sleep_data = client.get_daily_sleep(start_date="2024-01-01")
    """

    def __init__(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        redirect_port: int = 8765,
        user_id: int = None,
    ):
        self.client_id = client_id or os.getenv("OURA_CLIENT_ID")
        self.client_secret = client_secret or os.getenv("OURA_CLIENT_SECRET")
        self.redirect_port = redirect_port
        self.redirect_uri = f"http://localhost:{redirect_port}/callback"
        self.user_id = user_id

        if not self.client_id or not self.client_secret:
            raise OuraAuthError(
                "OURA_CLIENT_ID and OURA_CLIENT_SECRET environment variables required.\n"
                "Get these from https://cloud.ouraring.com/oauth/applications"
            )

        self.session = requests.Session()
        self._load_tokens()

    def _load_tokens(self):
        """Load tokens from database for this user."""
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT access_token, refresh_token, expires_at FROM oauth_tokens WHERE service = 'oura' AND user_id = ?",
                (self.user_id,)
            ).fetchone()

            if row:
                self.access_token = row['access_token']
                self.refresh_token = row['refresh_token']
                self.expires_at = datetime.fromisoformat(row['expires_at']) if row['expires_at'] else None
                self.session.headers['Authorization'] = f"Bearer {self.access_token}"
            else:
                self.access_token = None
                self.refresh_token = None
                self.expires_at = None
        finally:
            conn.close()

    def _save_tokens(self, token_data: dict, conn=None):
        """Save tokens to database for this user (in `conn`'s transaction if
        given — the refresh holds a row lock while it saves)."""
        own = conn is None
        conn = conn or get_connection()
        try:
            expires_at = None
            if 'expires_in' in token_data:
                expires_at = datetime.now() + timedelta(seconds=token_data['expires_in'])

            conn.execute("""
                INSERT OR REPLACE INTO oauth_tokens
                (user_id, service, access_token, refresh_token, token_type, expires_at, scope, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                self.user_id,
                'oura',
                token_data['access_token'],
                token_data.get('refresh_token'),
                token_data.get('token_type', 'Bearer'),
                expires_at.isoformat() if expires_at else None,
                token_data.get('scope', ''),
                datetime.now().isoformat()
            ))
            if own:
                conn.commit()

            self.access_token = token_data['access_token']
            self.refresh_token = token_data.get('refresh_token')
            self.expires_at = expires_at
            self.session.headers['Authorization'] = f"Bearer {self.access_token}"
        finally:
            if own:
                conn.close()

    def is_authenticated(self) -> bool:
        """Check if we have valid tokens."""
        if not self.access_token:
            return False

        # Try to refresh if expired
        if self.expires_at and datetime.now() >= self.expires_at:
            try:
                self._refresh_access_token()
            except OuraAuthError:
                return False

        return True

    def _refresh_access_token(self):
        """Refresh the access token using refresh token.

        Oura rotates refresh tokens: using one retires it. Several callers
        refresh (a sync, the status probe, the periodic loop), and two at
        once used to race — the loser's retired token got saved over the
        winner's, and the next refresh failed as if the person had revoked
        access. So: lock the token row, re-read it, and if someone else has
        already refreshed while we waited, take their tokens instead.
        """
        if not self.refresh_token:
            raise TokenRefreshError("No refresh token available")
        if self.user_id is None:
            return self._refresh_unlocked()
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT access_token, refresh_token, expires_at FROM oauth_tokens "
                "WHERE service = 'oura' AND user_id = ? FOR UPDATE", (self.user_id,)).fetchone()
            if row and row["refresh_token"] and row["refresh_token"] != self.refresh_token:
                self.access_token = row["access_token"]
                self.refresh_token = row["refresh_token"]
                self.expires_at = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
                self.session.headers['Authorization'] = f"Bearer {self.access_token}"
                conn.rollback()
                return
            response = requests.post(OURA_TOKEN_URL, timeout=(10, 30), data={
                'grant_type': 'refresh_token',
                'refresh_token': self.refresh_token,
                'client_id': self.client_id,
                'client_secret': self.client_secret,
            })
            if response.status_code != 200:
                conn.rollback()
                raise TokenRefreshError(f"Token refresh failed: {response.text[:300]}")
            self._save_tokens(response.json(), conn=conn)
            conn.commit()
        finally:
            conn.close()
        print("Access token refreshed successfully")

    def _refresh_unlocked(self):
        response = requests.post(OURA_TOKEN_URL, timeout=(10, 30), data={
            'grant_type': 'refresh_token',
            'refresh_token': self.refresh_token,
            'client_id': self.client_id,
            'client_secret': self.client_secret,
        })
        if response.status_code != 200:
            raise TokenRefreshError(f"Token refresh failed: {response.text[:300]}")
        self._save_tokens(response.json())

    def authorize(self, scopes: list[str] = None):
        """
        Run OAuth2 authorization flow.
        Opens browser for user to authorize, then captures callback.
        """
        scopes = scopes or DEFAULT_SCOPES
        state = secrets.token_urlsafe(32)

        # Build authorization URL
        auth_params = {
            'response_type': 'code',
            'client_id': self.client_id,
            'redirect_uri': self.redirect_uri,
            'scope': ' '.join(scopes),
            'state': state,
        }
        auth_url = f"{OURA_AUTH_URL}?{urlencode(auth_params)}"

        print(f"\nOpening browser for Oura authorization...")
        print(f"If browser doesn't open, visit: {auth_url}\n")

        # Capture authorization code via local HTTP server
        auth_code = None

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                nonlocal auth_code
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)

                if 'code' in params and params.get('state', [None])[0] == state:
                    auth_code = params['code'][0]
                    self.send_response(200)
                    self.send_header('Content-type', 'text/html')
                    self.end_headers()
                    self.wfile.write(b"""
                        <html><body style="font-family: sans-serif; text-align: center; padding-top: 50px;">
                        <h1>Authorization Successful!</h1>
                        <p>You can close this window and return to the terminal.</p>
                        </body></html>
                    """)
                else:
                    self.send_response(400)
                    self.send_header('Content-type', 'text/html')
                    self.end_headers()
                    error = params.get('error', ['Unknown error'])[0]
                    self.wfile.write(f"<html><body><h1>Error: {error}</h1></body></html>".encode())

            def log_message(self, format, *args):
                pass  # Suppress HTTP server logs

        # Start local server and open browser
        server = HTTPServer(('localhost', self.redirect_port), CallbackHandler)
        server.timeout = 120  # 2 minute timeout

        webbrowser.open(auth_url)
        print("Waiting for authorization (timeout: 2 minutes)...")
        server.handle_request()

        if not auth_code:
            raise OuraAuthError("Authorization failed - no code received")

        # Exchange code for tokens
        print("Exchanging authorization code for tokens...")
        response = requests.post(OURA_TOKEN_URL, timeout=(10, 30), data={
            'grant_type': 'authorization_code',
            'code': auth_code,
            'redirect_uri': self.redirect_uri,
            'client_id': self.client_id,
            'client_secret': self.client_secret,
        })

        if response.status_code != 200:
            raise OuraAuthError(f"Token exchange failed: {response.text}")

        self._save_tokens(response.json())
        print("Authorization successful! Tokens saved.")

    def _api_request(self, endpoint: str, params: dict = None) -> dict:
        """Make authenticated API request."""
        if not self.is_authenticated():
            raise OuraAuthError("Not authenticated. Call authorize() first.")

        url = f"{OURA_API_BASE}/{endpoint}"
        response = self._get(url, params)

        if response.status_code == 401:
            # Try to refresh and retry
            self._refresh_access_token()
            response = self._get(url, params)

        if response.status_code != 200:
            raise OuraAPIError(f"API request failed ({response.status_code}): {response.text}",
                               status=response.status_code)

        return response.json()

    def _get(self, url: str, params: dict):
        """GET with a timeout, honoring 429 and retrying a transient 5xx.

        There was no timeout at all, so one stalled request held a sync — and
        the "Connecting…" status every page showed — forever."""
        for attempt in range(4):
            try:
                response = self.session.get(url, params=params, timeout=(10, 60))
            except requests.RequestException as e:
                if attempt == 3:
                    raise OuraAPIError(f"Oura didn't answer: {e}") from e
                time.sleep(2 ** attempt)
                continue
            if response.status_code == 429 and attempt < 3:
                wait = response.headers.get("Retry-After")
                time.sleep(min(60, int(wait)) if wait and wait.isdigit() else 5 * (attempt + 1))
                continue
            if response.status_code >= 500 and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            return response
        return response

    def _fetch_paginated(
        self,
        endpoint: str,
        start_date: str = None,
        end_date: str = None,
        params: dict = None,
    ) -> Generator[dict, None, None]:
        """Fetch all pages of data from a paginated endpoint. `params`, when
        given, is sent as is (the heart-rate endpoint wants datetimes under
        different names)."""
        if params is None:
            params = {}
            if start_date:
                params['start_date'] = start_date
            if end_date:
                params['end_date'] = end_date
        else:
            params = dict(params)

        while True:
            data = self._api_request(endpoint, params)

            for item in data.get('data', []):
                yield item

            next_token = data.get('next_token')
            if not next_token:
                break
            params['next_token'] = next_token

    def get_daily_sleep(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch daily sleep summaries."""
        return list(self._fetch_paginated('daily_sleep', start_date, end_date))

    def get_daily_activity(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch daily activity summaries."""
        return list(self._fetch_paginated('daily_activity', start_date, end_date))

    def get_daily_readiness(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch daily readiness summaries."""
        return list(self._fetch_paginated('daily_readiness', start_date, end_date))

    def get_heart_rate(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch heart rate data (5-minute intervals) for one window.

        The endpoint takes start_datetime/end_datetime. These used to be built
        and then passed on as start_date/end_date, which it ignores — so every
        call returned only Oura's default of the last few days, and a first
        sync never brought in any heart-rate history at all. Keep windows
        short (see heart_rate_windows): it's the densest collection.
        """
        params = {}
        if start_date:
            params['start_datetime'] = f"{start_date}T00:00:00+00:00"
        if end_date:
            params['end_datetime'] = f"{end_date}T23:59:59+00:00"
        return list(self._fetch_paginated('heartrate', params=params))

    def get_sleep_sessions(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch detailed sleep sessions."""
        return list(self._fetch_paginated('sleep', start_date, end_date))

    def get_workouts(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch workout data."""
        return list(self._fetch_paginated('workout', start_date, end_date))

    def get_daily_stress(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch daily stress data."""
        return list(self._fetch_paginated('daily_stress', start_date, end_date))

    def get_daily_cardiovascular_age(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch Oura's daily vascular-age estimate.

        Newer than the other collections, so a ring or plan that doesn't
        provide it answers 404 — the caller treats that as "no data" rather
        than as a failed sync.
        """
        return list(self._fetch_paginated('daily_cardiovascular_age', start_date, end_date))

    def get_vo2_max(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch Oura's VO2 max estimates (HUD-489).

        The path is `vO2_max`, capitalized as Oura's spec has it. Behind the
        `heart_health` scope, like cardiovascular age, and optional for the
        same reason.
        """
        return list(self._fetch_paginated('vO2_max', start_date, end_date))

    def get_daily_spo2(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch Oura's overnight blood oxygen (SpO2) and breathing disturbance index.

        Behind the `spo2` scope and requires Oura Ring Gen 3+ with Blood Oxygen
        Sensing enabled; older rings or grants without `spo2` answer 401/403/404,
        so callers treat it as optional.
        """
        return list(self._fetch_paginated('daily_spo2', start_date, end_date))

    def get_tags(self, start_date: str = None, end_date: str = None) -> list[dict]:
        """Fetch tag data."""
        return list(self._fetch_paginated('tag', start_date, end_date))


HISTORICAL_START = "2015-01-01"  # Oura Ring launched in 2015

# (label shown to the person, results key = oura_sync_state.data_type,
#  client method, upsert, optional). Heart rate is handled separately.
_COLLECTIONS = [
    ("sleep", "daily_sleep", "get_daily_sleep", "_upsert_daily_sleep", False),
    ("readiness", "daily_readiness", "get_daily_readiness", "_upsert_daily_readiness", False),
    ("activity", "daily_activity", "get_daily_activity", "_upsert_daily_activity", False),
    ("stress", "daily_stress", "get_daily_stress", "_upsert_daily_stress", False),
    # Newer collection: a ring or plan without it answers 404, which must not
    # take the whole sync down with it.
    ("cardiovascular age", "cardiovascular_age", "get_daily_cardiovascular_age", "_upsert_cva", True),
    ("sleep sessions", "sleep_sessions", "get_sleep_sessions", "_upsert_sleep_session", False),
    ("workouts", "workouts", "get_workouts", "_upsert_workout", False),
    ("tags", "tags", "get_tags", "_upsert_tag", True),
    # Last: adding a collection makes its whole history pending for everyone
    # already connected, and the next sync loads it from HISTORICAL_START.
    ("VO2 max", "vo2_max", "get_vo2_max", "_upsert_vo2_max", True),
    ("blood oxygen", "daily_spo2", "get_daily_spo2", "_upsert_daily_spo2", True),
]
_ALL_KEYS = [c[1] for c in _COLLECTIONS] + ["heart_rate"]
# What a first sync has to finish. An optional collection is not here: one
# added later (VO2 max, HUD-489) would otherwise make everyone already
# connected look as if they had never finished their first sync.
_REQUIRED_KEYS = [c[1] for c in _COLLECTIONS if not c[4]] + ["heart_rate"]
# Behind optional scopes (`heart_health` for cardiovascular_age/vo2_max, `spo2`
# for daily_spo2). A token granted without the scope is refused, and the refusal
# is recorded as that history being complete; a new grant has to ask again
# (reset_scope_gated_history).
SCOPE_GATED_KEYS = ("cardiovascular_age", "vo2_max", "daily_spo2")
# No webhook announces these, so the scheduled sync is the only way a late
# estimate arrives (a ring that hadn't synced for days). It looks back this
# far for them instead of two days; they are a few rows.
LOOKBACK_DAYS = {"cardiovascular_age": RECENT_DAYS, "vo2_max": RECENT_DAYS}


def reset_scope_gated_history(conn, user_id: int) -> None:
    """After a new Oura grant: load the scope-gated collections' history
    again on the next sync. The caller commits."""
    marks = ", ".join("?" for _ in SCOPE_GATED_KEYS)
    conn.execute(
        f"UPDATE oura_sync_state SET history_complete = FALSE "
        f"WHERE user_id = ? AND data_type IN ({marks})", (user_id, *SCOPE_GATED_KEYS))


def _upsert_cva(conn, item: dict, user_id: int = None) -> bool:
    if item.get('vascular_age') is None:
        return False
    _upsert_cardiovascular_age(conn, item, user_id)
    return True


def load_sync_state(user_id: int) -> dict:
    """data_type → {last_sync_date, history_complete, history_cursor}."""
    db = get_connection()
    try:
        rows = db.execute(
            "SELECT data_type, last_sync_date, history_complete, history_cursor "
            "FROM oura_sync_state WHERE user_id = ?", (user_id,)).fetchall()
    finally:
        db.close()
    return {r["data_type"]: dict(r) for r in rows}


def history_complete(user_id: int) -> bool:
    """Whether the first sync has finished: every required collection's
    history is in. Optional ones load their history too, but waiting on one
    is not a first sync."""
    st = load_sync_state(user_id)
    return all(st.get(k, {}).get("history_complete") for k in _REQUIRED_KEYS)


def _save_state(db, user_id: int, key: str, count: int, last_sync_date: str, *,
                history_complete: Optional[bool] = None, history_cursor: Optional[str] = None) -> None:
    now = datetime.now().isoformat()
    db.execute("""
        INSERT INTO oura_sync_state
            (data_type, user_id, last_sync_date, last_sync_time, total_records, history_complete, history_cursor)
        VALUES (%s, %s, %s, %s, %s, COALESCE(%s, FALSE), %s)
        ON CONFLICT (data_type, user_id) DO UPDATE SET
            last_sync_date = EXCLUDED.last_sync_date,
            last_sync_time = EXCLUDED.last_sync_time,
            total_records = oura_sync_state.total_records + EXCLUDED.total_records,
            history_complete = COALESCE(%s, oura_sync_state.history_complete),
            history_cursor = COALESCE(%s, oura_sync_state.history_cursor)
    """, (key, user_id, last_sync_date, now, count, history_complete, history_cursor,
          history_complete, history_cursor))


def sync_oura_data(
    days: int = None,
    full_sync: bool = False,
    conn: Optional[sqlite3.Connection] = None,
    user_id: int = None,
    progress=None,
    interactive: bool = False,
    on_phase=None,
) -> dict:
    """
    Sync Oura data to local database.

    Each collection is fetched, saved and committed before the next, so data
    appears as it lands and no DB connection is held during an HTTP request.
    Whether a collection's full history is in is recorded per collection
    (oura_sync_state.history_complete), so a sync that dies partway resumes
    the unfinished ones next time rather than treating "some sleep rows
    exist" as "the history is in" — which left permanent gaps.

    A first sync (no data at all yet) runs in two phases: the last RECENT_DAYS
    of everything, so last night shows up within seconds, then the history.
    Heart rate — the densest collection — goes in 30-day windows, newest
    first, each committed, with a cursor so an interrupted backfill resumes
    where it stopped.

    Args:
        days: Sync only the last N days of everything (a manual catch-up).
        full_sync: Re-fetch every collection's full history.
        conn: Ignored (fresh connections are used).
        user_id: Person id for multi-user data isolation.
        progress: Optional callable (line, step, steps) for the UI's status.
        interactive: Allow the terminal OAuth flow when not signed in.
        on_phase: Optional callable (phase, seconds, {collections_ok, records})
            after the "recent" and "history" phases of a first sync.

    Returns:
        Dict with counts of synced records per data type.
    """
    client = OuraClient(user_id=user_id)
    if not client.is_authenticated():
        # authorize() is the command-line flow: it opens a browser and waits
        # on a localhost callback. From the web app's background thread it can
        # only stall the sync, so outside a terminal this is an error the page
        # can show.
        if not interactive:
            raise OuraAuthError("Oura isn't connected, or its sign-in has expired. Reconnect Oura.")
        print("Not authenticated. Running authorization flow...")
        client.authorize()

    results = {k: 0 for k in _ALL_KEYS}
    new_workouts: list[dict] = []
    today = datetime.now().date()
    # Oura's daily endpoints treat end_date as EXCLUSIVE, so passing today
    # omits today's (in-progress) summaries; query through tomorrow.
    end_str = (today + timedelta(days=1)).isoformat()
    total = len(_COLLECTIONS) + 1
    state = load_sync_state(user_id)

    def done(key):
        return bool(state.get(key, {}).get("history_complete")) and not full_sync

    def run_phase(verb: str, starts: dict, hr_plan, mark_history: bool, *, track_new_workouts: bool = False) -> dict:
        """`starts`: key → start date for each daily collection to fetch.
        `hr_plan`: (from_date, to_date) or None. With mark_history, each
        collection that finishes is recorded as history-complete, and heart
        rate keeps a cursor as it walks back."""
        ok, before = 0, sum(results.values())
        mod = globals()
        for i, (label, key, method, upsert_name, optional) in enumerate(_COLLECTIONS, 1):
            if key not in starts:
                continue
            if progress:
                progress(f"{verb}: {label} ({i} of {total})", i, total)
            try:
                items = getattr(client, method)(starts[key], end_str)
            except Exception as e:
                if not optional:
                    raise SyncStepError(label, e) from e
                # The status, not the error: for a refusal that is Oura's whole
                # response body, and this prints on every sync while it lasts.
                print(f"  {label} unavailable ({type(e).__name__}, status {getattr(e, 'status', None)}); skipping")
                if is_transient(e):
                    # Recording this as synced would mark the history loaded
                    # with nothing in it, for good; leave it for the next sync.
                    continue
                items = []
            upsert = mod[upsert_name]
            db = get_connection()
            try:
                existing_workout_ids: Optional[set[str]] = None
                if (
                    key == "workouts"
                    and track_new_workouts
                    and not mark_history
                    and not full_sync
                    and user_id is not None
                    and items
                ):
                    existing_workout_ids = existing_oura_workout_ids(db, user_id, items)
                if _pg_cursor(db) is not None and upsert is _ORIG_UPSERTS.get(upsert_name):
                    n = _batch_upsert_collection(db, key, items, user_id)
                else:
                    n = 0
                    for item in items:
                        if upsert(db, item, user_id) is not False:
                            n += 1
                results[key] += n
                _save_state(db, user_id, key, n, end_str,
                            history_complete=True if mark_history else None)
                db.commit()
                if existing_workout_ids is not None:
                    for item in items:
                        wid = item.get("id") if isinstance(item, dict) else None
                        if wid and str(wid) not in existing_workout_ids:
                            new_workouts.append(oura_workout_refresh_entry(item))
            finally:
                db.close()
            ok += 1

        if hr_plan:
            hr_from, hr_to = hr_plan
            windows, w_end = [], hr_to
            while w_end > hr_from:
                w_start = max(hr_from, w_end - timedelta(days=30))
                windows.append((w_start, w_end))
                w_end = w_start
            for n_w, (w_start, w_end) in enumerate(windows, 1):
                if progress:
                    suffix = f" ({n_w} of {len(windows)} months)" if len(windows) > 1 else ""
                    progress(f"{verb}: heart rate, {w_start.strftime('%b %Y')}{suffix}", total, total)
                try:
                    items = client.get_heart_rate(w_start.isoformat(), w_end.isoformat())
                except Exception as e:
                    raise SyncStepError("heart rate", e) from e
                db = get_connection()
                try:
                    if _pg_cursor(db) is not None and _upsert_heart_rate is _ORIG_UPSERT_HEART_RATE:
                        _batch_upsert_heart_rate(db, items, user_id)
                    else:
                        for item in items:
                            _upsert_heart_rate(db, item, user_id)
                    results['heart_rate'] += len(items)
                    _save_state(db, user_id, 'heart_rate', len(items), end_str,
                                history_cursor=w_start.isoformat() if mark_history else None,
                                history_complete=True if (mark_history and n_w == len(windows)) else None)
                    db.commit()
                finally:
                    db.close()
            if mark_history and not windows:
                db = get_connection()
                try:
                    _save_state(db, user_id, 'heart_rate', 0, end_str, history_complete=True)
                    db.commit()
                finally:
                    db.close()
            ok += 1
        return {"collections_ok": ok, "records": sum(results.values()) - before}

    def incremental_start(key):
        last = state.get(key, {}).get("last_sync_date")
        if not last:
            return (today - timedelta(days=RECENT_DAYS)).isoformat()
        return (datetime.fromisoformat(str(last)[:10]).date()
                - timedelta(days=LOOKBACK_DAYS.get(key, 2))).isoformat()

    if days:
        start = (today - timedelta(days=days))
        run_phase("Syncing", {c[1]: start.isoformat() for c in _COLLECTIONS}, (start, today), False,
                  track_new_workouts=not full_sync)
    else:
        pending = [k for k in _ALL_KEYS if not done(k)]
        db = get_connection()
        try:
            has_any = db.execute("SELECT 1 FROM oura_daily_sleep WHERE user_id = ? LIMIT 1",
                                 (user_id,)).fetchone()
        finally:
            db.close()
        recent_from = today - timedelta(days=RECENT_DAYS)

        if pending and not has_any:
            # A first sync: the recent fortnight of everything first.
            t0 = time.monotonic()
            r = run_phase("Importing recent days", {c[1]: recent_from.isoformat() for c in _COLLECTIONS},
                          (recent_from, today), False, track_new_workouts=False)
            if on_phase:
                on_phase("recent", round(time.monotonic() - t0), r)

        # Collections whose history is in: just what's new since the last sync.
        fresh = {c[1]: incremental_start(c[1]) for c in _COLLECTIONS if c[1] not in pending}
        hr_fresh = None
        if "heart_rate" not in pending:
            hr_fresh = (datetime.fromisoformat(incremental_start("heart_rate")).date(), today)
        if fresh or hr_fresh:
            run_phase("Syncing", fresh, hr_fresh, False, track_new_workouts=not full_sync)

        if pending:
            # The history of whatever isn't complete, from the beginning (heart
            # rate: from its cursor, back to the first night with the ring).
            t0 = time.monotonic()
            starts = {c[1]: HISTORICAL_START for c in _COLLECTIONS if c[1] in pending}
            hr_plan = None
            if "heart_rate" in pending:
                cursor = state.get("heart_rate", {}).get("history_cursor")
                hr_to = datetime.fromisoformat(cursor).date() if cursor else \
                    (recent_from if not has_any else today)
                # The floor is read after the daily history above has landed.
                hr_plan = "deferred"
            r = run_phase("Importing your history", starts, None, True)
            if hr_plan == "deferred":
                db = get_connection()
                try:
                    row = db.execute("SELECT MIN(day) AS d FROM oura_daily_sleep WHERE user_id = ?",
                                     (user_id,)).fetchone()
                finally:
                    db.close()
                floor = datetime.fromisoformat(str(row["d"])[:10]).date() if row and row["d"] else hr_to
                r2 = run_phase("Importing your history", {}, (floor, hr_to), True)
                r = {"collections_ok": r["collections_ok"] + r2["collections_ok"],
                     "records": r["records"] + r2["records"]}
            if on_phase:
                on_phase("history", round(time.monotonic() - t0), r)

    if new_workouts and user_id is not None:
        try:
            from backend.services.fitness_insights_brief import maybe_refresh_fitness_brief_after_workout
            maybe_refresh_fitness_brief_after_workout(
                user_id,
                workouts=new_workouts,
                trigger="oura_sync",
            )
            from backend.routers.peloton import maybe_trigger_peloton_sync_for_workouts
            maybe_trigger_peloton_sync_for_workouts(
                user_id,
                workouts=new_workouts,
                trigger="oura_sync",
            )
        except Exception as exc:  # noqa: BLE001
            # Never fail an Oura sync if the web-app brief service is unavailable
            # (e.g. standalone CLI), while keeping cross-tenant errors fatal.
            if type(exc).__name__ in ("PrincipalChanged", "PrincipalConflict"):
                raise

    if progress:
        progress("Finishing up", total, total)

    print("\nSync complete!")
    for data_type, count in results.items():
        print(f"  {data_type}: {count} records")
    return results


def _upsert_daily_sleep(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update daily sleep record."""
    contributors = item.get('contributors', {})
    conn.execute("""
        INSERT OR REPLACE INTO oura_daily_sleep
        (id, user_id, day, score, contributors_deep_sleep, contributors_efficiency,
         contributors_latency, contributors_rem_sleep, contributors_restfulness,
         contributors_timing, contributors_total_sleep, timestamp, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        item.get('day'),
        item.get('score'),
        contributors.get('deep_sleep'),
        contributors.get('efficiency'),
        contributors.get('latency'),
        contributors.get('rem_sleep'),
        contributors.get('restfulness'),
        contributors.get('timing'),
        contributors.get('total_sleep'),
        item.get('timestamp'),
        json.dumps(item),
    ))


def _upsert_daily_activity(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update daily activity record."""
    conn.execute("""
        INSERT OR REPLACE INTO oura_daily_activity
        (id, user_id, day, score, active_calories, average_met_minutes, steps,
         equivalent_walking_distance, high_activity_met_minutes, high_activity_time,
         low_activity_met_minutes, low_activity_time, medium_activity_met_minutes,
         medium_activity_time, sedentary_met_minutes, sedentary_time,
         target_calories, total_calories, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        item.get('day'),
        item.get('score'),
        item.get('active_calories'),
        item.get('average_met_minutes'),
        item.get('steps'),
        item.get('equivalent_walking_distance'),
        item.get('high_activity_met_minutes'),
        item.get('high_activity_time'),
        item.get('low_activity_met_minutes'),
        item.get('low_activity_time'),
        item.get('medium_activity_met_minutes'),
        item.get('medium_activity_time'),
        item.get('sedentary_met_minutes'),
        item.get('sedentary_time'),
        item.get('target_calories'),
        item.get('total_calories'),
        json.dumps(item),
    ))


def _upsert_daily_readiness(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update daily readiness record."""
    contributors = item.get('contributors', {})
    conn.execute("""
        INSERT OR REPLACE INTO oura_daily_readiness
        (id, user_id, day, score, temperature_deviation, temperature_trend_deviation,
         contributors_activity_balance, contributors_body_temperature,
         contributors_hrv_balance, contributors_previous_day_activity,
         contributors_previous_night, contributors_recovery_index,
         contributors_resting_heart_rate, contributors_sleep_balance, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        item.get('day'),
        item.get('score'),
        item.get('temperature_deviation'),
        item.get('temperature_trend_deviation'),
        contributors.get('activity_balance'),
        contributors.get('body_temperature'),
        contributors.get('hrv_balance'),
        contributors.get('previous_day_activity'),
        contributors.get('previous_night'),
        contributors.get('recovery_index'),
        contributors.get('resting_heart_rate'),
        contributors.get('sleep_balance'),
        json.dumps(item),
    ))


def _upsert_heart_rate(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update heart rate record."""
    timestamp = item.get('timestamp')
    day = timestamp[:10] if timestamp else None  # Extract YYYY-MM-DD

    conn.execute("""
        INSERT OR IGNORE INTO oura_heart_rate (user_id, timestamp, day, bpm, source)
        VALUES (?, ?, ?, ?, ?)
    """, (
        user_id,
        timestamp,
        day,
        item.get('bpm'),
        item.get('source'),
    ))


def _upsert_sleep_session(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update detailed sleep session."""
    # Oura v2 /sleep returns the efficiency value as `efficiency`, not
    # `sleep_efficiency` — fall back across both names to stay safe.
    efficiency = item.get('efficiency')
    if efficiency is None:
        efficiency = item.get('sleep_efficiency')

    conn.execute("""
        INSERT OR REPLACE INTO oura_sleep_sessions
        (id, user_id, day, bedtime_start, bedtime_end, type, total_sleep_duration,
         awake_time, deep_sleep_duration, light_sleep_duration, rem_sleep_duration,
         restless_periods, sleep_efficiency, time_in_bed, average_heart_rate,
         lowest_heart_rate, average_hrv, latency, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        item.get('day'),
        item.get('bedtime_start'),
        item.get('bedtime_end'),
        item.get('type'),
        item.get('total_sleep_duration'),
        item.get('awake_time'),
        item.get('deep_sleep_duration'),
        item.get('light_sleep_duration'),
        item.get('rem_sleep_duration'),
        item.get('restless_periods'),
        efficiency,
        item.get('time_in_bed'),
        item.get('average_heart_rate'),
        item.get('lowest_heart_rate'),
        item.get('average_hrv'),
        item.get('latency'),
        json.dumps(item),
    ))


def _upsert_daily_stress(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update daily stress record."""
    conn.execute("""
        INSERT OR REPLACE INTO oura_daily_stress
        (id, user_id, day, stress_high, recovery_high, day_summary, timestamp, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        item.get('day'),
        item.get('stress_high'),
        item.get('recovery_high'),
        item.get('day_summary'),
        item.get('timestamp'),
        json.dumps(item),
    ))


def _upsert_cardiovascular_age(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update one day's cardiovascular age."""
    conn.execute("""
        INSERT OR REPLACE INTO oura_daily_cardiovascular_age
        (user_id, day, vascular_age, raw_json)
        VALUES (?, ?, ?, ?)
    """, (
        user_id,
        item.get('day'),
        item.get('vascular_age'),
        json.dumps(item),
    ))


# The same plausible range Apple Health's VO2 max is held to
# (backend/services/apple_health.py SAMPLE_METRICS), in mL/kg/min.
VO2_MAX_RANGE = (5, 100)


def _upsert_vo2_max(conn, item: dict, user_id: int = None) -> bool:
    """Insert or update one VO2 max estimate. False when there is nothing
    usable in it: no id or day, or a value that is missing or implausible."""
    value = item.get('vo2_max')
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if not (VO2_MAX_RANGE[0] <= value <= VO2_MAX_RANGE[1]):
        return False
    if not item.get('id') or not item.get('day'):
        return False
    conn.execute("""
        INSERT INTO oura_vo2_max (user_id, id, day, vo2_max, timestamp)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (user_id, id) DO UPDATE SET
            day = EXCLUDED.day, vo2_max = EXCLUDED.vo2_max, timestamp = EXCLUDED.timestamp
    """, (user_id, str(item['id']), str(item['day'])[:10], float(value),
          str(item['timestamp'])[:40] if item.get('timestamp') else None))
    return True


# Plausible bounds for Oura's daily_spo2 payload:
# - spo2_percentage.average: overnight mean peripheral oxygen saturation (%),
#   70–100% (optical pulse oximetry calibration floor per ISO 80601-2-61).
# - breathing_disturbance_index: Oura's proprietary unitless 0–100 index
#   derived from detected SpO2 drops (per Oura OpenAPI v2 spec; not clinical AHI).
SPO2_AVERAGE_RANGE = (70.0, 100.0)
BDI_RANGE = (0.0, 100.0)


def _upsert_daily_spo2(conn, item: dict, user_id: int = None) -> bool:
    """Insert or update one night's blood oxygen (SpO2) and breathing
    disturbance index. False when item is malformed, id/day is missing or
    invalid, or neither metric is usable/plausible."""
    if not isinstance(item, dict):
        return False
    doc_id = item.get('id')
    day = item.get('day')
    if not isinstance(doc_id, str) or not isinstance(day, str):
        return False
    doc_id = doc_id.strip()[:128]
    day_str = day.strip()[:10]
    if not doc_id or "\x00" in doc_id or "\x00" in day_str:
        return False
    try:
        date.fromisoformat(day_str)
    except ValueError:
        return False

    spo2_avg = None
    spo2_obj = item.get('spo2_percentage')
    if isinstance(spo2_obj, dict):
        raw_avg = spo2_obj.get('average')
        if not isinstance(raw_avg, bool) and isinstance(raw_avg, (int, float)) and math.isfinite(raw_avg):
            if SPO2_AVERAGE_RANGE[0] <= raw_avg <= SPO2_AVERAGE_RANGE[1]:
                spo2_avg = float(raw_avg)

    bdi = None
    raw_bdi = item.get('breathing_disturbance_index')
    if not isinstance(raw_bdi, bool) and isinstance(raw_bdi, (int, float)) and math.isfinite(raw_bdi):
        if BDI_RANGE[0] <= raw_bdi <= BDI_RANGE[1]:
            bdi = float(raw_bdi)

    if spo2_avg is None and bdi is None:
        return False

    conn.execute("""
        INSERT INTO oura_daily_spo2 (user_id, id, day, spo2_average, breathing_disturbance_index)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (user_id, id) DO UPDATE SET
            day = EXCLUDED.day,
            spo2_average = EXCLUDED.spo2_average,
            breathing_disturbance_index = EXCLUDED.breathing_disturbance_index
    """, (user_id, doc_id, day_str, spo2_avg, bdi))
    return True


def _upsert_tag(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update tag record."""
    conn.execute("""
        INSERT OR REPLACE INTO oura_tags
        (id, user_id, day, tag_type_code, text, timestamp, start_date, end_date, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        item.get('day'),
        item.get('tag_type_code'),
        item.get('text'),
        item.get('timestamp'),
        item.get('start_date'),
        item.get('end_date'),
        json.dumps(item),
    ))


def oura_workout_duration(item: dict) -> Optional[int]:
    """Compute Oura workout duration in seconds, deriving from timestamps when
    Oura omits the explicit `duration` field."""
    duration = item.get('duration')
    if duration is not None:
        try:
            return int(duration)
        except (ValueError, TypeError):
            return None
    start_dt = item.get('start_datetime', '')
    end_dt = item.get('end_datetime', '')
    if start_dt and end_dt:
        try:
            start = datetime.fromisoformat(start_dt.replace('Z', '+00:00'))
            end = datetime.fromisoformat(end_dt.replace('Z', '+00:00'))
            return int((end - start).total_seconds())
        except (ValueError, TypeError):
            return None
    return None


def oura_workout_refresh_entry(item: dict) -> dict:
    """Normalize an Oura workout API payload for Fitness Brief auto-refresh eligibility."""
    start_dt = item.get('start_datetime', '')
    day = item.get('day') or (start_dt[:10] if start_dt else None)
    return {
        "source": "oura",
        "activity_type": item.get('activity'),
        "name": item.get('label') or item.get('activity'),
        "duration_seconds": oura_workout_duration(item),
        "day": day,
    }


def existing_oura_workout_ids(conn, user_id: int, items: list[dict]) -> set[str]:
    """Return the subset of Oura workout IDs already stored for `user_id`."""
    ids = [str(it['id']) for it in items if isinstance(it, dict) and it.get('id')]
    if not ids or user_id is None:
        return set()
    found: set[str] = set()
    for idx in range(0, len(ids), 500):
        chunk = ids[idx:idx + 500]
        marks = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT id FROM oura_workouts WHERE user_id = ? AND id IN ({marks})",
            (user_id, *chunk),
        ).fetchall()
        for r in rows or ():
            val = r["id"] if isinstance(r, dict) or hasattr(r, "keys") else r[0]
            if val is not None:
                found.add(str(val))
    return found


def _upsert_workout(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update workout record."""
    start_dt = item.get('start_datetime', '')
    day = item.get('day') or (start_dt[:10] if start_dt else None)
    duration = oura_workout_duration(item)

    conn.execute("""
        INSERT OR REPLACE INTO oura_workouts
        (id, user_id, day, activity, start_datetime, end_datetime, duration, distance,
         calories, average_heart_rate, max_heart_rate, source, intensity, label, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.get('id'),
        user_id,
        day,
        item.get('activity'),
        item.get('start_datetime'),
        item.get('end_datetime'),
        duration,
        item.get('distance'),
        item.get('calories'),
        item.get('average_heart_rate'),
        item.get('max_heart_rate'),
        item.get('source'),
        item.get('intensity'),
        item.get('label'),
        json.dumps(item),
    ))


# ---------------------------------------------------------------------------
# Postgres batch upserts (HUD-526): collapse per-row Flycast RTTs into
# psycopg2.extras.execute_values chunks while keeping every tenancy guard
# (`WHERE oura_*.user_id = EXCLUDED.user_id`) and validation rule identical.
# ---------------------------------------------------------------------------

def _pg_cursor(conn):
    """Return the underlying psycopg2 cursor for `execute_values`, or None."""
    raw = getattr(conn, "_conn", None)
    cur = getattr(conn, "_cursor", None)
    if raw is None or cur is None:
        return None
    if any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__):
        return cur
    return None


def _dedupe_rows(rows: list[tuple], key_fn) -> list[tuple]:
    """Keep the last row per conflict key so PG ON CONFLICT DO UPDATE never
    raises CardinalityViolation on duplicate keys within one VALUES batch."""
    seen: dict = {}
    for row in rows:
        seen[key_fn(row)] = row
    return list(seen.values())


def _batch_upsert_heart_rate(conn, items: list[dict], user_id: int) -> int:
    if not items:
        return 0
    from psycopg2.extras import execute_values
    cur = _pg_cursor(conn)
    rows = []
    for item in items:
        ts = item.get('timestamp')
        day = ts[:10] if ts else None
        rows.append((user_id, ts, day, item.get('bpm'), item.get('source')))
    execute_values(
        cur,
        "INSERT INTO oura_heart_rate (user_id, timestamp, day, bpm, source) "
        "VALUES %s ON CONFLICT (user_id, timestamp) DO NOTHING",
        rows,
        page_size=1000,
    )
    return len(rows)


def _extract_vo2_row(item: dict, user_id: int):
    value = item.get('vo2_max')
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not (VO2_MAX_RANGE[0] <= value <= VO2_MAX_RANGE[1]):
        return None
    if not item.get('id') or not item.get('day'):
        return None
    return (
        user_id, str(item['id']), str(item['day'])[:10], float(value),
        str(item['timestamp'])[:40] if item.get('timestamp') else None,
    )


def _extract_spo2_row(item: dict, user_id: int):
    if not isinstance(item, dict):
        return None
    doc_id = item.get('id')
    day = item.get('day')
    if not isinstance(doc_id, str) or not isinstance(day, str):
        return None
    doc_id = doc_id.strip()[:128]
    day_str = day.strip()[:10]
    if not doc_id or "\x00" in doc_id or "\x00" in day_str:
        return None
    try:
        date.fromisoformat(day_str)
    except ValueError:
        return None
    spo2_avg = None
    spo2_obj = item.get('spo2_percentage')
    if isinstance(spo2_obj, dict):
        raw_avg = spo2_obj.get('average')
        if not isinstance(raw_avg, bool) and isinstance(raw_avg, (int, float)) and math.isfinite(raw_avg):
            if SPO2_AVERAGE_RANGE[0] <= raw_avg <= SPO2_AVERAGE_RANGE[1]:
                spo2_avg = float(raw_avg)
    bdi = None
    raw_bdi = item.get('breathing_disturbance_index')
    if not isinstance(raw_bdi, bool) and isinstance(raw_bdi, (int, float)) and math.isfinite(raw_bdi):
        if BDI_RANGE[0] <= raw_bdi <= BDI_RANGE[1]:
            bdi = float(raw_bdi)
    if spo2_avg is None and bdi is None:
        return None
    return (user_id, doc_id, day_str, spo2_avg, bdi)


def _batch_upsert_collection(conn, key: str, items: list[dict], user_id: int) -> int:
    """Batch-upsert one Oura collection via `execute_values`. Returns count of
    valid records processed (matching per-row `_upsert_*` return semantics)."""
    if not items:
        return 0
    from psycopg2.extras import execute_values
    cur = _pg_cursor(conn)

    if key == 'daily_sleep':
        rows = []
        for item in items:
            c = item.get('contributors', {})
            rows.append((
                item.get('id'), user_id, item.get('day'), item.get('score'),
                c.get('deep_sleep'), c.get('efficiency'), c.get('latency'),
                c.get('rem_sleep'), c.get('restfulness'), c.get('timing'),
                c.get('total_sleep'), item.get('timestamp'), json.dumps(item),
            ))
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_daily_sleep "
            "(id, user_id, day, score, contributors_deep_sleep, contributors_efficiency, "
            " contributors_latency, contributors_rem_sleep, contributors_restfulness, "
            " contributors_timing, contributors_total_sleep, timestamp, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, score = EXCLUDED.score, "
            "contributors_deep_sleep = EXCLUDED.contributors_deep_sleep, "
            "contributors_efficiency = EXCLUDED.contributors_efficiency, "
            "contributors_latency = EXCLUDED.contributors_latency, "
            "contributors_rem_sleep = EXCLUDED.contributors_rem_sleep, "
            "contributors_restfulness = EXCLUDED.contributors_restfulness, "
            "contributors_timing = EXCLUDED.contributors_timing, "
            "contributors_total_sleep = EXCLUDED.contributors_total_sleep, "
            "timestamp = EXCLUDED.timestamp, raw_json = EXCLUDED.raw_json "
            "WHERE oura_daily_sleep.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    if key == 'daily_activity':
        rows = [(
            item.get('id'), user_id, item.get('day'), item.get('score'),
            item.get('active_calories'), item.get('average_met_minutes'), item.get('steps'),
            item.get('equivalent_walking_distance'), item.get('high_activity_met_minutes'),
            item.get('high_activity_time'), item.get('low_activity_met_minutes'),
            item.get('low_activity_time'), item.get('medium_activity_met_minutes'),
            item.get('medium_activity_time'), item.get('sedentary_met_minutes'),
            item.get('sedentary_time'), item.get('target_calories'),
            item.get('total_calories'), json.dumps(item),
        ) for item in items]
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_daily_activity "
            "(id, user_id, day, score, active_calories, average_met_minutes, steps, "
            " equivalent_walking_distance, high_activity_met_minutes, high_activity_time, "
            " low_activity_met_minutes, low_activity_time, medium_activity_met_minutes, "
            " medium_activity_time, sedentary_met_minutes, sedentary_time, "
            " target_calories, total_calories, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, score = EXCLUDED.score, active_calories = EXCLUDED.active_calories, "
            "average_met_minutes = EXCLUDED.average_met_minutes, steps = EXCLUDED.steps, "
            "equivalent_walking_distance = EXCLUDED.equivalent_walking_distance, "
            "high_activity_met_minutes = EXCLUDED.high_activity_met_minutes, "
            "high_activity_time = EXCLUDED.high_activity_time, "
            "low_activity_met_minutes = EXCLUDED.low_activity_met_minutes, "
            "low_activity_time = EXCLUDED.low_activity_time, "
            "medium_activity_met_minutes = EXCLUDED.medium_activity_met_minutes, "
            "medium_activity_time = EXCLUDED.medium_activity_time, "
            "sedentary_met_minutes = EXCLUDED.sedentary_met_minutes, "
            "sedentary_time = EXCLUDED.sedentary_time, target_calories = EXCLUDED.target_calories, "
            "total_calories = EXCLUDED.total_calories, raw_json = EXCLUDED.raw_json "
            "WHERE oura_daily_activity.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    if key == 'daily_readiness':
        rows = []
        for item in items:
            c = item.get('contributors', {})
            rows.append((
                item.get('id'), user_id, item.get('day'), item.get('score'),
                item.get('temperature_deviation'), item.get('temperature_trend_deviation'),
                c.get('activity_balance'), c.get('body_temperature'), c.get('hrv_balance'),
                c.get('previous_day_activity'), c.get('previous_night'),
                c.get('recovery_index'), c.get('resting_heart_rate'),
                c.get('sleep_balance'), json.dumps(item),
            ))
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_daily_readiness "
            "(id, user_id, day, score, temperature_deviation, temperature_trend_deviation, "
            " contributors_activity_balance, contributors_body_temperature, "
            " contributors_hrv_balance, contributors_previous_day_activity, "
            " contributors_previous_night, contributors_recovery_index, "
            " contributors_resting_heart_rate, contributors_sleep_balance, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, score = EXCLUDED.score, "
            "temperature_deviation = EXCLUDED.temperature_deviation, "
            "temperature_trend_deviation = EXCLUDED.temperature_trend_deviation, "
            "contributors_activity_balance = EXCLUDED.contributors_activity_balance, "
            "contributors_body_temperature = EXCLUDED.contributors_body_temperature, "
            "contributors_hrv_balance = EXCLUDED.contributors_hrv_balance, "
            "contributors_previous_day_activity = EXCLUDED.contributors_previous_day_activity, "
            "contributors_previous_night = EXCLUDED.contributors_previous_night, "
            "contributors_recovery_index = EXCLUDED.contributors_recovery_index, "
            "contributors_resting_heart_rate = EXCLUDED.contributors_resting_heart_rate, "
            "contributors_sleep_balance = EXCLUDED.contributors_sleep_balance, "
            "raw_json = EXCLUDED.raw_json "
            "WHERE oura_daily_readiness.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    if key == 'sleep_sessions':
        rows = []
        for item in items:
            eff = item.get('efficiency')
            if eff is None:
                eff = item.get('sleep_efficiency')
            rows.append((
                item.get('id'), user_id, item.get('day'), item.get('bedtime_start'),
                item.get('bedtime_end'), item.get('type'), item.get('total_sleep_duration'),
                item.get('awake_time'), item.get('deep_sleep_duration'),
                item.get('light_sleep_duration'), item.get('rem_sleep_duration'),
                item.get('restless_periods'), eff, item.get('time_in_bed'),
                item.get('average_heart_rate'), item.get('lowest_heart_rate'),
                item.get('average_hrv'), item.get('latency'), json.dumps(item),
            ))
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_sleep_sessions "
            "(id, user_id, day, bedtime_start, bedtime_end, type, total_sleep_duration, "
            " awake_time, deep_sleep_duration, light_sleep_duration, rem_sleep_duration, "
            " restless_periods, sleep_efficiency, time_in_bed, average_heart_rate, "
            " lowest_heart_rate, average_hrv, latency, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, bedtime_start = EXCLUDED.bedtime_start, "
            "bedtime_end = EXCLUDED.bedtime_end, type = EXCLUDED.type, "
            "total_sleep_duration = EXCLUDED.total_sleep_duration, "
            "awake_time = EXCLUDED.awake_time, deep_sleep_duration = EXCLUDED.deep_sleep_duration, "
            "light_sleep_duration = EXCLUDED.light_sleep_duration, "
            "rem_sleep_duration = EXCLUDED.rem_sleep_duration, "
            "restless_periods = EXCLUDED.restless_periods, "
            "sleep_efficiency = EXCLUDED.sleep_efficiency, time_in_bed = EXCLUDED.time_in_bed, "
            "average_heart_rate = EXCLUDED.average_heart_rate, "
            "lowest_heart_rate = EXCLUDED.lowest_heart_rate, "
            "average_hrv = EXCLUDED.average_hrv, latency = EXCLUDED.latency, "
            "raw_json = EXCLUDED.raw_json "
            "WHERE oura_sleep_sessions.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    if key == 'daily_stress':
        rows = [(
            item.get('id'), user_id, item.get('day'), item.get('stress_high'),
            item.get('recovery_high'), item.get('day_summary'), item.get('timestamp'),
            json.dumps(item),
        ) for item in items]
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_daily_stress "
            "(id, user_id, day, stress_high, recovery_high, day_summary, timestamp, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, stress_high = EXCLUDED.stress_high, "
            "recovery_high = EXCLUDED.recovery_high, day_summary = EXCLUDED.day_summary, "
            "timestamp = EXCLUDED.timestamp, raw_json = EXCLUDED.raw_json "
            "WHERE oura_daily_stress.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    if key == 'cardiovascular_age':
        rows = [(user_id, item.get('day'), item.get('vascular_age'), json.dumps(item)) for item in items]
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_daily_cardiovascular_age (user_id, day, vascular_age, raw_json) "
            "VALUES %s ON CONFLICT (user_id, day) DO UPDATE SET "
            "vascular_age = EXCLUDED.vascular_age, raw_json = EXCLUDED.raw_json",
            _dedupe_rows(rows, lambda r: (r[0], r[1])),
            page_size=500,
        )
        return count

    if key == 'vo2_max':
        rows = [r for r in (_extract_vo2_row(item, user_id) for item in items) if r is not None]
        if rows:
            execute_values(
                cur,
                "INSERT INTO oura_vo2_max (user_id, id, day, vo2_max, timestamp) "
                "VALUES %s ON CONFLICT (user_id, id) DO UPDATE SET "
                "day = EXCLUDED.day, vo2_max = EXCLUDED.vo2_max, timestamp = EXCLUDED.timestamp",
                _dedupe_rows(rows, lambda r: (r[0], r[1])),
                page_size=500,
            )
        return len(rows)

    if key == 'daily_spo2':
        rows = [r for r in (_extract_spo2_row(item, user_id) for item in items) if r is not None]
        if rows:
            execute_values(
                cur,
                "INSERT INTO oura_daily_spo2 (user_id, id, day, spo2_average, breathing_disturbance_index) "
                "VALUES %s ON CONFLICT (user_id, id) DO UPDATE SET "
                "day = EXCLUDED.day, spo2_average = EXCLUDED.spo2_average, "
                "breathing_disturbance_index = EXCLUDED.breathing_disturbance_index",
                _dedupe_rows(rows, lambda r: (r[0], r[1])),
                page_size=500,
            )
        return len(rows)

    if key == 'tags':
        rows = [(
            item.get('id'), user_id, item.get('day'), item.get('tag_type_code'),
            item.get('text'), item.get('timestamp'), item.get('start_date'),
            item.get('end_date'), json.dumps(item),
        ) for item in items]
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_tags "
            "(id, user_id, day, tag_type_code, text, timestamp, start_date, end_date, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, tag_type_code = EXCLUDED.tag_type_code, text = EXCLUDED.text, "
            "timestamp = EXCLUDED.timestamp, start_date = EXCLUDED.start_date, "
            "end_date = EXCLUDED.end_date, raw_json = EXCLUDED.raw_json "
            "WHERE oura_tags.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    if key == 'workouts':
        rows = []
        for item in items:
            start_dt = item.get('start_datetime', '')
            day = item.get('day') or (start_dt[:10] if start_dt else None)
            duration = oura_workout_duration(item)
            rows.append((
                item.get('id'), user_id, day, item.get('activity'),
                item.get('start_datetime'), item.get('end_datetime'), duration,
                item.get('distance'), item.get('calories'), item.get('average_heart_rate'),
                item.get('max_heart_rate'), item.get('source'), item.get('intensity'),
                item.get('label'), json.dumps(item),
            ))
        count = len(rows)
        execute_values(
            cur,
            "INSERT INTO oura_workouts "
            "(id, user_id, day, activity, start_datetime, end_datetime, duration, distance, "
            " calories, average_heart_rate, max_heart_rate, source, intensity, label, raw_json) "
            "VALUES %s ON CONFLICT (id) DO UPDATE SET "
            "day = EXCLUDED.day, activity = EXCLUDED.activity, start_datetime = EXCLUDED.start_datetime, "
            "end_datetime = EXCLUDED.end_datetime, duration = EXCLUDED.duration, "
            "distance = EXCLUDED.distance, calories = EXCLUDED.calories, "
            "average_heart_rate = EXCLUDED.average_heart_rate, max_heart_rate = EXCLUDED.max_heart_rate, "
            "source = EXCLUDED.source, intensity = EXCLUDED.intensity, label = EXCLUDED.label, "
            "raw_json = EXCLUDED.raw_json "
            "WHERE oura_workouts.user_id = EXCLUDED.user_id",
            _dedupe_rows(rows, lambda r: r[0]),
            page_size=500,
        )
        return count

    raise ValueError(f"unknown Oura collection: {key}")


_ORIG_UPSERTS = {
    "_upsert_daily_sleep": _upsert_daily_sleep,
    "_upsert_daily_activity": _upsert_daily_activity,
    "_upsert_daily_readiness": _upsert_daily_readiness,
    "_upsert_sleep_session": _upsert_sleep_session,
    "_upsert_daily_stress": _upsert_daily_stress,
    "_upsert_cardiovascular_age": _upsert_cardiovascular_age,
    "_upsert_vo2_max": _upsert_vo2_max,
    "_upsert_daily_spo2": _upsert_daily_spo2,
    "_upsert_tag": _upsert_tag,
    "_upsert_workout": _upsert_workout,
}
_ORIG_UPSERT_HEART_RATE = _upsert_heart_rate


if __name__ == '__main__':
    import sys

    if len(sys.argv) > 1:
        if sys.argv[1] == 'auth':
            client = OuraClient()
            client.authorize()
        elif sys.argv[1] == 'sync':
            days = int(sys.argv[2]) if len(sys.argv) > 2 else None
            sync_oura_data(days=days)
        elif sys.argv[1] == 'full-sync':
            sync_oura_data(full_sync=True)
    else:
        print("Usage:")
        print("  python -m pipeline.oura_client auth       # Authorize with Oura")
        print("  python -m pipeline.oura_client sync [N]   # Sync last N days (default: incremental)")
        print("  python -m pipeline.oura_client full-sync  # Full historical sync")
