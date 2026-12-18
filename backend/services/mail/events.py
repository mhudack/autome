"""Delivery events from Cloudflare: delivered, deferred, bounced, failed,
rejected, complained.

Cloudflare puts them on a Queue (`email-sending-events`), not a webhook, and
this pulls them over the Queues HTTP pull-consumer API every five minutes
(POST /api/internal/email/events, scripts/email-events.sh).

One pass: pull a batch → parse → write into email_events (deduped on the
provider's eventId), update the outbox row the event names (by message id),
suppress the address on a hard bounce or a complaint → COMMIT → ack. The ack
comes only after the commit: a crash in between redelivers the batch after
its visibility timeout, and the eventId dedupe makes that a no-op. Acking
first would lose events for good.

Parsing is pure (`parse_message`), and defensive about where Cloudflare
puts things: a queue message body may arrive as an object, a JSON string or
base64 (the pull API base64-encodes `json` and `bytes` content types), and
the event's own fields may sit at the top level or under `data` / `payload`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import Any, Optional

logger = logging.getLogger(__name__)

API_BASE = "https://api.cloudflare.com/client/v4"
TYPE_PREFIX = "cf.email.sending.message."
KNOWN_TYPES = ("delivered", "deferred", "bounced", "failed", "rejected", "complained")
PERMANENT_BOUNCE = ("permanent", "hard")


@dataclass
class Event:
    event_id: str
    type: str                        # one of KNOWN_TYPES, or 'unparsed' / 'other'
    message_id: Optional[str] = None
    recipient: Optional[str] = None
    terminal: bool = False
    bounce_type: Optional[str] = None
    reason: Optional[str] = None
    payload: dict = field(default_factory=dict)

    @property
    def hard_bounce(self) -> bool:
        return self.type == "bounced" and (
            (self.bounce_type or "").lower() in PERMANENT_BOUNCE or self.terminal)

    @property
    def suppresses(self) -> Optional[str]:
        """The suppression reason this event warrants, if any."""
        if self.hard_bounce:
            return "hard_bounce"
        if self.type == "complained":
            return "complaint"
        return None


def decode_body(body: Any) -> Optional[dict]:
    """A queue message body → the event object, or None."""
    if isinstance(body, dict):
        return body
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", "replace")
    if not isinstance(body, str):
        return None
    s = body.strip()
    if s.startswith("{"):
        try:
            v = json.loads(s)
            return v if isinstance(v, dict) else None
        except ValueError:
            return None
    try:
        raw = base64.b64decode(s, validate=True)
        v = json.loads(raw.decode("utf-8"))
        return v if isinstance(v, dict) else None
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


def _get(d: Any, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _addr(v) -> Optional[str]:
    if not isinstance(v, str) or not v.strip():
        return None
    a = parseaddr(v)[1] or v
    return a.strip().lower()


def parse_event(obj: dict, fallback_id: str) -> Event:
    """The event envelope → an Event. Payload fields may be top-level or
    nested under `data` / `payload` (either is accepted)."""
    inner = obj
    for key in ("data", "payload"):
        if isinstance(obj.get(key), dict):
            inner = obj[key]
            break

    def pick(*path):
        v = _get(inner, *path)
        return v if v is not None else _get(obj, *path)

    raw_type = str(obj.get("type") or inner.get("type") or "")
    short = raw_type[len(TYPE_PREFIX):] if raw_type.startswith(TYPE_PREFIX) else raw_type.rsplit(".", 1)[-1]
    etype = short if short in KNOWN_TYPES else "other"

    event_id = pick("eventId") or pick("event_id") or fallback_id
    terminal = pick("terminal")
    reason = (pick("bounce", "reason") or pick("failure", "reason")
              or pick("rejection", "reason") or pick("complaint", "type"))
    return Event(
        event_id=str(event_id),
        type=etype,
        message_id=(str(pick("messageId")) if pick("messageId") else None),
        recipient=_addr(pick("recipient")),
        terminal=terminal is True or str(terminal).lower() == "true",
        bounce_type=(str(pick("bounce", "type")) if pick("bounce", "type") else None),
        reason=str(reason)[:300] if reason else None,
        payload=obj,
    )


def parse_message(msg: dict) -> Event:
    """One pulled queue message → an Event. Never raises: an unreadable body
    becomes an 'unparsed' event (stored, acked) rather than a poison message
    redelivered forever."""
    body = msg.get("body") if isinstance(msg, dict) else None
    fallback = "sha256:" + hashlib.sha256(
        json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
    obj = decode_body(body)
    if obj is None:
        return Event(event_id=fallback, type="unparsed",
                     payload={"body_sha256": fallback, "queue_message_id": _get(msg, "id")})
    try:
        return parse_event(obj, fallback)
    except Exception:  # noqa: BLE001
        return Event(event_id=fallback, type="unparsed", payload={"body_sha256": fallback})


def apply_events(conn, events: list[Event]) -> dict:
    """Write events and their consequences. Does not commit: the caller
    commits, then acks."""
    counts = {"new": 0, "duplicate": 0, "suppressed": 0}
    from .dispatcher import suppress
    for ev in events:
        outbox = None
        if ev.message_id:
            outbox = conn.execute(
                "SELECT id, status FROM email_outbox WHERE provider_message_id = %s",
                (ev.message_id,)).fetchone()
        row = conn.execute(
            "INSERT INTO email_events (outbox_id, provider_event_id, type, recipient, payload) "
            "VALUES (%s, %s, %s, %s, %s::jsonb) ON CONFLICT (provider_event_id) DO NOTHING RETURNING id",
            (outbox["id"] if outbox else None, ev.event_id, ev.type, ev.recipient,
             json.dumps(ev.payload, default=str))).fetchone()
        if not row:
            counts["duplicate"] += 1
            continue
        counts["new"] += 1
        if outbox and ev.type in ("bounced", "failed", "rejected") and (ev.terminal or ev.hard_bounce):
            conn.execute(
                "UPDATE email_outbox SET status = 'failed', last_error = %s, updated_at = now() "
                "WHERE id = %s", (f"{ev.type}: {ev.reason or ''}".strip()[:300], outbox["id"]))
        elif outbox and ev.type == "delivered" and outbox["status"] != "sent":
            conn.execute(
                "UPDATE email_outbox SET status = 'sent', sent_at = COALESCE(sent_at, now()), "
                "updated_at = now() WHERE id = %s", (outbox["id"],))
        reason = ev.suppresses
        if reason and ev.recipient:
            suppress(conn, ev.recipient, reason, f"event:{ev.type}")
            counts["suppressed"] += 1
        logger.info("email: event %s outbox=%s", ev.type, outbox["id"] if outbox else None)
    return counts


# ─── The queue ────────────────────────────────────────────────────────

class QueueClient:
    def __init__(self, account_id: str, queue_id: str, token: str, client=None):
        if not (account_id and queue_id and token):
            raise RuntimeError("email events need CLOUDFLARE_ACCOUNT_ID, "
                               "CLOUDFLARE_EMAIL_API_TOKEN and EMAIL_EVENTS_QUEUE_ID")
        self._base = f"{API_BASE}/accounts/{account_id}/queues/{queue_id}/messages"
        self._token = token
        self._client = client

    def __repr__(self) -> str:
        return "QueueClient(…)"

    def _http(self):
        if self._client is None:
            import httpx
            self._client = httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0))
        return self._client

    def _post(self, path: str, body: dict) -> dict:
        r = self._http().post(f"{self._base}/{path}", json=body,
                              headers={"Authorization": f"Bearer {self._token}"})
        r.raise_for_status()
        try:
            return r.json() or {}
        except ValueError:
            return {}

    def pull(self, batch_size: int, visibility_timeout_ms: int) -> list[dict]:
        data = self._post("pull", {"batch_size": batch_size,
                                   "visibility_timeout_ms": visibility_timeout_ms})
        msgs = _get(data, "result", "messages")
        return msgs if isinstance(msgs, list) else []

    def ack(self, lease_ids: list[str]) -> None:
        if lease_ids:
            self._post("ack", {"acks": [{"lease_id": x} for x in lease_ids], "retries": []})


DEFAULT_QUEUE_ID = "6e2ea0edb809419fb9254a9f389be3e4"


def default_queue() -> QueueClient:
    return QueueClient(os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
                       os.environ.get("EMAIL_EVENTS_QUEUE_ID") or DEFAULT_QUEUE_ID,
                       os.environ.get("CLOUDFLARE_EMAIL_API_TOKEN", ""))


def pull_once(queue, get_conn=None, batch_size: int = 100, visibility_timeout_ms: int = 120_000,
              max_batches: int = 10) -> dict:
    """Pull, apply, commit, THEN ack. Repeats while batches come back full."""
    if get_conn is None:
        from ...database import get_db_context as get_conn
    totals = {"pulled": 0, "new": 0, "duplicate": 0, "suppressed": 0}
    for _ in range(max_batches):
        msgs = queue.pull(batch_size, visibility_timeout_ms)
        if not msgs:
            break
        events = [parse_message(m) for m in msgs]
        from .. import db_context
        with db_context.cross_user("mail.events"), get_conn() as conn:
            try:
                counts = apply_events(conn, events)
                conn.commit()
            except Exception:
                conn.rollback()
                raise   # nothing acked: the batch comes back after the timeout
        queue.ack([m["lease_id"] for m in msgs if isinstance(m, dict) and m.get("lease_id")])
        totals["pulled"] += len(msgs)
        for k in ("new", "duplicate", "suppressed"):
            totals[k] += counts[k]
        if len(msgs) < batch_size:
            break
    return totals


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from ..secret_scrub import install_log_scrubbing
    install_log_scrubbing()
    print(pull_once(default_queue()))  # python -m backend.services.mail.events
