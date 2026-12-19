"""Owner-only reads via renpho-py. Never log upstream errors or raw payloads."""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import time
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from psycopg2.errors import UniqueViolation

from ..auth.config import auth_config
from ..database import get_db_context
from ..utils.request_tz import request_tz
from .account_data import account_open
from .renpho import MAX_ROWS, save_readings
from .time_zones import stored_zone


class CloudError(Exception):
    """Fixed messages only, safe to show in the UI."""


RECONNECT = "RENPHO session unavailable. Sign in again to sync."
UNAVAILABLE = "Could not read RENPHO Health. Try again later or import a CSV."


def _key(purpose):
    return hmac.digest(auth_config.jwt_secret_key.encode(), ("renpho:v1:" + purpose).encode(), "sha256")


def _cipher(uid):
    return Fernet(base64.urlsafe_b64encode(_key(f"session:{uid}")))


def _stamp(item, zone):
    # RENPHO exports local wall time. Use the same key as CSV even after travel.
    local = item.get("localCreatedAt")
    if isinstance(local, str):
        try:
            stamp = datetime.fromisoformat(local)
            if stamp.tzinfo is None:
                return stamp.replace(microsecond=0)
        except ValueError:
            pass
    ts = float(item.get("timeStamp") or item.get("time_stamp"))
    return datetime.fromtimestamp(ts / 1000 if ts >= 1e12 else ts, zone).replace(tzinfo=None, microsecond=0)


def _reading(item, zone):
    weight = float(item["weight"])
    if not 10 <= weight <= 500:
        raise ValueError

    def optional(key, high):
        value = float(item.get(key) or 0)
        if not math.isfinite(value) or not 0 <= value <= high:
            raise ValueError
        return value or None

    stamp = _stamp(item, zone)
    if not 1990 <= stamp.year <= datetime.now(timezone.utc).year + 1:
        raise ValueError
    # Some scales supply estimates even for weight-only weigh-ins.
    if str(item.get("resistance")) in ("0", "0.0", "100", "100.0"):
        return (stamp, weight, None, None, None, None, None)
    fat = optional("bodyfat", 100)
    water = optional("water", 100)
    lean = optional("fatFreeWeight", weight)
    if not lean and fat:
        lean = round(weight * (1 - fat / 100), 4)
    # renpho-py identifies "muscle" as a percentage and "sinew" as kg.
    return (stamp, weight, fat, lean, optional("sinew", weight), optional("bone", weight),
            round(weight * water / 100, 4) if water else None)


def _history(client, zone):
    owner = str(client.user_id)
    rows = {}
    seen = set()
    # The library's general helper may select the first family member or
    # discover unadvertised tables. Use only this owner's listed scales.
    for scale in client.get_device_info().get("scale", []):
        table = scale.get("tableName")
        ids = scale.get("userIds") or []
        if not table or table in seen or owner not in map(str, ids):
            continue
        seen.add(table)
        records = client.get_body_composition_measurements(table, owner, page_size=100)
        if not records:
            records = client.get_measurements(table, owner, page_size=100)
        for item in records:
            if str(item.get("bUserId") or item.get("userId")) != owner:
                continue
            row = _reading(item, zone)
            if rows.setdefault(row[0], row) != row:
                raise CloudError("Conflicting RENPHO readings. Try a single-profile CSV.")
            if len(rows) > MAX_ROWS:
                raise CloudError("Too many RENPHO readings. Import a shorter CSV date range.")
    if not rows:
        raise CloudError("No readings found for the signed-in profile. Check the account in RENPHO Health.")
    return list(rows.values())


def _account_key(owner):
    return hmac.new(_key("account"), str(owner).encode(), hashlib.sha256).hexdigest()


def fetch(credentials, session, zone, expected_key):
    from renpho import RenphoAPIError, RenphoClient, RenphoSessionError

    try:
        if credentials:
            client = RenphoClient(*credentials, timeout=(4, 10))
        else:
            client = RenphoClient.from_session(session, timeout=(4, 10))
        # Pinned client 1.3.5 exposes no public transport options for these.
        http = client._transport.session
        http.max_redirects = 0
        http.trust_env = False
        started = time.monotonic()
        calls = 0

        def budget(response, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 210 or time.monotonic() - started > 45:
                raise CloudError("RENPHO sync took too long. Retry or import a CSV.")

        http.hooks["response"].append(budget)
        with http:
            if credentials:
                try:
                    client.login()
                except RenphoAPIError:
                    raise CloudError("RENPHO sign-in failed. Check your RENPHO Health email and password.") from None
                finally:
                    client.password = ""
            if not str(client.user_id).isascii() or not str(client.user_id).isdigit() or not client.token:
                raise CloudError(RECONNECT)
            if expected_key and _account_key(client.user_id) != expected_key:
                raise CloudError("Disconnect the current RENPHO account before connecting another.")
            return {"user_id": str(client.user_id), "token": client.token}, _history(client, ZoneInfo(zone))
    except CloudError:
        raise
    except RenphoSessionError:
        raise CloudError(RECONNECT) from None
    except Exception:
        raise CloudError(UNAVAILABLE) from None


def account(conn, uid, *, lock=False):
    return conn.execute(
        "SELECT account_key, session_ciphertext, zone, synced_at FROM renpho_accounts WHERE user_id = ?"
        + (" FOR UPDATE" if lock else ""), (uid,)).fetchone()


def sync(uid, credentials=None):
    with get_db_context() as conn:
        old = account(conn, uid)
        zone = old["zone"] if old else request_tz() or stored_zone(conn, uid) or "UTC"
    session = None
    if not credentials:
        if not old:
            raise CloudError(RECONNECT)
        try:
            session = json.loads(_cipher(uid).decrypt(old["session_ciphertext"].encode()))
        except (InvalidToken, ValueError):
            raise CloudError(RECONNECT) from None

    # No database connection is held while waiting for the device provider.
    grant, rows = fetch(credentials, session, zone, old["account_key"] if old else None)
    key = _account_key(grant["user_id"])
    if old and old["account_key"] != key:
        raise CloudError("Disconnect the current RENPHO account before connecting another.")
    ciphertext = _cipher(uid).encrypt(json.dumps(grant).encode()).decode()
    with get_db_context() as conn:
        try:
            # The FK on both tables also covers deletion after this check.
            if not account_open(conn, uid):
                raise CloudError("Account is no longer available.")
            # Disconnect or another login while this was fetching wins.
            if account(conn, uid, lock=True) != old:
                raise CloudError("The connection changed during sync. Reload and try again.")
            if old:
                conn.execute("UPDATE renpho_accounts SET session_ciphertext = ?, synced_at = now() "
                             "WHERE user_id = ?", (ciphertext, uid))
            else:
                conn.execute("INSERT INTO renpho_accounts (user_id, account_key, session_ciphertext, zone) "
                             "VALUES (?, ?, ?, ?)", (uid, key, ciphertext, zone))
            added = save_readings(conn, uid, rows, cloud=True)
            conn.commit()
        except UniqueViolation:
            conn.rollback()
            raise CloudError("This RENPHO account is already connected.") from None
        except Exception:
            conn.rollback()
            raise
    return {"added": added, "count": len(rows)}
