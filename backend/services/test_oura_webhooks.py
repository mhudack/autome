#!/usr/bin/env python3
"""Oura webhooks: signed deliveries, the challenge answer, and one app-level set.

Until Oct 2026 (HUD-58) the subscriptions pointed at a host that no longer
existed, the verification handler answered with the token instead of the
challenge, and the receiver took any unsigned POST. Oura held no
subscriptions at all.
"""

import hashlib
import hmac
import inspect
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")
os.environ["OURA_CLIENT_ID"] = "cid"
os.environ["OURA_CLIENT_SECRET"] = "shh"
os.environ["WEBHOOK_BASE_URL"] = "https://health.example.com"

from backend.services import oura_webhooks as W  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _sign(ts: str, body: bytes, secret="shh") -> str:
    return hmac.new(secret.encode(), ts.encode() + body, hashlib.sha256).hexdigest().upper()


def test_signature():
    body = json.dumps({"event_type": "create", "data_type": "sleep", "user_id": "u1"},
                      separators=(",", ":")).encode()
    ts = str(int(time.time()))
    check("Oura's signature passes", W.verify_signature(body, _sign(ts, body), ts) is None)
    check("lowercase hex passes", W.verify_signature(body, _sign(ts, body).lower(), ts) is None)
    check("unsigned is refused", W.verify_signature(body, None, ts) == "unsigned")
    check("another key is refused", W.verify_signature(body, _sign(ts, body, "other"), ts) == "bad signature")
    tampered = body.replace(b"u1", b"u2")
    check("a changed body is refused", W.verify_signature(tampered, _sign(ts, body), ts) == "bad signature")
    old = str(int(time.time()) - 3600)
    check("an old timestamp is refused", W.verify_signature(body, _sign(old, body), old) == "stale timestamp")
    ms = str(int(time.time() * 1000))
    check("millisecond timestamps work", W.verify_signature(body, _sign(ms, body), ms) is None)
    spaced = json.dumps(json.loads(body)).encode()
    check("a re-spaced body still verifies against the compact form",
          W.verify_signature(spaced, _sign(ts, body), ts) is None)


def test_receiver_and_challenge():
    from backend.routers import oura as O
    check("challenge is answered with the challenge",
          O.verify_webhook(W.verification_token(), "abc123") == {"challenge": "abc123"})
    try:
        O.verify_webhook("wrong", "abc123")
        check("a wrong token is refused", False)
    except Exception as e:
        check("a wrong token is refused", getattr(e, "status_code", None) == 403)
    src = inspect.getsource(O.receive_webhook)
    check("receiver verifies before parsing", src.find("verify_signature") < src.find("json.loads"))
    check("callback is public https", W.callback_url() == "https://health.example.com/api/oura/webhook")
    check("no dead default host", "fly.dev" not in inspect.getsource(W))
    connect = inspect.getsource(O)
    check("connect no longer registers per person", "_register_webhooks_for_user" not in connect)


class _Resp:
    def __init__(self, status, data=None):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeOura:
    def __init__(self, subs):
        self.subs = {s["id"]: dict(s) for s in subs}
        self.n = 0
        self.calls = []

    def get(self, url, **kw):
        return _Resp(200, list(self.subs.values()))

    def post(self, url, json=None, **kw):
        self.calls.append(("create", json["data_type"], json["event_type"]))
        assert json["verification_token"] == W.verification_token()
        self.n += 1
        sid = f"new{self.n}"
        self.subs[sid] = {"id": sid, "callback_url": json["callback_url"], "data_type": json["data_type"],
                          "event_type": json["event_type"], "expiration_time": "2027-01-01T00:00:00+00:00"}
        return _Resp(201, self.subs[sid])

    def put(self, url, **kw):
        sid = url.rsplit("/", 1)[1]
        self.calls.append(("renew", sid))
        self.subs[sid]["expiration_time"] = "2027-02-01T00:00:00+00:00"
        return _Resp(200, self.subs[sid])

    def delete(self, url, **kw):
        sid = url.rsplit("/", 1)[1]
        self.calls.append(("delete", sid))
        self.subs.pop(sid, None)
        return _Resp(204)


def test_ensure_reconciles():
    W._mirror = lambda subs: None
    url = W.callback_url()
    now = datetime(2026, 10, 10, tzinfo=timezone.utc)
    soon = (now + timedelta(days=2)).isoformat()
    later = (now + timedelta(days=60)).isoformat()
    oura = FakeOura([
        {"id": "dead", "callback_url": "https://retired.example.invalid/api/oura/webhook",
         "data_type": "sleep", "event_type": "update", "expiration_time": later},
        {"id": "keep", "callback_url": url, "data_type": "sleep", "event_type": "create", "expiration_time": later},
        {"id": "dupe", "callback_url": url, "data_type": "sleep", "event_type": "create", "expiration_time": later},
        {"id": "expiring", "callback_url": url, "data_type": "tag", "event_type": "update", "expiration_time": soon},
    ])
    out = W.ensure(http=oura, now=now)
    want = len(W.DATA_TYPES) * len(W.EVENT_TYPES)
    check("one subscription per pair", out["active"] == want and len(oura.subs) == want, out)
    check("the dead host is deleted", ("delete", "dead") in oura.calls)
    check("the duplicate is deleted", ("delete", "dupe") in oura.calls and "keep" in oura.subs)
    check("the expiring one is renewed, not recreated", ("renew", "expiring") in oura.calls
          and ("create", "tag", "update") not in oura.calls)
    check("everything points at us", all(s["callback_url"] == url for s in oura.subs.values()))
    check("delete events aren't subscribed", all(s["event_type"] != "delete" for s in oura.subs.values()))
    oura.calls.clear()
    W.ensure(http=oura, now=now)
    check("a second run changes nothing", oura.calls == [], oura.calls)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
