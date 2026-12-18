#!/usr/bin/env python3
"""The dashboard's "Get set up" module is the whole first run (HUD-294).

The rules are pure functions in `src/lib/onboarding.ts`; this bundles that
file with esbuild and runs them under node: the step order, a new person
seeing the question first, nobody already set up being asked it, Connect
your AI counting only an MCP connector, and the example prompts. Then
static checks for what a function can't carry: the welcome screen is gone
and its route redirects, the redirect to it is gone, every result card
ends in a Next button, and hiding is a server preference.

`python frontend/test_setup_flow.py`.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def run(cases):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(f"import * as O from {json.dumps(str(SRC / 'lib' / 'onboarding.ts'))}\n")
            fh.write("const out: any = {}\n")
            for name, expr in cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {expr} }} catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error",
                            "--define:import.meta.env={}"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-600:]}")
        r = subprocess.run(["node", built], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"node failed: {r.stderr[-600:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])


ANSWERS = "{ tracks: ['oura'], ai: null, has_blood_test: false, has_dna_file: false, has_wgs: false }"
KEYS = "(a, s, o) => O.buildSteps(a, s, o).map(x => x.key)"


def run_setup_cache(expr):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "m.ts")
        with open(mod, "w") as fh:
            fh.write(read("lib/setupCache.ts"))
            fh.write(f"\nconsole.log(JSON.stringify({expr}))\n")
        built = os.path.join(tmp, "m.js")
        subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                        f"--outfile={built}", "--log-level=error"], check=True)
        return json.loads(subprocess.run(["node", built], capture_output=True, text=True, check=True).stdout)


def run_wizard(cases):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "w.ts")
        with open(mod, "w") as fh:
            fh.write(f"import * as W from {json.dumps(str(SRC / 'lib' / 'setupWizard.ts'))}\n")
            fh.write("const out: any = {}\n")
            for name, expr in cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {expr} }} catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "w.js")
        subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                        f"--outfile={built}", "--log-level=error"], check=True)
        return json.loads(subprocess.run(["node", built], capture_output=True, text=True, check=True).stdout)


def test_wizard_state_machine():
    print("\ntest_wizard_state_machine")
    pinned = "['blood_test', 'ai', 'genome', 'food']"
    out = run_wizard({
        # Bug #1: blood_test completes on default linear flow (picked === null) -> pins synchronously without jumping away
        "pin_blood_on_null": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'blood_test', state: 'done' }},
                {{ key: 'ai', state: 'todo' }},
            ],
            picked: null,
            finished: false,
            prevActiveKey: 'blood_test',
            prevStates: {{ track: 'done', blood_test: 'todo', ai: 'todo' }},
            pinnedKeys: {pinned},
        }})""",
        # Bug #1b: final required step (ai) completes on default linear flow -> stays holding on ai to show prompts + Finish
        "pin_last_ai_holds": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'ai', state: 'done' }},
                {{ key: 'oura', state: 'todo', optional: true }},
            ],
            picked: null,
            finished: false,
            prevActiveKey: 'ai',
            prevStates: {{ track: 'done', ai: 'todo', oura: 'todo' }},
            pinnedKeys: {pinned},
        }})""",
        # Bug #2: after core done, clicking Next: Oura (or optional pill or /?setup=oura) keeps wizard open
        "step_into_optional_holds": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'ai', state: 'done' }},
                {{ key: 'oura', state: 'todo', optional: true }},
            ],
            picked: 'oura',
            finished: false,
            prevActiveKey: 'ai',
            prevStates: {{ track: 'done', ai: 'done', oura: 'todo' }},
            pinnedKeys: {pinned},
        }})""",
        # Answering GLP-1 removes optional_tracking -> if core is done, holding becomes false and finishes cleanly
        "glp1_disappears_finishes": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'ai', state: 'done' }},
            ],
            picked: 'optional_tracking',
            finished: false,
            prevActiveKey: 'optional_tracking',
            prevStates: {{ track: 'done', ai: 'done', optional_tracking: 'todo' }},
            pinnedKeys: {pinned},
        }})""",
        # Clicking Finish setup drops holding even if previously pinned
        "finish_setup_closes": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'ai', state: 'done' }},
            ],
            picked: null,
            finished: true,
            prevActiveKey: 'ai',
            prevStates: {{ track: 'done', ai: 'done' }},
            pinnedKeys: {pinned},
        }})""",
        # Bug #6: returning from Oura OAuth (in_progress) focuses Oura and holds wizard open even if core is done
        "oauth_in_progress_focuses": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'ai', state: 'done' }},
                {{ key: 'oura', state: 'in_progress', optional: true }},
            ],
            picked: null,
            finished: false,
            prevActiveKey: null,
            prevStates: {{}},
            pinnedKeys: {pinned},
        }})""",
        # Fresh visit with all required done and nothing picked/syncing -> does not hold (renders null)
        "already_done_revisit_hidden": f"""W.resolveWizardState({{
            steps: [
                {{ key: 'track', state: 'done' }},
                {{ key: 'ai', state: 'done' }},
                {{ key: 'oura', state: 'todo', optional: true }},
            ],
            picked: null,
            finished: false,
            prevActiveKey: null,
            prevStates: {{}},
            pinnedKeys: {pinned},
        }})""",
    })
    check("completing blood_test with picked=null pins it synchronously so results don't vanish",
          out["pin_blood_on_null"]["newlyPinned"] == "blood_test"
          and out["pin_blood_on_null"]["activeKey"] == "blood_test", out["pin_blood_on_null"])
    check("completing last required step (ai) with picked=null pins and holds wizard open",
          out["pin_last_ai_holds"]["newlyPinned"] == "ai"
          and out["pin_last_ai_holds"]["activeKey"] == "ai"
          and out["pin_last_ai_holds"]["holding"] is True, out["pin_last_ai_holds"])
    check("stepping into an optional step after core completion keeps wizard open (holding=true)",
          out["step_into_optional_holds"]["activeKey"] == "oura"
          and out["step_into_optional_holds"]["holding"] is True, out["step_into_optional_holds"])
    check("when optional_tracking disappears after answering, wizard exits holding cleanly",
          out["glp1_disappears_finishes"]["effectivePicked"] is None
          and out["glp1_disappears_finishes"]["holding"] is False, out["glp1_disappears_finishes"])
    check("Finish setup closes holding",
          out["finish_setup_closes"]["holding"] is False, out["finish_setup_closes"])
    check("returning from Oura/Withings OAuth (in_progress) selects that step and holds open",
          out["oauth_in_progress_focuses"]["activeKey"] == "oura"
          and out["oauth_in_progress_focuses"]["holding"] is True, out["oauth_in_progress_focuses"])
    check("fresh visit with all required done does not hold open",
          out["already_done_revisit_hidden"]["allRequiredDone"] is True
          and out["already_done_revisit_hidden"]["holding"] is False, out["already_done_revisit_hidden"])


def test_steps():
    print("\ntest_steps")
    out = run({
        "full": f"({KEYS})({ANSWERS}, {{}}, {{}})",
        "wgs": f"({KEYS})({{ tracks: ['oura'], ai: null, has_blood_test: true, has_dna_file: false, has_wgs: true }}, {{}}, {{}})",
        "array": f"({KEYS})({{ tracks: ['nothing'], ai: 'claude', has_blood_test: true, has_dna_file: true, has_wgs: false }}, {{}}, {{}})",
        "new": f"({KEYS})(null, {{}}, {{ asking: true }})",
        "legacy": f"({KEYS})(null, {{}}, {{ asking: false }})",
        "prefilled": f"({KEYS})({ANSWERS}, {{}}, {{ asking: true }})",
        "optional_no_dna": f"O.buildSteps({ANSWERS}, {{}}, {{}}).filter(s => s.optional).map(s => s.key)",
        "optional_wgs": f"O.buildSteps({{ tracks: ['oura'], ai: null, has_blood_test: true, has_dna_file: false, has_wgs: true }}, {{}}, {{}}).filter(s => s.optional).map(s => s.key)",
        "optional_wgs_no_blood": f"O.buildSteps({{ tracks: ['oura'], ai: null, has_blood_test: false, has_dna_file: false, has_wgs: true }}, {{}}, {{}}).filter(s => s.optional).map(s => s.key)",
        "completed_before": f"O.buildSteps({{ tracks: ['oura'], ai: 'claude', has_blood_test: true, has_dna_file: false, has_wgs: true }}, {{ track: true, ai: true }}, {{ completed: true }}).filter(s => !s.optional).map(s => s.key)",
        "next_skips_optional": f"(() => {{ const st = O.buildSteps({{ tracks: ['oura'], ai: null, has_blood_test: false, has_dna_file: false, has_wgs: false }}, {{}}, {{}}); const done: any = {{ track: true, ai: true }}; return O.nextStep(st, done) }})()",
    })
    check("someone who only tracks Oura sees blood test, AI, then optional genome and Oura (no food/mood/diary)",
          out["full"] == ["track", "blood_test", "ai", "genome", "oura"], out["full"])
    check("whole-genome user gets genome FIRST, then blood_test, AI, and optional Oura",
          out["wgs"] == ["track", "genome", "blood_test", "ai", "oura"], out["wgs"])
    check("23andMe/Ancestry user gets genome FIRST, then blood_test and AI",
          out["array"] == ["track", "genome", "blood_test", "ai"], out["array"])
    check("a new person who hasn't answered sees the intake question and AI only (no food/mood/diary)",
          out["new"] == ["track", "ai"], out["new"])
    check("an account from before first run is offered blood test, AI, optional genome and wearables",
          "oura" in out["legacy"] and "withings" in out["legacy"] and "blood_test" in out["legacy"], out["legacy"])
    check("waitlist answers rebuild the list under the open question", "oura" in out["prefilled"], out["prefilled"])
    check("without DNA or blood-test checked, blood_test, genome, and wearables are optional",
          out["optional_no_dna"] == ["blood_test", "genome", "oura"], out["optional_no_dna"])
    check("with WGS and blood_test checked, both are required and only wearables are optional",
          out["optional_wgs"] == ["oura"], out["optional_wgs"])
    check("with WGS checked but no blood_test checked, blood_test stays optional so setup can finish",
          out["optional_wgs_no_blood"] == ["blood_test", "oura"], out["optional_wgs_no_blood"])
    check("an already-completed account doesn't have genome or blood_test resurface as required",
          out["completed_before"] == ["track", "ai"], out["completed_before"])
    check("optional blood_test, genome, and wearables never block done", out["next_skips_optional"] is None, out["next_skips_optional"])


def test_track_answered():
    print("\ntest_track_answered")
    out = run({
        "none": "O.trackAnswered(undefined)",
        "empty": "O.trackAnswered({})",
        "prefilled_only": "O.trackAnswered({ prefilled: true, tracks: ['oura'] })",
        "answered": "O.trackAnswered({ answered: true })",
        "answered_at": "O.trackAnswered({ answered_at: '2026-10-19' })",
        "legacy": "O.trackAnswered({ skipped_at: '2026-10-10' })",
        "finished": "O.trackAnswered({ completed_at: '2026-10-10' })",
    })
    check("a brand-new person hasn't", out["none"] is False and out["empty"] is False)
    check("waitlist answers aren't an answer until confirmed", out["prefilled_only"] is False)
    check("answered counts", out["answered"] is True and out["answered_at"] is True)
    check("everyone who finished or left first run before is set up already",
          out["legacy"] is True and out["finished"] is True)


def test_ai_and_prompts():
    print("\ntest_ai_and_prompts")
    out = run({
        "none": "O.connectedClients(undefined)",
        "in_app_only": "O.connectedClients({ clients: [{ client: 'in_app' }] })",
        "claude": "O.connectedClients({ clients: [{ client: 'in_app' }, { client: 'claude' }] })",
        "names": "O.clientNames(['claude', 'chatgpt'])",
        "other": "O.clientNames(['other'])",
        "labs": "O.examplePrompts(['labs', 'oura'], [{ text: 'A' }, { text: 'B' }, { text: 'C' }])",
        "nolabs": "O.examplePrompts(['oura'], [{ text: 'A' }, { text: 'B' }, { text: 'C' }, { text: 'D' }, { text: 'E' }, { text: 'F' }])",
        "dupe": "O.examplePrompts(['labs'], [{ text: \"What's out of range in my last blood test, and how does it compare with my genetics?\" }, { text: 'B' }])",
        "genome": "O.examplePrompts(['genome', 'oura', 'labs'], [])",
        "fw": "O.examplePrompts(['food', 'workouts'], [])",
        "oura6": "O.examplePrompts(['oura'], [{ text: 'A' }, { text: 'B' }, { text: 'C' }, { text: 'D' }, { text: 'E' }, { text: 'F' }])",
        "empty": "O.examplePrompts([], [])",
    })
    check("only an MCP connector counts as connected", out["none"] == [] and out["in_app_only"] == [] and out["claude"] == ["claude"])
    check("which AI is named", out["names"] == "Claude and ChatGPT" and out["other"] == "your AI")
    check("a blood-test prompt only when a report exists",
          "out of range in my last blood test" in " ".join(out["labs"])
          and not any("blood test" in p for p in out["nolabs"]), out)
    check("starters follow the wedge sources: CPIC DNA, labs vs genetics, sleep",
          out["genome"] == [
              "Check my medications against my CPIC pharmacogenomics.",
              "What's out of range in my last blood test, and how does it compare with my genetics?",
              "How did I sleep last night?",
          ]
          and out["fw"] == ["How is my protein intake this week?", "Summarize my last month of workouts."]
          and out["oura6"] == ["How did I sleep last night?", "A", "B", "C", "D"], out)
    check("five prompts at most, no repeats", len(out["nolabs"]) == 5 and len(out["dupe"]) == 2, out)
    check("always something to copy", len(out["empty"]) == 1)


def test_wiring():
    print("\ntest_wiring")
    check("the welcome page is gone", not (SRC / "pages" / "Welcome.tsx").exists())
    routes = strip_comments(read("AppRoutes.tsx"))
    check("/welcome redirects to the dashboard",
          'path="/welcome" element={<Navigate to="/" replace />}' in routes and "Welcome" not in routes.replace("/welcome", ""))
    dash = strip_comments(read("pages/Dashboard.tsx"))
    check("the dashboard doesn't send anyone to /welcome", "/welcome" not in dash and "needs_onboarding" not in dash)
    for f in ("lib/onboarding.ts", "lib/deviceConnect.ts", "components/dashboard/SetupChecklist.tsx"):
        check(f"{f} doesn't name /welcome as a place", "'/welcome'" not in strip_comments(read(f)))
    hid = strip_comments(read("hooks/useSetupHidden.ts"))
    check("hiding is the server's setup.hidden preference, not localStorage",
          "'setup.hidden'" in hid and "localStorage.setItem" not in hid)
    check("Settings brings it back", "<SetupSection />" in read("pages/Settings.tsx")
          and "useSetupHidden" in read("components/settings/SetupSection.tsx"))
    chk = strip_comments(read("components/dashboard/SetupChecklist.tsx"))
    check("setup is hidden from the module's own link", "Hide setup" in chk and "track('setup_hidden'" in chk)
    check("the module is the first run: question, devices, AI and genome panels",
          all(x in chk for x in ("<TrackQuestion", "<BloodTestFirst", "<ConnectAI", "<GenomeStep", "<GenomeImport")))
    mcp = strip_comments(read("components/onboarding/McpSetup.tsx"))
    conn = strip_comments(read("components/onboarding/ConnectAI.tsx"))
    setup = strip_comments(read("pages/ClaudeSetup.tsx"))
    check("Always allow is one shared sentence: in the Claude steps, and after connecting (HUD-327)",
          "Always allow" in mcp and "{ALWAYS_ALLOW}" in mcp and "{ALWAYS_ALLOW}" in conn and "{ALWAYS_ALLOW}" in setup
          and "ALWAYS_ALLOW" not in mcp.split("tab-chatgpt")[1])
    check("after connecting, Always allow is gated on a grant and not shown to ChatGPT-only people",
          "granted ? (" in conn and conn.index("granted ? (") < conn.index("{ALWAYS_ALLOW}")
          and "clients.includes('claude') || (clients.length === 0 && ai !== 'chatgpt')" in conn
          and "connected ? (" in setup and setup.index("connected ? (") < setup.index("{ALWAYS_ALLOW}")
          and "clients.includes('claude') || (clients.length === 0 && onboarding.data?.ai !== 'chatgpt')" in setup)
    check("Settings and onboarding share the starter questions", "examplePrompts(" in setup and "examplePrompts(" in conn)
    check("a deep link opens a step (?setup=)", "params.get('setup')" in chk)
    nxt = strip_comments(read("components/onboarding/NextStepButton.tsx"))
    check("Next names the step and falls back to Back to dashboard",
          "`Next: ${" in nxt and "Back to dashboard" in nxt)
    check("hiding done in this browser before is carried to the server once",
          "hh.setup-hidden" in read("hooks/useSetupHidden.ts") and "removeItem(LEGACY_KEY)" in hid)
    check("the wizard resolves pinning and holding via setupWizard.ts",
          "resolveWizardState(" in chk and "const { activeKey, activeIdx, holding, newlyPinned } = wiz" in chk and "!holding" in chk)
    check("the setup module is a step-by-step wizard with clickable step strip, Back/Skip/Finish, dark half-ring, and wearable analytics",
          "aria-current={isCurrent ? 'step' : undefined}" in chk
          and "← Back" in chk and "Skip for now →" in chk and "Finish setup" in chk
          and "setPicked(st.key)" in chk
          and "dark:border-r-transparent" in chk
          and "<RunningDot />" in chk
          and "trackStepClicked(base)" in chk)
    check("setup_completed fires only for a visit that started incomplete", "!startedIncomplete.current) return" in chk)
    check("MCP grant completes Connect your AI (in-app Claude is optional); prior activation stays done",
          run_setup_cache("aiSetupStep(false, false, true).state") == "done"
          and run_setup_cache("aiSetupStep(false, false).state") == "todo"
          and run_setup_cache("aiSetupStep(true, false).state") == "todo"
          and run_setup_cache("aiSetupStep(false, true).state") == "done"
          and run_setup_cache("aiSetupStep(true, true).state") == "done"
          and "ai_answered: !!ai.data?.activation?.activated" in strip_comments(read("hooks/useStepStatuses.ts")))
    ai = strip_comments(read("components/onboarding/ConnectAI.tsx"))
    mcp_src = strip_comments(read("components/onboarding/McpSetup.tsx"))
    check("Connect your AI leads with MCP client setup and places optional in-app Claude below",
          "<McpSetup" in ai and "<InAppClaudeOptional" in ai
          and ai.index("<McpSetup") < ai.index("<InAppClaudeOptional")
          and 'label="Server URL" value={url}' in mcp_src
          and "claude mcp add --transport http autome" in mcp_src
          and "codex mcp add autome --url" in mcp_src)
    check("MCP tabs include Claude, Claude Code, ChatGPT, and Codex, support keyboard nav & reactive defaultClient, and wrap prompts",
          all(label in mcp_src for label in ("'Claude'", "'Claude Code'", "'ChatGPT'", "'Codex'"))
          and all(k in mcp_src for k in ("ArrowRight", "ArrowLeft", "Home", "End"))
          and "const client: McpClient = selectedClient ?? preferred" in mcp_src
          and "defaultClient={defaultClient}" in ai
          and "ai === 'chatgpt' ? 'chatgpt' : 'claude'" in ai
          and '<CopyRow label="Prompt" value={p} wrap />' in ai and "wrap = false" in mcp_src)
    nxt_hook = strip_comments(read("hooks/useNextSetupStep.ts"))
    check("the AI step builds from aiSetupStep and useNextSetupStep passes completed",
          "aiSetupStep(" in chk and "aiSetupStep(" in nxt_hook and "completed:" in nxt_hook)
    check("in-app first question is gone from the front end",
          "useAskFirstQuestion" not in strip_comments(read("lib/onboarding.ts")))


def main():
    if not ESBUILD.exists():
        print("  \033[33mNOT RUN\033[0m  needs frontend/node_modules (npm ci)")
        return 1
    test_steps()
    test_wizard_state_machine()
    test_track_answered()
    test_ai_and_prompts()
    test_wiring()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
