"""The model call behind insight generation: the Anthropic API directly,
with a fresh context per request, so batches run in parallel and no
batch pays for the history of the ones before it.

The Claude Code channel remains the fallback (and the path for every
chat-shaped feature): a run through the shared session was 21 sequential
turns, each re-reading the whole session — about 200k cached tokens by
the end — at one to two minutes a turn. Here each batch is one stateless
request of ~35k tokens in, ~4k out, and four run at once.

Selection: `INSIGHTS_BACKEND=api` (default when ANTHROPIC_API_KEY is set)
or `channel`. Model: `INSIGHTS_MODEL`, default Opus 5.5 (Fable while the subscription has Fable usage).
"""

from __future__ import annotations

import logging
import os
import time
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
MAX_OUTPUT_TOKENS = 8_000


CLI_WORKDIR = os.getenv("INSIGHTS_CLI_WORKDIR", "/data/tmp/insights-cli")


def _cli_available() -> bool:
    import shutil
    return shutil.which("claude") is not None


def backend() -> str:
    """`api` with an API key, else `cli` (a headless `claude -p` per batch on
    the same claude.ai login the session uses — stateless, so batches run
    in parallel), else the shared session channel. INSIGHTS_BACKEND forces
    one."""
    forced = (os.getenv("INSIGHTS_BACKEND") or "").strip().lower()
    if forced in ("api", "cli", "channel"):
        return forced
    if os.getenv("ANTHROPIC_API_KEY"):
        return "api"
    if _cli_available():
        return "cli"
    return "channel"


def ask_cli(prompt: str, *, system: Optional[str] = None, timeout_s: float = 300.0) -> str:
    """One headless Claude Code run: a fresh context, no tools, the reply
    as text. Runs in an empty working directory so no CLAUDE.md or
    project memory is loaded — the prompt is the whole context."""
    import subprocess
    os.makedirs(CLI_WORKDIR, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")}
    # Disable built-in tools, MCP servers and shared settings for batch runs.
    # JSON output: the reply text plus the run's token counts, which cost
    # accounting records (HUD-38). Nothing from stdout ever goes into an
    # error or a log line: it is the model's reply, and an insights prompt
    # carries someone's genome. Errors name the exit code, a fixed label for
    # the CLI's error subtype, and the tail of stderr (the CLI's own output).
    # Avoid saving sensitive prompts in CLI session transcripts.
    cmd = ["claude", "-p", "--no-session-persistence", "--model", model_name(), "--output-format", "json",
           "--tools", "", "--strict-mcp-config", "--setting-sources", ""]
    if system:
        cmd += ["--append-system-prompt", system]
    started = time.monotonic()
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout_s,
                          cwd=CLI_WORKDIR, env=env)
    elapsed = time.monotonic() - started
    envelope = _json_envelope(proc.stdout)
    if proc.returncode != 0:
        _record("cli", False, elapsed, envelope)
        raise RuntimeError(f"claude -p exited {proc.returncode}"
                           f"{_subtype_label(envelope)}{_stderr_tail(proc)}")
    if envelope is None:
        _record("cli", False, elapsed)
        raise RuntimeError(f"claude -p printed no JSON result{_stderr_tail(proc)}")
    if envelope.get("is_error"):
        _record("cli", False, elapsed, envelope)
        raise RuntimeError(f"claude -p returned an error{_subtype_label(envelope)}{_stderr_tail(proc)}")
    text = str(envelope.get("result") or "")
    _record("cli", bool(text.strip()), elapsed, envelope)
    if not text.strip():
        raise RuntimeError("empty reply from claude -p")
    return text


def _json_envelope(stdout: Optional[str]) -> Optional[dict]:
    """The `--output-format json` result object: the last non-empty line of
    stdout, parsed. None when that line isn't a result object."""
    import json
    lines = [l for l in (stdout or "").splitlines() if l.strip()]
    if not lines:
        return None
    try:
        obj = json.loads(lines[-1])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and obj.get("type") == "result" else None


# The CLI's result subtypes, as fixed words for an error message. Anything
# else is "other": the subtype string itself is never echoed.
_SUBTYPE_LABELS = {
    "success": "success",
    "error_max_turns": "max turns reached",
    "error_during_execution": "error during execution",
    "error_max_budget_usd": "budget reached",
}


def _subtype_label(envelope: Optional[dict]) -> str:
    if envelope is None:
        return ""
    return f" ({_SUBTYPE_LABELS.get(str(envelope.get('subtype') or ''), 'other')})"


def _stderr_tail(proc) -> str:
    tail = (proc.stderr or "").strip()[-400:]
    return f": {tail}" if tail else ""


def _record(path: str, ok: bool, elapsed_s: float, envelope: Optional[dict] = None,
            api_usage=None) -> None:
    """One `ai` usage event for an insights request, on the server's own
    credentials (API key or the subscription login). The person and feature
    come from usage.acting_for(), which dna_insights._ask sets. Never raises."""
    try:
        from . import usage
        meta = {"path": path, "billing": "server", "ok": ok, "model": model_name(),
                "wall_ms": int(max(0.0, elapsed_s) * 1000)}
        if envelope is not None:
            meta.update(usage.ai_meta_from_result(envelope))
        if api_usage is not None:
            cc = getattr(api_usage, "cache_creation", None)
            meta.update({
                "input_tokens": getattr(api_usage, "input_tokens", None),
                "output_tokens": getattr(api_usage, "output_tokens", None),
                "cache_read_tokens": getattr(api_usage, "cache_read_input_tokens", None),
                "cache_write_tokens": getattr(api_usage, "cache_creation_input_tokens", None),
                "cache_write_1h_tokens": getattr(cc, "ephemeral_1h_input_tokens", None),
            })
        usage.record(None, "ai", 1, meta=meta)
    except Exception:  # noqa: BLE001
        pass


def model_name() -> str:
    return os.getenv("INSIGHTS_MODEL") or DEFAULT_MODEL


def parallelism() -> int:
    try:
        return max(1, int(os.getenv("INSIGHTS_PARALLEL", "4")))
    except ValueError:
        return 4


def ask_model(prompt: str, *, system: Optional[str] = None, timeout_s: float = 300.0,
              max_tokens: int = MAX_OUTPUT_TOKENS) -> str:
    """One stateless request; the text of the reply."""
    if backend() == "cli":
        return ask_cli(prompt, system=system, timeout_s=timeout_s)
    import anthropic
    client = anthropic.Anthropic(timeout=timeout_s, max_retries=2)
    started = time.monotonic()
    try:
        msg = client.messages.create(
            model=model_name(),
            max_tokens=max_tokens,
            system=system or "",
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception:
        _record("api", False, time.monotonic() - started)
        raise
    parts = [getattr(block, "text", "") for block in msg.content]
    text = "".join(p for p in parts if p)
    _record("api", bool(text.strip()), time.monotonic() - started,
            api_usage=getattr(msg, "usage", None))
    if not text.strip():
        raise RuntimeError("empty reply from the model")
    return text
