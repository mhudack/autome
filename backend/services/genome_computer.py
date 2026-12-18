"""Genome Computer: order (or connect) a whole genome through their hosted flow,
follow it to `ready`, and retrieve the .genome bundle.

See docs/plans/genome-computer-ordering.md. This module is the client and the
pure rules (configuration, webhook verification, how state moves); the router
(backend/routers/genome_connect.py) does the reading and writing.

Two things not to get wrong, both from GC's security notes:
- `client_user_reference` is opaque. Never an email, name or our user id.
- A hosted-flow `customer_url` is a bearer secret. It is returned to the one
  signed-in user who asked and never logged, stored or put in an error.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

BASE_URLS = {
    "staging": "https://staging.api.genome.computer",
    "production": "https://api.genome.computer",
}
KEY_VARS = {
    "staging": "GENOME_COMPUTER_STAGING_API_KEY",
    "production": "GENOME_COMPUTER_API_KEY",
}

# Fulfillment stages, in order. An existing genome goes straight to `ready`.
STAGES = [
    "awaiting_customer", "order_confirmed", "outbound_to_customer", "with_customer",
    "inbound_to_lab", "at_lab", "processing", "ready",
]
STAGE_RANK = {s: i for i, s in enumerate(STAGES)}

# What each stage means to the person waiting. Plain statements, no ETAs:
# GC's progress carries none, and an invented one is a promise we can't keep.
STAGE_TEXT = {
    "awaiting_customer": "Complete order on Genome Computer",
    "order_confirmed": "Order confirmed",
    "outbound_to_customer": "Your kit is on its way to you",
    "with_customer": "Your kit has arrived — send your sample back when you're ready",
    "inbound_to_lab": "Your sample is on its way to the lab",
    "at_lab": "The lab has your sample",
    "processing": "Sequencing and analysis in progress",
    "ready": "Your genome is ready",
}

WEBHOOK_TOLERANCE_S = 300
TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class NotConfigured(Exception):
    """No API key for the configured environment — the feature is off."""


class GCError(Exception):
    """An error from GC's API, with its machine-readable code. The message
    never carries a customer_url."""

    def __init__(self, status: int, code: str, message: str, retryable: bool = False,
                 request_id: Optional[str] = None, retry_after: Optional[float] = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.retryable = status, code, retryable
        self.request_id, self.retry_after = request_id, retry_after


# ─── Configuration ────────────────────────────────────────────────

@dataclass(frozen=True)
class Config:
    environment: str
    base_url: str
    api_key: str
    webhook_secret: Optional[str]
    # While on staging, orders are dummies (no payment, no kit): offer the
    # flow only to these accounts, or a real person could place a pretend
    # order. In production it's open to every signed-in user.
    test_emails: frozenset

    def available_to(self, email: Optional[str]) -> bool:
        if self.environment == "production":
            return True
        return bool(email) and email.strip().lower() in self.test_emails


def config(env: Optional[dict] = None) -> Config:
    env = os.environ if env is None else env
    environment = (env.get("GENOME_COMPUTER_ENV") or "staging").strip().lower()
    if environment not in BASE_URLS:
        raise NotConfigured(f"GENOME_COMPUTER_ENV must be staging or production, not {environment!r}")
    key = (env.get(KEY_VARS[environment]) or "").strip()
    if not key:
        raise NotConfigured(f"{KEY_VARS[environment]} is not set")
    tests = frozenset(e.strip().lower() for e in (env.get("GENOME_COMPUTER_TEST_EMAILS") or "").split(",") if e.strip())
    return Config(environment, BASE_URLS[environment], key,
                  (env.get("GENOME_COMPUTER_WEBHOOK_SECRET") or "").strip() or None, tests)


def new_client_user_reference() -> str:
    """Opaque and unguessable. Not derived from anything about the user."""
    return f"gcu_{uuid.uuid4().hex}"


def new_idempotency_key() -> str:
    return secrets.token_hex(16)


# ─── HTTP ─────────────────────────────────────────────────────────

def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        err = resp.json().get("error") or {}
    except ValueError:
        err = {}
    retry_after = None
    if resp.headers.get("retry-after"):
        try:
            retry_after = float(resp.headers["retry-after"])
        except ValueError:
            pass
    raise GCError(resp.status_code, err.get("code") or "http_error",
                  err.get("message") or resp.reason_phrase,
                  retryable=bool(err.get("retryable")) or resp.status_code >= 500 or resp.status_code == 429,
                  request_id=err.get("request_id"), retry_after=retry_after)


def request(cfg: Config, method: str, path: str, *, json_body: Any = None, params: Optional[dict] = None,
            idempotency_key: Optional[str] = None, attempts: int = 3) -> dict:
    """One API call, retried when GC says it's retryable — with the same
    idempotency key, so a retried create can't create twice."""
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Accept": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    last: Optional[GCError] = None
    for i in range(attempts):
        try:
            with httpx.Client(base_url=cfg.base_url, timeout=TIMEOUT) as c:
                resp = c.request(method, path, json=json_body, params=params, headers=headers)
            _raise_for(resp)
            return resp.json()
        except GCError as e:
            last = e
            if not e.retryable or i == attempts - 1:
                raise
            time.sleep(min(e.retry_after or (2 ** i), 30))
        except httpx.TransportError as e:
            last = GCError(0, "transport_error", type(e).__name__, retryable=True)
            if i == attempts - 1:
                raise last from None
            time.sleep(2 ** i)
    raise last or GCError(0, "unknown", "request failed")


def create_connection(cfg: Config, client_user_reference: str, return_url: str, idempotency_key: str) -> dict:
    return request(cfg, "POST", "/v2/genome_connections",
                   json_body={"client_user_reference": client_user_reference, "return_url": return_url},
                   idempotency_key=idempotency_key)


def find_connection(cfg: Config, client_user_reference: str) -> Optional[dict]:
    r = request(cfg, "GET", "/v2/genome_connections",
                params={"client_user_reference": client_user_reference, "limit": 10})
    # Only connections that name this person's reference. The query filters
    # on it, but a filter we don't check is one their server could ignore —
    # and the first row would then be someone else's genome (tenancy audit,
    # Oct 2026).
    rows = [c for c in (r.get("data") or [])
            if c.get("client_user_reference") == client_user_reference]
    live = [c for c in rows if c.get("status") != "expired"]
    return (live or rows or [None])[0]


def get_connection(cfg: Config, genome_connection_id: str) -> dict:
    return request(cfg, "GET", f"/v2/genome_connections/{genome_connection_id}")


def get_progress(cfg: Config, genome_connection_id: str) -> dict:
    return request(cfg, "GET", f"/v2/genome_connections/{genome_connection_id}/progress")


def request_permissions(cfg: Config, genome_connection_id: str, idempotency_key: str) -> dict:
    return request(cfg, "POST", f"/v2/genome_connections/{genome_connection_id}/permission_requests",
                   idempotency_key=idempotency_key)


def bundle_link(cfg: Config, genome_connection_id: str) -> dict:
    """A signed download URL, valid ~15 minutes; ask again whenever."""
    return request(cfg, "GET", f"/v2/genome_connections/{genome_connection_id}/bundle")


# ─── Webhooks ─────────────────────────────────────────────────────

def sign(secret: str, timestamp: str, raw_body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256)
    return "v1=" + mac.hexdigest()


def verify_webhook(secret: Optional[str], timestamp: Optional[str], signature: Optional[str],
                   raw_body: bytes, now: Optional[float] = None) -> Optional[str]:
    """None when the delivery is genuine and fresh; otherwise why not."""
    if not secret:
        return "webhook secret not configured"
    if not timestamp or not signature:
        return "missing signature headers"
    try:
        ts = float(timestamp)
    except ValueError:
        return "bad timestamp"
    if ts > 1e12:  # milliseconds
        ts /= 1000.0
    if abs((now if now is not None else time.time()) - ts) > WEBHOOK_TOLERANCE_S:
        return "stale timestamp"
    expected = sign(secret, timestamp, raw_body)
    # Several signatures may be sent during a secret rotation.
    for candidate in (s.strip() for s in signature.split(",")):
        if hmac.compare_digest(candidate, expected):
            return None
    return "signature mismatch"


# ─── State ────────────────────────────────────────────────────────

def permission_granted(permissions: Any, name: str) -> bool:
    return any(p.get("permission") == name and p.get("status") == "granted" for p in (permissions or []))


def merge_stage(current: Optional[str], incoming: Optional[str]) -> Optional[str]:
    """Stages only move forward. Webhooks arrive out of order and at least
    once; a late `processing` must never undo `ready`."""
    if incoming not in STAGE_RANK:
        return current
    if current not in STAGE_RANK:
        return incoming
    return incoming if STAGE_RANK[incoming] >= STAGE_RANK[current] else current


def connection_fields(conn_obj: dict) -> dict:
    """The columns we mirror from a GC genome_connection object."""
    return {
        "genome_connection_id": conn_obj.get("genome_connection_id"),
        "client_genome_id": conn_obj.get("client_genome_id"),
        "status": conn_obj.get("status"),
        "access_status": conn_obj.get("access_status"),
        "journey": conn_obj.get("journey"),
        "permissions": json.dumps(conn_obj.get("permissions") or []),
    }


# How long an automatic import waits after its Nth consecutive failure.
IMPORT_BACKOFF = (timedelta(hours=1), timedelta(hours=6), timedelta(hours=24))


def import_retry_at(row: dict) -> Optional[datetime]:
    """When an automatic retry is next allowed, or None if it is now."""
    failures = int(row.get("import_failures") or 0)
    failed_at = row.get("import_failed_at")
    if failures <= 0 or not failed_at:
        return None
    if isinstance(failed_at, str):
        failed_at = datetime.fromisoformat(failed_at.replace("Z", "+00:00"))
    if failed_at.tzinfo is None:
        failed_at = failed_at.replace(tzinfo=timezone.utc)
    return failed_at + IMPORT_BACKOFF[min(failures, len(IMPORT_BACKOFF)) - 1]


def needs_import(row: dict, now: Optional[datetime] = None) -> bool:
    """Ready, allowed, never imported — and not inside a backoff after a
    failed attempt. Every status read asks this, so without the backoff a
    failing import is retried, bundle download and all, every few seconds.
    (A new bundle_version is offered, not imported silently — the router
    decides.)"""
    if not (row.get("stage") == "ready"
            and row.get("access_status") == "active"
            and permission_granted(row.get("permissions"), "genome_bundle_downloads")
            and not row.get("imported_at")):
        return False
    retry_at = import_retry_at(row)
    return retry_at is None or (now or datetime.now(timezone.utc)) >= retry_at


def view(row: Optional[dict]) -> dict:
    """What the app shows. Never includes a customer_url."""
    if not row:
        return {"connected": False, "stage": None}
    perms = row.get("permissions")
    if isinstance(perms, str):
        perms = json.loads(perms)
    stage = row.get("stage")
    return {
        "connected": True,
        "status": row.get("status"),
        "access_status": row.get("access_status"),
        "journey": row.get("journey"),
        "stage": stage,
        "stage_text": STAGE_TEXT.get(stage or "", None),
        "stage_index": STAGE_RANK.get(stage or "", -1),
        "stages": [{"stage": s, "text": STAGE_TEXT[s]} for s in STAGES],
        "stage_updated_at": row["stage_updated_at"].isoformat() if hasattr(row.get("stage_updated_at"), "isoformat") else row.get("stage_updated_at"),
        "downloads_allowed": permission_granted(perms, "genome_bundle_downloads"),
        "revoked": row.get("access_status") == "revoked",
        "imported_at": row["imported_at"].isoformat() if hasattr(row.get("imported_at"), "isoformat") else row.get("imported_at"),
        "import_job_id": row.get("import_job_id"),
        "newer_bundle": bool(row.get("imported_bundle_version") and row.get("bundle_version")
                             and row["bundle_version"] != row["imported_bundle_version"]),
        "last_error": row.get("last_error"),
    }
