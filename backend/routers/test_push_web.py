#!/usr/bin/env python3
"""/api/push/web/* (HUD-320): config, subscribe, unsubscribe, with no
database. The tenancy rule (an endpoint someone else holds is never
re-pointed) is pinned on the statement here and on real Postgres in
backend/services/test_notifications_pg.py.

    .venv/bin/python backend/routers/test_push_web.py
"""

from __future__ import annotations

import os
import sys
import types
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import backend.routers.push as R  # noqa: E402
from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.services import webpush as W  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


class _Cur:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class FakeSubs:
    """Applies the two statements the routes run, with the ON CONFLICT …
    WHERE semantics Postgres gives them."""

    def __init__(self):
        self.rows = {}   # endpoint -> {user_id, p256dh, auth, seq}
        self.sql = []
        self.seq = 0
        self.rolled_back = 0

    @contextmanager
    def ctx(self):
        yield self

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        self.sql.append(q)
        if q.startswith("INSERT INTO web_push_subscriptions"):
            assert "ON CONFLICT (endpoint) DO UPDATE SET" in q
            assert "WHERE web_push_subscriptions.user_id = EXCLUDED.user_id" in q
            assert "user_id =" not in q.split("DO UPDATE SET")[1].split("WHERE")[0], "never re-point user_id"
            assert q.endswith("RETURNING user_id")
            uid, ep, p, a = params
            cur = self.rows.get(ep)
            self.seq += 1
            if cur is None:
                self.rows[ep] = {"user_id": uid, "p256dh": p, "auth": a, "seq": self.seq}
                return _Cur({"user_id": uid})
            if cur["user_id"] == uid:
                cur.update(p256dh=p, auth=a, seq=self.seq)
                return _Cur({"user_id": uid})
            return _Cur(None)
        if q.startswith("DELETE FROM web_push_subscriptions WHERE user_id = %s AND id NOT IN"):
            assert "ORDER BY updated_at DESC, id DESC LIMIT %s" in q
            uid, _uid, limit = params
            mine = sorted((r["seq"], ep) for ep, r in self.rows.items() if r["user_id"] == uid)
            for _, ep in mine[:-limit] if len(mine) > limit else []:
                del self.rows[ep]
            return _Cur()
        if q.startswith("DELETE FROM web_push_subscriptions WHERE endpoint = %s AND user_id = %s"):
            ep, uid = params
            if ep in self.rows and self.rows[ep]["user_id"] == uid:
                del self.rows[ep]
            return _Cur()
        raise AssertionError(q)

    def commit(self):
        pass

    def rollback(self):
        self.rolled_back += 1


WHO = [User(email="a@g.test", name="A", picture="", user_id=1)]


def _client():
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: WHO[0]
    return TestClient(app, raise_server_exceptions=False)


def _keys():
    k = ec.generate_private_key(ec.SECP256R1())
    p = W.b64u(k.public_key().public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint))
    return {"p256dh": p, "auth": W.b64u(os.urandom(16))}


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


def test_config():
    c = _client()
    with env(VAPID_PRIVATE_KEY=None, VAPID_PUBLIC_KEY=None, VAPID_SUBJECT=None):
        r = c.get("/api/push/web/config")
        check("unconfigured: public_key null", r.status_code == 200 and r.json() == {"public_key": None}, r.text)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()).decode()
    pub = W.b64u(key.public_key().public_bytes(serialization.Encoding.X962,
                                               serialization.PublicFormat.UncompressedPoint))
    with env(VAPID_PRIVATE_KEY=pem, VAPID_PUBLIC_KEY=pub, VAPID_SUBJECT="mailto:alice@example.com"):
        r = c.get("/api/push/web/config")
        check("configured: the public key, nothing else", r.json() == {"public_key": pub}, r.text)


def test_subscribe_validation_and_tenancy():
    db = FakeSubs()
    c = _client()
    ep = "https://fcm.googleapis.com/fcm/send/abc"
    k1, k2 = _keys(), _keys()
    with _patched_db(db):
        WHO[0] = User(email="a@g.test", name="A", picture="", user_id=1)
        r = c.post("/api/push/web/subscribe", json={"endpoint": ep, "keys": k1, "expirationTime": None})
        check("subscribe answers the contract", r.status_code == 200 and r.json() == {"status": "subscribed"}, r.text)
        check("stored for the caller", db.rows[ep]["user_id"] == 1 and db.rows[ep]["p256dh"] == k1["p256dh"])
        for bad in ("http://fcm.googleapis.com/x", "https://169.254.169.254/latest", "https://evil.example/push",
                    "https://fcm.googleapis.com.evil.example/x"):
            r = c.post("/api/push/web/subscribe", json={"endpoint": bad, "keys": k1})
            check(f"422 for {bad}", r.status_code == 422 and bad not in db.rows, r.status_code)
        r = c.post("/api/push/web/subscribe", json={"endpoint": ep + "2", "keys": {"p256dh": "AAAA", "auth": k1["auth"]}})
        check("422 for keys that aren't a P-256 point", r.status_code == 422)
        check("422 for a missing keys object", c.post("/api/push/web/subscribe", json={"endpoint": ep}).status_code == 422)
        # B tries to take A's endpoint.
        WHO[0] = User(email="b@g.test", name="B", picture="", user_id=2)
        r = c.post("/api/push/web/subscribe", json={"endpoint": ep, "keys": k2})
        check("B posting A's endpoint gets 409 {status: taken}",
              r.status_code == 409 and r.json() == {"status": "taken"}, (r.status_code, r.text))
        check("…nothing of B's is committed", db.rolled_back == 1)
        check("…and the row stays A's, with A's keys",
              db.rows[ep]["user_id"] == 1 and db.rows[ep]["p256dh"] == k1["p256dh"], db.rows[ep])
        r = c.post("/api/push/web/unsubscribe", json={"endpoint": ep})
        check("B can't delete A's row", r.json() == {"status": "unsubscribed"} and ep in db.rows)
        # A refreshes keys on the same endpoint, then unsubscribes.
        WHO[0] = User(email="a@g.test", name="A", picture="", user_id=1)
        c.post("/api/push/web/subscribe", json={"endpoint": ep, "keys": k2})
        check("A can refresh A's own keys", db.rows[ep]["p256dh"] == k2["p256dh"])
        c.post("/api/push/web/unsubscribe", json={"endpoint": ep})
        check("A unsubscribes A's row", ep not in db.rows)
        padded = {"p256dh": k1["p256dh"] + "=", "auth": k1["auth"] + "=="}
        c.post("/api/push/web/subscribe", json={"endpoint": ep, "keys": padded})
        check("keys are stored unpadded (fits the column CHECKs)",
              db.rows[ep]["p256dh"] == k1["p256dh"] and db.rows[ep]["auth"] == k1["auth"], db.rows[ep])


@contextmanager
def _patched_db(db):
    saved = R.get_db_context
    R.get_db_context = db.ctx
    try:
        yield
    finally:
        R.get_db_context = saved


def test_at_most_ten_browsers_per_person():
    db = FakeSubs()
    c = _client()
    WHO[0] = User(email="a@g.test", name="A", picture="", user_id=1)
    with _patched_db(db):
        WHO[0] = User(email="b@g.test", name="B", picture="", user_id=2)
        c.post("/api/push/web/subscribe", json={"endpoint": "https://fcm.googleapis.com/fcm/send/b", "keys": _keys()})
        WHO[0] = User(email="a@g.test", name="A", picture="", user_id=1)
        for i in range(12):
            r = c.post("/api/push/web/subscribe",
                       json={"endpoint": f"https://fcm.googleapis.com/fcm/send/a{i}", "keys": _keys()})
            assert r.status_code == 200, r.text
    mine = sorted(ep.rsplit("/", 1)[1] for ep, r in db.rows.items() if r["user_id"] == 1)
    check("A keeps the 10 most recent", mine == sorted(f"a{i}" for i in range(2, 12)), mine)
    check("B's is untouched", "https://fcm.googleapis.com/fcm/send/b" in db.rows)
    check("the cap is 10", R.MAX_WEB_SUBSCRIPTIONS == 10)


def test_subscribe_is_rate_limited_and_test_push_copy():
    import inspect
    from backend.middleware.rate_limit import LIMITS
    check("subscribe has a per-caller limit", ("POST", "/api/push/web/subscribe") in LIMITS)
    src = inspect.getsource(R.test_push)
    check("the test push says Autome, plainly",
          '"Autome", "Test notification."' in src and "FullDNA" not in src
          and not any(ord(ch) >= 0x2600 for ch in src), src)


class FakeTokens:
    """/register's statement with Postgres's ON CONFLICT … WHERE … RETURNING."""

    def __init__(self):
        self.rows = {}   # token -> {user_id, platform}

    @contextmanager
    def ctx(self):
        yield self

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        assert q.startswith("INSERT INTO push_device_tokens"), q
        assert q.endswith("RETURNING user_id"), q
        assert "user_id =" not in q.split("DO UPDATE SET")[1].split("WHERE")[0]
        assert "WHERE push_device_tokens.user_id = EXCLUDED.user_id" in q, "only the owner may update"
        uid, tok, plat, signin = params
        assert "mcp_token_id" in q
        cur = self.rows.get(tok)
        if cur is None or cur["user_id"] == uid:
            self.rows[tok] = {"user_id": uid, "platform": plat, "mcp_token_id": signin}
            return _Cur({"user_id": uid})
        return _Cur(None)

    def commit(self):
        pass


def test_register_token_held_by_another_account():
    db = FakeTokens()
    c = _client()
    saved = R.get_db_context
    R.get_db_context = db.ctx
    try:
        WHO[0] = User(email="a@g.test", name="A", picture="", user_id=1)
        r = c.post("/api/push/register", json={"token": "tok1", "platform": "ios"})
        check("A registers a free token", r.status_code == 200 and r.json() == {"status": "registered"}, r.text)
        r = c.post("/api/push/register", json={"token": "tok1", "platform": "ios"})
        check("A re-registering its own token is 200", r.status_code == 200, r.text)
        WHO[0] = User(email="b@g.test", name="B", picture="", user_id=2)
        r = c.post("/api/push/register", json={"token": "tok1", "platform": "android"})
        check("B gets 409 claimed", r.status_code == 409 and r.json() == {"status": "claimed"}, r.text)
        check("A's row is unchanged", db.rows["tok1"] == {"user_id": 1, "platform": "ios", "mcp_token_id": None}, db.rows)
    finally:
        R.get_db_context = saved


def test_register_records_the_signin_token():
    """A phone signed out by the server can't unregister; revoking the token it
    registered with deletes the row, which needs the link recorded (HUD-434)."""
    from datetime import datetime, timedelta, timezone
    from backend.auth.token_manager import token_manager, TokenPayload
    db = FakeTokens()
    c = _client()
    saved = R.get_db_context, R.token_manager.decode_token
    R.get_db_context = db.ctx
    now = datetime.now(timezone.utc)
    R.token_manager.decode_token = lambda t: TokenPayload(
        sub="a", email="a@g.test", name="", picture="", token_type="mcp",
        exp=now + timedelta(days=1), iat=now, jti="signin-1") if t == "good" else None
    try:
        WHO[0] = User(email="a@g.test", name="A", picture="", user_id=1)
        r = c.post("/api/push/register", json={"token": "tok9"}, headers={"Authorization": "Bearer good"})
        check("registers", r.status_code == 200, r.text)
        check("the row records the sign-in token", db.rows["tok9"]["mcp_token_id"] == "signin-1", db.rows)
        r = c.post("/api/push/register", json={"token": "tok8"}, headers={"Authorization": "Bearer junk"})
        check("a bearer that isn't a sign-in token records none", db.rows["tok8"]["mcp_token_id"] is None, db.rows)
    finally:
        R.get_db_context, R.token_manager.decode_token = saved


def test_routes_need_auth():
    from fastapi.routing import APIRoute
    for r in R.router.routes:
        if isinstance(r, APIRoute) and "/web/" in r.path:
            deps = {d.call.__name__ for d in r.dependant.dependencies}
            check(f"{r.path} requires auth", "require_auth" in deps, deps)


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
