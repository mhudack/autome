"""Genome Computer integration: configuration, webhook verification, how
state moves, the API client's retries, and bundle download.

`python backend/services/test_genome_computer.py`.
"""

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import httpx  # noqa: E402

from backend.services import genome_computer as gc  # noqa: E402

SECRET = "whsec_test"


def _raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


# ─── Configuration ────────────────────────────────────────────────

def test_staging_is_the_default_and_needs_its_key():
    _raises(gc.NotConfigured, gc.config, {})
    c = gc.config({"GENOME_COMPUTER_STAGING_API_KEY": "gc_test_x"})
    assert c.environment == "staging" and c.base_url == "https://staging.api.genome.computer"
    _raises(gc.NotConfigured, gc.config, {"GENOME_COMPUTER_ENV": "production", "GENOME_COMPUTER_STAGING_API_KEY": "x"})
    p = gc.config({"GENOME_COMPUTER_ENV": "production", "GENOME_COMPUTER_API_KEY": "gc_live_x"})
    assert p.base_url == "https://api.genome.computer"
    _raises(gc.NotConfigured, gc.config, {"GENOME_COMPUTER_ENV": "prod"})


def test_staging_is_offered_only_to_test_accounts_production_to_everyone():
    s = gc.config({"GENOME_COMPUTER_STAGING_API_KEY": "x", "GENOME_COMPUTER_TEST_EMAILS": " Test@Example.com , other@x.io"})
    assert s.available_to("test@example.com") and s.available_to("OTHER@x.io")
    assert not s.available_to("alice@example.com") and not s.available_to(None)
    p = gc.config({"GENOME_COMPUTER_ENV": "production", "GENOME_COMPUTER_API_KEY": "x"})
    assert p.available_to("anyone@example.com")


def test_client_user_references_are_opaque_and_unique():
    a, b = gc.new_client_user_reference(), gc.new_client_user_reference()
    assert a != b and a.startswith("gcu_") and "@" not in a and len(a) > 20


# ─── Webhooks ─────────────────────────────────────────────────────

def _signed(body: bytes, ts=None, secret=SECRET):
    ts = str(int(time.time()) if ts is None else ts)
    return ts, gc.sign(secret, ts, body)


def test_a_genuine_fresh_delivery_verifies():
    body = b'{"id":"evt_1","type":"genome_connection.ready"}'
    ts, sig = _signed(body)
    assert gc.verify_webhook(SECRET, ts, sig, body) is None
    assert sig.startswith("v1=")


def test_forged_tampered_stale_and_unsigned_are_refused():
    body = b'{"id":"evt_1"}'
    ts, sig = _signed(body)
    assert gc.verify_webhook(SECRET, ts, sig, body + b" ") == "signature mismatch"
    assert gc.verify_webhook(SECRET, ts, _signed(body, secret="other")[1], body) == "signature mismatch"
    old_ts, old_sig = _signed(body, ts=int(time.time()) - 301)
    assert gc.verify_webhook(SECRET, old_ts, old_sig, body) == "stale timestamp"
    assert gc.verify_webhook(SECRET, None, sig, body) == "missing signature headers"
    assert gc.verify_webhook(None, ts, sig, body) == "webhook secret not configured"
    assert gc.verify_webhook(SECRET, "soon", sig, body) == "bad timestamp"


def test_millisecond_timestamps_and_rotated_signatures_verify():
    body = b'{}'
    ms = str(int(time.time() * 1000))
    sig = gc.sign(SECRET, ms, body)
    assert gc.verify_webhook(SECRET, ms, sig, body) is None
    ts, good = _signed(body)
    assert gc.verify_webhook(SECRET, ts, f"v1=deadbeef, {good}", body) is None


# ─── State ────────────────────────────────────────────────────────

def test_stages_only_move_forward():
    assert gc.merge_stage(None, "order_confirmed") == "order_confirmed"
    assert gc.merge_stage("at_lab", "processing") == "processing"
    assert gc.merge_stage("ready", "processing") == "ready", "a late webhook can't undo ready"
    assert gc.merge_stage("at_lab", "at_lab") == "at_lab"
    assert gc.merge_stage("at_lab", "made_up") == "at_lab"
    assert gc.STAGES[-1] == "ready" and set(gc.STAGE_TEXT) == set(gc.STAGES)


def test_an_import_is_due_only_when_ready_allowed_and_not_done():
    granted = [{"permission": "genome_bundle_downloads", "status": "granted"}]
    base = {"stage": "ready", "access_status": "active", "permissions": granted, "imported_at": None}
    assert gc.needs_import(base)
    assert not gc.needs_import({**base, "stage": "processing"})
    assert not gc.needs_import({**base, "access_status": "revoked"})
    assert not gc.needs_import({**base, "permissions": [{"permission": "genome_bundle_downloads", "status": "declined"}]})
    assert not gc.needs_import({**base, "permissions": []}), "a missing permission is not granted"
    assert not gc.needs_import({**base, "imported_at": "2026-10-09"})


def test_a_failed_import_backs_off():
    """Oct 9 2026: a bundle that failed validation was re-downloaded and
    rejected seven times in three minutes, once per status read."""
    from datetime import datetime, timedelta, timezone
    granted = [{"permission": "genome_bundle_downloads", "status": "granted"}]
    t0 = datetime(2026, 10, 9, 15, 0, tzinfo=timezone.utc)
    row = {"stage": "ready", "access_status": "active", "permissions": granted,
           "imported_at": None, "import_failures": 1, "import_failed_at": t0}
    assert not gc.needs_import(row, now=t0 + timedelta(minutes=5)), "retried within the hour"
    assert gc.needs_import(row, now=t0 + timedelta(hours=1, minutes=1)), "an hour later it may try again"
    two = {**row, "import_failures": 2}
    assert not gc.needs_import(two, now=t0 + timedelta(hours=5))
    assert gc.needs_import(two, now=t0 + timedelta(hours=6, minutes=1))
    many = {**row, "import_failures": 9}
    assert not gc.needs_import(many, now=t0 + timedelta(hours=23)), "caps at a day, doesn't run away"
    assert gc.needs_import(many, now=t0 + timedelta(hours=24, minutes=1))
    assert gc.needs_import({**row, "import_failures": 0}, now=t0), "no failures, no wait"
    naive = {**row, "import_failed_at": "2026-10-09 15:00:00"}
    assert not gc.needs_import(naive, now=t0 + timedelta(minutes=5)), "a string timestamp is read too"


def test_the_apps_view_never_carries_a_customer_url():
    row = {"stage": "at_lab", "status": "connected", "access_status": "pending_genome", "journey": "new_order",
           "permissions": json.dumps([]), "customer_url": "https://secret", "stage_updated_at": None,
           "imported_at": None, "imported_bundle_version": None, "bundle_version": None}
    v = gc.view(row)
    assert "customer_url" not in json.dumps(v) and "secret" not in json.dumps(v)
    assert v["stage_index"] == gc.STAGE_RANK["at_lab"] and v["stage_text"] == "The lab has your sample"
    assert gc.view(None) == {"connected": False, "stage": None}
    assert gc.view({**row, "imported_bundle_version": "1", "bundle_version": "2"})["newer_bundle"]


# ─── Client ───────────────────────────────────────────────────────

class _Mock:
    """Route httpx.Client through a MockTransport for the duration."""

    def __init__(self, handler):
        self.handler, self.orig = handler, httpx.Client

    def __enter__(self):
        handler, orig = self.handler, self.orig
        gc.httpx.Client = lambda **kw: orig(transport=httpx.MockTransport(handler), **kw)
        gc.time.sleep = lambda s: None
        return self

    def __exit__(self, *a):
        gc.httpx.Client = self.orig
        gc.time.sleep = time.sleep


CFG = gc.config({"GENOME_COMPUTER_STAGING_API_KEY": "gc_test_key"})


def test_retryable_errors_retry_with_the_same_idempotency_key():
    seen = []

    def handler(req):
        seen.append((req.headers.get("idempotency-key"), req.headers.get("authorization")))
        if len(seen) < 3:
            return httpx.Response(503, json={"error": {"code": "server_error", "message": "x", "request_id": "r", "retryable": True}})
        return httpx.Response(201, json={"genome_connection": {"genome_connection_id": "gconn_1"}, "customer_url": "https://u"})

    with _Mock(handler):
        r = gc.create_connection(CFG, "gcu_x", "https://example.com/genome/connect/return", "idem-1")
    assert r["genome_connection"]["genome_connection_id"] == "gconn_1"
    assert [k for k, _ in seen] == ["idem-1"] * 3, seen
    assert all(a == "Bearer gc_test_key" for _, a in seen)


def test_a_conflict_is_not_retried_and_keeps_its_code():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(409, json={"error": {"code": "active_connection_exists", "message": "m", "request_id": "r"}})

    with _Mock(handler):
        e = _raises(gc.GCError, gc.create_connection, CFG, "gcu_x", "https://x/y", "k")
    assert e.code == "active_connection_exists" and e.status == 409 and len(calls) == 1


def test_errors_never_echo_a_customer_url():
    def handler(req):
        return httpx.Response(400, json={"error": {"code": "invalid_request", "message": "bad return url", "request_id": "r"}})

    with _Mock(handler):
        e = _raises(gc.GCError, gc.create_connection, CFG, "gcu_x", "https://x/y", "k")
    assert "https://" not in str(e)


# ─── Download ─────────────────────────────────────────────────────

def test_an_expired_link_mid_download_gets_a_fresh_one():
    from backend.routers import genome_connect as router
    payload = b"bundle-bytes" * 1000
    links = iter([{"download_url": "https://dl/expired", "bundle_version": "1.1"},
                  {"download_url": "https://dl/fresh", "bundle_version": "1.1"}])
    orig_link, orig_stream = gc.bundle_link, httpx.stream

    def fake_stream(method, url, **kw):
        status = 403 if url.endswith("expired") else 200
        client = httpx.Client(transport=httpx.MockTransport(
            lambda req: httpx.Response(status, content=payload if status == 200 else b"",
                                       headers={"content-length": str(len(payload)) if status == 200 else "0"})))
        return client.stream(method, url)

    gc.bundle_link = lambda cfg, gid: next(links)
    router.httpx.stream = fake_stream
    try:
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "x.genome"
            digest, version, size = router._download(CFG, "gconn_1", dest)
            assert size == len(payload) and version == "1.1"
            assert digest == hashlib.sha256(payload).hexdigest() == hashlib.sha256(dest.read_bytes()).hexdigest()
    finally:
        gc.bundle_link, router.httpx.stream = orig_link, orig_stream


def test_an_oversized_bundle_is_refused():
    from backend.routers import genome_connect as router
    orig_link, orig_stream, orig_max = gc.bundle_link, httpx.stream, router.MAX_BUNDLE_BYTES
    gc.bundle_link = lambda cfg, gid: {"download_url": "https://dl/big", "bundle_version": "1"}
    router.MAX_BUNDLE_BYTES = 10
    router.httpx.stream = lambda method, url, **kw: httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=b"x" * 50, headers={"content-length": "50"}))).stream(method, url)
    try:
        with tempfile.TemporaryDirectory() as d:
            e = _raises(RuntimeError, router._download, CFG, "g", Path(d) / "x.genome")
            assert "limit" in str(e)
    finally:
        gc.bundle_link, router.httpx.stream, router.MAX_BUNDLE_BYTES = orig_link, orig_stream, orig_max


def test_webhook_binds_db_context_before_queries():
    import asyncio
    import contextlib
    from unittest.mock import MagicMock
    from backend.routers import genome_connect as router
    from backend.services import db_context as D

    principals: list = []

    class _FakeRes:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class _FakeConn:
        def execute(self, sql, params=None):
            p = D.current()
            assert p is not None, f"query ran with principal=None: {sql}"
            principals.append((type(p).__name__, getattr(p, "reason", getattr(p, "user_id", None)), sql.split()[0]))
            if "FROM genome_connections WHERE genome_connection_id" in sql:
                return _FakeRes({"id": 7, "user_id": 42})
            if "INSERT INTO genome_connection_events" in sql:
                return _FakeRes({"event_id": "evt_1"})
            if "FROM genome_connections WHERE user_id" in sql:
                return _FakeRes({"id": 7, "user_id": 42, "environment": "staging",
                                 "genome_connection_id": "gc_1", "stage": "ordering"})
            return _FakeRes(None)

        def commit(self):
            pass

    @contextlib.contextmanager
    def _fake_db():
        yield _FakeConn()

    payload = json.dumps({
        "id": "evt_1",
        "type": "genome_connection.ready",
        "data": {"genome_connection_id": "gc_1", "stage": "ready"},
    }).encode()
    cfg = gc.config({"GENOME_COMPUTER_STAGING_API_KEY": "gc_test_x",
                     "GENOME_COMPUTER_WEBHOOK_SECRET": SECRET})
    ts, sig = _signed(payload, secret=SECRET)

    req = MagicMock()
    req.headers = {"gc-webhook-timestamp": ts, "gc-webhook-signature": sig}
    async def _body():
        return payload
    req.body = _body

    orig = (router._cfg_or_none, router.get_db_context, router._refresh, router._maybe_start_import)
    router._cfg_or_none = lambda: cfg
    router.get_db_context = _fake_db
    router._refresh = lambda conn, cfg, row: row
    router._maybe_start_import = lambda row: None
    try:
        out = asyncio.run(router.webhook(req))
        assert out == {"ok": True}, out
        assert ("CrossUser", "webhook.genome_connect", "SELECT") in principals, principals
        assert ("CrossUser", "webhook.genome_connect", "INSERT") in principals, principals
        assert ("Person", 42, "SELECT") in principals, principals
        assert ("Person", 42, "UPDATE") in principals, principals
    finally:
        router._cfg_or_none, router.get_db_context, router._refresh, router._maybe_start_import = orig


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
