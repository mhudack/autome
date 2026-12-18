"""Device-token registration + a test endpoint for push notifications.

APNs device tokens (/register, /unregister) for the iOS app, and browser Web
Push subscriptions (/web/*, HUD-320) for the web app:

* GET  /api/push/web/config       {"public_key": VAPID public key or null}
* POST /api/push/web/subscribe    the browser's PushSubscription.toJSON();
                                  {"status": "subscribed"}, or 409
                                  {"status": "taken"} when another person
                                  holds the endpoint
* POST /api/push/web/unsubscribe  {"endpoint": ...}; the caller's row only

An endpoint is accepted only on a known push service (services/webpush.py,
endpoint_allowed: the SSRF guard), and one already claimed by another
person is never re-pointed, the rule /register follows (tenancy audit,
finding 12). That answers 409, not "subscribed": a browser whose earlier
session belonged to someone else must not believe it will be notified, while
the other person's prompts keep landing on it. The frontend unsubscribes the
browser and subscribes again, which gives it a fresh endpoint. A person keeps
at most MAX_WEB_SUBSCRIPTIONS browsers; a new one drops the least recently
subscribed. Endpoints are capability URLs: never logged.
"""

from typing import Optional
from fastapi import APIRouter, Depends, BackgroundTasks, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..database import get_db_context
from ..auth.dependencies import require_auth, bearer_scheme, User
from ..auth.token_manager import token_manager
from fastapi.security import HTTPAuthorizationCredentials
from ..services.push import send_push, push_configured
from ..services.time_zones import remember_request_zone

router = APIRouter(prefix="/api/push", tags=["push"])


class Tokenbody(BaseModel):
    token: str
    platform: Optional[str] = "ios"


@router.post("/register")
def register_token(body: Tokenbody, user: User = Depends(require_auth),
                   credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme)):
    """Register (or re-point) an APNs device token to the current user."""
    token = body.token.strip()
    if not token:
        return {"status": "ignored"}
    # The sign-in token this device registered with: revoking it deletes the
    # row, since a phone the server signed out can't unregister (HUD-434).
    signin_id = None
    if credentials:
        p = token_manager.decode_token(credentials.credentials)
        if p and p.token_type == "mcp" and p.jti:
            signin_id = p.jti
    with get_db_context() as conn:
        row = conn.execute(
            """
            INSERT INTO push_device_tokens (user_id, token, platform, mcp_token_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (token) DO UPDATE SET
                -- Deliberately NOT user_id. Re-pointing an existing token
                -- meant registering someone else's APNs token redirected
                -- their notifications to you (tenancy audit, finding 12).
                -- A token already claimed stays with whoever claimed it.
                platform   = EXCLUDED.platform,
                mcp_token_id = EXCLUDED.mcp_token_id,
                updated_at = NOW()
            WHERE push_device_tokens.user_id = EXCLUDED.user_id
            RETURNING user_id
            """,
            (user.user_id, token, body.platform or "ios", signin_id),
        ).fetchone()
        conn.commit()
    if row is None:
        # Held by another account (its sign-out unregister never arrived).
        # Not a 200: a client that treats a 2xx as recorded would not try
        # again (HUD-410). Same answer as the web subscribe route.
        return JSONResponse({"status": "claimed"}, status_code=409)
    remember_request_zone(user.user_id)
    return {"status": "registered"}


@router.post("/unregister")
def unregister_token(body: Tokenbody, user: User = Depends(require_auth)):
    """Drop a device token (called on logout)."""
    with get_db_context() as conn:
        conn.execute(
            "DELETE FROM push_device_tokens WHERE token = %s AND user_id = %s",
            (body.token.strip(), user.user_id),
        )
        conn.commit()
    return {"status": "unregistered"}


@router.post("/test")
def test_push(background_tasks: BackgroundTasks, user: User = Depends(require_auth)):
    """Send a test push to the caller's own devices — for verifying setup."""
    background_tasks.add_task(
        send_push, user.user_id, "Autome", "Test notification.", {"test": True}
    )
    return {"status": "sent" if push_configured() else "apns_not_configured"}


# ─── Web Push (HUD-320) ───────────────────────────────────────────────

MAX_WEB_SUBSCRIPTIONS = 10


class WebPushKeys(BaseModel):
    p256dh: str = Field(max_length=256)
    auth: str = Field(max_length=256)


class WebSubscription(BaseModel):
    endpoint: str = Field(max_length=4096)
    keys: WebPushKeys
    # PushSubscription.toJSON() also sends expirationTime; accepted, unused.
    expirationTime: Optional[float] = None


class WebEndpoint(BaseModel):
    endpoint: str = Field(max_length=4096)


@router.get("/web/config")
def web_push_config(user: User = Depends(require_auth)):
    from ..services.webpush import public_key
    return {"public_key": public_key()}


@router.post("/web/subscribe")
def web_push_subscribe(body: WebSubscription, user: User = Depends(require_auth)):
    """Save the caller's browser subscription. Only endpoints on a known
    push service; keys must parse. An endpoint someone else already holds
    stays with them, and the caller gets 409 {"status": "taken"}."""
    from ..services.webpush import b64u, b64u_decode, endpoint_allowed, valid_keys
    endpoint = body.endpoint.strip()
    if not endpoint_allowed(endpoint):
        raise HTTPException(422, "endpoint is not a supported push service")
    if not valid_keys(body.keys.p256dh, body.keys.auth):
        raise HTTPException(422, "keys are not a valid push subscription")
    # Stored re-encoded (base64url, unpadded): 87 and 22 characters.
    p256dh, auth = b64u(b64u_decode(body.keys.p256dh)), b64u(b64u_decode(body.keys.auth))
    with get_db_context() as conn:
        mine = conn.execute(
            """
            INSERT INTO web_push_subscriptions (user_id, endpoint, p256dh, auth)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (endpoint) DO UPDATE SET
                -- Never user_id: an endpoint already claimed stays with
                -- whoever claimed it (the /register rule above).
                p256dh        = EXCLUDED.p256dh,
                auth          = EXCLUDED.auth,
                failure_count = 0,
                updated_at    = NOW()
            WHERE web_push_subscriptions.user_id = EXCLUDED.user_id
            RETURNING user_id
            """,
            (user.user_id, endpoint, p256dh, auth),
        ).fetchone()
        if mine is None:
            conn.rollback()
            return JSONResponse({"status": "taken"}, status_code=409)
        # At most MAX_WEB_SUBSCRIPTIONS per person: the least recently
        # subscribed go first.
        conn.execute(
            """
            DELETE FROM web_push_subscriptions
            WHERE user_id = %s AND id NOT IN (
                SELECT id FROM web_push_subscriptions WHERE user_id = %s
                ORDER BY updated_at DESC, id DESC LIMIT %s)
            """,
            (user.user_id, user.user_id, MAX_WEB_SUBSCRIPTIONS),
        )
        conn.commit()
    remember_request_zone(user.user_id)
    return {"status": "subscribed"}


@router.post("/web/unsubscribe")
def web_push_unsubscribe(body: WebEndpoint, user: User = Depends(require_auth)):
    """Drop the caller's own subscription for this endpoint (another
    person's row with the same endpoint is untouched)."""
    with get_db_context() as conn:
        conn.execute(
            "DELETE FROM web_push_subscriptions WHERE endpoint = %s AND user_id = %s",
            (body.endpoint.strip(), user.user_id),
        )
        conn.commit()
    return {"status": "unsubscribed"}
