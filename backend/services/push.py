"""APNs push notifications (token-based / .p8 auth).

`send_push(user_id, title, body, data)` looks up the user's registered
device tokens and delivers an alert via APNs over HTTP/2, signing the
request with a cached ES256 JWT, and returns how many devices APNs accepted
(HUD-320: services/notify.py falls back to email on 0). Best-effort: it
never raises into the caller (it's meant to run in a FastAPI BackgroundTask), and it prunes dead
tokens (HTTP 410 / BadDeviceToken).

Config (env / Fly secrets):
  APNS_KEY          contents of the AuthKey_XXXX.p8 (PEM)
  APNS_KEY_ID       the key's 10-char Key ID
  APNS_TEAM_ID      Apple Developer Team ID
  APNS_BUNDLE_ID    app bundle id / apns-topic (default com.example.autome)
  APNS_USE_SANDBOX  "true" → api.sandbox.push.apple.com (Xcode dev builds);
                    default false → api.push.apple.com (TestFlight/App Store)
"""

import os
import time
import logging
from typing import Optional

import httpx
from jose import jwt

from ..database import get_db_context

logger = logging.getLogger(__name__)

_APNS_KEY = (os.getenv("APNS_KEY", "") or "").replace("\\n", "\n").strip()
_APNS_KEY_ID = os.getenv("APNS_KEY_ID", "")
_APNS_TEAM_ID = os.getenv("APNS_TEAM_ID", "")
_APNS_BUNDLE_ID = os.getenv("APNS_BUNDLE_ID", "com.example.autome")
_APNS_HOST = (
    "api.sandbox.push.apple.com"
    if os.getenv("APNS_USE_SANDBOX", "false").lower() == "true"
    else "api.push.apple.com"
)

# Cache the provider JWT — APNs allows reuse for up to an hour; we refresh
# every ~50 minutes.
_token_cache: dict = {"jwt": None, "iat": 0.0}


def push_configured() -> bool:
    return bool(_APNS_KEY and _APNS_KEY_ID and _APNS_TEAM_ID)


def _provider_jwt() -> str:
    now = time.time()
    if _token_cache["jwt"] and (now - _token_cache["iat"]) < 50 * 60:
        return _token_cache["jwt"]
    token = jwt.encode(
        {"iss": _APNS_TEAM_ID, "iat": int(now)},
        _APNS_KEY,
        algorithm="ES256",
        headers={"kid": _APNS_KEY_ID},
    )
    _token_cache["jwt"] = token
    _token_cache["iat"] = now
    return token


def _device_tokens(user_id: str) -> list[str]:
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT token FROM push_device_tokens WHERE user_id = %s",
            (user_id,),
        ).fetchall()
    return [r["token"] for r in rows]


def _delete_token(token: str) -> None:
    try:
        with get_db_context() as conn:
            conn.execute("DELETE FROM push_device_tokens WHERE token = %s", (token,))
            conn.commit()
    except Exception:
        logger.exception("Failed to delete dead device token")


def send_push(user_id: int, title: str, body: str, data: Optional[dict] = None) -> int:
    """Deliver an alert push to all of the user's devices. Best-effort.
    Returns the number of devices APNs accepted (0 on any failure)."""
    if not push_configured():
        logger.info("APNs not configured; skipping push to %s", user_id)
        return 0

    try:
        tokens = _device_tokens(user_id)
    except Exception:
        logger.exception("send_push: token lookup failed for %s", user_id)
        return 0
    logger.info("send_push: %s → %d device token(s) via %s", user_id, len(tokens), _APNS_HOST)
    if not tokens:
        return 0

    payload = {"aps": {"alert": {"title": title, "body": body}, "sound": "default"}}
    if data:
        payload.update(data)

    delivered = 0
    try:
        auth = _provider_jwt()
        headers = {
            "authorization": f"bearer {auth}",
            "apns-topic": _APNS_BUNDLE_ID,
            "apns-push-type": "alert",
        }
        with httpx.Client(http2=True, timeout=10.0) as client:
            for token in tokens:
                try:
                    resp = client.post(
                        f"https://{_APNS_HOST}/3/device/{token}",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code == 200:
                        delivered += 1
                        continue
                    reason = ""
                    try:
                        reason = resp.json().get("reason", "")
                    except Exception:
                        pass
                    if resp.status_code == 410 or reason in ("Unregistered", "BadDeviceToken"):
                        logger.info("Pruning dead APNs token (%s %s)", resp.status_code, reason)
                        _delete_token(token)
                    else:
                        logger.warning("APNs push failed: %s %s", resp.status_code, reason)
                except Exception:
                    logger.exception("APNs request error for one token")
        logger.info("send_push: delivered %d/%d for %s", delivered, len(tokens), user_id)
    except Exception:
        logger.exception("send_push failed for %s", user_id)
    return delivered
