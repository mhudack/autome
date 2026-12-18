"""Connecting a device (Oura, Withings): what both OAuth flows share.

* where a connect lands afterwards (an allowlisted in-app path, or the iOS
  app's deep link), with only allowlisted error codes in the URL;
* the OAuth state: who started the connect, from where, web or app;
* one device account per person, claimed atomically with the token;
* the iOS app's connect, finished by the app confirming it;
* the funnel events PostHog gets, with nothing about anyone's health in them.

The routers (routers/oura.py, routers/withings.py) do the provider-specific
parts: the token exchange, learning the device account's id, the sync.
"""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

from ..database import get_db_context, purge_expired_oauth_states

logger = logging.getLogger(__name__)

FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")
NATIVE_SCHEME = "fulldna://"

# Each device's own page, where a connect lands unless it started elsewhere.
DEVICE_PAGE = {"oura": "/oura", "withings": "/scales"}

# The only places a connect may return to. Checked when stored and when used,
# so a crafted state can't turn the callback into an open redirect.
RETURN_TO_ALLOWED = ("/", "/oura", "/scales", "/settings", "/upload")

# Error codes the landing page understands. A provider's own ?error= is never
# reflected: it's reduced to access_denied or provider_error.
LANDING_ERRORS = {
    "access_denied", "provider_error", "invalid_state", "unknown_user", "no_code",
    "token_exchange_failed", "already_linked", "confirm_failed",
}

WEB_STATE_TTL = timedelta(minutes=10)
NATIVE_STATE_TTL = timedelta(minutes=5)
PENDING_TTL_S = 5 * 60


class AlreadyLinked(Exception):
    """The device account is connected to another Autome account."""


# ─── Landing ──────────────────────────────────────────────────────────


def clean_return_to(value: Optional[str], device: str) -> str:
    return value if value in RETURN_TO_ALLOWED else DEVICE_PAGE[device]


def provider_error_code(raw: Optional[str]) -> str:
    return "access_denied" if raw == "access_denied" else "provider_error"


def landing_url(device: str, return_to: Optional[str] = None, *, native: bool = False,
                connected: bool = False, error: Optional[str] = None,
                confirm: Optional[str] = None) -> str:
    """Where the browser goes after the callback.

    Web: {FRONTEND_URL}{return_to}?connected=<device>
         {FRONTEND_URL}{return_to}?error=<code>&device=<device>
    App: fulldna://<path>?device=<device>&confirm=<code>  (then POST .../auth/confirm)
         fulldna://<path>?error=<code>&device=<device>
    """
    path = clean_return_to(return_to, device)
    params: dict[str, str] = {}
    if error:
        params["error"] = error if error in LANDING_ERRORS else "provider_error"
        params["device"] = device
    elif confirm:
        params["device"] = device
        params["confirm"] = confirm
    elif connected:
        params["connected"] = device
    query = urlencode(params)
    if native:
        # NativeDeepLinks routes fulldna://<path>?<query> to /<path>?<query>.
        host = path.strip("/") or "home"
        return f"{NATIVE_SCHEME}{host}" + (f"?{query}" if query else "")
    return f"{FRONTEND_URL}{path}" + (f"?{query}" if query else "")


# ─── OAuth state ──────────────────────────────────────────────────────


def store_state(state: str, device: str, user_id: int, *,
                return_to: Optional[str] = None, native: bool = False) -> None:
    ttl = NATIVE_STATE_TTL if native else WEB_STATE_TTL
    with get_db_context() as conn:
        purge_expired_oauth_states(conn)
        conn.execute(
            "INSERT INTO oauth_states (state, expires_at, flow, user_id, return_to, native) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (state) DO UPDATE SET expires_at = EXCLUDED.expires_at, flow = EXCLUDED.flow, "
            "user_id = EXCLUDED.user_id, return_to = EXCLUDED.return_to, native = EXCLUDED.native",
            (state, datetime.now(timezone.utc) + ttl, device, user_id,
             clean_return_to(return_to, device), bool(native)))
        conn.commit()


def consume_state(state: Optional[str], device: str) -> Optional[dict]:
    """Single use: the row is deleted whether or not it's still valid."""
    if not state:
        return None
    from . import db_context
    with db_context.auth_bound(key=("oauth_states", state), source="presented"), get_db_context() as conn:
        row = conn.execute(
            "SELECT expires_at, user_id, return_to, native FROM oauth_states "
            "WHERE state = ? AND flow = ?", (state, device)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
        conn.commit()
    exp = row["expires_at"]
    if isinstance(exp, str):
        exp = datetime.fromisoformat(exp)
    if exp and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if not row["user_id"] or (exp and exp < datetime.now(timezone.utc)):
        return None
    return {"user_id": row["user_id"], "return_to": row["return_to"],
            "native": bool(row["native"])}


# ─── One device account per person ────────────────────────────────────

_ACCOUNT_TABLES = {"oura": ("oura_accounts", "oura_user_id"),
                   "withings": ("withings_accounts", "withings_user_id")}


def claim_account(conn, device: str, user_id: int, external_id: str) -> None:
    """Record that `user_id` holds this device account, inside the caller's
    transaction. Raises AlreadyLinked (with the transaction still usable) if
    another person holds it — the UNIQUE index decides, so two connects
    racing can't both win."""
    table, col = _ACCOUNT_TABLES[device]
    conn.execute("SAVEPOINT claim_device_account")
    try:
        conn.execute(
            f"INSERT INTO {table} (user_id, {col}) VALUES (?, ?) "
            f"ON CONFLICT (user_id) DO UPDATE SET {col} = EXCLUDED.{col}, updated_at = CURRENT_TIMESTAMP",
            (user_id, str(external_id)))
    except Exception as e:
        conn.execute("ROLLBACK TO SAVEPOINT claim_device_account")
        if "unique" in str(e).lower() or "duplicate" in str(e).lower():
            raise AlreadyLinked(device) from None
        raise
    conn.execute("RELEASE SAVEPOINT claim_device_account")


def account_holder(conn, device: str, external_id: str) -> Optional[int]:
    table, col = _ACCOUNT_TABLES[device]
    row = conn.execute(f"SELECT user_id FROM {table} WHERE {col} = ?", (str(external_id),)).fetchone()
    return row["user_id"] if row else None


def has_mapping(conn, device: str, user_id: int) -> bool:
    table, _ = _ACCOUNT_TABLES[device]
    return bool(conn.execute(f"SELECT 1 FROM {table} WHERE user_id = ?", (user_id,)).fetchone())


# ─── The iOS app's connect ────────────────────────────────────────────
#
# The web flow binds the connect to the browser that started it with a
# cookie. The app's system browser has none, so a forwarded authorize link
# could otherwise file one person's ring under another's account. Instead,
# the callback holds the tokens here under a one-time confirm code, which it
# delivers only in the deep link back to the device that completed the
# sign-in; the app — signed in as whoever started the connect — sends it
# back. The person who forwarded a link never sees the code; the person who
# followed it has the code but is signed in as someone else. Held in memory
# for five minutes; a reload drops it and the connect is simply retried.

_pending: dict[str, dict] = {}
_pending_lock = threading.Lock()


def hold_pending(device: str, user_id: int, payload: dict) -> str:
    code = secrets.token_urlsafe(24)
    now = time.time()
    with _pending_lock:
        for k in [k for k, v in _pending.items() if v["expires"] < now]:
            _pending.pop(k, None)
        _pending[code] = {"device": device, "user_id": user_id, "payload": payload,
                          "expires": now + PENDING_TTL_S}
    return code


def take_pending(device: str, user_id: int, code: str) -> Optional[dict]:
    """The held payload if `code` is this person's pending connect for this
    device; single use either way."""
    with _pending_lock:
        entry = _pending.pop(code, None)
    if not entry or entry["expires"] < time.time():
        return None
    if entry["device"] != device or entry["user_id"] != user_id:
        logger.warning("%s: a connect confirm by user %s didn't match its starter", device, user_id)
        return None
    return entry["payload"]


# ─── Funnel events ────────────────────────────────────────────────────
#
# Properties are allowlisted per event and checked here, so nothing about
# anyone's health can be added at a call site by accident.

EVENT_PROPS = {
    "device_connected": {"device", "first_time"},
    "device_connect_refused": {"device", "reason"},
    "device_first_sync_completed": {"device", "duration_s", "collections_ok", "records_bucket", "phase", "outcome"},
    "device_first_sync_failed": {"device", "step", "error_class"},
    "device_token_refresh_failed": {"device"},
}


def records_bucket(n: int) -> str:
    for limit, label in ((0, "0"), (10, "1-10"), (100, "11-100"), (1_000, "101-1k"),
                         (10_000, "1k-10k"), (100_000, "10k-100k")):
        if n <= limit:
            return label
    return "100k+"


def track(user_id: Optional[int], event: str, **props) -> None:
    allowed = EVENT_PROPS[event]
    unknown = set(props) - allowed
    if unknown:
        raise ValueError(f"{event}: properties not allowed: {sorted(unknown)}")
    if not user_id:
        return
    try:
        from . import analytics
        analytics.capture_user(user_id, event, props)
    except Exception:
        logger.debug("device event %s not sent", event, exc_info=True)
