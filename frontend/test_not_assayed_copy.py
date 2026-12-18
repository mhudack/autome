#!/usr/bin/env python3
"""A position a genotyping chip doesn't read is "Not tested by your chip" —
never "not carried", "normal" or "no pathogenic variants" (HUD-29, spec §5).

Static checks over the source (the MCP side is
mcp_server/test_array_genome_tools.py):

  * no rendered string anywhere says "not carried" or "no pathogenic
    variants" (comments are allowed to name the rule);
  * near every `not_assayed` branch, "normal" is never rendered, and the
    branch renders the fixed wording (NotTested / NOT_TESTED /
    notAssayedSentence);
  * the fixed wording itself is what spec §4.9 says.

`python frontend/test_not_assayed_copy.py`.
"""

import pathlib
import re
import sys

SRC = pathlib.Path(__file__).resolve().parent / "src"
WINDOW = 8
failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def strip_comments(text: str) -> str:
    """Blank out /* */, {/* */} and // comments, keeping line numbers."""
    def blank(m):
        return re.sub(r"[^\n]", " ", m.group(0))
    text = re.sub(r"/\*.*?\*/", blank, text, flags=re.S)
    return re.sub(r"(?m)(^|[^:'\"`])//[^\n]*", lambda m: m.group(1) + " " * (len(m.group(0)) - len(m.group(1))), text)


def sources():
    for p in sorted(SRC.rglob("*")):
        if p.suffix in (".ts", ".tsx") and p.is_file():
            yield p, strip_comments(p.read_text())


def test_no_banned_phrase_is_rendered():
    hits = []
    for p, code in sources():
        for n, line in enumerate(code.splitlines(), 1):
            if re.search(r"not carried|no pathogenic variants", line, re.I):
                hits.append(f"{p.relative_to(SRC)}:{n}")
    check("no 'not carried' / 'no pathogenic variants' in rendered code", not hits, ", ".join(hits))


def test_not_assayed_branches_use_the_fixed_wording():
    bad_normal, no_wording, seen = [], [], 0
    for p, code in sources():
        lines = code.splitlines()
        for i, line in enumerate(lines):
            # Type declarations name the status; they render nothing.
            if "not_assayed" not in line or p.name == "useGenomeSource.ts" or "types" in p.parts:
                continue
            seen += 1
            window = "\n".join(lines[max(0, i - WINDOW):i + WINDOW + 1])
            if re.search(r"['\"`>][^'\"`<]*\bnormal\b", window, re.I):
                bad_normal.append(f"{p.relative_to(SRC)}:{i + 1}")
            if not re.search(r"NotTested|NOT_TESTED|notAssayedSentence|Not tested by your chip|not assayed",
                             window, re.I):
                no_wording.append(f"{p.relative_to(SRC)}:{i + 1}")
    check("the frontend handles not_assayed somewhere", seen > 0)
    check("'normal' is never rendered beside a not_assayed branch", not bad_normal, ", ".join(bad_normal))
    check("every not_assayed branch renders the fixed wording", not no_wording, ", ".join(no_wording))


def test_fixed_wording():
    hook = (SRC / "hooks" / "useGenomeSource.ts").read_text()
    check("NOT_TESTED is the spec's wording", "NOT_TESTED = 'Not tested by your chip'" in hook)
    check("the chip-row label", "'Array genotype · not clinically confirmed'" in hook)
    check("the unconfirmed-calls header", "Unconfirmed chip calls. Rare-variant calls from genotyping chips "
                                          "require confirmation by sequencing." in hook)
    comp = (SRC / "components" / "genome" / "CoverageLabel.tsx").read_text()
    check("NotTested renders the fixed wording", "Not tested by your chip" in comp)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: " + ", ".join(failures))
        sys.exit(1)
    print("\033[32mall passed\033[0m")
