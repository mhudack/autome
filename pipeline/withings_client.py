"""
Withings API client with OAuth2 authentication.
Handles data fetching, token management, and database sync.
"""

import os
import json
import logging
import math
import sqlite3
import secrets
import webbrowser
from datetime import date, datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlencode, urlparse, parse_qs
from typing import Mapping, Optional, Generator
from pathlib import Path

import time

import requests

from .database import get_connection

logger = logging.getLogger(__name__)

# Load .env file from project root
from dotenv import load_dotenv
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(env_path)

# Withings API configuration
WITHINGS_AUTH_URL = "https://account.withings.com/oauth2_user/authorize2"
WITHINGS_TOKEN_URL = "https://wbsapi.withings.net/v2/oauth2"
WITHINGS_API_BASE = "https://wbsapi.withings.net"

# Default scopes for data access
DEFAULT_SCOPES = [
    "user.metrics",    # Weight, body composition
    "user.activity",   # Activity data
]

# Withings measurement types (whole-body + vitals)
MEASURE_TYPES = {
    1: 'weight',                 # kg
    4: 'height',                 # meters
    5: 'fat_free_mass',          # kg
    6: 'fat_ratio',              # %
    8: 'fat_mass',               # kg
    9: 'diastolic',              # mmHg
    10: 'systolic',              # mmHg
    11: 'heart_rate',            # bpm
    12: 'temperature',           # celsius
    54: 'spo2',                  # %
    71: 'body_temperature',      # celsius
    73: 'skin_temperature',      # celsius
    76: 'muscle_mass',           # kg
    77: 'hydration',             # kg
    88: 'bone_mass',             # kg
    91: 'pulse_wave_velocity',   # m/s
    123: 'vo2max',               # ml/min/kg
    168: 'extracellular_water',  # kg (Body Scan)
    169: 'intracellular_water',  # kg (Body Scan)
    170: 'visceral_fat',         # index (Body Scan / Body Comp)
    226: 'basal_metabolic_rate', # kcal/day (Body Scan)
    227: 'metabolic_age',        # years (Body Scan)
}

# Segmental body composition measure types (Withings Body Scan / Body Fit).
# Each measure carries a `position` integer identifying the body segment.
SEGMENTAL_MEASURE_TYPES = {
    173: 'fat_free_mass',        # kg
    174: 'fat_mass',             # kg
    175: 'muscle_mass',          # kg
}

# Official Withings `position` enum (OpenAPI measure/getmeas spec).
POSITION_NAMES = {
    0: 'right_wrist',
    1: 'left_wrist',
    2: 'right_arm',
    3: 'left_arm',
    4: 'right_foot',
    5: 'left_foot',
    6: 'between_legs',
    7: 'whole_body',
    8: 'left_body',
    9: 'right_body',
    10: 'left_leg',
    11: 'right_leg',
    12: 'torso',
    13: 'left_hand',
    14: 'right_hand',
}

BODY_SEGMENTS = ('torso', 'left_arm', 'right_arm', 'left_leg', 'right_leg')

DEFAULT_BODY_MEASTYPES = '1,5,6,8,76,77,88,91,168,169,170,173,174,175,226,227'


class WithingsAuthError(Exception):
    """Raised when authentication fails."""
    pass


class TokenRefreshError(Exception):
    """Withings refused to renew the sign-in: the person has to reconnect."""


class SyncStepError(Exception):
    """A collection failed during a sync; `step` names which one."""
    def __init__(self, step: str, cause: Exception):
        super().__init__(f"{step}: {cause}")
        self.step = step
        self.cause = cause


# A first sync imports this many recent days first, then the history.
RECENT_DAYS = 14
# Routine incremental syncs reconcile at least this many recent days for
# grpid-keyed collections so measurements deleted or reassigned in Withings
# days or weeks later are removed locally too (HUD-573).
RECONCILE_DAYS = 30
# Guard against wiping historical data if Withings ever returns an empty or
# malformed/partial list for a large window due to an upstream quirk.
MAX_EMPTY_RESPONSE_DELETE = 50
MAX_GETMEAS_PAGES = 200
_MIN_BIGINT = -(1 << 63)
_MAX_BIGINT = (1 << 63) - 1


class WithingsAPIError(Exception):
    """Raised when API request fails."""
    pass


class WithingsClient:
    """
    Withings API client with OAuth2 authentication.

    Usage:
        client = WithingsClient(user_id=1)

        # First time: authorize
        if not client.is_authenticated():
            client.authorize()

        # Fetch data
        measurements = client.get_measurements()
    """

    def __init__(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        redirect_port: int = 8766,  # Different port from Oura
        user_id: int = None,
    ):
        self.client_id = client_id or os.getenv("WITHINGS_CLIENT_ID")
        self.client_secret = client_secret or os.getenv("WITHINGS_CLIENT_SECRET")
        self.redirect_port = redirect_port
        self.redirect_uri = f"http://localhost:{redirect_port}/callback"
        self.user_id = user_id

        if not self.client_id or not self.client_secret:
            raise WithingsAuthError(
                "WITHINGS_CLIENT_ID and WITHINGS_CLIENT_SECRET environment variables required.\n"
                "Get these from https://developer.withings.com/dashboard"
            )

        self.session = requests.Session()
        self._load_tokens()

    def _load_tokens(self):
        """Load tokens from database for this user."""
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT access_token, refresh_token, expires_at FROM oauth_tokens WHERE service = 'withings' AND user_id = ?",
                (self.user_id,)
            ).fetchone()

            if row:
                self.access_token = row['access_token']
                self.refresh_token = row['refresh_token']
                self.expires_at = datetime.fromisoformat(row['expires_at']) if row['expires_at'] else None
            else:
                self.access_token = None
                self.refresh_token = None
                self.expires_at = None
        finally:
            conn.close()

    def _save_tokens(self, token_data: dict, conn=None):
        """Save tokens to database for this user (in `conn`'s transaction if
        given). Withings includes the account's `userid` in every token
        response, so this is also where an older connection gets its
        withings_accounts row (m150) — DO NOTHING if either side is taken."""
        own = conn is None
        conn = conn or get_connection()
        try:
            # Withings returns expires_in in seconds
            expires_at = None
            if 'expires_in' in token_data:
                expires_at = datetime.now() + timedelta(seconds=token_data['expires_in'])

            conn.execute("""
                INSERT OR REPLACE INTO oauth_tokens
                (user_id, service, access_token, refresh_token, token_type, expires_at, scope, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                self.user_id,
                'withings',
                token_data['access_token'],
                token_data.get('refresh_token'),
                token_data.get('token_type', 'Bearer'),
                expires_at.isoformat() if expires_at else None,
                token_data.get('scope', ''),
                datetime.now().isoformat()
            ))
            if token_data.get('userid') and self.user_id is not None:
                conn.execute(
                    "INSERT INTO withings_accounts (user_id, withings_user_id) VALUES (?, ?) "
                    "ON CONFLICT DO NOTHING", (self.user_id, str(token_data['userid'])))
            if own:
                conn.commit()

            self.access_token = token_data['access_token']
            self.refresh_token = token_data.get('refresh_token')
            self.expires_at = expires_at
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
            except WithingsAuthError:
                return False

        return True

    def _refresh_access_token(self):
        """Refresh the access token using refresh token.

        Withings rotates refresh tokens, so two refreshes at once — a sync and
        a status check — used to race, and the loser's retired token got
        saved. Lock the row, re-read it, and take a refresh someone else just
        did rather than doing another.
        """
        if not self.refresh_token:
            raise TokenRefreshError("No refresh token available")
        conn = get_connection()
        try:
            if self.user_id is not None:
                row = conn.execute(
                    "SELECT access_token, refresh_token, expires_at FROM oauth_tokens "
                    "WHERE service = 'withings' AND user_id = ? FOR UPDATE", (self.user_id,)).fetchone()
                if row and row["refresh_token"] and row["refresh_token"] != self.refresh_token:
                    self.access_token = row["access_token"]
                    self.refresh_token = row["refresh_token"]
                    self.expires_at = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
                    conn.rollback()
                    return
            response = requests.post(WITHINGS_TOKEN_URL, timeout=(10, 30), data={
                'action': 'requesttoken',
                'grant_type': 'refresh_token',
                'refresh_token': self.refresh_token,
                'client_id': self.client_id,
                'client_secret': self.client_secret,
            })
            data = response.json() if response.status_code == 200 else {}
            if response.status_code != 200 or data.get('status') != 0:
                conn.rollback()
                raise TokenRefreshError(f"Token refresh failed: {str(data or response.text)[:300]}")
            self._save_tokens(data['body'], conn=conn)
            conn.commit()
        finally:
            conn.close()
        print("Access token refreshed successfully")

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
            'scope': ','.join(scopes),
            'state': state,
        }
        auth_url = f"{WITHINGS_AUTH_URL}?{urlencode(auth_params)}"

        print(f"\nOpening browser for Withings authorization...")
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
            raise WithingsAuthError("Authorization failed - no code received")

        # Exchange code for tokens
        print("Exchanging authorization code for tokens...")
        response = requests.post(WITHINGS_TOKEN_URL, timeout=(10, 30), data={
            'action': 'requesttoken',
            'grant_type': 'authorization_code',
            'code': auth_code,
            'redirect_uri': self.redirect_uri,
            'client_id': self.client_id,
            'client_secret': self.client_secret,
        })

        if response.status_code != 200:
            raise WithingsAuthError(f"Token exchange failed: {response.text}")

        data = response.json()
        if data.get('status') != 0:
            raise WithingsAuthError(f"Token exchange failed: {data}")

        self._save_tokens(data['body'])
        print("Authorization successful! Tokens saved.")

    def _api_request(self, endpoint: str, action: str, params: dict = None) -> dict:
        """Make authenticated API request."""
        if not self.is_authenticated():
            raise WithingsAuthError("Not authenticated. Call authorize() first.")

        url = f"{WITHINGS_API_BASE}/{endpoint}"

        data = {
            'action': action,
            **(params or {})
        }

        headers = {
            'Authorization': f'Bearer {self.access_token}'
        }

        response = self._post(url, data, headers)

        if response.status_code == 401 or (response.json().get('status') == 401):
            # Try to refresh and retry
            self._refresh_access_token()
            headers['Authorization'] = f'Bearer {self.access_token}'
            response = self._post(url, data, headers)

        if response.status_code != 200:
            raise WithingsAPIError(f"API request failed ({response.status_code}): {response.text}")

        result = response.json()
        if result.get('status') != 0:
            raise WithingsAPIError(f"API error (status {result.get('status')}): {result}")

        return result.get('body', {})

    def _post(self, url: str, data: dict, headers: dict):
        """POST with a timeout; backs off on rate limiting (HTTP 429, or
        Withings' own status 601 inside a 200) and retries a transient 5xx.
        There was no timeout, so one stalled request held a sync forever."""
        for attempt in range(4):
            try:
                response = self.session.post(url, data=data, headers=headers, timeout=(10, 60))
            except requests.RequestException as e:
                if attempt == 3:
                    raise WithingsAPIError(f"Withings didn't answer: {e}") from e
                time.sleep(2 ** attempt)
                continue
            limited = response.status_code == 429
            if response.status_code == 200:
                try:
                    limited = response.json().get('status') == 601
                except ValueError:
                    pass
            if (limited or response.status_code >= 500) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            return response
        return response

    def _getmeas_all(self, params: dict) -> list[dict]:
        """getmeas pages its results (`more` + `offset`); it used to read only
        the first page, so a long range came back silently short. Validates
        untrusted response shape and pagination progress fail-closed so a
        malformed or looping upstream response cannot stall sync or wipe rows."""
        groups, params = [], dict(params)
        prev_offset: Optional[int] = None
        for _ in range(MAX_GETMEAS_PAGES):
            data = self._api_request('measure', 'getmeas', params)
            if not isinstance(data, dict):
                raise WithingsAPIError("Withings getmeas returned non-object body")
            raw_groups = data.get('measuregrps', [])
            if not isinstance(raw_groups, list):
                raise WithingsAPIError("Withings getmeas returned non-list measuregrps")
            groups.extend(raw_groups)
            if not data.get('more'):
                return groups
            next_offset = _safe_int(data.get('offset'))
            if next_offset is None or (prev_offset is not None and next_offset <= prev_offset):
                raise WithingsAPIError(f"Withings getmeas pagination did not advance (offset={data.get('offset')!r})")
            prev_offset = next_offset
            params['offset'] = next_offset
        raise WithingsAPIError(f"Withings getmeas exceeded {MAX_GETMEAS_PAGES} pages")

    def get_measurements(
        self,
        start_date: str = None,
        end_date: str = None,
        measure_types: list[int] = None
    ) -> list[dict]:
        """
        Fetch body measurements (weight, body composition, etc.)

        Args:
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)
            measure_types: List of Withings measure type IDs (default: weight + body comp)

        Returns:
            List of measurement groups
        """
        params = {}

        if start_date:
            params['startdate'] = int(datetime.fromisoformat(start_date).timestamp())
        if end_date:
            # End date should be end of day
            end_dt = datetime.fromisoformat(end_date).replace(hour=23, minute=59, second=59)
            params['enddate'] = int(end_dt.timestamp())

        # Default to weight, whole-body composition, Body Scan metrics, and segmental types
        if measure_types:
            params['meastypes'] = ','.join(str(t) for t in measure_types)
        else:
            params['meastypes'] = DEFAULT_BODY_MEASTYPES

        params['category'] = 1  # Real measurements (not goals)
        return self._getmeas_all(params)

    def get_blood_pressure(
        self,
        start_date: str = None,
        end_date: str = None
    ) -> list[dict]:
        """
        Fetch blood pressure measurements.

        Args:
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)

        Returns:
            List of measurement groups
        """
        params = {}

        if start_date:
            params['startdate'] = int(datetime.fromisoformat(start_date).timestamp())
        if end_date:
            end_dt = datetime.fromisoformat(end_date).replace(hour=23, minute=59, second=59)
            params['enddate'] = int(end_dt.timestamp())

        # Systolic, diastolic, heart rate
        params['meastypes'] = '9,10,11'
        params['category'] = 1
        return self._getmeas_all(params)

    def get_sleep(
        self,
        start_date: str = None,
        end_date: str = None
    ) -> list[dict]:
        """
        Fetch sleep data (requires Sleep Analyzer device).

        Args:
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)

        Returns:
            List of sleep records
        """
        params = {}

        if start_date:
            params['startdateymd'] = start_date
        if end_date:
            params['enddateymd'] = end_date

        data = self._api_request('v2/sleep', 'getsummary', params)
        return data.get('series', [])


HISTORICAL_START = "2009-01-01"  # Withings' first connected scale

# (label shown to the person, results key = withings_sync_state.data_type,
#  client method, upsert). Sleep last: nothing in the app shows it yet.
_COLLECTIONS = [
    ("weight and body composition", "measurements", "get_measurements", "_upsert_measurement"),
    ("blood pressure", "blood_pressure", "get_blood_pressure", "_upsert_blood_pressure"),
    ("sleep", "sleep", "get_sleep", "_upsert_sleep"),
]
_ALL_KEYS = [c[1] for c in _COLLECTIONS]
MEASUREMENT_WINDOW_DAYS = 730


def load_sync_state(user_id: int) -> dict:
    db = get_connection()
    try:
        rows = db.execute(
            "SELECT data_type, last_sync_date, history_complete, history_cursor "
            "FROM withings_sync_state WHERE user_id = ?", (user_id,)).fetchall()
    finally:
        db.close()
    return {r["data_type"]: dict(r) for r in rows}


def history_complete(user_id: int) -> bool:
    st = load_sync_state(user_id)
    return all(st.get(k, {}).get("history_complete") for k in _ALL_KEYS)


def _save_state(db, user_id: int, key: str, count: int, last_sync_date: str, *,
                history_complete: Optional[bool] = None, history_cursor: Optional[str] = None) -> None:
    now = datetime.now().isoformat()
    db.execute("""
        INSERT INTO withings_sync_state
            (data_type, user_id, last_sync_date, last_sync_time, total_records, history_complete, history_cursor)
        VALUES (%s, %s, %s, %s, %s, COALESCE(%s, FALSE), %s)
        ON CONFLICT (data_type, user_id) DO UPDATE SET
            last_sync_date = EXCLUDED.last_sync_date,
            last_sync_time = EXCLUDED.last_sync_time,
            total_records = withings_sync_state.total_records + EXCLUDED.total_records,
            history_complete = COALESCE(%s, withings_sync_state.history_complete),
            history_cursor = COALESCE(%s, withings_sync_state.history_cursor)
    """, (key, user_id, last_sync_date, now, count, history_complete, history_cursor,
          history_complete, history_cursor))


def sync_withings_data(
    days: int = None,
    full_sync: bool = False,
    conn: Optional[sqlite3.Connection] = None,
    user_id: int = None,
    progress=None,
    interactive: bool = False,
    on_phase=None,
) -> dict:
    """
    Sync Withings data to local database — the same shape as Oura's
    (pipeline/oura_client.py): each collection saved and committed as it
    lands, history completion recorded per collection so an interrupted
    first sync resumes, a first sync that imports the last RECENT_DAYS
    before the history, and progress the page can show.

    Body measurements go back in MEASUREMENT_WINDOW_DAYS windows, newest
    first, each committed with a cursor. A window that fails is raised, not
    skipped: it used to be printed and passed over, and the sync reported
    success with years missing.

    Args mirror sync_oura_data.
    """
    client = WithingsClient(user_id=user_id)
    if not client.is_authenticated():
        # authorize() is the command-line flow (a localhost callback server);
        # from the web app's background thread it can only stall the sync.
        if not interactive:
            raise WithingsAuthError("Withings isn't connected, or its sign-in has expired. Reconnect Withings.")
        print("Not authenticated. Running authorization flow...")
        client.authorize()

    results = {k: 0 for k in _ALL_KEYS}
    today = datetime.now().date()
    today_str = today.isoformat()
    total = len(_COLLECTIONS)
    state = load_sync_state(user_id)

    def done(key):
        return bool(state.get(key, {}).get("history_complete")) and not full_sync

    def save(key, items, upsert, reconcile_window=None, **st):
        db = get_connection()
        try:
            if _pg_cursor(db) is not None and upsert is _ORIG_UPSERTS.get(key):
                _batch_upsert_withings(db, key, items, user_id)
            else:
                for item in items:
                    upsert(db, item, user_id)
            if reconcile_window is not None and user_id is not None:
                r_start, r_end = reconcile_window
                deleted = _reconcile_window_deletions(db, key, items, user_id, r_start, r_end)
                if deleted:
                    logger.info(
                        "withings: removed %d deleted %s record(s) for user %s in [%s, %s]",
                        deleted, key, user_id, r_start, r_end,
                    )
            if key == "measurements" and user_id is not None:
                from backend.services.withings_outliers import refresh_withings_outliers
                out_stats = refresh_withings_outliers(db, user_id)
                if out_stats["flagged"] or out_stats["cleared"]:
                    logger.info(
                        "withings: outlier refresh for user %s flagged=%d cleared=%d",
                        user_id, out_stats["flagged"], out_stats["cleared"],
                    )
            results[key] += len(items)
            _save_state(db, user_id, key, len(items), today_str, **st)
            db.commit()
        finally:
            db.close()

    def _padded_fetch_dates(start_iso: str, end_iso: str) -> tuple[str, str]:
        """Pad the Withings API fetch window by ±1 day around the reconciled
        calendar-date window so timezone offsets cannot falsely delete a live
        measurement sitting near midnight on a window boundary."""
        s = (date.fromisoformat(start_iso) - timedelta(days=1)).isoformat()
        e = (date.fromisoformat(end_iso) + timedelta(days=1)).isoformat()
        return s, e

    def run_phase(verb: str, starts: dict, mark_history: bool) -> dict:
        ok, before = 0, sum(results.values())
        mod = globals()
        for i, (label, key, method, upsert_name) in enumerate(_COLLECTIONS, 1):
            if key not in starts:
                continue
            upsert = mod[upsert_name]
            line = f"{verb}: {label} ({i} of {total})"
            fetch = getattr(client, method)
            if key == "measurements" and mark_history:
                # Newest first, from the cursor if a previous run got partway.
                # An explicit full_sync ignores any completed cursor so every
                # historical window is re-fetched and reconciled.
                cursor = None if full_sync else state.get(key, {}).get("history_cursor")
                w_end = datetime.fromisoformat(cursor).date() if cursor else today
                floor = datetime.fromisoformat(starts[key]).date()
                windows = []
                while w_end > floor:
                    w_start = max(floor, w_end - timedelta(days=MEASUREMENT_WINDOW_DAYS))
                    windows.append((w_start, w_end))
                    w_end = w_start - timedelta(days=1)
                for n, (w_start, w_end) in enumerate(windows, 1):
                    if progress:
                        progress(f"{line}, back to {w_start.year}", i, total)
                    r_start, r_end = w_start.isoformat(), w_end.isoformat()
                    f_start, f_end = _padded_fetch_dates(r_start, r_end)
                    try:
                        items = fetch(f_start, f_end)
                    except Exception as e:
                        raise SyncStepError(label, e) from e
                    save(key, items, upsert, reconcile_window=(r_start, r_end),
                         history_cursor=r_start,
                         history_complete=True if n == len(windows) else None)
                if not windows:
                    save(key, [], upsert, history_complete=True)
            else:
                if progress:
                    progress(line, i, total)
                reconcile_win = None
                if key in ("measurements", "blood_pressure"):
                    r_start, r_end = starts[key], today_str
                    f_start, f_end = _padded_fetch_dates(r_start, r_end)
                    reconcile_win = (r_start, r_end)
                else:
                    f_start, f_end = starts[key], today_str
                try:
                    items = fetch(f_start, f_end)
                except Exception as e:
                    raise SyncStepError(label, e) from e
                save(key, items, upsert, reconcile_window=reconcile_win,
                     history_complete=True if mark_history else None)
            ok += 1
        return {"collections_ok": ok, "records": sum(results.values()) - before}

    def incremental_start(key):
        last = state.get(key, {}).get("last_sync_date")
        if not last:
            days_back = RECONCILE_DAYS if key in ("measurements", "blood_pressure") else RECENT_DAYS
            return (today - timedelta(days=days_back)).isoformat()
        inc = datetime.fromisoformat(str(last)[:10]).date() - timedelta(days=2)
        if key in ("measurements", "blood_pressure"):
            reconcile_floor = today - timedelta(days=RECONCILE_DAYS)
            return min(inc, reconcile_floor).isoformat()
        return inc.isoformat()

    if days:
        start = (today - timedelta(days=days)).isoformat()
        run_phase("Syncing", {k: start for k in _ALL_KEYS}, False)
    else:
        pending = [k for k in _ALL_KEYS if not done(k)]
        db = get_connection()
        try:
            has_any = db.execute("SELECT 1 FROM withings_measurements WHERE user_id = ? LIMIT 1",
                                 (user_id,)).fetchone()
        finally:
            db.close()
        if pending and not has_any:
            t0 = time.monotonic()
            recent = (today - timedelta(days=RECENT_DAYS)).isoformat()
            r = run_phase("Importing recent days", {k: recent for k in _ALL_KEYS}, False)
            if on_phase:
                on_phase("recent", round(time.monotonic() - t0), r)
        fresh = {k: incremental_start(k) for k in _ALL_KEYS if k not in pending}
        if fresh:
            run_phase("Syncing", fresh, False)
        if pending:
            t0 = time.monotonic()
            r = run_phase("Importing your history", {k: HISTORICAL_START for k in pending}, True)
            if on_phase:
                on_phase("history", round(time.monotonic() - t0), r)

    if progress:
        progress("Finishing up", total, total)
    print("\nSync complete!")
    for data_type, count in results.items():
        print(f"  {data_type}: {count} records")
    return results


_WHOLE_BODY_TRIGGER_FIELDS = (
    'weight', 'fat_mass', 'fat_ratio', 'muscle_mass',
    'extracellular_water', 'intracellular_water', 'visceral_fat',
    'basal_metabolic_rate', 'metabolic_age',
)


def _safe_int(raw) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _parse_measure_group(grp: dict) -> dict:
    """Parse a Withings measurement group into whole-body metrics, measure
    positions, and per-position segmental body composition rows.

    Validates untrusted API fields (grpid, date, value, unit, position, model)
    fail-closed so malformed upstream payloads cannot raise overflow/type errors
    or poison a sync batch.
    """
    if not isinstance(grp, dict):
        return {'grpid': None, 'segments': {}, 'measure_positions': {}}

    grpid = _safe_int(grp.get('grpid'))
    if grpid is not None and not (_MIN_BIGINT <= grpid <= _MAX_BIGINT):
        grpid = None
    ts_int = _safe_int(grp.get('date'))
    if ts_int is None or ts_int < 0 or ts_int > 4102444800:  # 1970..2100
        ts_int = 0
    raw_model = grp.get('model')
    device_model = raw_model[:128] if isinstance(raw_model, str) and raw_model.strip() else None

    result: dict = {
        'grpid': grpid,
        'timestamp': datetime.fromtimestamp(ts_int).isoformat(),
        'date': datetime.fromtimestamp(ts_int).strftime('%Y-%m-%d'),
        'device_model': device_model,
        'measure_positions': {},
        'segments': {},
    }

    measures = grp.get('measures')
    if not isinstance(measures, list):
        return result

    for measure in measures:
        if not isinstance(measure, dict):
            continue
        mtype = _safe_int(measure.get('type'))
        raw_val = measure.get('value')
        raw_unit = measure.get('unit', 0)
        if mtype is None or raw_val is None or isinstance(raw_val, bool):
            continue
        unit_int = _safe_int(raw_unit)
        if unit_int is None or unit_int < -12 or unit_int > 12:
            continue
        try:
            value = float(raw_val) * (10.0 ** unit_int)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(value):
            continue

        pos_raw = measure.get('position')
        pos_int = _safe_int(pos_raw)
        if pos_int is not None and not (0 <= pos_int <= 1000):
            pos_int = None

        if mtype in SEGMENTAL_MEASURE_TYPES:
            if pos_int is None:
                continue
            seg = result['segments'].setdefault(pos_int, {
                'position': pos_int,
                'segment': POSITION_NAMES.get(pos_int, f'pos_{pos_int}'),
                'fat_free_mass': None,
                'fat_mass': None,
                'muscle_mass': None,
                'fat_ratio': None,
                'raw_measures': [],
            })
            seg[SEGMENTAL_MEASURE_TYPES[mtype]] = round(value, 4)
            seg['raw_measures'].append(measure)
        elif mtype in MEASURE_TYPES:
            field = MEASURE_TYPES[mtype]
            result[field] = value
            if pos_int is not None:
                result['measure_positions'][field] = pos_int

    for seg in result['segments'].values():
        fm = seg.get('fat_mass')
        ffm = seg.get('fat_free_mass')
        if fm is not None and ffm is not None and (fm + ffm) > 0:
            seg['fat_ratio'] = round((fm / (fm + ffm)) * 100.0, 2)

    return result


_RECONCILE_TABLES = frozenset((
    "withings_measurements",
    "withings_segmental_measurements",
    "withings_blood_pressure",
))


def _delete_missing_grpids(
    conn,
    table: str,
    user_id: int,
    start_date: str,
    end_date: str,
    keep_grpids: set[int],
    response_was_empty: bool,
) -> int:
    """Delete local rows in `[start_date, end_date]` for `user_id` whose `grpid`
    is no longer returned by Withings. Caller commits."""
    if table not in _RECONCILE_TABLES:
        raise ValueError(f"unsupported reconcile table: {table}")

    rows = conn.execute(
        f"SELECT DISTINCT grpid FROM {table} "
        f"WHERE user_id = ? AND date >= ? AND date <= ? AND grpid IS NOT NULL",
        (user_id, start_date, end_date),
    ).fetchall()
    existing_grpids = {
        int(r["grpid"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[0])
        for r in rows
    }
    stale = sorted(existing_grpids - keep_grpids)
    if not stale:
        return 0

    if len(stale) > MAX_EMPTY_RESPONSE_DELETE and (
        response_was_empty
        or not keep_grpids
        or (len(stale) / len(existing_grpids)) >= 0.9
    ):
        logger.warning(
            "withings: skipped bulk delete on %s for user %s in [%s, %s] "
            "(%d stale of %d existing groups, %d kept)",
            table, user_id, start_date, end_date,
            len(stale), len(existing_grpids), len(keep_grpids),
        )
        return 0

    for i in range(0, len(stale), 500):
        chunk = stale[i : i + 500]
        placeholders = ", ".join("?" for _ in chunk)
        conn.execute(
            f"DELETE FROM {table} "
            f"WHERE user_id = ? AND date >= ? AND date <= ? AND grpid IN ({placeholders})",
            (user_id, start_date, end_date, *chunk),
        )
    return len(stale)


def _reconcile_window_deletions(
    conn,
    key: str,
    items: list[dict],
    user_id: int,
    start_date: str,
    end_date: str,
) -> int:
    """Remove local Withings rows in `[start_date, end_date]` that were deleted
    or reassigned in Withings (no longer returned by `getmeas`)."""
    if key == "measurements":
        whole_grpids: set[int] = set()
        seg_grpids: set[int] = set()
        for grp in items:
            data = _parse_measure_group(grp)
            grpid = data.get("grpid")
            if grpid is None:
                continue
            if any(k in data for k in _WHOLE_BODY_TRIGGER_FIELDS):
                whole_grpids.add(grpid)
            if data.get("segments"):
                seg_grpids.add(grpid)
        response_empty = len(items) == 0
        deleted = _delete_missing_grpids(
            conn, "withings_measurements", user_id, start_date, end_date,
            whole_grpids, response_empty,
        )
        deleted += _delete_missing_grpids(
            conn, "withings_segmental_measurements", user_id, start_date, end_date,
            seg_grpids, response_empty,
        )
        return deleted

    if key == "blood_pressure":
        bp_grpids: set[int] = set()
        for grp in items:
            data = _parse_measure_group(grp)
            grpid = data.get("grpid")
            if grpid is None:
                continue
            if "systolic" in data or "diastolic" in data:
                bp_grpids.add(grpid)
        return _delete_missing_grpids(
            conn, "withings_blood_pressure", user_id, start_date, end_date,
            bp_grpids, len(items) == 0,
        )

    return 0


def _upsert_measurement(conn: sqlite3.Connection, grp: dict, user_id: int = None):
    """Insert or update body measurement record and any segmental rows."""
    data = _parse_measure_group(grp)
    if data.get('grpid') is None:
        return
    segments = data.get('segments') or {}

    has_whole = any(k in data for k in _WHOLE_BODY_TRIGGER_FIELDS)
    if not has_whole and not segments:
        return

    positions_json = json.dumps(data['measure_positions']) if data.get('measure_positions') else None

    if has_whole:
        conn.execute("""
            INSERT INTO withings_measurements
            (user_id, grpid, date, timestamp, weight, fat_mass, fat_free_mass, fat_ratio,
             muscle_mass, bone_mass, hydration, heart_rate, pulse_wave_velocity,
             extracellular_water, intracellular_water, visceral_fat,
             basal_metabolic_rate, metabolic_age, device_model, measure_positions, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (grpid, user_id) DO UPDATE SET
                date = EXCLUDED.date,
                timestamp = EXCLUDED.timestamp,
                weight = COALESCE(EXCLUDED.weight, withings_measurements.weight),
                fat_mass = COALESCE(EXCLUDED.fat_mass, withings_measurements.fat_mass),
                fat_free_mass = COALESCE(EXCLUDED.fat_free_mass, withings_measurements.fat_free_mass),
                fat_ratio = COALESCE(EXCLUDED.fat_ratio, withings_measurements.fat_ratio),
                muscle_mass = COALESCE(EXCLUDED.muscle_mass, withings_measurements.muscle_mass),
                bone_mass = COALESCE(EXCLUDED.bone_mass, withings_measurements.bone_mass),
                hydration = COALESCE(EXCLUDED.hydration, withings_measurements.hydration),
                heart_rate = COALESCE(EXCLUDED.heart_rate, withings_measurements.heart_rate),
                pulse_wave_velocity = COALESCE(EXCLUDED.pulse_wave_velocity, withings_measurements.pulse_wave_velocity),
                extracellular_water = COALESCE(EXCLUDED.extracellular_water, withings_measurements.extracellular_water),
                intracellular_water = COALESCE(EXCLUDED.intracellular_water, withings_measurements.intracellular_water),
                visceral_fat = COALESCE(EXCLUDED.visceral_fat, withings_measurements.visceral_fat),
                basal_metabolic_rate = COALESCE(EXCLUDED.basal_metabolic_rate, withings_measurements.basal_metabolic_rate),
                metabolic_age = COALESCE(EXCLUDED.metabolic_age, withings_measurements.metabolic_age),
                device_model = COALESCE(EXCLUDED.device_model, withings_measurements.device_model),
                measure_positions = COALESCE(EXCLUDED.measure_positions, withings_measurements.measure_positions),
                raw_json = EXCLUDED.raw_json
        """, (
            user_id,
            data.get('grpid'),
            data.get('date'),
            data.get('timestamp'),
            data.get('weight'),
            data.get('fat_mass'),
            data.get('fat_free_mass'),
            data.get('fat_ratio'),
            data.get('muscle_mass'),
            data.get('bone_mass'),
            data.get('hydration'),
            data.get('heart_rate'),
            data.get('pulse_wave_velocity'),
            data.get('extracellular_water'),
            data.get('intracellular_water'),
            data.get('visceral_fat'),
            data.get('basal_metabolic_rate'),
            data.get('metabolic_age'),
            data.get('device_model'),
            positions_json,
            json.dumps(grp),
        ))

    for seg in segments.values():
        conn.execute("""
            INSERT INTO withings_segmental_measurements
            (user_id, grpid, date, timestamp, position, segment,
             fat_free_mass, fat_mass, muscle_mass, fat_ratio, device_model, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id, grpid, position) DO UPDATE SET
                date = EXCLUDED.date,
                timestamp = EXCLUDED.timestamp,
                segment = EXCLUDED.segment,
                fat_free_mass = COALESCE(EXCLUDED.fat_free_mass, withings_segmental_measurements.fat_free_mass),
                fat_mass = COALESCE(EXCLUDED.fat_mass, withings_segmental_measurements.fat_mass),
                muscle_mass = COALESCE(EXCLUDED.muscle_mass, withings_segmental_measurements.muscle_mass),
                fat_ratio = COALESCE(EXCLUDED.fat_ratio, withings_segmental_measurements.fat_ratio),
                device_model = COALESCE(EXCLUDED.device_model, withings_segmental_measurements.device_model),
                raw_json = EXCLUDED.raw_json
        """, (
            user_id,
            data.get('grpid'),
            data.get('date'),
            data.get('timestamp'),
            seg['position'],
            seg['segment'],
            seg.get('fat_free_mass'),
            seg.get('fat_mass'),
            seg.get('muscle_mass'),
            seg.get('fat_ratio'),
            data.get('device_model'),
            json.dumps(seg['raw_measures']),
        ))


def _upsert_blood_pressure(conn: sqlite3.Connection, grp: dict, user_id: int = None):
    """Insert or update blood pressure record."""
    data = _parse_measure_group(grp)

    # Skip if no BP measurements
    if 'systolic' not in data and 'diastolic' not in data:
        return

    conn.execute("""
        INSERT OR REPLACE INTO withings_blood_pressure
        (user_id, grpid, date, timestamp, systolic, diastolic, heart_rate, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        user_id,
        data.get('grpid'),
        data.get('date'),
        data.get('timestamp'),
        data.get('systolic'),
        data.get('diastolic'),
        data.get('heart_rate'),
        json.dumps(grp),
    ))


def _upsert_sleep(conn: sqlite3.Connection, item: dict, user_id: int = None):
    """Insert or update sleep record."""
    start_ts = item.get('startdate', 0)
    end_ts = item.get('enddate', 0)

    conn.execute("""
        INSERT OR REPLACE INTO withings_sleep
        (user_id, date, startdate, enddate, lightsleepduration, deepsleepduration,
         remsleepduration, wakeupduration, wakeupcount, durationtosleep,
         durationtowakeup, hr_average, hr_min, hr_max, rr_average, rr_min,
         rr_max, sleep_score, snoring, snoringepisodecount, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        user_id,
        item.get('date'),
        datetime.fromtimestamp(start_ts).isoformat() if start_ts else None,
        datetime.fromtimestamp(end_ts).isoformat() if end_ts else None,
        item.get('data', {}).get('lightsleepduration'),
        item.get('data', {}).get('deepsleepduration'),
        item.get('data', {}).get('remsleepduration'),
        item.get('data', {}).get('wakeupduration'),
        item.get('data', {}).get('wakeupcount'),
        item.get('data', {}).get('durationtosleep'),
        item.get('data', {}).get('durationtowakeup'),
        item.get('data', {}).get('hr_average'),
        item.get('data', {}).get('hr_min'),
        item.get('data', {}).get('hr_max'),
        item.get('data', {}).get('rr_average'),
        item.get('data', {}).get('rr_min'),
        item.get('data', {}).get('rr_max'),
        item.get('data', {}).get('sleep_score'),
        item.get('data', {}).get('snoring'),
        item.get('data', {}).get('snoringepisodecount'),
        json.dumps(item),
    ))


def _pg_cursor(conn):
    raw = getattr(conn, "_conn", None)
    cur = getattr(conn, "_cursor", None)
    if raw is None or cur is None:
        return None
    if any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__):
        return cur
    return None


def _dedupe_rows(rows: list[tuple], key_fn) -> list[tuple]:
    seen: dict = {}
    for row in rows:
        seen[key_fn(row)] = row
    return list(seen.values())


def _batch_upsert_withings(conn, key: str, items: list[dict], user_id: int) -> None:
    if not items:
        return
    from psycopg2.extras import execute_values
    cur = _pg_cursor(conn)

    if key == "measurements":
        whole_rows = []
        seg_rows = []
        for grp in items:
            data = _parse_measure_group(grp)
            grpid = data.get('grpid')
            if grpid is None:
                continue
            segments = data.get('segments') or {}
            has_whole = any(k in data for k in _WHOLE_BODY_TRIGGER_FIELDS)
            if not has_whole and not segments:
                continue
            positions_json = json.dumps(data['measure_positions']) if data.get('measure_positions') else None
            if has_whole:
                whole_rows.append((
                    user_id, grpid, data.get('date'), data.get('timestamp'),
                    data.get('weight'), data.get('fat_mass'), data.get('fat_free_mass'),
                    data.get('fat_ratio'), data.get('muscle_mass'), data.get('bone_mass'),
                    data.get('hydration'), data.get('heart_rate'), data.get('pulse_wave_velocity'),
                    data.get('extracellular_water'), data.get('intracellular_water'),
                    data.get('visceral_fat'), data.get('basal_metabolic_rate'),
                    data.get('metabolic_age'), data.get('device_model'),
                    positions_json, json.dumps(grp),
                ))
            for seg in segments.values():
                seg_rows.append((
                    user_id, grpid, data.get('date'), data.get('timestamp'),
                    seg['position'], seg['segment'],
                    seg.get('fat_free_mass'), seg.get('fat_mass'),
                    seg.get('muscle_mass'), seg.get('fat_ratio'),
                    data.get('device_model'), json.dumps(seg['raw_measures']),
                ))
        if whole_rows:
            execute_values(
                cur,
                "INSERT INTO withings_measurements "
                "(user_id, grpid, date, timestamp, weight, fat_mass, fat_free_mass, fat_ratio, "
                " muscle_mass, bone_mass, hydration, heart_rate, pulse_wave_velocity, "
                " extracellular_water, intracellular_water, visceral_fat, "
                " basal_metabolic_rate, metabolic_age, device_model, measure_positions, raw_json) "
                "VALUES %s ON CONFLICT (grpid, user_id) DO UPDATE SET "
                "date = EXCLUDED.date, timestamp = EXCLUDED.timestamp, "
                "weight = COALESCE(EXCLUDED.weight, withings_measurements.weight), "
                "fat_mass = COALESCE(EXCLUDED.fat_mass, withings_measurements.fat_mass), "
                "fat_free_mass = COALESCE(EXCLUDED.fat_free_mass, withings_measurements.fat_free_mass), "
                "fat_ratio = COALESCE(EXCLUDED.fat_ratio, withings_measurements.fat_ratio), "
                "muscle_mass = COALESCE(EXCLUDED.muscle_mass, withings_measurements.muscle_mass), "
                "bone_mass = COALESCE(EXCLUDED.bone_mass, withings_measurements.bone_mass), "
                "hydration = COALESCE(EXCLUDED.hydration, withings_measurements.hydration), "
                "heart_rate = COALESCE(EXCLUDED.heart_rate, withings_measurements.heart_rate), "
                "pulse_wave_velocity = COALESCE(EXCLUDED.pulse_wave_velocity, withings_measurements.pulse_wave_velocity), "
                "extracellular_water = COALESCE(EXCLUDED.extracellular_water, withings_measurements.extracellular_water), "
                "intracellular_water = COALESCE(EXCLUDED.intracellular_water, withings_measurements.intracellular_water), "
                "visceral_fat = COALESCE(EXCLUDED.visceral_fat, withings_measurements.visceral_fat), "
                "basal_metabolic_rate = COALESCE(EXCLUDED.basal_metabolic_rate, withings_measurements.basal_metabolic_rate), "
                "metabolic_age = COALESCE(EXCLUDED.metabolic_age, withings_measurements.metabolic_age), "
                "device_model = COALESCE(EXCLUDED.device_model, withings_measurements.device_model), "
                "measure_positions = COALESCE(EXCLUDED.measure_positions, withings_measurements.measure_positions), "
                "raw_json = EXCLUDED.raw_json",
                _dedupe_rows(whole_rows, lambda r: (r[1], r[0])),
                page_size=500,
            )
        if seg_rows:
            execute_values(
                cur,
                "INSERT INTO withings_segmental_measurements "
                "(user_id, grpid, date, timestamp, position, segment, "
                " fat_free_mass, fat_mass, muscle_mass, fat_ratio, device_model, raw_json) "
                "VALUES %s ON CONFLICT (user_id, grpid, position) DO UPDATE SET "
                "date = EXCLUDED.date, timestamp = EXCLUDED.timestamp, segment = EXCLUDED.segment, "
                "fat_free_mass = COALESCE(EXCLUDED.fat_free_mass, withings_segmental_measurements.fat_free_mass), "
                "fat_mass = COALESCE(EXCLUDED.fat_mass, withings_segmental_measurements.fat_mass), "
                "muscle_mass = COALESCE(EXCLUDED.muscle_mass, withings_segmental_measurements.muscle_mass), "
                "fat_ratio = COALESCE(EXCLUDED.fat_ratio, withings_segmental_measurements.fat_ratio), "
                "device_model = COALESCE(EXCLUDED.device_model, withings_segmental_measurements.device_model), "
                "raw_json = EXCLUDED.raw_json",
                _dedupe_rows(seg_rows, lambda r: (r[0], r[1], r[4])),
                page_size=500,
            )
        return

    if key == "blood_pressure":
        rows = []
        for grp in items:
            data = _parse_measure_group(grp)
            if 'systolic' not in data and 'diastolic' not in data:
                continue
            rows.append((
                user_id, data.get('grpid'), data.get('date'), data.get('timestamp'),
                data.get('systolic'), data.get('diastolic'), data.get('heart_rate'),
                json.dumps(grp),
            ))
        if rows:
            execute_values(
                cur,
                "INSERT INTO withings_blood_pressure "
                "(user_id, grpid, date, timestamp, systolic, diastolic, heart_rate, raw_json) "
                "VALUES %s ON CONFLICT (grpid, user_id) DO UPDATE SET "
                "date = EXCLUDED.date, timestamp = EXCLUDED.timestamp, systolic = EXCLUDED.systolic, "
                "diastolic = EXCLUDED.diastolic, heart_rate = EXCLUDED.heart_rate, "
                "raw_json = EXCLUDED.raw_json",
                _dedupe_rows(rows, lambda r: (r[1], r[0])),
                page_size=500,
            )
        return

    if key == "sleep":
        rows = []
        for item in items:
            start_ts = item.get('startdate', 0)
            end_ts = item.get('enddate', 0)
            d = item.get('data', {})
            rows.append((
                user_id, item.get('date'),
                datetime.fromtimestamp(start_ts).isoformat() if start_ts else None,
                datetime.fromtimestamp(end_ts).isoformat() if end_ts else None,
                d.get('lightsleepduration'), d.get('deepsleepduration'), d.get('remsleepduration'),
                d.get('wakeupduration'), d.get('wakeupcount'), d.get('durationtosleep'),
                d.get('durationtowakeup'), d.get('hr_average'), d.get('hr_min'), d.get('hr_max'),
                d.get('rr_average'), d.get('rr_min'), d.get('rr_max'), d.get('sleep_score'),
                d.get('snoring'), d.get('snoringepisodecount'), json.dumps(item),
            ))
        if rows:
            execute_values(
                cur,
                "INSERT INTO withings_sleep "
                "(user_id, date, startdate, enddate, lightsleepduration, deepsleepduration, "
                " remsleepduration, wakeupduration, wakeupcount, durationtosleep, "
                " durationtowakeup, hr_average, hr_min, hr_max, rr_average, rr_min, "
                " rr_max, sleep_score, snoring, snoringepisodecount, raw_json) "
                "VALUES %s ON CONFLICT (date, startdate, user_id) DO UPDATE SET "
                "enddate = EXCLUDED.enddate, lightsleepduration = EXCLUDED.lightsleepduration, "
                "deepsleepduration = EXCLUDED.deepsleepduration, remsleepduration = EXCLUDED.remsleepduration, "
                "wakeupduration = EXCLUDED.wakeupduration, wakeupcount = EXCLUDED.wakeupcount, "
                "durationtosleep = EXCLUDED.durationtosleep, durationtowakeup = EXCLUDED.durationtowakeup, "
                "hr_average = EXCLUDED.hr_average, hr_min = EXCLUDED.hr_min, hr_max = EXCLUDED.hr_max, "
                "rr_average = EXCLUDED.rr_average, rr_min = EXCLUDED.rr_min, rr_max = EXCLUDED.rr_max, "
                "sleep_score = EXCLUDED.sleep_score, snoring = EXCLUDED.snoring, "
                "snoringepisodecount = EXCLUDED.snoringepisodecount, raw_json = EXCLUDED.raw_json",
                _dedupe_rows(rows, lambda r: (r[1], r[2], r[0])),
                page_size=500,
            )
        return

    raise ValueError(f"unknown Withings collection: {key}")


_ORIG_UPSERTS = {
    "measurements": _upsert_measurement,
    "blood_pressure": _upsert_blood_pressure,
    "sleep": _upsert_sleep,
}


if __name__ == '__main__':
    import sys

    if len(sys.argv) > 1:
        if sys.argv[1] == 'auth':
            client = WithingsClient()
            client.authorize()
        elif sys.argv[1] == 'sync':
            days = int(sys.argv[2]) if len(sys.argv) > 2 else None
            sync_withings_data(days=days)
        elif sys.argv[1] == 'full-sync':
            sync_withings_data(full_sync=True)
    else:
        print("Usage:")
        print("  python -m pipeline.withings_client auth       # Authorize with Withings")
        print("  python -m pipeline.withings_client sync [N]   # Sync last N days (default: incremental)")
        print("  python -m pipeline.withings_client full-sync  # Full historical sync")
