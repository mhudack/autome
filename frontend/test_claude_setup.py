#!/usr/bin/env python3
"""The setup wizard's "Connect your AI" step and standalone /claude page (HUD-296).

Static and unit checks over the sources: the step links to /claude (never
/welcome), /claude is a routed page, every setup link goes to a routed path,
MCP grant completes the step (in-app Claude is optional so ChatGPT/Codex users
aren't blocked), the page leads with MCP setup before optional in-app Claude,
and no client credential or hardcoded 'Claude' fallback leaks.

`python frontend/test_claude_setup.py`.
"""

import pathlib
import re
import sys

SRC = pathlib.Path(__file__).resolve().parent / "src"
failures = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


checklist = read("components/dashboard/SetupChecklist.tsx")
routes = read("AppRoutes.tsx")
page = read("pages/ClaudeSetup.tsx")
statuses = read("hooks/useStepStatuses.ts")

links = re.search(r"STEP_LINKS[^=]*=\s*\{(.*?)\n\}", checklist, re.S).group(1)
tos = dict(re.findall(r"(\w+): \{ label: '[^']*', to: '([^']*)'", links))
check("ai step links to /claude", tos.get("ai") == "/claude")
check("no step links to /welcome", "/welcome" not in tos.values())
paths = set(re.findall(r'path="(/[^"]*)"', routes))
for key, to in tos.items():
    p = re.split(r"[?#]", to)[0]
    check(f"{key} link goes to a routed page ({p})", p in paths)
check("/claude is routed", "/claude" in paths)

check("the checklist builds the step from aiSetupStep", "aiSetupStep(" in checklist)
import json, os, subprocess, tempfile
ESBUILD = SRC.parent / "node_modules" / ".bin" / "esbuild"
with tempfile.TemporaryDirectory() as tmp:
    mod = os.path.join(tmp, "m.ts")
    with open(mod, "w") as fh:
        fh.write(read("lib/setupCache.ts"))
        fh.write("\nconsole.log(JSON.stringify([[false,false],[true,false],[false,true],[true,true]].map(([a,b]) => aiSetupStep(a as boolean,b as boolean))))\n")
    built = os.path.join(tmp, "m.js")
    subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs", f"--outfile={built}", "--log-level=error"], check=True)
    out = json.loads(subprocess.run(["node", built], capture_output=True, text=True, check=True).stdout)
check("done as soon as MCP connector is granted (in-app Claude is optional)", [o["state"] for o in out] == ["todo", "todo", "done", "done"])
check("sub-items tick from each half (MCP first, optional in-app Claude second)",
      [[i["done"] for i in o["subitems"]] for o in out] == [[False, False], [False, True], [True, False], [True, True]])
check("sub-items are named", [i["label"] for i in out[0]["subitems"]] == ["Connect your AI app (MCP)", "In-app Claude (optional)"])
check("sign-in ticks from the stored credential", "claude_signed_in: !!claude.data?.connected" in statuses)
check("connector ticks from the OAuth grant", "mcp_granted: !!ai.data?.mcp_granted" in statuses)

check("MCP connector section comes before optional in-app Claude sign-in",
      0 <= page.index('title="Add Autome to your AI app (MCP)"') < page.index('title="Optional: In-app AI with Claude"'))
setup = (SRC / "components/onboarding/McpSetup.tsx").read_text()
check("connected state falls back to 'your AI' (never hardcoded Claude) and uses the shared setup block",
      "Connected to {clients.length > 0 ? clientNames(clients) : 'your AI'}" in page and "<McpSetup" in page)
check("setup block has Claude, Claude Code, ChatGPT, and Codex tabs and both help links",
      all(t in setup for t in ("'Claude'", "'Claude Code'", "'ChatGPT'", "'Codex'"))
      and "support.claude.com" in setup and "developers.openai.com" in setup)
check("setup block says no keys or secrets needed", "No keys or secrets needed." in setup)
# HUD-299: no screen asks for or shows a connector credential.
for rel in ("components/onboarding/McpSetup.tsx", "components/onboarding/ConnectAI.tsx",
            "pages/ClaudeSetup.tsx", "pages/Settings.tsx"):
    text = (SRC / rel).read_text()
    check(f"{rel} shows no client credential",
          not re.search(r"Client secret|New credential|your_client_id|Authorization URL|Token URL", text))
check("the page doesn't mention the shared fallback", "shared" not in page.lower())

if failures:
    print(f"{len(failures)} failed")
    sys.exit(1)
print("all passed")
