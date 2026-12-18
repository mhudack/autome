#!/usr/bin/env python3
"""Unit & integration tests for server Antigravity CLI (`agy`) login endpoints.

Run directly (no pytest):
  .venv/bin/python backend/routers/test_agy_login.py
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
import textwrap
import types
from pathlib import Path
from types import SimpleNamespace

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = Path(__file__).resolve().parents[2]
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-for-agy-login-unit-tests")

# Optional instrumentation stub when sentry_sdk is absent.
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake

from fastapi.testclient import TestClient  # noqa: E402

from backend.auth import dependencies as auth_deps  # noqa: E402
from backend.auth.config import auth_config  # noqa: E402
from backend.main import app  # noqa: E402
from backend.middleware.rate_limit import LIMITS  # noqa: E402
from backend.services import agy_auth, secret_scrub  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


@contextlib.contextmanager
def temp_env(**updates: str | None):
    saved: dict[str, str | None] = {}
    for k, v in updates.items():
        saved[k] = os.environ.get(k)
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        yield
    finally:
        for k, prev in saved.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


SAME_ORIGIN_HEADERS = {
    "Origin": "https://example.com",
    "Sec-Fetch-Site": "same-origin",
}


@contextlib.contextmanager
def override_auth(user: auth_deps.User | None, *, operator_emails: set[str] | None = None, same_origin: bool = True):
    """Override `require_auth` (so `require_operator` runs its real check!)."""
    prev_overrides = dict(app.dependency_overrides)
    prev_operators = auth_config.operators
    if operator_emails is not None:
        auth_config.operators = frozenset(e.lower() for e in operator_emails)
    if user is not None:
        async def _fake_user():
            return user
        app.dependency_overrides[auth_deps.require_auth] = _fake_user
    try:
        headers = dict(SAME_ORIGIN_HEADERS) if same_origin else {}
        yield TestClient(app, base_url="https://example.com", headers=headers, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev_overrides)
        auth_config.operators = prev_operators


def _make_fake_agy(bin_dir: Path, state_dir: Path) -> Path:
    """Create an executable fake `agy` CLI script for deterministic PTY/subprocess tests."""
    script = bin_dir / "agy"
    body = textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, pathlib, sys, time

        STATE = pathlib.Path({str(state_dir)!r})
        OAUTH_FILE = STATE / "oauth_active"
        ENV_DUMP = STATE / "last_env.json"
        ARGS_DUMP = STATE / "last_args.json"

        args = sys.argv[1:]
        ENV_DUMP.write_text(json.dumps(dict(os.environ)), encoding="utf-8")
        ARGS_DUMP.write_text(json.dumps(args), encoding="utf-8")

        if "--version" in args:
            print("1.9.9-test")
            sys.exit(0)

        if "usage" in args:
            if OAUTH_FILE.exists():
                print(json.dumps({{"status": "SUCCESS", "response": "ok"}}))
                sys.exit(0)
            print("Error: Please sign in to view account usage.", file=sys.stderr)
            sys.exit(1)

        for a in args:
            if a.startswith("--print="):
                if os.environ.get("FAKE_AGY_FAIL_WITH_SECRET"):
                    print("failed using key " + os.environ.get("GEMINI_API_KEY", ""), file=sys.stderr)
                    sys.exit(3)
                print("OK")
                sys.exit(0)

        # Interactive PTY mode (OAuth login or /logout)
        if OAUTH_FILE.exists():
            print("Antigravity CLI ready.", flush=True)
            line = sys.stdin.readline()
            if "/logout" in line:
                OAUTH_FILE.unlink(missing_ok=True)
                print("Logged out. Select login method:", flush=True)
            sys.exit(0)

        print("Welcome to the Antigravity CLI. You are currently not signed in.", flush=True)
        print("Select login method:", flush=True)
        print("> 1. Google OAuth", flush=True)
        sys.stdin.readline()
        url = (
            "https://accounts.google.com/o/oauth2/auth"
            "?access_type=offline"
            "&client_id=test-client.apps.googleusercontent.com"
            "&code_challenge=abc123challenge"
            "&code_challenge_method=S256"
            "&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback"
            "&response_type=code"
            "&state=state123"
        )
        print("Open the URL below in your browser:", flush=True)
        print(url, flush=True)
        print("After authenticating, copy the code displayed in the browser and paste it below:", flush=True)
        print("authorization code...", flush=True)
        code = sys.stdin.readline().strip()
        if code == "4/0ValidOAuthTestCode1234567890":
            OAUTH_FILE.write_text("signed-in", encoding="utf-8")
            print("Signed in successfully!", flush=True)
            time.sleep(30)
        else:
            print('Got an error: token exchange failed: oauth2: "invalid_grant" "Malformed auth code."', flush=True)
            time.sleep(5)
    """)
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return script


# ─── 1. Auth & operator-only gates ──────────────────────────────────────────


def test_operator_only_auth():
    print("operator-only auth gates (401 unauthenticated, 403 non-operator)")
    endpoints = [
        ("GET", "/api/agy/login/status", None),
        ("POST", "/api/agy/login/start", None),
        ("POST", "/api/agy/login/complete", {"code": "4/0SomeAuthorizationCode1234", "session_id": "session-id-123456"}),
        ("POST", "/api/agy/login/api-key", {"key": "AIzaSyTestKey1234567890abcdefg"}),
        ("DELETE", "/api/agy/login", None),
        ("POST", "/api/agy/login/test", None),
    ]
    # Unauthenticated -> 401 on every endpoint
    with override_auth(None, operator_emails={"op@example.com"}) as client:
        for method, path, body in endpoints:
            kw = {"json": body} if body is not None else {}
            r = client.request(method, path, **kw)
            check(f"unauthenticated {method} {path} -> 401", r.status_code == 401, r.status_code)

    # Authenticated non-operator -> 403 on every endpoint
    non_op = auth_deps.User(email="member@example.com", name="Member", picture="", user_id=2)
    with override_auth(non_op, operator_emails={"op@example.com"}) as client:
        for method, path, body in endpoints:
            kw = {"json": body} if body is not None else {}
            r = client.request(method, path, **kw)
            check(f"non-operator {method} {path} -> 403", r.status_code == 403, (r.status_code, r.text))


def test_csrf_and_bearer_token_rejection():
    print("CSRF Origin/Sec-Fetch-Site checks and MCP bearer token rejection")
    op = auth_deps.User(email="op@example.com", name="Op", picture="", user_id=1)
    mutating = [
        ("POST", "/api/agy/login/start", None),
        ("POST", "/api/agy/login/complete", {"code": "4/0SomeAuthorizationCode1234", "session_id": "session-id-123456"}),
        ("POST", "/api/agy/login/api-key", {"key": "AIzaSyTestKey1234567890abcdefg"}),
        ("DELETE", "/api/agy/login", None),
        ("POST", "/api/agy/login/test", None),
    ]
    all_routes = [("GET", "/api/agy/login/status", None), *mutating]

    # Missing Origin -> 403 on every mutating endpoint
    with override_auth(op, operator_emails={"op@example.com"}, same_origin=False) as client:
        for method, path, body in mutating:
            kw = {"json": body} if body is not None else {}
            r = client.request(method, path, **kw)
            check(f"missing Origin {method} {path} -> 403", r.status_code == 403, (r.status_code, r.text))

        # Cross-origin Origin header -> 403
        for method, path, body in mutating:
            kw = {"headers": {"Origin": "https://evil.example"}}
            if body is not None:
                kw["json"] = body
            r = client.request(method, path, **kw)
            check(f"cross-origin Origin {method} {path} -> 403", r.status_code == 403, (r.status_code, r.text))

        # Sec-Fetch-Site: cross-site even with same-origin Origin -> 403
        for method, path, body in mutating:
            kw = {"headers": {"Origin": "https://example.com", "Sec-Fetch-Site": "cross-site"}}
            if body is not None:
                kw["json"] = body
            r = client.request(method, path, **kw)
            check(f"cross-site Sec-Fetch-Site {method} {path} -> 403", r.status_code == 403, (r.status_code, r.text))

    # MCP / OAuth bearer token -> 403 on ALL 6 endpoints (including GET /status)
    with override_auth(op, operator_emails={"op@example.com"}, same_origin=True) as client:
        for method, path, body in all_routes:
            kw = {"headers": {"Authorization": "Bearer mcp-operator-token-xyz"}}
            if body is not None:
                kw["json"] = body
            r = client.request(method, path, **kw)
            check(f"bearer token rejected on {method} {path} -> 403", r.status_code == 403, (r.status_code, r.text))


# ─── 2. Status reporting & zero secret leakage ──────────────────────────────


def test_status_reporting_and_no_secret_leak():
    print("status reporting, plugins, and zero secret leakage")
    op = auth_deps.User(email="op@example.com", name="Op", picture="", user_id=1)

    with tempfile.TemporaryDirectory(prefix="agy_status_") as tmp:
        root = Path(tmp)
        agy_home = root / "agy-config"
        bin_dir = root / "bin"
        state_dir = root / "state"
        bin_dir.mkdir()
        state_dir.mkdir()

        # Case A: agy not on PATH -> unavailable
        with temp_env(AGY_HOME=str(agy_home), PATH=str(bin_dir), GEMINI_API_KEY=None):
            with override_auth(op, operator_emails={"op@example.com"}) as client:
                r = client.get("/api/agy/login/status")
                data = r.json()
                check("unavailable when agy missing", r.status_code == 200
                      and data["installed"] is False and data["connected"] is False
                      and data["method"] is None and data["state"] == "unavailable", data)

        # Install fake agy + seed plugins (with symlink alias deduplication)
        _make_fake_agy(bin_dir, state_dir)
        plugins_root = agy_home / "gemini" / "config" / "plugins"
        (plugins_root / "science").mkdir(parents=True)
        (plugins_root / "science" / "plugin.json").write_text(json.dumps({"name": "genomics"}), encoding="utf-8")
        os.symlink("science", plugins_root / "genomics")

        # Case B: installed, no creds (even if GEMINI_API_KEY is set without modelProvider)
        env_key = "AIzaSyEnvSecretKeyNeverEchoed123456"
        with temp_env(AGY_HOME=str(agy_home), PATH=str(bin_dir), GEMINI_API_KEY=env_key):
            with override_auth(op, operator_emails={"op@example.com"}) as client:
                r = client.get("/api/agy/login/status")
                data = r.json()
                check("missing when GEMINI_API_KEY set without modelProvider=gemini",
                      r.status_code == 200 and data["installed"] is True
                      and data["version"] == "1.9.9-test"
                      and data["connected"] is False and data["method"] is None
                      and data["state"] == "missing" and data["plugins"] == ["genomics"], data)
                check("env key never echoed in status", env_key not in r.text, r.text)

        # Case C: modelProvider=gemini + env GEMINI_API_KEY (no stored key file)
        settings_path = agy_home / "gemini" / "antigravity-cli" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps({"modelProvider": "gemini"}), encoding="utf-8")
        with temp_env(AGY_HOME=str(agy_home), PATH=str(bin_dir), GEMINI_API_KEY=env_key):
            with override_auth(op, operator_emails={"op@example.com"}) as client:
                r = client.get("/api/agy/login/status")
                data = r.json()
                check("env_api_key detected when modelProvider=gemini + env key",
                      r.status_code == 200 and data["connected"] is True
                      and data["method"] == "env_api_key" and data["state"] == "ok", data)
                check("env key still never echoed", env_key not in r.text, r.text)


# ─── 3. Gemini API key save (0600, settings.json), verification & disconnect ─


def test_gemini_api_key_lifecycle():
    print("Gemini API key validation, 0600 storage, settings.json update, and disconnect")
    op = auth_deps.User(email="op@example.com", name="Op", picture="", user_id=1)

    with tempfile.TemporaryDirectory(prefix="agy_key_") as tmp:
        root = Path(tmp)
        agy_home = root / "agy-config"
        bin_dir = root / "bin"
        state_dir = root / "state"
        bin_dir.mkdir()
        state_dir.mkdir()
        _make_fake_agy(bin_dir, state_dir)

        # Pre-existing settings.json key must be preserved.
        settings_path = agy_home / "gemini" / "antigravity-cli" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps({"theme": "dark", "custom": 42}), encoding="utf-8")

        # Plant a symlink at gemini-api-key to confirm it gets unlinked, not followed.
        victim = root / "victim.txt"
        victim.write_text("untouched", encoding="utf-8")
        os.symlink(victim, agy_home / "gemini-api-key")

        seen_requests: list[tuple[str, dict]] = []
        orig_get = agy_auth.httpx.get

        def fake_httpx_get(url, *, headers=None, timeout=None):
            seen_requests.append((url, dict(headers or {})))
            if (headers or {}).get("x-goog-api-key") == "AIzaSyInvalidKeyRejectedByGoogle123":
                return SimpleNamespace(status_code=400, text="API key not valid")
            return SimpleNamespace(status_code=200, text='{"models": []}')

        agy_auth.httpx.get = fake_httpx_get
        try:
            with temp_env(AGY_HOME=str(agy_home), PATH=str(bin_dir), GEMINI_API_KEY=None):
                with override_auth(op, operator_emails={"op@example.com"}) as client:
                    # Bad format (whitespace/newline) -> 400
                    r_bad = client.post("/api/agy/login/api-key", json={"key": "AIzaSyBad Key With Spaces 123456"})
                    check("malformed key rejected with 400", r_bad.status_code == 400, r_bad.status_code)

                    # Rejected by Google verification -> 400, nothing saved
                    r_inv = client.post("/api/agy/login/api-key", json={"key": "AIzaSyInvalidKeyRejectedByGoogle123"})
                    check("invalid key rejected with 400", r_inv.status_code == 400, r_inv.status_code)
                    check("settings.json unchanged on rejected key",
                          json.loads(settings_path.read_text()).get("modelProvider") is None)

                    # Valid key -> 200, 0600 file, symlink unlinked, victim untouched, settings.json updated
                    good_key = "AIzaSyValidOperatorGeminiKey987654321"
                    r_ok = client.post("/api/agy/login/api-key", json={"key": good_key})
                    data = r_ok.json()
                    key_path = agy_home / "gemini-api-key"
                    key_mode = stat.S_IMODE(key_path.lstat().st_mode)
                    settings_data = json.loads(settings_path.read_text())

                    check("valid key returns connected api_key status",
                          r_ok.status_code == 200 and data["connected"] is True
                          and data["method"] == "api_key" and data["state"] == "ok", data)
                    check("key never echoed in response", good_key not in r_ok.text, r_ok.text)
                    check("verification sent key via header, never query string",
                          seen_requests and good_key not in seen_requests[-1][0]
                          and seen_requests[-1][1].get("x-goog-api-key") == good_key, seen_requests[-1])
                    check("key file is regular 0600 (not symlink)",
                          not key_path.is_symlink() and key_mode == 0o600, oct(key_mode))
                    check("symlink victim file untouched", victim.read_text() == "untouched")
                    check("settings.json has modelProvider=gemini and preserves existing keys",
                          settings_data.get("modelProvider") == "gemini"
                          and settings_data.get("theme") == "dark"
                          and settings_data.get("custom") == 42, settings_data)

                    # Disconnect cleans up key file & reverts modelProvider
                    r_del = client.delete("/api/agy/login")
                    del_data = r_del.json()
                    after_settings = json.loads(settings_path.read_text())
                    check("DELETE /api/agy/login disconnects cleanly",
                          r_del.status_code == 200 and del_data["connected"] is False
                          and del_data["method"] is None and del_data["state"] == "missing", del_data)
                    check("key file removed on disconnect", not key_path.exists())
                    check("modelProvider removed while preserving other settings",
                          "modelProvider" not in after_settings and after_settings.get("theme") == "dark",
                          after_settings)
        finally:
            agy_auth.httpx.get = orig_get


# ─── 4. Allowlisted subprocess env & secret scrubbing ───────────────────────


def test_allowlisted_env_and_secret_scrubbing():
    print("allowlisted subprocess env and GEMINI_API_KEY scrubbing")
    op = auth_deps.User(email="op@example.com", name="Op", picture="", user_id=1)

    with tempfile.TemporaryDirectory(prefix="agy_env_") as tmp:
        root = Path(tmp)
        agy_home = root / "agy-config"
        bin_dir = root / "bin"
        state_dir = root / "state"
        bin_dir.mkdir()
        state_dir.mkdir()
        _make_fake_agy(bin_dir, state_dir)

        stored_key = "AIzaSyStoredOperatorSecretKey11223344"

        secrets_env = {
            "AGY_HOME": str(agy_home),
            "PATH": str(bin_dir),
            "DATABASE_URL": "postgresql://u:supersecretpw@db.internal:5432/prod",
            "JWT_SECRET_KEY": "jwt-super-secret-value",
            "R2_ACCESS_KEY_ID": "r2-key-id-secret",
            "R2_SECRET_ACCESS_KEY": "r2-secret-access-key",
            "OAUTH_CLIENT_SECRET": "oauth-secret-value",
            "ANTHROPIC_API_KEY": "sk-ant-secret-value",
            "CLAUDE_CODE_OAUTH_TOKEN": "claude-oauth-token-secret",
            "GOOGLE_CLIENT_SECRET": "google-client-secret",
            "SENTRY_DSN": "https://key@sentry.example/1",
            "GEMINI_API_KEY": None,
        }

        with temp_env(**secrets_env):
            agy_auth._ensure_private_dir(agy_home)
            agy_auth._write_private_file(agy_home / "gemini-api-key", stored_key + "\n")
            agy_auth._update_settings(lambda d: d.__setitem__("modelProvider", "gemini"))

            env = agy_auth.build_agy_env(include_gemini_key=True, ssh_oauth=False)
            for forbidden in (
                "DATABASE_URL", "JWT_SECRET_KEY", "R2_ACCESS_KEY_ID",
                "R2_SECRET_ACCESS_KEY", "OAUTH_CLIENT_SECRET", "ANTHROPIC_API_KEY",
                "CLAUDE_CODE_OAUTH_TOKEN", "GOOGLE_CLIENT_SECRET", "SENTRY_DSN",
            ):
                check(f"build_agy_env strips {forbidden}", forbidden not in env)
            check("build_agy_env sets AGY_CLI_DISABLE_AUTO_UPDATE=true",
                  env.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true")
            check("build_agy_env sets AGY_DISABLE_AUTO_UPDATE=1", env.get("AGY_DISABLE_AUTO_UPDATE") == "1")
            check("build_agy_env injects stored GEMINI_API_KEY", env.get("GEMINI_API_KEY") == stored_key)

            ssh_env = agy_auth.build_agy_env(include_gemini_key=True, ssh_oauth=True)
            check("ssh_oauth env sets SSH_CONNECTION, AGY_CLI_DISABLE_AUTO_UPDATE, and omits GEMINI_API_KEY",
                  ssh_env.get("SSH_CONNECTION") == "1 1 1 1"
                  and ssh_env.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true"
                  and "GEMINI_API_KEY" not in ssh_env)

            # Test POST /api/agy/login/test runs with allowlisted env & scrubs secrets on failure
            with override_auth(op, operator_emails={"op@example.com"}) as client:
                r_ok = client.post("/api/agy/login/test")
                check("POST /api/agy/login/test succeeds when connected",
                      r_ok.status_code == 200 and r_ok.json().get("ok") is True
                      and r_ok.json().get("detail") == "OK", r_ok.text)
                dumped_env = json.loads((state_dir / "last_env.json").read_text())
                check("child agy subprocess saw AGY_CLI_DISABLE_AUTO_UPDATE=true",
                      dumped_env.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true")
                check("child agy subprocess never saw DATABASE_URL or JWT_SECRET_KEY",
                      "DATABASE_URL" not in dumped_env and "JWT_SECRET_KEY" not in dumped_env
                      and "R2_SECRET_ACCESS_KEY" not in dumped_env)
                dumped_args = json.loads((state_dir / "last_args.json").read_text())
                check("child agy invoked with --print=Reply with OK",
                      "--print=Reply with OK" in dumped_args and "--print-timeout" in dumped_args, dumped_args)

        # Verify secret_scrub redacts GEMINI_API_KEY from env, KV strings, and Sentry dicts
        env_secret = "AIzaSyScrubTestGeminiKey9988776655"
        with temp_env(GEMINI_API_KEY=env_secret):
            scrubbed_raw = secret_scrub.scrub_text(f"upstream failed with {env_secret}")
            scrubbed_kv = secret_scrub.scrub_text("GEMINI_API_KEY=AIzaSyInlineKeyValue123456")
            scrubbed_ev = secret_scrub.scrub_event({"gemini_api_key": env_secret, "msg": env_secret})
            check("scrub_text redacts GEMINI_API_KEY env value",
                  env_secret not in scrubbed_raw and secret_scrub.REDACTED in scrubbed_raw, scrubbed_raw)
            check("scrub_text redacts GEMINI_API_KEY=kv",
                  "AIzaSyInlineKeyValue123456" not in scrubbed_kv, scrubbed_kv)
            check("scrub_event filters gemini_api_key dict key and body",
                  scrubbed_ev["gemini_api_key"] == "[Filtered]" and env_secret not in scrubbed_ev["msg"], scrubbed_ev)


# ─── 5. PTY Remote SSH OAuth flow end-to-end ────────────────────────────────


def test_oauth_pty_flow_and_url_validation():
    print("OAuth URL validation and PTY SSH OAuth flow")
    op = auth_deps.User(email="op@example.com", name="Op", picture="", user_id=1)

    # URL validator checks
    good_url = (
        "https://accounts.google.com/o/oauth2/auth"
        "?client_id=abc&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback&code_challenge=xyz"
    )
    check("validate_oauth_url accepts valid Google OAuth URL",
          agy_auth.validate_oauth_url(good_url) == good_url)
    for bad_label, bad_url in (
        ("http scheme", good_url.replace("https://", "http://", 1)),
        ("wrong host", good_url.replace("accounts.google.com", "evil.example")),
        ("wrong path", good_url.replace("/o/oauth2/auth", "/evil")),
        ("missing code_challenge", "https://accounts.google.com/o/oauth2/auth?client_id=a&redirect_uri=b"),
    ):
        threw = False
        try:
            agy_auth.validate_oauth_url(bad_url)
        except agy_auth.AgyUnavailableError:
            threw = True
        check(f"validate_oauth_url rejects {bad_label}", threw)

    with tempfile.TemporaryDirectory(prefix="agy_oauth_e2e_") as tmp:
        root = Path(tmp)
        agy_home = root / "agy-config"
        bin_dir = root / "bin"
        state_dir = root / "state"
        bin_dir.mkdir()
        state_dir.mkdir()
        _make_fake_agy(bin_dir, state_dir)

        with temp_env(AGY_HOME=str(agy_home), PATH=str(bin_dir), GEMINI_API_KEY=None):
            with override_auth(op, operator_emails={"op@example.com"}) as client:
                # Test when disconnected -> returns ok: False without running --print
                r_test_off = client.post("/api/agy/login/test")
                check("test returns ok=False when disconnected",
                      r_test_off.status_code == 200 and r_test_off.json().get("ok") is False, r_test_off.text)

                # Start OAuth flow #1
                r_start1 = client.post("/api/agy/login/start")
                d1 = r_start1.json()
                check("OAuth start returns authorize_url and session_id",
                      r_start1.status_code == 200
                      and d1.get("authorize_url", "").startswith("https://accounts.google.com/o/oauth2/auth")
                      and bool(d1.get("session_id")), d1)
                first_proc = agy_auth._active_session.proc if agy_auth._active_session else None

                # Start OAuth flow #2 -> terminates flow #1 cleanly (single active session)
                r_start2 = client.post("/api/agy/login/start")
                d2 = r_start2.json()
                check("second OAuth start succeeds with new session_id",
                      r_start2.status_code == 200 and d2["session_id"] != d1["session_id"], d2)
                check("first PTY process was terminated cleanly",
                      first_proc is not None and first_proc.poll() is not None)

                # Missing session_id rejected with 422
                r_no_sid = client.post("/api/agy/login/complete", json={
                    "code": "4/0ValidOAuthTestCode1234567890",
                })
                check("missing session_id rejected with 422", r_no_sid.status_code == 422, r_no_sid.status_code)

                # Control characters, spaces, and non-ASCII in code rejected
                for bad_label, bad_code in (
                    ("newline", "4/0BadCode\n/exit"),
                    ("space", "4/0Bad Code With Spaces"),
                    ("non-ascii", "4/0BadCode\u00e912345"),
                ):
                    r_bad_ch = client.post("/api/agy/login/complete", json={
                        "code": bad_code,
                        "session_id": d2["session_id"],
                    })
                    check(f"{bad_label} in auth code rejected with 400",
                          r_bad_ch.status_code == 400, r_bad_ch.status_code)

                # Wrong session_id rejected (and session stays intact)
                r_mismatch = client.post("/api/agy/login/complete", json={
                    "code": "4/0ValidOAuthTestCode1234567890",
                    "session_id": "wrong-session-id-value",
                })
                check("mismatched session_id rejected with 400", r_mismatch.status_code == 400, r_mismatch.status_code)

                # Invalid code -> fake agy reports token exchange error -> 400 & PTY cleaned up
                r_bad_code = client.post("/api/agy/login/complete", json={
                    "code": "4/0InvalidExpiredAuthCode999",
                    "session_id": d2["session_id"],
                })
                check("invalid OAuth code rejected with 400", r_bad_code.status_code == 400, r_bad_code.text)
                check("active session cleared after error", agy_auth._active_session is None)

                # Seed a stale gemini key first to ensure OAuth completion clears it
                agy_auth._ensure_private_dir(agy_home)
                agy_auth._write_private_file(agy_home / "gemini-api-key", "AIzaSyOldKeyToClearAfterOAuth12345\n")
                agy_auth._update_settings(lambda d: d.__setitem__("modelProvider", "gemini"))

                # Valid OAuth flow end-to-end
                r_start3 = client.post("/api/agy/login/start")
                d3 = r_start3.json()
                proc3 = agy_auth._active_session.proc if agy_auth._active_session else None
                r_done = client.post("/api/agy/login/complete", json={
                    "code": "4/0ValidOAuthTestCode1234567890",
                    "session_id": d3["session_id"],
                })
                done_data = r_done.json()
                check("valid OAuth code completes and connects",
                      r_done.status_code == 200 and done_data["connected"] is True
                      and done_data["method"] == "oauth" and done_data["state"] == "ok", done_data)
                check("PTY process cleaned up after completion",
                      proc3 is not None and proc3.poll() is not None and agy_auth._active_session is None)
                check("prior Gemini API key and modelProvider cleared after OAuth",
                      not (agy_home / "gemini-api-key").exists()
                      and "modelProvider" not in agy_auth.read_settings())

                # Start while already connected -> 409 and never double-closes master_fd
                terminate_calls: list[tuple[object, object]] = []
                orig_terminate = agy_auth._terminate_pty
                orig_timeout = agy_auth.OAUTH_START_TIMEOUT_S

                def tracking_terminate(proc, master_fd):
                    terminate_calls.append((proc, master_fd))
                    orig_terminate(proc, master_fd)

                agy_auth._terminate_pty = tracking_terminate
                agy_auth.OAUTH_START_TIMEOUT_S = 0.8
                try:
                    r_already = client.post("/api/agy/login/start")
                    check("OAuth start while already connected returns 409",
                          r_already.status_code == 409, (r_already.status_code, r_already.text))
                    non_null_fd_closes = [fd for _, fd in terminate_calls if fd is not None]
                    check("master_fd closed at most once on start failure (no double-close)",
                          len(non_null_fd_closes) == 1, terminate_calls)
                finally:
                    agy_auth._terminate_pty = orig_terminate
                    agy_auth.OAUTH_START_TIMEOUT_S = orig_timeout

                # Disconnect runs /logout in PTY and clears OAuth
                r_disc = client.delete("/api/agy/login")
                disc_data = r_disc.json()
                check("DELETE /api/agy/login logs out active OAuth session",
                      r_disc.status_code == 200 and disc_data["connected"] is False
                      and disc_data["method"] is None and disc_data["state"] == "missing", disc_data)


# ─── 6. Rate limits registered ──────────────────────────────────────────────


def test_rate_limits_registered():
    print("rate limits registered for all /api/agy/login* mutation/test routes")
    for route in (
        ("POST", "/api/agy/login/start"),
        ("POST", "/api/agy/login/complete"),
        ("POST", "/api/agy/login/api-key"),
        ("DELETE", "/api/agy/login"),
        ("POST", "/api/agy/login/test"),
    ):
        check(f"rate limit present for {route[0]} {route[1]}", route in LIMITS)


def _run() -> int:
    test_operator_only_auth()
    test_csrf_and_bearer_token_rejection()
    test_status_reporting_and_no_secret_leak()
    test_gemini_api_key_lifecycle()
    test_allowlisted_env_and_secret_scrubbing()
    test_oauth_pty_flow_and_url_validation()
    test_rate_limits_registered()
    if failures:
        print(f"\n{len(failures)} FAILED: {failures}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
