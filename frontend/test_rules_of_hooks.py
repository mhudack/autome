"""The rules-of-hooks lint (HUD-372) catches what it's there for.

scripts/test.sh runs `eslint src` as its own step; this pins that the config
still flags a conditional hook and a hook after an early return, and passes a
well-formed component, so the step can't quietly turn into a no-op.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ESLINT = os.path.join(HERE, "node_modules", ".bin", "eslint")

BAD_CONDITIONAL = "import {useState} from 'react'\nexport function A({x}:{x:boolean}){ if (x) { useState(0) } return null }\n"
BAD_EARLY_RETURN = "import {useState} from 'react'\nexport function A({x}:{x:boolean}){ if (x) return null\n const [a] = useState(0); return <b>{a}</b> }\n"
GOOD = "import {useState} from 'react'\nexport function A({x}:{x:boolean}){ const [a] = useState(0); if (x) return null; return <b>{a}</b> }\n"


def lint(code):
    p = subprocess.run([ESLINT, "--quiet", "--stdin", "--stdin-filename", "src/probe.tsx"],
                       cwd=HERE, input=code, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def _run():
    if not os.path.exists(ESLINT):
        print("FAIL: eslint is not installed (npm ci in frontend/)")
        return 1
    failures = []
    for name, code, want in (("conditional", BAD_CONDITIONAL, 1), ("early return", BAD_EARLY_RETURN, 1), ("well-formed", GOOD, 0)):
        rc, out = lint(code)
        if rc != want or (want and "rules-of-hooks" not in out):
            failures.append(f"{name}: exit {rc}, wanted {want}\n{out}")
    if failures:
        print("\n".join(failures))
        return 1
    print("3 passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
