#!/usr/bin/env python3
"""Tests for OAuth refresh-token concurrency grace window & Basic Auth token endpoint.

`python backend/auth/test_oauth_refresh_grace.py`
"""

import base64
import hashlib
import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import quote_plus

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth import config as C  # noqa: E402
from backend.auth import token_manager as TM  # noqa: E402
from backend.routers import auth as A  # noqa: E402
from backend.services import account_data as AD  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}: {detail}" if detail else name)
        print(f"  FAIL {name} {detail}")


class _CompatConn:
    """Minimal sqlite3 wrapper exposing `._cursor.rowcount` like PostgresConn."""

    def __init__(self, raw: sqlite3.Connection, *, force_zero_claim: bool = False):
        self._raw = raw
        self._cursor = None
        self._force_zero_claim = force_zero_claim

    def execute(self, sql: str, params=()):
        if self._force_zero_claim and "SET used_at = ?" in sql:
            # Simulate lost cross-process race (0 rows updated).
            self._cursor = self._raw.execute("UPDATE oauth_refresh_tokens SET used_at = ? WHERE 1 = 0", (params[0],))
            return self
        self._cursor = self._raw.execute(sql, params)
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()


def _make_db(*, force_zero_claim: bool = False):
    raw = sqlite3.connect(":memory:", check_same_thread=False)
    raw.row_factory = sqlite3.Row
    conf_secret = "s3cr:et+a%b"
    conf_hash = hashlib.sha256(conf_secret.encode()).hexdigest()
    raw.executescript(
        f"""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            email TEXT NOT NULL
        );
        CREATE TABLE oauth_clients (
            client_id TEXT PRIMARY KEY,
            client_secret_hash TEXT NOT NULL,
            user_id INTEGER,
            scope TEXT,
            name TEXT,
            created_at TEXT,
            last_used_at TEXT,
            expires_at TEXT,
            revoked_at TEXT,
            token_endpoint_auth_method TEXT,
            redirect_uris TEXT,
            approved_at TEXT
        );
        CREATE TABLE oauth_refresh_tokens (
            id TEXT PRIMARY KEY,
            token_hash TEXT UNIQUE NOT NULL,
            client_id TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            scope TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            revoked_at TEXT
        );
        CREATE TABLE oauth_authorization_codes (
            code TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL
        );
        INSERT INTO users (id, email) VALUES (1, 'alice@example.com');
        INSERT INTO users (id, email) VALUES (2, 'bob@example.com');
        INSERT INTO oauth_clients (client_id, client_secret_hash, user_id, scope, name, created_at, token_endpoint_auth_method)
        VALUES ('hh_dcr_pub', '', 1, 'mcp:read mcp:tools', 'Antigravity', '2026-01-01T00:00:00+00:00', 'none');
        INSERT INTO oauth_clients (client_id, client_secret_hash, user_id, scope, name, created_at, token_endpoint_auth_method)
        VALUES ('hh_conf_1', '{conf_hash}', 1, 'mcp:read', 'SettingsClient', '2026-01-01T00:00:00+00:00', 'client_secret_post');
        """
    )
    raw.commit()
    db_lock = threading.RLock()

    @contextmanager
    def _ctx():
        with db_lock:
            yield _CompatConn(raw, force_zero_claim=force_zero_claim)

    return raw, _ctx, conf_secret


def _run_with_db(raw, ctx, fn, *, grace: int = 60, rotate: bool = True):
    TM.TokenManager.clear_refresh_grace()
    with (
        patch.object(TM, "get_db_context", ctx),
        patch.object(C.auth_config, "oauth_refresh_grace_seconds", grace),
        patch.object(C.auth_config, "oauth_rotate_refresh_tokens", rotate),
    ):
        return fn()


def test_in_grace_retry_returns_same_successor_without_revoking():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read mcp:tools")
        res1 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("first exchange succeeds", res1 is not None)
        r2 = res1["refresh_token"]
        check("rotated token differs", r2 != r1)

        res2 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("grace replay succeeds", res2 is not None)
        check("grace replay returns identical successor", res2 and res2["refresh_token"] == r2)

        total = raw.execute("SELECT count(*) FROM oauth_refresh_tokens").fetchone()[0]
        revoked = raw.execute("SELECT count(*) FROM oauth_refresh_tokens WHERE revoked_at IS NOT NULL").fetchone()[0]
        check("no extra refresh token minted", total == 2, f"total={total}")
        check("no chain revoked during grace", revoked == 0, f"revoked={revoked}")

        res3 = tm.exchange_refresh_token(r2, "hh_dcr_pub", None)
        check("successor r2 works", res3 is not None and res3["refresh_token"] != r2)

    _run_with_db(raw, ctx, body)


def test_negative_clock_skew_stays_in_grace():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        res1 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        r2 = res1["refresh_token"]

        # Simulate 2s backward NTP step (used_at appears 2s in the future).
        slightly_future = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        raw.execute(
            "UPDATE oauth_refresh_tokens SET used_at = ? WHERE token_hash = ?",
            (slightly_future, hashlib.sha256(r1.encode()).hexdigest()),
        )
        raw.commit()

        res2 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("minor negative skew stays in grace", res2 is not None and res2["refresh_token"] == r2)
        revoked = raw.execute("SELECT count(*) FROM oauth_refresh_tokens WHERE revoked_at IS NOT NULL").fetchone()[0]
        check("minor negative skew does not revoke chain", revoked == 0, f"revoked={revoked}")

    _run_with_db(raw, ctx, body)


def test_post_grace_replay_revokes_entire_chain():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        res1 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("initial rotation ok", res1 is not None)
        r2 = res1["refresh_token"]

        past = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        raw.execute(
            "UPDATE oauth_refresh_tokens SET used_at = ? WHERE token_hash = ?",
            (past, hashlib.sha256(r1.encode()).hexdigest()),
        )
        raw.commit()

        res_bad = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("post-grace replay rejected", res_bad is None)
        live = raw.execute(
            "SELECT count(*) FROM oauth_refresh_tokens WHERE client_id = 'hh_dcr_pub' AND revoked_at IS NULL"
        ).fetchone()[0]
        check("post-grace replay revokes full chain", live == 0, f"live={live}")
        check("successor r2 also rejected after revocation", tm.exchange_refresh_token(r2, "hh_dcr_pub", None) is None)

    _run_with_db(raw, ctx, body)


def test_revoked_row_client_and_account_deletion_purge_grace_cache():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        res1 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("rotation populates grace cache", res1 is not None and len(TM.TokenManager._refresh_grace) == 1)

        # Account deletion cache forget purges RAM immediately.
        AD._forget_auth_caches()
        check("_forget_auth_caches clears _refresh_grace", len(TM.TokenManager._refresh_grace) == 0)

        # DB-revoked row cannot be served even when in grace cache.
        r2 = res1["refresh_token"]
        check("rotate r2 ok", tm.exchange_refresh_token(r2, "hh_dcr_pub", None) is not None)
        raw.execute("UPDATE oauth_refresh_tokens SET revoked_at = ?", (datetime.now(timezone.utc).isoformat(),))
        raw.commit()
        check("DB-revoked token refused even within grace", tm.exchange_refresh_token(r2, "hh_dcr_pub", None) is None)

        # Revoking client clears grace entries for ALL users who consented to that client.
        raw.execute("DELETE FROM oauth_refresh_tokens")
        raw.commit()
        ra = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        rb = tm.create_oauth_refresh_token("hh_dcr_pub", 2, "mcp:read")
        check("user 1 rotation ok", tm.exchange_refresh_token(ra, "hh_dcr_pub", None) is not None)
        check("user 2 rotation ok", tm.exchange_refresh_token(rb, "hh_dcr_pub", None) is not None)
        check("both users cached", len(TM.TokenManager._refresh_grace) == 2)
        check("client revoked", tm.revoke_oauth_client("hh_dcr_pub", 1))
        check("revoke_oauth_client purges all users for client", len(TM.TokenManager._refresh_grace) == 0)
        check("revoked client refused even within grace", tm.exchange_refresh_token(ra, "hh_dcr_pub", None) is None)

    _run_with_db(raw, ctx, body)


def test_grace_cache_miss_after_restart_does_not_revoke_healthy_chain():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        res1 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        r2 = res1["refresh_token"]

        TM.TokenManager.clear_refresh_grace()
        check("cache-miss within grace fails closed", tm.exchange_refresh_token(r1, "hh_dcr_pub", None) is None)
        live = raw.execute(
            "SELECT count(*) FROM oauth_refresh_tokens WHERE client_id = 'hh_dcr_pub' AND revoked_at IS NULL"
        ).fetchone()[0]
        check("healthy rotated chain NOT revoked on grace-window cache miss", live == 2, f"live={live}")
        check("healthy r2 still works", tm.exchange_refresh_token(r2, "hh_dcr_pub", None) is not None)

    _run_with_db(raw, ctx, body)


def test_cross_process_lost_claim_respects_grace_and_zero_grace():
    # grace > 0: lost atomic claim does not mint duplicate and does not revoke chain
    raw1, ctx1, _ = _make_db(force_zero_claim=True)

    def body_grace():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        res = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("lost claim with grace>0 fails closed on cache miss", res is None)
        total = raw1.execute("SELECT count(*) FROM oauth_refresh_tokens").fetchone()[0]
        revoked = raw1.execute("SELECT count(*) FROM oauth_refresh_tokens WHERE revoked_at IS NOT NULL").fetchone()[0]
        check("lost claim with grace>0 mints no duplicate", total == 1, f"total={total}")
        check("lost claim with grace>0 does not revoke chain", revoked == 0, f"revoked={revoked}")

    _run_with_db(raw1, ctx1, body_grace, grace=60)

    # grace == 0: lost atomic claim triggers immediate chain revocation
    raw2, ctx2, _ = _make_db(force_zero_claim=True)

    def body_zero():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        res = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("lost claim with grace=0 rejected", res is None)
        live = raw2.execute("SELECT count(*) FROM oauth_refresh_tokens WHERE revoked_at IS NULL").fetchone()[0]
        check("lost claim with grace=0 revokes chain", live == 0, f"live={live}")

    _run_with_db(raw2, ctx2, body_zero, grace=0)


def test_concurrent_threads_receive_same_successor_and_release_locks():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        barrier = threading.Barrier(4)
        results: list = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            res = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
            with lock:
                results.append(res)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        check("all 4 concurrent refreshes succeeded", all(r is not None for r in results), str(results))
        tokens = {r["refresh_token"] for r in results if r}
        check("all 4 got the exact same successor token", len(tokens) == 1, str(len(tokens)))
        total = raw.execute("SELECT count(*) FROM oauth_refresh_tokens").fetchone()[0]
        check("only 1 successor row created under contention", total == 2, f"total={total}")
        check("no per-key lock leaked after contention", TM.TokenManager._refresh_key_locks == {})

    _run_with_db(raw, ctx, body)


def test_zero_grace_immediately_revokes_on_replay():
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        check("first exchange ok", tm.exchange_refresh_token(r1, "hh_dcr_pub", None) is not None)
        check("immediate replay refused with grace=0", tm.exchange_refresh_token(r1, "hh_dcr_pub", None) is None)
        live = raw.execute("SELECT count(*) FROM oauth_refresh_tokens WHERE revoked_at IS NULL").fetchone()[0]
        check("grace=0 revokes immediately", live == 0, f"live={live}")

    _run_with_db(raw, ctx, body, grace=0)


def test_oauth_token_basic_auth_and_edge_cases():
    raw, ctx, conf_secret = _make_db()
    app = FastAPI()
    app.include_router(A.router)
    client = TestClient(app)

    def body():
        tm = TM.token_manager
        r_pub = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read")
        basic_pub = base64.b64encode(b"hh_dcr_pub:").decode()

        # Public client Basic Auth refresh works
        resp = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": r_pub},
            headers={"Authorization": f"Basic {basic_pub}"},
        )
        check("Basic auth public refresh succeeds", resp.status_code == 200, f"{resp.status_code} {resp.text}")

        # Public client presenting non-empty Basic secret is rejected
        bad_pub_secret = base64.b64encode(b"hh_dcr_pub:unexpected").decode()
        r_pub_bad = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": r_pub},
            headers={"Authorization": f"Basic {bad_pub_secret}"},
        )
        check("public client with non-empty Basic secret rejected", r_pub_bad.status_code == 400, str(r_pub_bad.status_code))

        # Confidential client with percent-encoded special chars + literal ':' in secret
        r_conf = tm.create_oauth_refresh_token("hh_conf_1", 1, "mcp:read")
        encoded_cred = f"{quote_plus('hh_conf_1')}:{quote_plus(conf_secret)}".encode()
        basic_conf = base64.b64encode(encoded_cred).decode()
        resp_conf = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": r_conf},
            headers={"Authorization": f"Basic {basic_conf}"},
        )
        check("confidential client Basic refresh with encoded chars succeeds", resp_conf.status_code == 200, f"{resp_conf.status_code} {resp_conf.text}")

        # client_credentials via Basic Auth: valid (200), empty secret (400), wrong secret (401)
        cc_ok = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "client_credentials"},
            headers={"Authorization": f"Basic {basic_conf}"},
        )
        check("client_credentials via Basic Auth succeeds", cc_ok.status_code == 200, f"{cc_ok.status_code} {cc_ok.text}")
        cc_empty = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "client_credentials"},
            headers={"Authorization": f"Basic {base64.b64encode(b'hh_conf_1:').decode()}"},
        )
        check("client_credentials with empty Basic secret returns 400", cc_empty.status_code == 400, str(cc_empty.status_code))
        cc_wrong = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "client_credentials"},
            headers={"Authorization": f"Basic {base64.b64encode(b'hh_conf_1:wrong').decode()}"},
        )
        check("client_credentials with wrong Basic secret returns 401", cc_wrong.status_code == 401, str(cc_wrong.status_code))

        # Duplicate Basic + form client_id or form client_secret rejected with 400
        dup_id = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "client_id": "hh_dcr_pub", "refresh_token": r_pub},
            headers={"Authorization": f"Basic {basic_pub}"},
        )
        check("duplicate Basic + form client_id returns 400", dup_id.status_code == 400, str(dup_id.status_code))
        dup_sec = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "client_secret": "x", "refresh_token": r_pub},
            headers={"Authorization": f"Basic {basic_pub}"},
        )
        check("duplicate Basic + form client_secret returns 400", dup_sec.status_code == 400, str(dup_sec.status_code))

        # Malformed Basic headers all fail closed with 400 (never fall through to form body)
        for label, hdr in (
            ("bare Basic", "Basic"),
            ("Basic trailing spaces", "Basic   "),
            ("bad base64", "Basic !!!not-base64!!!"),
            ("non-UTF-8 bytes", f"Basic {base64.b64encode(b'\xff\xfe:x').decode()}"),
            ("missing colon", f"Basic {base64.b64encode(b'hh_dcr_pub').decode()}"),
            ("empty client_id", f"Basic {base64.b64encode(b':secret').decode()}"),
        ):
            r_mal = client.post(
                "/api/auth/oauth/token",
                data={"grant_type": "refresh_token", "client_id": "hh_dcr_pub", "refresh_token": r_pub},
                headers={"Authorization": hdr},
            )
            check(f"malformed Basic ({label}) returns 400", r_mal.status_code == 400, f"{r_mal.status_code} {r_mal.text}")

        # Duplicate Authorization headers rejected with 400
        r_multi = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": r_pub},
            headers=[("Authorization", f"Basic {basic_pub}"), ("Authorization", f"Basic {basic_pub}")],
        )
        check("multiple Authorization headers return 400", r_multi.status_code == 400, str(r_multi.status_code))

        # Missing client_id returns RFC 6749 400 invalid_request (not 422)
        missing = client.post(
            "/api/auth/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": r_pub},
        )
        check("missing client_id returns 400", missing.status_code == 400, str(missing.status_code))

    _run_with_db(raw, ctx, body)


def test_non_rotating_default_supports_multi_process_refreshes_and_revocation():
    """Default non-rotating mode lets multiple local CLI/IDE processes refresh
    with the same token minutes/hours apart without revoking each other's chain,
    while client revocation, DB token revocation, and expiry still fail closed."""
    raw, ctx, _ = _make_db()

    def body():
        tm = TM.token_manager
        check("default oauth_rotate_refresh_tokens is False", C.auth_config.oauth_rotate_refresh_tokens is False)
        check("default oauth_access_token_expire_seconds is 86400",
              C.auth_config.oauth_access_token_expire_seconds == 86400)

        tok, ttl = tm.create_access_token_for_client("hh_dcr_pub", "u1@example.com", "mcp:read mcp:tools")
        check("access token TTL uses 24h default", ttl == 86400 and bool(tok), str(ttl))

        r1 = tm.create_oauth_refresh_token("hh_dcr_pub", 1, "mcp:read mcp:tools")
        res1 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("first non-rotating refresh succeeds", res1 is not None and res1["refresh_token"] == r1)

        # Simulate another process refreshing 2 hours later (well past 60s grace)
        h1 = hashlib.sha256(r1.encode()).hexdigest()
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        raw.execute("UPDATE oauth_refresh_tokens SET used_at = ? WHERE token_hash = ?", (old, h1))
        raw.commit()

        res2 = tm.exchange_refresh_token(r1, "hh_dcr_pub", None)
        check("delayed second-process refresh succeeds without chain revocation",
              res2 is not None and res2["refresh_token"] == r1)
        total = raw.execute("SELECT count(*) FROM oauth_refresh_tokens").fetchone()[0]
        revoked = raw.execute("SELECT count(*) FROM oauth_refresh_tokens WHERE revoked_at IS NOT NULL").fetchone()[0]
        check("no extra rows minted and zero revoked", total == 1 and revoked == 0, f"total={total} revoked={revoked}")

        # Wrong client_id still rejected
        check("wrong client_id refused", tm.exchange_refresh_token(r1, "hh_conf", "secret") is None)

        # Revoking the client revokes BOTH the client and its refresh tokens
        check("revoke_oauth_client returns True", tm.revoke_oauth_client("hh_dcr_pub", 1))
        revoked_after = raw.execute(
            "SELECT count(*) FROM oauth_refresh_tokens WHERE client_id = 'hh_dcr_pub' AND revoked_at IS NOT NULL"
        ).fetchone()[0]
        check("client revocation revokes refresh token rows", revoked_after == 1, str(revoked_after))
        check("refresh after client revocation refused", tm.exchange_refresh_token(r1, "hh_dcr_pub", None) is None)

    TM.TokenManager.clear_refresh_grace()
    with patch.object(TM, "get_db_context", ctx):
        body()


def _run() -> int:
    for fn in (
        test_non_rotating_default_supports_multi_process_refreshes_and_revocation,
        test_in_grace_retry_returns_same_successor_without_revoking,
        test_negative_clock_skew_stays_in_grace,
        test_post_grace_replay_revokes_entire_chain,
        test_revoked_row_client_and_account_deletion_purge_grace_cache,
        test_grace_cache_miss_after_restart_does_not_revoke_healthy_chain,
        test_cross_process_lost_claim_respects_grace_and_zero_grace,
        test_concurrent_threads_receive_same_successor_and_release_locks,
        test_zero_grace_immediately_revokes_on_replay,
        test_oauth_token_basic_auth_and_edge_cases,
    ):
        print(fn.__name__)
        fn()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
