#!/usr/bin/env python3
"""HUD-367: lib/backLink.ts, run in node through the esbuild vite ships.

Router state is untrusted, so readBackLink must refuse anything a browser
would resolve to another host, and every malformed shape falls back. The
path builders keep the query and never stack `tab` / `highlight`.

`python frontend/test_back_link.py`.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
failures = []

FALLBACK = {"to": "/dna", "label": "DNA"}


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {detail}'}")
    if not cond:
        failures.append(name)


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "bl.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/lib/backLink.ts"), "--bundle",
                        "--format=esm", "--platform=node", "--log-level=error",
                        f"--outfile={mod}"], check=True, cwd=FRONTEND)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def read_all(states):
    """readBackLink over each state (given as a JS expression)."""
    exprs = ", ".join(states)
    return run_js(f"const fb = {json.dumps(FALLBACK)};\n"
                  f"console.log(JSON.stringify([{exprs}].map((s) => m.readBackLink(s, fb))))")


def test_valid_state():
    r = read_all(['{ backTo: "/dna?tab=insights&highlight=7", backLabel: "Insights" }',
                  '{ backTo: "/dna?tab=clinical", backLabel: "Clinical" }'])
    check("valid insight state comes back", r[0] == {"to": "/dna?tab=insights&highlight=7", "label": "Insights"}, r[0])
    check("valid browse state comes back", r[1] == {"to": "/dna?tab=clinical", "label": "Clinical"}, r[1])


def test_unsafe_paths_fall_back():
    cases = {
        "//evil.com": '"//evil.com"',
        "/\\evil.com": '"/\\\\evil.com"',
        "/\\t/evil.com": '"/\\t/evil.com"',
        "/\\n/evil.com": '"/\\n/evil.com"',
        "/\\r/evil.com": '"/\\r/evil.com"',
        "/ /evil.com": '"/ /evil.com"',
        "/\\u0000x": '"/\\u0000x"',
        "/\\u007fx": '"/\\u007fx"',
        "https://x": '"https://x"',
        "javascript:alert(1)": '"javascript:alert(1)"',
        "relative": '"dna"',
        "empty": '""',
    }
    r = read_all([f'{{ backTo: {js}, backLabel: "Insights" }}' for js in cases.values()])
    for name, got in zip(cases, r):
        check(f"path {name} falls back", got == FALLBACK, got)


def test_bad_shapes_fall_back():
    cases = {
        "non-string path": '{ backTo: 42, backLabel: "Insights" }',
        "array path": '{ backTo: ["/dna"], backLabel: "Insights" }',
        "missing path": '{ backLabel: "Insights" }',
        "null state": 'null',
        "undefined state": 'undefined',
        "string state": '"/dna"',
        "number state": '7',
        "array state": '["/dna", "Insights"]',
        "non-string label": '{ backTo: "/dna", backLabel: 7 }',
        "41-char label": '{ backTo: "/dna", backLabel: "x".repeat(41) }',
        "blank label": '{ backTo: "/dna", backLabel: "   " }',
        "empty label": '{ backTo: "/dna", backLabel: "" }',
    }
    r = read_all(list(cases.values()))
    for name, got in zip(cases, r):
        check(f"{name} falls back", got == FALLBACK, got)


def test_label_rules():
    r = read_all(['{ backTo: "/dna", backLabel: "  SNPedia  " }',
                  '{ backTo: "/dna", backLabel: "x".repeat(40) }'])
    check("a padded label comes back trimmed", r[0] == {"to": "/dna", "label": "SNPedia"}, r[0])
    check("a 40-char label is allowed", r[1] == {"to": "/dna", "label": "x" * 40}, r[1])


def test_path_builders():
    r = run_js("console.log(JSON.stringify(["
               "m.pathHere('/dna', '?tab=drugs&drug=warfarin'),"
               "m.pathHere('/dna', ''),"
               "m.citationBackPath('/dna', '?tab=insights&domain=heart&highlight=3', 7),"
               "m.citationBackPath('/dna', '', 7),"
               "m.citationBackPath('/dna', '?domain=heart', 9),"
               "m.backState('/dna?tab=drugs', 'Drugs'),"
               "m.citationBackPath('/dna', '?tab=medications', 11),"
               "m.citationBackPath('/dna', '?tab=medications&tab=other', 11),"
               "m.insightPath('medications', 12),"
               "m.insightPath('brain', 13),"
               "m.citationBackPath('/insights', '?tab=dna&domain=heart&highlight=3', 7),"
               "]))")
    check("pathHere keeps the query", r[0] == "/dna?tab=drugs&drug=warfarin", r[0])
    check("pathHere with no query", r[1] == "/dna", r[1])
    check("citation path replaces tab and highlight", r[2] == "/dna?tab=insights&domain=heart&highlight=7", r[2])
    check("citation path with no query", r[3] == "/dna?tab=insights&highlight=7", r[3])
    check("citation path keeps the domain", r[4] == "/dna?domain=heart&tab=insights&highlight=9", r[4])
    check("backState shape", r[5] == {"backTo": "/dna?tab=drugs", "backLabel": "Drugs"}, r[5])
    check("citation path preserves tab=medications", r[6] == "/dna?tab=medications&highlight=11", r[6])
    check("citation path collapses duplicate tab params", r[7] == "/dna?tab=medications&highlight=11", r[7])
    check("insightPath sends medications to the Medications tab", r[8] == "/dna?tab=medications&highlight=12", r[8])
    check("insightPath sends non-med domains to /insights?tab=dna", r[9] == "/insights?tab=dna&domain=brain&highlight=13", r[9])
    check("citationBackPath on /insights keeps tab=dna", r[10] == "/insights?tab=dna&domain=heart&highlight=7", r[10])
    # Built paths must pass the reader, or the way back silently falls back.
    again = read_all([f'{{ backTo: {json.dumps(p)}, backLabel: "Insights" }}' for p in (r[0], r[2], r[3], r[6], r[8], r[9], r[10])])
    check("built paths are accepted by readBackLink", all(a != FALLBACK for a in again), again)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
