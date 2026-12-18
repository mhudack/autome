#!/usr/bin/env python3
"""Whose Claude answers.

The operator's requests go to the server session (Daniel), which holds his
MCP tools, the filesystem and his credentials. Everyone else's go to their own
Claude, run by scripts/claude-tenant-broker.py as their own uid. Until Oct
2026 there was only the one session, and an invited user's food photo or lab
PDF landed in it — with text in the photo free to instruct a session that had
a shell.

These pin the lines that keep that from coming back:
  * every model call says whose request it is, and nothing defaults to the
    operator;
  * a non-operator never reaches the session;
  * the broker only ever runs as a person's own uid, with an environment that
    carries no secret, and with no built-in tools.
"""

import asyncio
import importlib.util
import inspect
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

failures: list[str] = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


def _broker():
    path = os.path.join(ROOT, "scripts", "claude-tenant-broker.py")
    spec = importlib.util.spec_from_file_location("tenant_broker", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ─── Every call names its person ──────────────────────────────────────


def test_user_id_is_required_and_has_no_default():
    from backend.services import claude_channel as cc
    for fn in (cc.ask_claude,):
        p = inspect.signature(fn).parameters.get("user_id")
        check(f"{fn.__name__} takes user_id", p is not None)
        if p is not None:
            check(f"{fn.__name__}'s user_id has no default", p.default is inspect.Parameter.empty)
            check(f"{fn.__name__}'s user_id is keyword-only", p.kind is inspect.Parameter.KEYWORD_ONLY)


def test_every_call_site_passes_user_id():
    """A call missing user_id would fail at runtime anyway — this finds it
    before a person does."""
    pat = re.compile(r"\b(ask_claude)\(")
    for base in ("backend", "mcp_server", "scripts"):
        for dirpath, _, files in os.walk(os.path.join(ROOT, base)):
            for f in files:
                if not f.endswith(".py") or f.startswith("test_"):
                    continue
                path = os.path.join(dirpath, f)
                src = open(path, encoding="utf-8").read()
                for m in pat.finditer(src):
                    line_start = src.rfind("\n", 0, m.start()) + 1
                    if src[line_start:m.start()].lstrip().startswith(("def ", "async def ")):
                        continue
                    # The call's own argument list: up to the matching paren.
                    depth, i = 0, m.end() - 1
                    while i < len(src):
                        depth += {"(": 1, ")": -1}.get(src[i], 0)
                        if depth == 0:
                            break
                        i += 1
                    call = src[m.start():i + 1]
                    rel = os.path.relpath(path, ROOT)
                    check(f"{rel}:{src.count(chr(10), 0, m.start()) + 1} passes user_id",
                          "user_id" in call, call[:120])


def test_only_the_channel_reaches_the_session():
    for dirpath, _, files in os.walk(os.path.join(ROOT, "backend")):
        for f in files:
            if f.endswith(".py") and not f.startswith("test_") and f != "claude_channel.py":
                src = open(os.path.join(dirpath, f), encoding="utf-8").read()
                check(f"{f} doesn't call the session directly", "_ask_session" not in src)


# ─── Routing ──────────────────────────────────────────────────────────


def _route(operator: bool):
    from backend.services import claude_channel as cc
    from backend.services import claude_tenants as ct
    calls = {"session": 0, "tenant": []}

    async def fake_session(prompt, **kw):
        calls["session"] += 1
        return "from-session"

    async def fake_tenant(user_id, content, **kw):
        calls["tenant"].append((user_id, content))
        return "from-tenant"

    saved = (cc._ask_session, ct.run, cc.is_operator_user)
    cc._ask_session = fake_session
    ct.run = fake_tenant
    cc.is_operator_user = lambda uid: operator
    try:
        out = asyncio.run(cc.ask_claude("hello", user_id=42))
    finally:
        cc._ask_session, ct.run, cc.is_operator_user = saved
    return out, calls


def test_a_non_operator_never_reaches_the_session():
    out, calls = _route(operator=False)
    check("went to their own Claude", out == "from-tenant" and calls["session"] == 0)
    check("as themselves", calls["tenant"] and calls["tenant"][0][0] == 42)


def test_the_operator_still_uses_the_session():
    out, calls = _route(operator=True)
    check("operator goes to the session", out == "from-session" and not calls["tenant"])


def test_no_user_is_refused():
    from backend.services import claude_channel as cc
    try:
        asyncio.run(cc.ask_claude("x", user_id=None))
        check("a call with no user is refused", False)
    except ValueError:
        check("a call with no user is refused", True)


# ─── The broker ───────────────────────────────────────────────────────


def test_the_broker_only_runs_as_a_persons_own_uid():
    b = _broker()
    check("user 1 is uid 200001", b.uid_for(1) == 200_001)
    for bad in (0, -1, 100_000, True, "1", 1.0, None):
        try:
            b.uid_for(bad)
            check(f"refuses user_id {bad!r}", False)
        except ValueError:
            check(f"refuses user_id {bad!r}", True)


def test_the_child_environment_carries_no_secret():
    b = _broker()
    os.environ["DATABASE_URL"] = "postgresql://secret@db/x"
    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-operator"
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = "operator-token"
    import tempfile
    b.TENANT_ROOT = __import__("pathlib").Path(tempfile.mkdtemp())
    b.FALLBACK_TOKEN = ""
    env = b._child_env(7)
    check("no DATABASE_URL", "DATABASE_URL" not in env)
    check("not the operator's API key", env.get("ANTHROPIC_API_KEY") != "sk-ant-operator")
    check("no OAuth token from the server", "CLAUDE_CODE_OAUTH_TOKEN" not in env)
    check("their own config dir", env["CLAUDE_CONFIG_DIR"].endswith("/7/.claude"))

    # Fallback on, nobody's own login: the shared token, and still only that.
    b.FALLBACK_TOKEN = "fallback-token"
    env = b._child_env(7)
    check("fallback: the shared inference token", env.get("CLAUDE_CODE_OAUTH_TOKEN") == "fallback-token")
    check("fallback: still their own config dir", env["CLAUDE_CONFIG_DIR"].endswith("/7/.claude"))
    check("fallback: still no DATABASE_URL", "DATABASE_URL" not in env)
    check("fallback: status says shared", b.op_status({"user_id": 7})["method"] == "shared")

    # Their own login wins over the fallback.
    home = b.home_for(7); (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "a", "refreshToken": "r", "expiresAt": 9999999999999}}')
    env = b._child_env(7)
    check("own login: no shared token", "CLAUDE_CODE_OAUTH_TOKEN" not in env)
    check("own login: status says claude_ai", b.op_status({"user_id": 7})["method"] == "claude_ai")
    b.FALLBACK_TOKEN = ""


def test_the_broker_gives_no_built_in_tools():
    src = open(os.path.join(ROOT, "scripts", "claude-tenant-broker.py"), encoding="utf-8").read()
    check("--tools is empty", '"--tools", ""' in src)
    check("only the configured MCP server", "--strict-mcp-config" in src)
    check("only the autome tools are allowed", '"--allowedTools", "mcp__autome"' in src)
    check("drops to the person's uid", "os.setuid(uid)" in src and "os.setgroups([])" in src)


def test_their_claude_is_pointed_at_the_real_mcp_endpoint():
    """It shipped pointing at /mcp while the router lives at /api/mcp, so a
    person's Claude would have started with no tools and said so politely."""
    from backend.services import claude_tenants as ct
    src = open(os.path.join(ROOT, "backend", "routers", "mcp.py"), encoding="utf-8").read()
    prefix = re.search(r'APIRouter\(prefix="([^"]+)"', src).group(1)
    check("MCP_URL path is the MCP router's prefix", ct.MCP_URL.endswith(prefix), f"{ct.MCP_URL} vs {prefix}")


def test_the_volume_is_closed_to_them():
    src = open(os.path.join(ROOT, "scripts", "start.sh"), encoding="utf-8").read()
    check("no blanket chown -R of /data", "chown -R daniel:daniel /data\n" not in src)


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
