"""Oura webhook subscriptions: one set for the app, kept alive (HUD-58).

Oura's subscriptions belong to the API application (they're keyed by client
id and secret), not to a person; each event names the Oura user it is about,
and the receiver routes it through `oura_accounts`. Until Oct 2026 they were
registered per person on every connect, against a callback host that no
longer existed, with a verification handler that answered the wrong value —
so Oura held none at all, and every update waited for the 30-minute poll.

`ensure()` makes Oura's list match what we want, and is safe to run any
number of times:

* drops subscriptions pointing anywhere but our callback, and duplicates;
* creates any (data_type, event_type) pair that is missing;
* renews any that expire within RENEW_WITHIN.

It runs at startup and daily (backend/main.py), and from the operator
endpoint. `oura_webhook_subscriptions` mirrors Oura's list after each run, for
reading; it is never the source of truth.

Deliveries are signed: x-oura-signature is HMAC-SHA256 over
x-oura-timestamp + body, keyed with the client secret, as uppercase hex.
"""

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

logger = logging.getLogger(__name__)

API = "https://api.ouraring.com/v2/webhook/subscription"

# What the targeted sync (routers/oura.py _run_targeted_sync) knows how to
# fetch. Subscribing to more would only produce events nothing acts on.
DATA_TYPES = ("daily_sleep", "daily_activity", "daily_readiness", "daily_stress",
              "daily_spo2", "workout", "sleep", "tag")
# A new night arrives as `create`, a re-scored one as `update`. `delete` is
# left out: the targeted sync upserts, so it would do nothing with one.
EVENT_TYPES = ("create", "update")

RENEW_WITHIN = timedelta(days=7)
# How far x-oura-timestamp may be from now. Generous, because Oura retries.
SIGNATURE_MAX_SKEW_S = 15 * 60

_lock = threading.Lock()


class NotConfigured(Exception):
    pass


def _credentials() -> tuple[str, str]:
    cid, secret = os.getenv("OURA_CLIENT_ID"), os.getenv("OURA_CLIENT_SECRET")
    if not cid or not secret:
        raise NotConfigured("OURA_CLIENT_ID / OURA_CLIENT_SECRET not set")
    return cid, secret


def callback_url() -> str:
    """Our public receiver. Through Cloudflare: the origin answers nothing
    else (HUD-57). WEBHOOK_BASE_URL overrides, for a staging app."""
    base = os.getenv("WEBHOOK_BASE_URL")
    if not base:
        from ..auth.config import auth_config
        base = auth_config.frontend_url
    if not base or not base.startswith("https://"):
        raise NotConfigured(f"no public https base for the webhook ({base!r})")
    return base.rstrip("/") + "/api/oura/webhook"


def verification_token() -> str:
    """The token Oura echoes when it checks our endpoint.

    Derived from the client secret rather than kept in memory: Oura checks
    on create and may check again on renew, and a reload in between used to
    lose it. It changes when the client secret does, and so do the
    subscriptions, which belong to that secret.
    """
    _, secret = _credentials()
    return hmac.new(secret.encode(), b"autome/oura-webhook-verification", hashlib.sha256).hexdigest()


def verify_signature(body: bytes, signature: str | None, timestamp: str | None,
                     now: float | None = None) -> str | None:
    """None when the delivery is Oura's; otherwise why it isn't."""
    if not signature or not timestamp:
        return "unsigned"
    try:
        ts = float(timestamp)
    except ValueError:
        return "bad timestamp"
    if ts > 1e12:          # milliseconds
        ts /= 1000
    if abs((now or time.time()) - ts) > SIGNATURE_MAX_SKEW_S:
        return "stale timestamp"
    try:
        _, secret = _credentials()
    except NotConfigured:
        return "not configured"

    def sig(payload: bytes) -> str:
        return hmac.new(secret.encode(), timestamp.encode() + payload, hashlib.sha256).hexdigest().upper()

    given = signature.strip().upper()
    if hmac.compare_digest(sig(body), given):
        return None
    # Oura's examples sign JSON.stringify(body): compact, keys in sent order.
    # Identical to the raw body unless something re-spaced it on the way.
    try:
        compact = json.dumps(json.loads(body), separators=(",", ":"), ensure_ascii=False).encode()
    except ValueError:
        return "bad signature"
    if compact != body and hmac.compare_digest(sig(compact), given):
        return None
    return "bad signature"


def _headers() -> dict:
    cid, secret = _credentials()
    return {"x-client-id": cid, "x-client-secret": secret, "Content-Type": "application/json"}


def _expires(sub: dict) -> datetime | None:
    raw = sub.get("expiration_time")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def list_remote(http=requests) -> list[dict]:
    r = http.get(API, headers=_headers(), timeout=20)
    r.raise_for_status()
    return r.json() or []


def ensure(http=requests, now: datetime | None = None) -> dict:
    """Make Oura's subscriptions match DATA_TYPES × EVENT_TYPES at our URL."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        return _ensure(http, now or datetime.now(timezone.utc))
    finally:
        _lock.release()


def _ensure(http, now: datetime) -> dict:
    url = callback_url()
    token = verification_token()
    headers = _headers()
    out = {"deleted": [], "created": [], "renewed": [], "errors": []}

    keep: dict[tuple, dict] = {}
    for sub in list_remote(http):
        key = (sub.get("data_type"), sub.get("event_type"))
        wanted = sub.get("callback_url") == url and key[0] in DATA_TYPES and key[1] in EVENT_TYPES
        if wanted and key not in keep:
            keep[key] = sub
            continue
        r = http.delete(f"{API}/{sub['id']}", headers=headers, timeout=20)
        (out["deleted"] if r.status_code in (200, 204, 404) else out["errors"]).append(
            {"id": sub["id"], "data_type": key[0], "event_type": key[1], "status": r.status_code})

    for key, sub in list(keep.items()):
        exp = _expires(sub)
        if exp is not None and exp - now > RENEW_WITHIN:
            continue
        r = http.put(f"{API}/renew/{sub['id']}", headers=headers, timeout=30)
        if r.status_code in (200, 201):
            keep[key] = r.json() or sub
            out["renewed"].append({"data_type": key[0], "event_type": key[1]})
        else:
            # Gone or unrenewable: drop it and create a fresh one below.
            out["errors"].append({"data_type": key[0], "event_type": key[1],
                                  "renew_status": r.status_code, "detail": r.text[:200]})
            http.delete(f"{API}/{sub['id']}", headers=headers, timeout=20)
            keep.pop(key)

    for data_type in DATA_TYPES:
        for event_type in EVENT_TYPES:
            key = (data_type, event_type)
            if key in keep:
                continue
            # Oura calls our GET /api/oura/webhook to verify before it answers.
            r = http.post(API, headers=headers, timeout=60, json={
                "callback_url": url, "verification_token": token,
                "event_type": event_type, "data_type": data_type,
            })
            if r.status_code in (200, 201):
                keep[key] = r.json()
                out["created"].append({"data_type": data_type, "event_type": event_type})
            else:
                out["errors"].append({"data_type": data_type, "event_type": event_type,
                                      "status": r.status_code, "detail": r.text[:200]})

    _mirror(list(keep.values()))
    out["active"] = len(keep)
    out["callback_url"] = url
    if out["errors"]:
        logger.warning("oura webhooks: %s", out["errors"])
    logger.info("oura webhooks: %d active, created %d, renewed %d, deleted %d",
                len(keep), len(out["created"]), len(out["renewed"]), len(out["deleted"]))
    return out


def delete_all(http=requests) -> list[dict]:
    headers = _headers()
    results = []
    for sub in list_remote(http):
        r = http.delete(f"{API}/{sub['id']}", headers=headers, timeout=20)
        results.append({"id": sub["id"], "status": r.status_code})
    _mirror([])
    return results


def _mirror(subs: list[dict]) -> None:
    """Replace the local copy with Oura's list. App-level rows: user_id NULL,
    so the per-person SQL readers (RLS on user_id) see none of them."""
    from ..database import get_db_context
    from . import db_context
    stamp = datetime.now(timezone.utc).isoformat()
    with db_context.cross_user("op.oura_webhooks"), get_db_context() as conn:
        conn.execute("DELETE FROM oura_webhook_subscriptions")
        for s in subs:
            conn.execute(
                "INSERT INTO oura_webhook_subscriptions "
                "(id, data_type, event_type, callback_url, expiration_time, created_at, user_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, NULL)",
                (str(s.get("id")), s.get("data_type"), s.get("event_type"),
                 s.get("callback_url"), s.get("expiration_time"), stamp))
        conn.commit()


def stored() -> list[dict]:
    from ..database import get_db_context
    from . import db_context
    with db_context.cross_user("op.oura_webhooks"), get_db_context() as conn:
        rows = conn.execute(
            "SELECT id, data_type, event_type, callback_url, expiration_time, created_at "
            "FROM oura_webhook_subscriptions ORDER BY data_type, event_type").fetchall()
    return [dict(r) for r in rows]
