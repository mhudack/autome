"""Operator-side Antigravity CLI (`agy`) authentication & status service.

Manages the server's `agy` session persisted under `/data/agy-config`
(symlinked into `daniel`'s `~/.gemini` and `~/.config/antigravity` by
the host container).

Supports both official headless/remote authentication paths documented at
https://antigravity.google/docs/install.md:

  1. Remote SSH OAuth flow (`agy` in a wide PTY with `SSH_CONNECTION` set):
     - `start_oauth_login()` spawns `agy` in SSH mode, selects Google OAuth,
       extracts and strictly validates the `https://accounts.google.com/...`
       authorize URL, and holds at most one active PTY session with a hard TTL
       and process-group cleanup.
     - `complete_oauth_login()` validates the pasted single-line authorization
       code, feeds it to the waiting PTY, confirms OAuth activation, and cleans
       up the child process group.

  2. Gemini API key (`modelProvider: "gemini"` + `GEMINI_API_KEY`):
     - `save_gemini_api_key()` validates key format, verifies the key against
       the Gemini models endpoint (using the `x-goog-api-key` header, never a
       URL query parameter), stores it mode `0600` at `<AGY_HOME>/gemini-api-key`,
       and sets `{"modelProvider": "gemini"}` in
       `<AGY_HOME>/gemini/antigravity-cli/settings.json`.

Security invariants:
  - Every `agy` subprocess runs with a strict allowlisted environment (never
    inheriting `DATABASE_URL`, `JWT_SECRET_KEY`, `R2_*`, `OAUTH_*`, or
    Anthropic/Google client secrets).
  - Stored keys and tokens are never logged, never echoed in API responses,
    and scrubbed via `secret_scrub.scrub_text`.
  - No database access; operator-only routes call into this module.
"""

from __future__ import annotations

import atexit
import fcntl
import hmac
import json
import logging
import os
import pty
import re
import secrets
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

import httpx

from .secret_scrub import REDACTED, scrub_text

logger = logging.getLogger(__name__)

SSH_LOGIN_COMMAND = os.getenv("AGY_SSH_LOGIN_COMMAND", "agy login")
OAUTH_SESSION_TTL_S = 300.0
OAUTH_START_TIMEOUT_S = 15.0
OAUTH_COMPLETE_TIMEOUT_S = 18.0
TEST_PRINT_TIMEOUT_S = 30
USAGE_CHECK_TIMEOUT_S = 8.0

_GEMINI_KEY_RE = re.compile(r"^[A-Za-z0-9_\-\.]{20,256}$")
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z$]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[()][A-B0-2]"
    r"|\x1b[=>]"
)
_OAUTH_URL_RE = re.compile(r"https://accounts\.google\.com/[^\s\"'<>]+")

_AGY_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "LANG",
    "LC_ALL",
    "GOOGLE_GEMINI_BASE_URL",
)

_OAUTH_ERROR_MARKERS = (
    "got an error:",
    "token exchange failed",
    "invalid_grant",
    "malformed auth code",
    "authentication failed",
    "sign-in failed",
)


class AgyAuthError(ValueError):
    """Caller-actionable auth error (bad key, expired/invalid code, no session)."""


class AgyAlreadyConnectedError(AgyAuthError):
    """OAuth sign-in attempted while an OAuth session is already active."""


class AgyUnavailableError(RuntimeError):
    """`agy` binary missing, unreachable upstream verification, or PTY failure."""


def agy_home() -> Path:
    return Path(os.environ.get("AGY_HOME") or "/data/agy-config")


def gemini_dir() -> Path:
    return agy_home() / "gemini"


def settings_file() -> Path:
    return gemini_dir() / "antigravity-cli" / "settings.json"


def api_key_file() -> Path:
    return agy_home() / "gemini-api-key"


def plugins_dir() -> Path:
    return gemini_dir() / "config" / "plugins"


def agy_binary() -> Optional[str]:
    return shutil.which("agy")


def read_stored_gemini_api_key() -> Optional[str]:
    """Read the operator's stored Gemini API key from `<AGY_HOME>/gemini-api-key`.

    Refuses symlinks so a planted link can never redirect reads.
    """
    path = api_key_file()
    if path.is_symlink() or not path.is_file():
        return None
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def _scrub_output(text: str) -> str:
    """Scrub standard secrets plus any stored operator Gemini API key."""
    if not text:
        return ""
    stored = read_stored_gemini_api_key()
    out = text
    if stored and len(stored) >= 6:
        out = out.replace(stored, REDACTED)
    return scrub_text(out)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def build_agy_env(
    *,
    include_gemini_key: bool = True,
    ssh_oauth: bool = False,
) -> dict[str, str]:
    """Build a minimal allowlisted environment for `agy` child processes.

    Strips `DATABASE_URL`, `JWT_SECRET_KEY`, `R2_*`, `OAUTH_*`,
    `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `GOOGLE_CLIENT_SECRET`,
    `SENTRY_DSN`, and every other non-allowlisted variable.
    """
    env = {k: os.environ[k] for k in _AGY_ENV_ALLOWLIST if k in os.environ}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    env["AGY_DISABLE_AUTO_UPDATE"] = "1"
    child_home = (os.environ.get("AGY_CHILD_HOME") or "").strip()
    if child_home:
        env["HOME"] = child_home
    if ssh_oauth:
        env["SSH_CONNECTION"] = "1 1 1 1"
        env["TERM"] = "xterm-256color"
        env.pop("GEMINI_API_KEY", None)
    elif include_gemini_key:
        key = read_stored_gemini_api_key() or (os.environ.get("GEMINI_API_KEY") or "").strip()
        if key:
            env["GEMINI_API_KEY"] = key
    return env


def _run_agy(
    args: list[str],
    *,
    env: dict[str, str],
    timeout: float,
    cwd: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    """Single subprocess.Popen wrapper for non-interactive `agy` commands.

    Runs in its own session (`start_new_session=True`) so a timeout kills the
    entire process group rather than stranding child processes.
    """
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=cwd,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.communicate(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.communicate(timeout=1.5)
            except subprocess.TimeoutExpired:
                pass
        raise
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _spawn_agy_pty(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: str,
) -> tuple[subprocess.Popen[bytes], int]:
    """Single subprocess.Popen wrapper for interactive PTY `agy` sessions."""
    master_fd, slave_fd = pty.openpty()
    try:
        # Wide terminal (50x1024) prevents OAuth authorize URL line-wrapping
        # and keeps the full prompt visible without scrolling.
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1024, 0, 0))
        proc = subprocess.Popen(
            args,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
    except Exception:
        os.close(master_fd)
        raise
    finally:
        os.close(slave_fd)
    return proc, master_fd


def _terminate_pty(proc: Optional[subprocess.Popen[bytes]], master_fd: Optional[int]) -> None:
    """Cleanly terminate a PTY child's entire process group and close master_fd."""
    if proc is not None:
        if proc.poll() is None:
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGTERM)
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    pgid = os.getpgid(proc.pid)
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        else:
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
    if master_fd is not None:
        try:
            os.close(master_fd)
        except OSError:
            pass


def _read_pty_until(
    master_fd: int,
    proc: subprocess.Popen[bytes],
    *,
    timeout_s: float,
    predicate: Optional[Callable[[str], bool]] = None,
    drain_after_match_s: float = 0.25,
) -> str:
    """Read raw PTY output until `predicate(clean_text)` matches or timeout expires."""
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        remaining = max(0.05, min(0.25, deadline - time.monotonic()))
        try:
            ready, _, _ = select.select([master_fd], [], [], remaining)
        except (OSError, ValueError):
            break
        if ready:
            try:
                data = os.read(master_fd, 8192)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
            if predicate is not None:
                clean = _strip_ansi(b"".join(chunks).decode("utf-8", errors="replace"))
                if predicate(clean):
                    drain_end = time.monotonic() + drain_after_match_s
                    while time.monotonic() < drain_end:
                        r2, _, _ = select.select([master_fd], [], [], 0.05)
                        if not r2:
                            break
                        try:
                            more = os.read(master_fd, 8192)
                        except OSError:
                            break
                        if not more:
                            break
                        chunks.append(more)
                    break
        if proc.poll() is not None:
            # Drain any final buffered output after process exit.
            while True:
                try:
                    r_end, _, _ = select.select([master_fd], [], [], 0.05)
                except (OSError, ValueError):
                    break
                if not r_end:
                    break
                try:
                    more = os.read(master_fd, 8192)
                except OSError:
                    break
                if not more:
                    break
                chunks.append(more)
            break
    return _strip_ansi(b"".join(chunks).decode("utf-8", errors="replace"))


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise AgyUnavailableError(f"Refusing symlink directory: {path.name}")
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _write_private_file(path: Path, content: str) -> None:
    """Atomically write UTF-8 `content` with mode `0600`, never following symlinks."""
    _ensure_private_dir(path.parent)
    if path.is_symlink():
        path.unlink()
    tmp_name = f".{path.name}.{secrets.token_hex(8)}.tmp"
    tmp_path = path.parent / tmp_name
    fd = os.open(
        str(tmp_path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_settings() -> dict[str, Any]:
    path = settings_file()
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _update_settings(mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    data = read_settings()
    mutator(data)
    _write_private_file(settings_file(), json.dumps(data, indent=2, sort_keys=True) + "\n")
    return data


def agy_version() -> Optional[str]:
    binary = agy_binary()
    if not binary:
        return None
    try:
        proc = _run_agy(
            [binary, "--version"],
            env=build_agy_env(include_gemini_key=False),
            timeout=5.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    first = (proc.stdout or "").strip().splitlines()
    return first[0].strip() if first else None


def installed_plugins() -> list[str]:
    """List installed Antigravity plugin names from `<AGY_HOME>/gemini/config/plugins`."""
    root = plugins_dir()
    if not root.is_dir():
        return []
    names: set[str] = set()
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    for entry in entries:
        manifest = entry / "plugin.json"
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            plugin_name = str(data.get("name") or "").strip() if isinstance(data, dict) else ""
        except (OSError, ValueError):
            plugin_name = ""
        names.add(plugin_name or entry.name)
    return sorted(names)


def check_oauth_connected() -> bool:
    """True when `agy` has an active Google OAuth account session."""
    binary = agy_binary()
    if not binary:
        return False
    try:
        proc = _run_agy(
            [binary, "--settings", '{"modelProvider":""}', "usage", "--json"],
            env=build_agy_env(include_gemini_key=False),
            timeout=USAGE_CHECK_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if proc.returncode != 0:
        return False
    try:
        payload = json.loads((proc.stdout or "").strip())
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("status") == "SUCCESS"


def get_status() -> dict[str, Any]:
    """Current Antigravity CLI installation, plugin, and authentication status.

    Never returns any API key, token, or credential value.
    """
    _prune_expired_oauth_session()
    binary = agy_binary()
    plugins = installed_plugins()
    if not binary:
        return {
            "installed": False,
            "version": None,
            "connected": False,
            "method": None,
            "plugins": plugins,
            "state": "unavailable",
            "ssh_command": SSH_LOGIN_COMMAND,
        }

    version = agy_version()
    settings = read_settings()
    provider = str(settings.get("modelProvider") or "").strip().lower()

    if provider == "gemini":
        if read_stored_gemini_api_key():
            return {
                "installed": True,
                "version": version,
                "connected": True,
                "method": "api_key",
                "plugins": plugins,
                "state": "ok",
                "ssh_command": SSH_LOGIN_COMMAND,
            }
        if (os.environ.get("GEMINI_API_KEY") or "").strip():
            return {
                "installed": True,
                "version": version,
                "connected": True,
                "method": "env_api_key",
                "plugins": plugins,
                "state": "ok",
                "ssh_command": SSH_LOGIN_COMMAND,
            }
        return {
            "installed": True,
            "version": version,
            "connected": False,
            "method": None,
            "plugins": plugins,
            "state": "missing",
            "ssh_command": SSH_LOGIN_COMMAND,
        }

    if check_oauth_connected():
        return {
            "installed": True,
            "version": version,
            "connected": True,
            "method": "oauth",
            "plugins": plugins,
            "state": "ok",
            "ssh_command": SSH_LOGIN_COMMAND,
        }

    return {
        "installed": True,
        "version": version,
        "connected": False,
        "method": None,
        "plugins": plugins,
        "state": "missing",
        "ssh_command": SSH_LOGIN_COMMAND,
    }


# ─── Gemini API key authentication ──────────────────────────────────────────


def validate_gemini_api_key_format(raw_key: str) -> str:
    key = (raw_key or "").strip()
    if not _GEMINI_KEY_RE.fullmatch(key):
        raise AgyAuthError("That doesn't look like a valid Gemini API key.")
    return key


def verify_gemini_api_key(key: str) -> None:
    """Verify a Gemini API key without spending model tokens.

    Sends the key in the `x-goog-api-key` header (never in the URL query string).
    """
    base = (os.environ.get("GOOGLE_GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise AgyUnavailableError("Invalid GOOGLE_GEMINI_BASE_URL configuration.")
    url = f"{base}/v1beta/models?pageSize=1"
    try:
        res = httpx.get(url, headers={"x-goog-api-key": key}, timeout=10.0)
    except httpx.HTTPError as exc:
        raise AgyUnavailableError(f"Could not reach Gemini API to verify key: {type(exc).__name__}") from exc
    if res.status_code in (400, 401, 403):
        raise AgyAuthError("Invalid Gemini API key — verify the key in Google AI Studio.")
    if res.status_code >= 500:
        raise AgyUnavailableError(f"Gemini API returned HTTP {res.status_code} while verifying key.")


def save_gemini_api_key(raw_key: str, *, verify: bool = True) -> dict[str, Any]:
    """Validate, verify, and persist a Gemini API key (`0600`) and enable `modelProvider: "gemini"`."""
    key = validate_gemini_api_key_format(raw_key)
    if verify:
        verify_gemini_api_key(key)
    cleanup_oauth_session()
    _ensure_private_dir(agy_home())
    _write_private_file(api_key_file(), key + "\n")
    _update_settings(lambda d: d.__setitem__("modelProvider", "gemini"))
    return get_status()


# ─── PTY-driven Remote SSH OAuth authentication ─────────────────────────────


@dataclass
class _OAuthPtySession:
    session_id: str
    proc: subprocess.Popen[bytes]
    master_fd: int
    cwd: str
    expires_at: float
    timer: Optional[threading.Timer] = None


_oauth_lock = threading.Lock()
_active_session: Optional[_OAuthPtySession] = None


def _schedule_oauth_expiry(session_id: str, ttl_s: float) -> threading.Timer:
    """Single threading.Timer wrapper that reaps an abandoned OAuth PTY session."""
    timer = threading.Timer(ttl_s, _expire_oauth_session, args=(session_id,))
    timer.daemon = True
    timer.start()
    return timer


def _destroy_session(sess: _OAuthPtySession) -> None:
    if sess.timer is not None:
        sess.timer.cancel()
    _terminate_pty(sess.proc, sess.master_fd)
    shutil.rmtree(sess.cwd, ignore_errors=True)


def _expire_oauth_session(session_id: str) -> None:
    sess_to_kill: Optional[_OAuthPtySession] = None
    with _oauth_lock:
        global _active_session
        if _active_session is not None and _active_session.session_id == session_id:
            sess_to_kill = _active_session
            _active_session = None
    if sess_to_kill is not None:
        _destroy_session(sess_to_kill)


def _prune_expired_oauth_session() -> None:
    sess_to_kill: Optional[_OAuthPtySession] = None
    with _oauth_lock:
        global _active_session
        if _active_session is not None and (
            time.monotonic() >= _active_session.expires_at or _active_session.proc.poll() is not None
        ):
            sess_to_kill = _active_session
            _active_session = None
    if sess_to_kill is not None:
        _destroy_session(sess_to_kill)


def cleanup_oauth_session() -> None:
    """Terminate any active OAuth PTY session immediately."""
    sess_to_kill: Optional[_OAuthPtySession] = None
    with _oauth_lock:
        global _active_session
        if _active_session is not None:
            sess_to_kill = _active_session
            _active_session = None
    if sess_to_kill is not None:
        _destroy_session(sess_to_kill)


atexit.register(cleanup_oauth_session)


def validate_oauth_url(url: str) -> str:
    """Strictly validate that an extracted URL is a Google OAuth authorize URL."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise AgyUnavailableError("Unexpected non-HTTPS OAuth URL from Antigravity CLI.")
    if parts.netloc.lower() != "accounts.google.com":
        raise AgyUnavailableError("Unexpected OAuth host from Antigravity CLI.")
    if not parts.path.startswith("/o/oauth2/"):
        raise AgyUnavailableError("Unexpected OAuth path from Antigravity CLI.")
    qs = parse_qs(parts.query)
    if not (qs.get("client_id") and qs.get("redirect_uri") and qs.get("code_challenge")):
        raise AgyUnavailableError("Incomplete OAuth authorize URL from Antigravity CLI.")
    return url.strip()


def extract_oauth_url(output: str) -> str:
    match = _OAUTH_URL_RE.search(output)
    if not match:
        raise AgyUnavailableError("Antigravity CLI did not print a Google OAuth URL.")
    return validate_oauth_url(match.group(0))


def _validate_auth_code(raw_code: str) -> str:
    code = (raw_code or "").strip()
    if len(code) < 8 or len(code) > 4096:
        raise AgyAuthError("Authorization code must be between 8 and 4096 characters.")
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in code):
        raise AgyAuthError("Authorization code must contain only printable ASCII characters without spaces.")
    return code


def start_oauth_login() -> dict[str, str]:
    """Start a PTY-driven Remote SSH Google OAuth flow in `agy`.

    Returns `{"authorize_url": "https://accounts.google.com/...", "session_id": "..."}`.
    """
    binary = agy_binary()
    if not binary:
        raise AgyUnavailableError("Antigravity CLI (agy) is not installed on this server.")

    with _oauth_lock:
        global _active_session
        if _active_session is not None:
            _destroy_session(_active_session)
            _active_session = None

        cwd = tempfile.mkdtemp(prefix="agy_oauth_")
        proc: Optional[subprocess.Popen[bytes]] = None
        master_fd: Optional[int] = None
        try:
            proc, master_fd = _spawn_agy_pty(
                [binary, "--settings", '{"modelProvider":""}'],
                env=build_agy_env(include_gemini_key=False, ssh_oauth=True),
                cwd=cwd,
            )
            initial = _read_pty_until(
                master_fd,
                proc,
                timeout_s=OAUTH_START_TIMEOUT_S,
                predicate=lambda s: (
                    "Select login method" in s
                    or "accounts.google.com/o/oauth2/" in s
                ),
            )
            if "Select login method" in initial:
                os.write(master_fd, b"\r")
                step2 = _read_pty_until(
                    master_fd,
                    proc,
                    timeout_s=OAUTH_START_TIMEOUT_S,
                    predicate=lambda s: (
                        "accounts.google.com/o/oauth2/" in s
                        and ("authorization code" in s.lower() or "paste it below" in s.lower())
                    ),
                )
                combined = initial + "\n" + step2
            else:
                combined = initial

            if "accounts.google.com/o/oauth2/" not in combined:
                _terminate_pty(proc, master_fd)
                proc = None
                master_fd = None
                shutil.rmtree(cwd, ignore_errors=True)
                if check_oauth_connected():
                    raise AgyAlreadyConnectedError(
                        "Antigravity is already signed in with a Google account. "
                        "Disconnect first to sign in again."
                    )
                raise AgyUnavailableError(
                    "Could not start Antigravity OAuth sign-in from the server CLI. "
                    "You can sign in over SSH or use a Gemini API key."
                )

            authorize_url = extract_oauth_url(combined)
            session_id = secrets.token_urlsafe(24)
            timer = _schedule_oauth_expiry(session_id, OAUTH_SESSION_TTL_S)
            _active_session = _OAuthPtySession(
                session_id=session_id,
                proc=proc,
                master_fd=master_fd,
                cwd=cwd,
                expires_at=time.monotonic() + OAUTH_SESSION_TTL_S,
                timer=timer,
            )
            return {"authorize_url": authorize_url, "session_id": session_id}
        except Exception:
            if _active_session is None or _active_session.proc is not proc:
                _terminate_pty(proc, master_fd)
                shutil.rmtree(cwd, ignore_errors=True)
            raise


def complete_oauth_login(raw_code: str, *, session_id: str) -> dict[str, Any]:
    """Feed the pasted Google OAuth authorization code to the waiting `agy` PTY."""
    code = _validate_auth_code(raw_code)
    sid = (session_id or "").strip()
    if len(sid) < 8:
        raise AgyAuthError("Missing sign-in session ID — start again.")
    _prune_expired_oauth_session()

    with _oauth_lock:
        global _active_session
        sess = _active_session
        if sess is None:
            raise AgyAuthError("No Antigravity sign-in in progress — start again.")
        if not hmac.compare_digest(sid, sess.session_id):
            raise AgyAuthError("That sign-in session is no longer active — start again.")
        _active_session = None
        if sess.timer is not None:
            sess.timer.cancel()

    try:
        try:
            os.write(sess.master_fd, code.encode("utf-8"))
            time.sleep(0.15)
            os.write(sess.master_fd, b"\r")
        except OSError as exc:
            raise AgyAuthError("Sign-in session closed unexpectedly — start again.") from exc

        deadline = time.monotonic() + OAUTH_COMPLETE_TIMEOUT_S
        next_status_check = time.monotonic() + 2.5
        accumulated = ""
        confirmed = False

        while time.monotonic() < deadline:
            chunk_text = _read_pty_until(
                sess.master_fd,
                sess.proc,
                timeout_s=min(1.5, max(0.2, deadline - time.monotonic())),
                predicate=lambda s: any(m in s.lower() for m in _OAUTH_ERROR_MARKERS),
                drain_after_match_s=0.15,
            )
            if chunk_text:
                accumulated += chunk_text
                low = accumulated.lower()
                if any(m in low for m in _OAUTH_ERROR_MARKERS):
                    raise AgyAuthError(
                        "Sign-in failed — the authorization code may be expired or invalid."
                    )
            if time.monotonic() >= next_status_check:
                if check_oauth_connected():
                    confirmed = True
                    break
                next_status_check = time.monotonic() + 1.5
            if sess.proc.poll() is not None:
                break

        if not confirmed:
            confirmed = check_oauth_connected()
        if not confirmed:
            raise AgyAuthError(
                "Sign-in did not complete in time — check the code or try starting again."
            )
    finally:
        _destroy_session(sess)

    # Clear any prior Gemini API key config so OAuth is the active provider.
    _clear_gemini_key_config()
    return get_status()


def _clear_gemini_key_config() -> None:
    key_path = api_key_file()
    if key_path.exists() or key_path.is_symlink():
        try:
            key_path.unlink()
        except OSError:
            pass
    if settings_file().is_file() and not settings_file().is_symlink():
        current = read_settings()
        if "modelProvider" in current:
            _update_settings(lambda d: d.pop("modelProvider", None))


def _logout_oauth_session() -> None:
    """Run `/logout` inside a bounded PTY `agy` session to clear OAuth credentials."""
    binary = agy_binary()
    if not binary:
        return
    cwd = tempfile.mkdtemp(prefix="agy_logout_")
    proc: Optional[subprocess.Popen[bytes]] = None
    master_fd: Optional[int] = None
    try:
        proc, master_fd = _spawn_agy_pty(
            [binary, "--settings", '{"modelProvider":""}'],
            env=build_agy_env(include_gemini_key=False, ssh_oauth=True),
            cwd=cwd,
        )
        # Wait briefly for TUI startup, then issue /logout.
        _read_pty_until(master_fd, proc, timeout_s=3.5)
        if proc.poll() is None:
            try:
                os.write(master_fd, b"/logout\r")
            except OSError:
                pass
            _read_pty_until(
                master_fd,
                proc,
                timeout_s=5.0,
                predicate=lambda s: "select login method" in s.lower() or "logged out" in s.lower(),
            )
    except OSError:
        pass
    finally:
        _terminate_pty(proc, master_fd)
        shutil.rmtree(cwd, ignore_errors=True)


def disconnect() -> dict[str, Any]:
    """Disconnect Antigravity: stop any pending OAuth PTY, remove stored key,
    revert `modelProvider`, and log out any active OAuth session."""
    cleanup_oauth_session()
    _clear_gemini_key_config()
    if check_oauth_connected():
        _logout_oauth_session()
    return get_status()


def test_connection() -> dict[str, Any]:
    """Run a quick non-destructive `agy --print` verification prompt."""
    status = get_status()
    if not status["installed"]:
        return {"ok": False, "detail": "Antigravity CLI (agy) is not installed on this server."}
    if not status["connected"]:
        return {"ok": False, "detail": "Antigravity is not connected yet."}
    binary = agy_binary()
    if not binary:
        return {"ok": False, "detail": "Antigravity CLI (agy) is not installed on this server."}

    with tempfile.TemporaryDirectory(prefix="agy_test_") as tmp_cwd:
        try:
            proc = _run_agy(
                [
                    binary,
                    "--output-format",
                    "text",
                    "--print-timeout",
                    f"{TEST_PRINT_TIMEOUT_S}s",
                    "--print=Reply with OK",
                ],
                env=build_agy_env(include_gemini_key=True, ssh_oauth=False),
                timeout=TEST_PRINT_TIMEOUT_S + 5.0,
                cwd=tmp_cwd,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "detail": "Antigravity check timed out."}
        except OSError as exc:
            return {"ok": False, "detail": _scrub_output(f"Could not launch agy: {type(exc).__name__}")}

    stdout = _scrub_output((proc.stdout or "").strip())
    stderr = _scrub_output((proc.stderr or "").strip())
    if proc.returncode == 0 and stdout:
        return {"ok": True, "detail": stdout[:200]}
    detail = stderr or stdout or f"agy exited with status {proc.returncode}"
    return {"ok": False, "detail": detail[:300]}
