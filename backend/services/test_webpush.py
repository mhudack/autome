#!/usr/bin/env python3
"""Web Push (HUD-320): the RFC 8291 encryption, VAPID, the SSRF allowlist and
pruning, with no network and no database.

    .venv/bin/python backend/services/test_webpush.py
"""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

from backend.services import webpush as W  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


# RFC 8291 §5, "Push Message Encryption Example".
RFC = {
    "plaintext": b"When I grow up, I want to be a watermelon",
    "as_private": "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
    "as_public": "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8",
    "ua_private": "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94",
    "ua_public": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
    "salt": "DGv6ra1nlYgDCS1FRnbzlw",
    "auth": "BTBZMqHH6r4Tts7J_aSIgg",
    "body": ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInm"
             "YWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgS"
             "xsj_Qulcy4a-fN"),
}


def _priv(b64: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(W.b64u_decode(b64), "big"), ec.SECP256R1())


def _decrypt(body: bytes, ua_private: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    """The user agent's side, written from the RFC independently of encrypt()."""
    import hashlib
    import hmac
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_public = body[21:21 + idlen]
    ct = body[21 + idlen:]
    assert rs >= 18 and idlen == 65
    ua_public = ua_private.public_key().public_bytes(serialization.Encoding.X962,
                                                     serialization.PublicFormat.UncompressedPoint)
    shared = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    h = lambda k, d: hmac.new(k, d, hashlib.sha256).digest()  # noqa: E731
    ikm = h(h(auth, shared), b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    prk = h(salt, ikm)
    pt = AESGCM(h(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]).decrypt(
        h(prk, b"Content-Encoding: nonce\x00\x01")[:12], ct, None)
    assert pt.rstrip(b"\x00").endswith(b"\x02")
    return pt.rstrip(b"\x00")[:-1]


def test_rfc8291_worked_example_byte_for_byte():
    asp = _priv(RFC["as_private"])
    check("the RFC's application-server key pair", W.b64u(W._point(asp.public_key())) == RFC["as_public"])
    out = W.encrypt(RFC["plaintext"], W.b64u_decode(RFC["ua_public"]), W.b64u_decode(RFC["auth"]),
                    as_private=asp, salt=W.b64u_decode(RFC["salt"]))
    check("encrypt() reproduces RFC 8291 §5's body exactly", W.b64u(out) == RFC["body"], W.b64u(out))
    check("the RFC's user agent decrypts it",
          _decrypt(out, _priv(RFC["ua_private"]), W.b64u_decode(RFC["auth"])) == RFC["plaintext"])


def test_fresh_key_and_salt_each_message_and_round_trip():
    ua = ec.generate_private_key(ec.SECP256R1())
    ua_pub = W._point(ua.public_key())
    auth = os.urandom(16)
    msg = json.dumps({"title": "Gratitude", "body": "x", "url": "/gratitude"}).encode()
    a, b = W.encrypt(msg, ua_pub, auth), W.encrypt(msg, ua_pub, auth)
    check("a fresh salt and key every message", a[:16] != b[:16] and a[21:86] != b[21:86])
    check("record size 4096, key id is the 65-byte point", a[16:20] == b"\x00\x00\x10\x00" and a[20] == 65)
    check("round-trips", _decrypt(a, ua, auth) == msg)
    try:
        W.encrypt(b"x" * 5000, ua_pub, auth)
        check("an oversized payload is refused", False)
    except ValueError:
        check("an oversized payload is refused", True)


def _vapid_env():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()).decode()
    return key, pem, W.b64u(W._point(key.public_key()))


@contextmanager
def env(**kv):
    saved = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_vapid_config_and_jwt_claims():
    from jose import jwt as jose_jwt
    key, pem, pub = _vapid_env()
    with env(VAPID_PRIVATE_KEY=None, VAPID_PUBLIC_KEY=None, VAPID_SUBJECT=None):
        check("unset: no config, public_key() is None", W.Vapid.from_env() is None and W.public_key() is None)
    # As a Fly secret it may arrive with literal \n.
    with env(VAPID_PRIVATE_KEY=pem.replace("\n", "\\n"), VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="mailto:alice@example.com"):
        v = W.Vapid.from_env()
        check("a PEM with literal \\n loads", v is not None)
        check("public_key() is the configured key", W.public_key() == pub)
        now = time.time()
        ep = "https://fcm.googleapis.com/fcm/send/abc:def"
        tok = v.jwt(ep, now)
        header = jose_jwt.get_unverified_header(tok)
        check("ES256", header.get("alg") == "ES256", header)
        pub_pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                                serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        claims = jose_jwt.decode(tok, pub_pem, algorithms=["ES256"], audience="https://fcm.googleapis.com")
        check("aud is the endpoint's origin, no path", claims["aud"] == "https://fcm.googleapis.com", claims)
        check("exp is in the future and at most 24 hours ahead",
              now < claims["exp"] <= now + 24 * 3600, claims["exp"] - now)
        check("sub is VAPID_SUBJECT", claims["sub"] == "mailto:alice@example.com")
        check("the signature is raw r||s (64 bytes), as JWS needs",
              len(W.b64u_decode(tok.split(".")[2])) == 64)
        a = v.authorization(ep, now)
        check("Authorization: vapid t=<jwt>, k=<public key>",
              a.startswith("vapid t=") and a.endswith(f", k={pub}") and a.count(".") == 2, a)
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=_vapid_env()[2], VAPID_SUBJECT="mailto:x@y.z"):
        check("a public key that isn't the private key's: not configured", W.Vapid.from_env() is None)
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="alice@example.com"):
        check("a subject that isn't mailto:/https: is refused", W.Vapid.from_env() is None)


def test_ssrf_allowlist():
    ok = [
        "https://fcm.googleapis.com/fcm/send/dXJ:APA91b",
        "https://updates.push.services.mozilla.com/wpush/v2/gAAAA",
        "https://web.push.apple.com/QGuQyavXutnMx",
        "https://wns2-par02p.notify.windows.com/w/?token=BQYAAA",
        "https://fcm.googleapis.com:443/fcm/send/x",
    ]
    bad = [
        "http://fcm.googleapis.com/fcm/send/x",                  # not https
        "https://evil.example/fcm.googleapis.com",               # wrong host
        "https://fcm.googleapis.com.evil.example/x",             # suffix trick
        "https://evilpush.apple.com/x",                          # no dot before the suffix
        "https://push.apple.com/x",                              # bare suffix, no subdomain
        "https://user:pw@fcm.googleapis.com/x",                  # credentials
        "https://fcm.googleapis.com@169.254.169.254/x",          # userinfo trick
        "https://fcm.googleapis.com:8443/x",                     # port
        "https://127.0.0.1/x", "https://[::1]/x", "https://localhost/x",
        "https://169.254.169.254/latest/meta-data",
        "https://fcm.googleapis.com./x",                         # trailing dot
        "https://fcm.googleapis.com\\@evil.example/x",           # backslash
        "https://fcm.googleapis.com/x\nHost: evil",              # control chars
        "https://a..push.apple.com/x",                           # empty label (HUD-320 review)
        "https://.push.apple.com/x",                             # empty first label
        "https://web.push.apple.com../x",                        # empty labels at the end
        "https://ｆcm.googleapis.com/x",                         # a full-width lookalike
        "https://xn--fcm-xyz.push.apple.com.evil/x",             # suffix not at the end
        "https://web_push.push.apple.com/x",                     # underscore: not [a-z0-9.-]
        "https://web%2epush.apple.com/x",                        # percent escape in the host
        "file:///etc/passwd", "", None, 42,
        "https://fcm.googleapis.com/" + "a" * 3000,              # too long
    ]
    for u in ok:
        check(f"allowed: {u[:50]}", W.endpoint_allowed(u))
    for u in bad:
        check(f"refused: {str(u)[:50]!r}", not W.endpoint_allowed(u))


def test_keys_validation():
    ua = ec.generate_private_key(ec.SECP256R1())
    p = W.b64u(W._point(ua.public_key()))
    a = W.b64u(os.urandom(16))
    check("real keys pass", W.valid_keys(p, a))
    check("padded base64url passes", W.valid_keys(p + "=", a + "=="))
    check("a 15-byte auth fails", not W.valid_keys(p, W.b64u(os.urandom(15))))
    check("a point off the curve fails", not W.valid_keys(W.b64u(b"\x04" + b"\x01" * 64), a))
    check("a compressed point fails", not W.valid_keys(W.b64u(b"\x02" + os.urandom(32)), a))
    check("junk fails", not W.valid_keys("!!!", a) and not W.valid_keys(None, a))


class _Resp:
    def __init__(self, status):
        self.status_code = status


class _Client:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers=None, content=None):
        self.calls.append((url, headers, content))
        s = self.statuses.pop(0)
        if isinstance(s, Exception):
            raise s
        return _Resp(s)


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class _DB:
    def __init__(self, subs):
        self.subs = subs
        self.stmts = []
        self.commits = 0
        self.fail_writes = False

    @contextmanager
    def ctx(self):
        yield self

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        self.stmts.append((q, tuple(params)))
        if q.startswith("SELECT id, endpoint, p256dh, auth FROM web_push_subscriptions WHERE user_id = %s"):
            return _Cur([s for s in self.subs if s["user_id"] == params[0]])
        if q.startswith("DELETE FROM web_push_subscriptions WHERE id = %s AND user_id = %s"):
            self.subs = [s for s in self.subs if not (s["id"] == params[0] and s["user_id"] == params[1])]
            return _Cur([])
        if self.fail_writes:
            raise RuntimeError("write failed")
        if q.startswith("UPDATE web_push_subscriptions SET last_success_at = now(), failure_count = 0"):
            for s in self.subs:
                if s["id"] == params[0] and s["user_id"] == params[1]:
                    s["failure_count"] = 0
            return _Cur([])
        if q.startswith("UPDATE web_push_subscriptions SET failure_count = failure_count + 1"):
            assert "RETURNING failure_count" in q
            for s in self.subs:
                if s["id"] == params[0] and s["user_id"] == params[1]:
                    s["failure_count"] = s.get("failure_count", 0) + 1
                    return _Cur([{"failure_count": s["failure_count"]}])
            return _Cur([])
        raise AssertionError(f"unexpected SQL: {q}")

    def commit(self):
        self.commits += 1


def test_send_prunes_404_410_and_counts():
    key, pem, pub = _vapid_env()
    ua = ec.generate_private_key(ec.SECP256R1())
    p = W.b64u(W._point(ua.public_key()))
    auth = os.urandom(16)
    a = W.b64u(auth)
    subs = [
        {"id": 1, "user_id": 7, "endpoint": "https://fcm.googleapis.com/fcm/send/one", "p256dh": p, "auth": a},
        {"id": 2, "user_id": 7, "endpoint": "https://updates.push.services.mozilla.com/wpush/v2/two", "p256dh": p, "auth": a},
        {"id": 3, "user_id": 7, "endpoint": "https://web.push.apple.com/three", "p256dh": p, "auth": a},
        {"id": 4, "user_id": 7, "endpoint": "https://wns2.notify.windows.com/w/four", "p256dh": p, "auth": a},
        {"id": 5, "user_id": 7, "endpoint": "https://169.254.169.254/latest", "p256dh": p, "auth": a},
        {"id": 6, "user_id": 8, "endpoint": "https://fcm.googleapis.com/fcm/send/other", "p256dh": p, "auth": a},
    ]
    db = _DB([dict(s) for s in subs])
    client = _Client([201, 410, 404, 500])
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="mailto:alice@example.com"):
        n = W.send_web_push(7, "Gratitude", "What are three things?", "/gratitude",
                            get_conn=db.ctx, client_factory=lambda: client)
    check("one delivered", n == 1, n)
    check("only the person's allowlisted endpoints were called (never the metadata address)",
          [c[0] for c in client.calls] == [s["endpoint"] for s in subs[:4]], [c[0] for c in client.calls])
    left = sorted(s["id"] for s in db.subs)
    check("410 and 404 pruned, an off-allowlist row pruned, 500 kept, another person's untouched",
          left == [1, 4, 6], left)
    check("the 500 counted one failure", [s.get("failure_count") for s in db.subs if s["id"] == 4] == [1], db.subs)
    _, headers, body = client.calls[0]
    check("headers: vapid auth, TTL, aes128gcm, Urgency normal",
          headers["Authorization"].startswith("vapid t=") and headers["Content-Encoding"] == "aes128gcm"
          and headers["Urgency"] == "normal" and int(headers["TTL"]) > 0, headers)
    check("the browser decrypts {title, body, url}",
          json.loads(_decrypt(body, ua, auth)) == {"title": "Gratitude", "body": "What are three things?",
                                                   "url": "/gratitude"})
    check("a success records last_success_at", any(q.startswith("UPDATE web_push_subscriptions SET last_success_at")
                                                   and p_ == (1, 7) for q, p_ in db.stmts))


def _setup_one(endpoint="https://fcm.googleapis.com/fcm/send/one"):
    ua = ec.generate_private_key(ec.SECP256R1())
    p = W.b64u(W._point(ua.public_key()))
    return {"id": 1, "user_id": 7, "endpoint": endpoint, "p256dh": p, "auth": W.b64u(os.urandom(16))}


def test_connect_errors_count_and_prune_after_max():
    """A connect or DNS error is what a dead host and our own outage both look
    like: counted, pruned after MAX_FAILURES in a row, reset by a success."""
    import httpx
    key, pem, pub = _vapid_env()
    db = _DB([_setup_one()])
    dns = httpx.ConnectError("[Errno 8] nodename nor servname provided")
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="mailto:alice@example.com"):
        for i in range(W.MAX_FAILURES - 1):
            W.send_web_push(7, "t", "b", "/x", get_conn=db.ctx, client_factory=lambda: _Client([dns]))
        check(f"{W.MAX_FAILURES - 1} connect errors: kept, counted",
              len(db.subs) == 1 and db.subs[0]["failure_count"] == W.MAX_FAILURES - 1, db.subs)
        W.send_web_push(7, "t", "b", "/x", get_conn=db.ctx, client_factory=lambda: _Client([201]))
        check("a success resets the count", db.subs[0]["failure_count"] == 0, db.subs)
        for i in range(W.MAX_FAILURES):
            W.send_web_push(7, "t", "b", "/x", get_conn=db.ctx,
                            client_factory=lambda: _Client([httpx.ConnectTimeout("t")]))
        check(f"{W.MAX_FAILURES} failures in a row: pruned", db.subs == [], db.subs)
        db = _DB([_setup_one()])
        W.send_web_push(7, "t", "b", "/x", get_conn=db.ctx,
                        client_factory=lambda: _Client([httpx.InvalidURL("bad")]))
        check("a URL httpx can't use is pruned at once", db.subs == [], db.subs)


def test_count_stands_when_bookkeeping_fails():
    """The caller decides on the count whether to email; a failed write
    afterwards must not turn a delivered push into a duplicate email."""
    key, pem, pub = _vapid_env()
    db = _DB([_setup_one(), dict(_setup_one("https://web.push.apple.com/two"), id=2)])
    db.fail_writes = True
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="mailto:alice@example.com"):
        n = W.send_web_push(7, "t", "b", "/x", get_conn=db.ctx, client_factory=lambda: _Client([201, 410]))
    check("delivered count is 1 although recording it failed", n == 1, n)


def test_send_never_raises_and_no_redirects():
    with env(VAPID_PRIVATE_KEY=None, VAPID_PUBLIC_KEY=None, VAPID_SUBJECT=None):
        check("unconfigured: 0, no database touched", W.send_web_push(7, "t", "b", "/x", get_conn=None) == 0)
    key, pem, pub = _vapid_env()

    @contextmanager
    def broken():
        raise RuntimeError("db down")
        yield  # noqa
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="mailto:alice@example.com"):
        check("a database failure is 0, not an exception", W.send_web_push(7, "t", "b", "/x", get_conn=broken) == 0)
        c = W._client()
        check("the real client never follows redirects and has a short timeout",
              c.follow_redirects is False and c.timeout.read is not None and c.timeout.read <= 10)
        c.close()
    check("a 3xx is a failure, not a success", W.classify(301) == W.FAILED and W.classify(201) == W.SENT
          and W.classify(410) == W.GONE and W.classify(404) == W.GONE and W.classify(429) == W.FAILED)


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
