"""Who actually sends: Cloudflare Email Service in production, stdout elsewhere.

`EMAIL_PROVIDER=cloudflare` selects the REST provider; anything else (unset
included) is the console provider, which sends nothing. So a laptop, a test
or a staging box without the variable can never mail a real person.

A send ends in one of four outcomes, and the dispatcher decides what each
means for the row:

* sent     — accepted; `message_id` is what events correlate on.
* retry    — not accepted, and safe to try again: 429, 5xx, or a connection
             that never got as far as writing the request.
* failed   — refused for good: any other 4xx (a malformed message, a bad
             address). Retrying would get the same answer.
* unknown  — the request may have reached Cloudflare: a read timeout or a
             connection dropped after the body was written. There is no
             idempotency key, so a retry could deliver twice.

The API token is never logged, and neither is an address or a body.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

API_BASE = "https://api.cloudflare.com/client/v4"


@dataclass
class Message:
    outbox_id: int
    kind: str
    to: str
    from_: str
    reply_to: Optional[str]
    subject: str
    html: str
    text: str
    headers: dict = field(default_factory=dict)


@dataclass
class SendResult:
    outcome: str                       # sent | retry | failed | unknown | suppressed
    message_id: Optional[str] = None
    error: Optional[str] = None        # short, no address, no body
    retry_after: Optional[float] = None
    # The provider refused the recipient as bounced/suppressed at send time.
    suppress_reason: Optional[str] = None


class Provider:
    name = "base"

    def send(self, msg: Message) -> SendResult:  # pragma: no cover - interface
        raise NotImplementedError


class ConsoleProvider(Provider):
    """Prints that a message would have gone out. The subject and the outbox
    id, not the address or the body: stdout is a log in production too."""
    name = "console"

    def send(self, msg: Message) -> SendResult:
        print(f"[email:console] outbox={msg.outbox_id} kind={msg.kind} "
              f"subject={msg.subject!r} (not sent)", flush=True)
        return SendResult("sent", message_id=f"<console-{msg.outbox_id}@localhost>")


class CloudflareRestProvider(Provider):
    name = "cloudflare"

    def __init__(self, account_id: str, token: str, client=None,
                 timeout: float = 15.0, connect_timeout: float = 5.0):
        if not account_id or not token:
            raise RuntimeError("Cloudflare email needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_EMAIL_API_TOKEN")
        self._account = account_id
        self._token = token
        self._client = client
        self._timeout = (timeout, connect_timeout)

    def __repr__(self) -> str:   # never the token
        return "CloudflareRestProvider(account=…)"

    @property
    def url(self) -> str:
        return f"{API_BASE}/accounts/{self._account}/email/sending/send"

    def _http(self):
        if self._client is None:
            import httpx
            read, connect = self._timeout
            self._client = httpx.Client(timeout=httpx.Timeout(read, connect=connect))
        return self._client

    @staticmethod
    def body(msg: Message) -> dict:
        out = {
            "from": msg.from_,
            "to": [msg.to],
            "subject": msg.subject,
            "text": msg.text,
            "html": msg.html,
            "headers": {str(k): str(v) for k, v in (msg.headers or {}).items()},
        }
        if msg.reply_to:
            out["reply_to"] = msg.reply_to
        return out

    def send(self, msg: Message) -> SendResult:
        import httpx
        try:
            resp = self._http().post(
                self.url, json=self.body(msg),
                headers={"Authorization": f"Bearer {self._token}"})
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            # Never connected (or never got a connection): nothing was sent.
            return SendResult("retry", error=f"connect: {type(e).__name__}")
        except httpx.TransportError as e:
            # Read/write timeout, a dropped connection mid-exchange: the
            # request may have been accepted.
            return SendResult("unknown", error=f"transport: {type(e).__name__}")
        return classify_response(resp.status_code, _json(resp), resp.headers, msg.to)


def _json(resp):
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        return None


def _retry_after(headers) -> Optional[float]:
    try:
        v = headers.get("retry-after") if headers is not None else None
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _error_code(data) -> str:
    if isinstance(data, dict):
        errs = data.get("errors") or []
        if errs and isinstance(errs[0], dict):
            return str(errs[0].get("message") or errs[0].get("code") or "")[:200]
    return ""


def classify_response(status: int, data, headers=None, recipient: str = "") -> SendResult:
    """Pure: an HTTP answer → an outcome. Separate so tests needn't fake httpx."""
    if status == 429 or status >= 500:
        return SendResult("retry", error=f"http {status} {_error_code(data)}".strip(),
                          retry_after=_retry_after(headers))
    if status >= 400:
        return SendResult("failed", error=f"http {status} {_error_code(data)}".strip())
    if 200 <= status < 300:
        result = data.get("result") if isinstance(data, dict) else None
        if isinstance(data, dict) and data.get("success") is False:
            return SendResult("failed", error=f"http {status} success=false {_error_code(data)}".strip())
        result = result if isinstance(result, dict) else {}
        rcpt = (recipient or "").lower()

        def _has(key):
            return any(isinstance(a, str) and a.lower() == rcpt for a in (result.get(key) or []))
        if rcpt and _has("suppressed_recipients"):
            return SendResult("suppressed", error="provider suppressed recipient",
                              suppress_reason="provider_suppressed")
        if rcpt and _has("permanent_bounces"):
            return SendResult("failed", error="permanent bounce at send",
                              suppress_reason="hard_bounce")
        mid = result.get("message_id")
        return SendResult("sent", message_id=str(mid) if mid else None,
                          error=None if mid else "accepted without message_id")
    return SendResult("unknown", error=f"http {status}")


def get_provider() -> Provider:
    if (os.environ.get("EMAIL_PROVIDER") or "").strip().lower() == "cloudflare":
        return CloudflareRestProvider(os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
                                      os.environ.get("CLOUDFLARE_EMAIL_API_TOKEN", ""))
    return ConsoleProvider()
