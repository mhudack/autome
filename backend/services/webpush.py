"""Web Push (HUD-320): notifications to a browser, with no new dependency.

A browser that allows notifications hands the page a PushSubscription: an
endpoint URL at its vendor's push service and two keys. We keep those in
`web_push_subscriptions` (m229) and, to notify, POST an encrypted body to the
endpoint, signed so the push service knows it came from us.

* Encryption: RFC 8291 (Message Encryption for Web Push) in the aes128gcm
  content coding of RFC 8188, one record. `encrypt` takes the ephemeral key
  and salt as arguments so the test can replay the RFC's worked example
  byte for byte (test_webpush.py).
* Identification: RFC 8292 (VAPID). An ES256 JWT with aud = the endpoint's
  origin, exp at most 24 hours ahead (we use 12), sub = VAPID_SUBJECT, sent as
  `Authorization: vapid t=<jwt>, k=<our public key>`.
* SSRF: an endpoint is a URL a browser handed us, so anyone signed in can
  hand us any URL. Only https on the known push services is accepted, at
  subscribe and again at send; redirects are not followed and the timeout
  is short. `endpoint_allowed` is the one check.
* A 404 or 410 from the push service means the subscription is gone (the
  person revoked permission or cleared the browser): the row is deleted. So
  is a row whose URL httpx can't use at all. Anything else that fails (a
  5xx, a timeout, a connect or DNS error) counts against the row, and
  MAX_FAILURES in a row prune it: a host that no longer exists fails forever
  and never says 410. Counted rather than pruned at once, because a connect
  error is also what our own network outage looks like, and one bad minute
  must not drop every browser. A success resets the count.
* The count the caller gets is what the push services accepted, even if
  recording it afterwards fails: the caller decides on it whether to send an
  email too, and a write error must not turn into a duplicate email.

Config (Fly secrets):
  VAPID_PRIVATE_KEY  PEM, EC P-256 ("BEGIN EC PRIVATE KEY"); literal \\n allowed
  VAPID_PUBLIC_KEY   base64url, unpadded, the 65-byte uncompressed point
  VAPID_SUBJECT      mailto: or https: contact for the push services

Nothing here logs an endpoint (it is a capability URL) or a payload.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import struct
import time
from typing import Optional
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)

# ─── The allowlist ────────────────────────────────────────────────────

# Exact hosts, and suffixes a host may end with (a leading dot, so
# "evilpush.apple.com" can't match ".push.apple.com").
ALLOWED_HOSTS = frozenset({"fcm.googleapis.com"})
ALLOWED_SUFFIXES = (".push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")
MAX_ENDPOINT = 2048
MAX_FAILURES = 5
_HOST_RE = re.compile(r"^[a-z0-9.-]+$")
TIMEOUT_S = 5.0
TTL_S = 12 * 3600
JWT_LIFETIME_S = 12 * 3600


def endpoint_allowed(endpoint) -> bool:
    """True only for https://<known push service>/... with no credentials,
    no explicit port other than 443, and no oddities a URL parser and an
    HTTP client might read differently."""
    if not isinstance(endpoint, str) or not endpoint or len(endpoint) > MAX_ENDPOINT:
        return False
    if any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in endpoint):
        return False
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 443):
        return False
    host = (parts.hostname or "").lower()
    # Plain DNS names only: no IDNA, no IP literal brackets, no percent
    # escapes, and no empty label ("a..push.apple.com", a trailing dot).
    if not host or not _HOST_RE.match(host) or any(not label for label in host.split(".")):
        return False
    # The netloc must be exactly the host (and an optional :443): no
    # userinfo and nothing else a different parser could take as the host.
    if parts.netloc.lower() not in (host, f"{host}:443"):
        return False
    return host in ALLOWED_HOSTS or any(host.endswith(s) and len(host) > len(s) for s in ALLOWED_SUFFIXES)


# ─── base64url ────────────────────────────────────────────────────────

def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64u_decode(s: str) -> bytes:
    if not isinstance(s, str) or not s or len(s) > 256:
        raise ValueError("not base64url")
    s = s.strip()
    if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=" for c in s):
        # Some browsers hand out standard base64; accept it, normalized.
        s = s.replace("+", "-").replace("/", "_")
        if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=" for c in s):
            raise ValueError("not base64url")
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def valid_keys(p256dh, auth) -> bool:
    """The browser's keys: a P-256 point (65 bytes, uncompressed, on the
    curve) and a 16-byte auth secret."""
    try:
        pub = b64u_decode(p256dh)
        sec = b64u_decode(auth)
        if len(pub) != 65 or pub[0] != 4 or len(sec) != 16:
            return False
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub)
        return True
    except Exception:  # noqa: BLE001
        return False


# ─── RFC 8291 ─────────────────────────────────────────────────────────

def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _point(pub: ec.EllipticCurvePublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(plaintext: bytes, ua_public: bytes, auth_secret: bytes, *,
            as_private: Optional[ec.EllipticCurvePrivateKey] = None,
            salt: Optional[bytes] = None, record_size: int = 4096) -> bytes:
    """The aes128gcm body for one push message (RFC 8291 §3.4, RFC 8188 §2).

    `as_private` and `salt` are fresh for every message; they are arguments
    only so the RFC's worked example can be replayed."""
    if len(auth_secret) != 16:
        raise ValueError("auth secret must be 16 bytes")
    if salt is None:
        salt = os.urandom(16)
    if as_private is None:
        as_private = ec.generate_private_key(ec.SECP256R1())
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    as_public = _point(as_private.public_key())

    ecdh_secret = as_private.exchange(ec.ECDH(), ua_key)
    # HKDF(auth_secret, ecdh_secret, "WebPush: info" || 0x00 || ua || as, 32)
    prk_key = _hmac(auth_secret, ecdh_secret)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    # HKDF(salt, IKM, ...) for the content-encryption key and nonce.
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]

    # One record: the plaintext, then the last-record delimiter 0x02.
    record = plaintext + b"\x02"
    if len(record) + 16 > record_size:
        raise ValueError("payload too large for one record")
    ciphertext = AESGCM(cek).encrypt(nonce, record, None)
    header = salt + struct.pack("!IB", record_size, len(as_public)) + as_public
    return header + ciphertext


# ─── RFC 8292 (VAPID) ─────────────────────────────────────────────────

class Vapid:
    """Our VAPID key pair and contact, read from the environment."""

    def __init__(self, private_pem: str, public_b64u: str, subject: str):
        self.private_pem = private_pem
        self.public_b64u = public_b64u
        self.subject = subject

    @classmethod
    def from_env(cls) -> Optional["Vapid"]:
        """None when unset or inconsistent (a public key that isn't the
        private key's, or a subject that isn't mailto:/https:), logged once
        per call without the key."""
        pem = (os.environ.get("VAPID_PRIVATE_KEY") or "").replace("\\n", "\n").strip()
        pub = (os.environ.get("VAPID_PUBLIC_KEY") or "").strip()
        sub = (os.environ.get("VAPID_SUBJECT") or "").strip()
        if not (pem and pub and sub):
            return None
        if not sub.startswith(("mailto:", "https://")):
            logger.error("webpush: VAPID_SUBJECT must be mailto: or https:")
            return None
        try:
            key = serialization.load_pem_private_key(pem.encode(), password=None)
            if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
                raise ValueError("not a P-256 key")
            if b64u(_point(key.public_key())) != pub.rstrip("="):
                raise ValueError("VAPID_PUBLIC_KEY is not the private key's public key")
        except Exception as e:  # noqa: BLE001
            logger.error("webpush: VAPID keys unusable: %s", type(e).__name__)
            return None
        return cls(pem, pub.rstrip("="), sub)

    def jwt(self, endpoint: str, now: Optional[float] = None) -> str:
        from jose import jwt as jose_jwt
        parts = urlsplit(endpoint)
        claims = {
            "aud": f"{parts.scheme}://{parts.hostname}",
            "exp": int((now if now is not None else time.time()) + JWT_LIFETIME_S),
            "sub": self.subject,
        }
        return jose_jwt.encode(claims, self.private_pem, algorithm="ES256")

    def authorization(self, endpoint: str, now: Optional[float] = None) -> str:
        return f"vapid t={self.jwt(endpoint, now)}, k={self.public_b64u}"


def public_key() -> Optional[str]:
    """What GET /api/push/web/config hands the browser, or None."""
    v = Vapid.from_env()
    return v.public_b64u if v else None


# ─── Sending ──────────────────────────────────────────────────────────

GONE = "gone"
SENT = "sent"
FAILED = "failed"


def build_request(endpoint: str, p256dh: str, auth: str, payload: dict, vapid: Vapid) -> tuple[dict, bytes]:
    """(headers, body) for one push. Raises ValueError for an endpoint off
    the allowlist or unusable keys."""
    if not endpoint_allowed(endpoint):
        raise ValueError("endpoint not on the push-service allowlist")
    body = encrypt(json.dumps(payload, separators=(",", ":")).encode(),
                   b64u_decode(p256dh), b64u_decode(auth))
    headers = {
        "Authorization": vapid.authorization(endpoint),
        "TTL": str(TTL_S),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "Urgency": "normal",
    }
    return headers, body


def classify(status: int) -> str:
    if 200 <= status < 300:
        return SENT
    if status in (404, 410):
        return GONE
    return FAILED


def send_one(client: httpx.Client, sub: dict, payload: dict, vapid: Vapid) -> str:
    """POST one push. SENT, GONE (prune it) or FAILED. Never raises."""
    try:
        headers, body = build_request(sub["endpoint"], sub["p256dh"], sub["auth"], payload, vapid)
    except ValueError:
        # Stored before the allowlist, or keys that no longer parse: the row
        # can never deliver.
        return GONE
    try:
        resp = client.post(sub["endpoint"], headers=headers, content=body)
    except (httpx.InvalidURL, httpx.UnsupportedProtocol):
        # httpx can't use this URL at all: it will never deliver.
        return GONE
    except Exception as e:  # noqa: BLE001
        logger.warning("webpush: request failed: %s", type(e).__name__)
        return FAILED
    out = classify(resp.status_code)
    if out == FAILED:
        logger.warning("webpush: push service answered %s", resp.status_code)
    return out


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_S, follow_redirects=False)


def send_web_push(user_id: int, title: str, body: str, url: str, *, get_conn=None,
                  client_factory=_client) -> int:
    """Deliver to every browser subscription the person has. Returns how many
    the push services accepted. Never raises."""
    sent: list = []
    try:
        vapid = Vapid.from_env()
        if vapid is None:
            return 0
        if get_conn is None:
            from ..database import get_db_context as get_conn
        with get_conn() as conn:
            subs = [dict(r) for r in conn.execute(
                "SELECT id, endpoint, p256dh, auth FROM web_push_subscriptions WHERE user_id = %s",
                (user_id,)).fetchall()]
        if not subs:
            return 0
        payload = {"title": title, "body": body, "url": url}
        gone, failed = [], []
        with client_factory() as client:
            for s in subs:
                r = send_one(client, s, payload, vapid)
                if r == SENT:
                    sent.append(s["id"])
                elif r == GONE:
                    gone.append(s["id"])
                else:
                    failed.append(s["id"])
        logger.info("webpush: delivered %d/%d for user %s", len(sent), len(subs), user_id)
    except Exception as e:  # noqa: BLE001
        logger.error("webpush: send failed for user %s: %s", user_id, type(e).__name__)
        return len(sent)
    # Bookkeeping, after the count is settled: a failure here is logged and
    # the count still stands.
    try:
        if sent or gone or failed:
            with get_conn() as conn:
                for sid in gone:
                    conn.execute("DELETE FROM web_push_subscriptions WHERE id = %s AND user_id = %s",
                                 (sid, user_id))
                for sid in sent:
                    conn.execute("UPDATE web_push_subscriptions SET last_success_at = now(), failure_count = 0 "
                                 "WHERE id = %s AND user_id = %s", (sid, user_id))
                for sid in failed:
                    row = conn.execute("UPDATE web_push_subscriptions SET failure_count = failure_count + 1 "
                                       "WHERE id = %s AND user_id = %s RETURNING failure_count",
                                       (sid, user_id)).fetchone()
                    if row and row["failure_count"] >= MAX_FAILURES:
                        conn.execute("DELETE FROM web_push_subscriptions WHERE id = %s AND user_id = %s",
                                     (sid, user_id))
                        gone.append(sid)
                conn.commit()
        if gone:
            logger.info("webpush: pruned %d subscription(s) for user %s", len(gone), user_id)
    except Exception as e:  # noqa: BLE001
        logger.error("webpush: bookkeeping failed for user %s: %s", user_id, type(e).__name__)
    return len(sent)
