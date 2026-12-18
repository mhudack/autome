#!/usr/bin/env python3
"""The setup checklist's GLP-1 question (HUD-143).

Who is asked and what an answer writes are pure functions in
`src/lib/glp1.ts`; this compiles that file with esbuild and runs them under
node. Then static checks over the checklist for what a function can't carry:
the step sends no analytics event and its id doesn't name GLP-1, the counts
the setup events carry leave it out, yes goes through the same preference
and refresh as the Settings switch, and the fixed wording.

`python frontend/test_setup_glp1.py`.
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


def run(cases, rel="lib/glp1.ts"):
    lib = read(rel)
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(lib)
            fh.write("\nconst out: any = {}\n")
            for name, expr in cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {expr} }} catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-600:]}")
        res = subprocess.run(["node", built], capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError(f"node failed: {res.stderr[-600:]}")
        return json.loads(res.stdout)


def test_who_is_asked():
    print("\ntest_who_is_asked")
    out = run({
        "loading": "glp1SetupQuestionShown(undefined, false) === undefined",
        "null_prefs": "glp1SetupQuestionShown(null, false) === undefined",
        "failed": "glp1SetupQuestionShown(undefined, true) === false",
        "failed_with_stale": "glp1SetupQuestionShown({}, true) === false",
        "fresh": "glp1SetupQuestionShown({ 'glp1.enabled': false }, false) === true",
        "unset": "glp1SetupQuestionShown({}, false) === true",
        "null_values": "glp1SetupQuestionShown({ 'glp1.enabled': null, 'glp1.setup_answered': null }, false) === true",
        "enabled": "glp1SetupQuestionShown({ 'glp1.enabled': true }, false) === false",
        "answered_no": "glp1SetupQuestionShown({ 'glp1.enabled': false, 'glp1.setup_answered': true }, false) === false",
        "answered_then_off": "glp1SetupQuestionShown({ 'glp1.enabled': false, 'glp1.setup_answered': true }, false) === false",
        "truthy_not_true": "glp1SetupQuestionShown({ 'glp1.enabled': 'true', 'glp1.setup_answered': 1 }, false) === true",
        "yes": "JSON.stringify(glp1SetupAnswer(true))",
        "no": "JSON.stringify(glp1SetupAnswer(false))",
    })
    for k in ["loading", "null_prefs", "failed", "failed_with_stale", "fresh", "unset", "null_values",
              "enabled", "answered_no", "answered_then_off", "truthy_not_true"]:
        check(k, out[k] is True, out[k])
    check("yes turns tracking on and records the answer",
          json.loads(out["yes"]) == {"glp1.enabled": True, "glp1.setup_answered": True}, out["yes"])
    check("no only records the answer (tracking stays off)",
          json.loads(out["no"]) == {"glp1.setup_answered": True}, out["no"])


def step_block(code):
    i = code.index("if (askGlp1)")
    return code[i:code.index("return steps", i)]


def test_no_glp1_in_analytics():
    print("\ntest_no_glp1_in_analytics")
    code = strip_comments(read("components/dashboard/SetupChecklist.tsx"))
    m = re.search(r"const OPTIONAL_TRACKING_KEY = '([^']+)'", code)
    check("the step has its own constant id", bool(m))
    key = m.group(1) if m else ""
    check("the step id doesn't name GLP-1", not re.search(r"glp|ozempic|wegovy|mounjaro|zepbound|semaglutide|tirzepatide|weight", key, re.I), key)
    block = step_block(code)
    check("the step uses that id", "key: OPTIONAL_TRACKING_KEY" in block)
    check("the step is private", "private: true" in block)
    check("the step itself calls no track(", not re.search(r"\btrack\s*\(", block))
    # Every analytics call in the file, by event.
    events = re.findall(r"\btrack\(\s*'([a-z_]+)'", code)
    check("only the three setup events", sorted(set(events)) == ["setup_completed", "setup_hidden", "setup_step_clicked"], events)
    check("setup_step_clicked sent in one place", events.count("setup_step_clicked") == 1)
    fn = code[code.index("function trackStepClicked("):]
    fn = fn[:fn.index("\n}\n")]
    check("the click event skips a private step", "if (s.private) return" in fn and "track('setup_step_clicked'" in fn)
    render = code[code.index("export function SetupChecklist("):]
    check("both step buttons (a reopen isn't a setup click) go through trackStepClicked",
          render.count("trackStepClicked(s)") == 2 and "track('setup_step_clicked'" not in render)
    dismiss = re.search(r"onClick=\{s\.dismiss\.onClick\}", render)
    check("the No button sends nothing", bool(dismiss))
    check("setup_hidden carries the public counts", "track('setup_hidden', publicCounts(steps))" in render)
    check("setup_completed carries the public counts",
          "const c = publicCounts(live)" in render and "track('setup_completed', { steps_done: c.done, total: c.total })" in render)
    pc = code[code.index("function publicCounts("):]
    pc = pc[:pc.index("\n}\n")]
    check("public counts drop private steps", "steps.filter(s => !s.private)" in pc)
    check("no GLP-1 wording anywhere near track(", not re.search(r"track\([^)]*glp", code, re.I))
    # The preference write sends nothing either (lib/analytics is never imported there).
    hook = strip_comments(read("hooks/useGlp1.ts"))
    check("useGlp1.ts imports no analytics", "lib/analytics" not in hook and not re.search(r"\btrack\s*\(", hook))


def test_yes_is_the_settings_switch():
    print("\ntest_yes_is_the_settings_switch")
    hook = strip_comments(read("hooks/useGlp1.ts"))
    fn = hook[hook.index("export function useAnswerGlp1Setup("):]
    fn = fn[:fn.index("\n}\n")]
    check("one PUT to /api/preferences", "api.put('/api/preferences', { values: glp1SetupAnswer(yes) })" in fn)
    check("refreshes preferences (the card's gate) and drops GLP-1 queries",
          "qc.removeQueries({ queryKey: ['glp1'] })" in fn and "qc.invalidateQueries({ queryKey: ['preferences'] })" in fn)
    sw = hook[hook.index("export function useSetGlp1Enabled("):]
    sw = sw[:sw.index("\n}\n")]
    check("the Settings switch refreshes the same way",
          "qc.removeQueries({ queryKey: ['glp1'] })" in sw and "qc.invalidateQueries({ queryKey: ['preferences'] })" in sw)
    hook_enabled = strip_comments(read("hooks/useGlp1Enabled.ts"))
    check("the card's gate reads the preferences query",
          "const prefs = usePreferences()" in hook_enabled and "prefs.data[GLP1_PREF_KEY] === true" in hook_enabled)
    tides = strip_comments(read("hooks/useTides.ts"))
    check("usePreferences is keyed ['preferences']", "queryKey: ['preferences']" in tides)
    code = strip_comments(read("components/dashboard/SetupChecklist.tsx"))
    block = step_block(code)
    check("Yes answers true", "answerGlp1.mutate(true)" in block)
    check("No answers false", "answerGlp1.mutate(false)" in block)
    check("checklist waits for the preferences", "askGlp1 === undefined) return null" in code)


def test_fixed_copy():
    print("\ntest_fixed_copy")
    code = read("components/dashboard/SetupChecklist.tsx")
    block = step_block(strip_comments(code))
    check("title", "title: 'Track a GLP-1 medicine?'" in block)
    check("body", "body: 'Log doses, injection sites if you inject, and side effects. Change it any time in Settings.'" in block)
    check("Yes", "label: 'Yes'" in block)
    check("No", "label: 'No'" in block)
    check("no weight or health assumption in the copy",
          not re.search(r"weight|lose|diabet|obes|health", block, re.I))
    check("en-US", "en-GB" not in code and not re.search(r"colour|labelled|behaviour", code, re.I))
    theme = (ROOT.parent / "THEME.md").read_text()
    check("THEME.md documents the setup question", "A setup question is a step with two answers" in theme)


def test_private_steps_are_not_cached():
    print("\ntest_private_steps_are_not_cached")
    steps = ("[{ key: 'oura', title: 'Connect Oura', body: 'b', state: 'in_progress', status: 'Connecting to Oura…', note: 'n', panel: {},"
             " action: { label: 'Connect', to: '/oura', onClick: () => 1 } },"
             " { key: 'optional_tracking', title: 'Track a GLP-1 medicine?', body: 'b', state: 'todo',"
             " private: true, busy: true, action: { label: 'Yes', to: '/settings#dashboard', onClick: () => 1 },"
             " dismiss: { label: 'No', onClick: () => 1 } }]")
    old = json.dumps(json.dumps([{"key": "food", "state": "done"},
                                 {"key": "optional_tracking", "private": True, "title": "Track a GLP-1 medicine?"}]))
    out = run({
        "ser": f"serializeSetupSteps({steps})",
        "parse_old": f"JSON.stringify(parseSetupSteps({old}))",
        "parse_null": "parseSetupSteps(null) === null",
        "parse_bad": "parseSetupSteps('{nope') === null",
        "parse_obj": "parseSetupSteps('{\"a\":1}') === null",
    }, rel="lib/setupCache.ts")
    ser = out["ser"]
    check("serializer output is JSON", isinstance(ser, str) and ser.startswith("["), ser)
    kept = json.loads(ser) if isinstance(ser, str) and ser.startswith("[") else []
    check("the private step isn't written", [k["key"] for k in kept] == ["oura"], ser)
    check("nothing GLP-1 reaches the cache", "GLP" not in ser and "glp" not in ser.lower() and "optional_tracking" not in ser, ser)
    check("notes, live status, panels, in_progress state, and handlers aren't kept",
          bool(kept) and "note" not in kept[0] and "status" not in kept[0] and "panel" not in kept[0]
          and kept[0]["state"] == "todo" and kept[0]["action"] == {"label": "Connect", "to": "/oura"}, ser)
    parsed = json.loads(out["parse_old"]) if isinstance(out["parse_old"], str) else None
    check("an older cache's private step is dropped on read",
          parsed == [{"key": "food", "state": "done"}], out["parse_old"])
    for k in ["parse_null", "parse_bad", "parse_obj"]:
        check(k, out[k] is True, out[k])
    code = strip_comments(read("components/dashboard/SetupChecklist.tsx"))
    check("the checklist writes through serializeSetupSteps",
          "const liveJson = live ? serializeSetupSteps(live) : null" in code and "JSON.stringify(" not in code)
    check("the checklist reads through parseSetupSteps",
          "parseSetupSteps<Step>(localStorage.getItem(CACHE_KEY))" in code and "JSON.parse(" not in code)


def test_buttons():
    print("\ntest_buttons")
    code = strip_comments(read("components/dashboard/SetupChecklist.tsx"))
    m = re.search(r"const STEP_DISMISS_CLS =\s*'([^']+)'", code)
    cls = m.group(1).split() if m else []
    check("No has a tap target", "px-1" in cls and "py-1.5" in cls, cls)
    check("No is neutral-500, not Hide's 400", "text-neutral-500" in cls and "text-neutral-400" not in cls, cls)
    check("busy is half opacity", "const BUSY_CLS = ' opacity-50 pointer-events-none'" in code)
    check("both buttons disable and set aria-busy while saving",
          code.count("disabled={s.busy} aria-busy={s.busy || undefined}") == 2
          and code.count("${s.busy ? BUSY_CLS : ''}") == 2)
    check("the step is busy while the answer saves",
          "const busy = answerGlp1.isPending" in step_block(code) and "busy,\n" in step_block(code))


def main():
    if not ESBUILD.exists():
        print("  \033[33mNOT RUN\033[0m  needs frontend/node_modules (npm ci)")
        return 1
    test_who_is_asked()
    test_no_glp1_in_analytics()
    test_yes_is_the_settings_switch()
    test_fixed_copy()
    test_private_steps_are_not_cached()
    test_buttons()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
