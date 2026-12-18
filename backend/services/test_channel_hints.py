#!/usr/bin/env python3
"""No hint sent over the Claude channel may forbid tools.

The channel's reply mechanism IS a tool. A session told not to use tools obeys
— it writes the answer as ordinary text in its own transcript, where nothing
on this side can ever see it, and the caller waits out its whole timeout for a
reply that was already written somewhere unreachable.

This is not a theoretical reading of the prompt. `_ask` has carried the
warning in its docstring since the channel's first week, and on Sep 8 2026 the
narrative hint said "do not use any tools except the reply tool" anyway. The
prompt arrived at 18:23:16; at 18:23:49 the session wrote 1,932 characters of
finished narrative into its transcript and stopped. Seven minutes later the
run recorded "no narrative this time". The story existed the whole time.

The exception clause is what makes this so easy to write: "except the reply
tool" reads like it solves the problem. It does not — the prohibition is what
lands. So the rule is phrase-level, not intent-level: don't write the words.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Where prompts and hints are written. Add a file here rather than relaxing
# the rule if a new one appears.
SOURCES = [
    os.path.join(ROOT, "services", "life_insights.py"),
    os.path.join(ROOT, "services", "claude_channel.py"),
    os.path.join(ROOT, "services", "dna_insights.py"),
]

# Matched against any string literal in those files. Each is a way of saying
# the one thing that breaks the channel.
FORBIDDEN = [
    re.compile(r"(do not|don't|never)\s+use\s+(any\s+)?tools", re.I),
    re.compile(r"without\s+(using\s+)?(any\s+)?tools", re.I),
    re.compile(r"no\s+tool\s+use", re.I),
    re.compile(r"(do not|don't)\s+call\s+(any\s+)?tools", re.I),
]

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def _hints(path):
    """The strings that actually go over the wire, with a name for each.

    Not every string in the file: `_ask`'s own docstring quotes the forbidden
    phrase in order to warn about it, and a test that fails on the warning is
    a test that gets deleted. So this collects only what is sent — the _HINT
    and _PROMPT constants, and anything passed as a `hint=` or `system_hint=`
    argument.

    Read through ast, because these are written as several adjacent literals
    across as many lines and the phrase can fall across a join, which is where
    a grep would miss exactly the sentence that matters.
    """
    import ast
    with open(path) as fh:
        tree = ast.parse(fh.read())

    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name.endswith(("_HINT", "_PROMPT")):
                try:
                    found.append((name, ast.literal_eval(node.value)))
                except ValueError:
                    pass
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg in ("hint", "system_hint"):
                    try:
                        found.append((f"{kw.arg}=", ast.literal_eval(kw.value)))
                    except ValueError:
                        pass  # a name, covered by its own constant
    return [(n, t) for n, t in found if isinstance(t, str)]


def test_no_hint_forbids_tools():
    for path in SOURCES:
        if not os.path.exists(path):
            continue
        name = os.path.basename(path)
        bad = []
        sent = _hints(path)
        for label, text in sent:
            flat = " ".join(text.split())
            for pattern in FORBIDDEN:
                m = pattern.search(flat)
                if m:
                    bad.append(f"{label}: …{flat[max(0, m.start() - 50):m.end() + 50]}…")
        check(f"{name} never tells the session not to use tools",
              not bad, "; ".join(bad[:2]))
        check(f"{name}: found the hints to check", sent or name != "life_insights.py",
              "an ast change that finds nothing would pass this silently")


def test_life_insights_is_off_the_channel():
    """HUD-136: life insights read diary text and other free text, so they
    run on the tool-less extract path, which has no reply tool to ask for.
    The narrative-hint rule this replaced (Sep 8 2026) no longer applies to
    it; if life insights ever go back to the channel, that rule comes back
    with them."""
    with open(SOURCES[0]) as fh:
        src = fh.read()
    check("life_insights never calls ask_claude", "ask_claude" not in src)
    check("it calls the extract path", "claude_extract.extract_text(" in src)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
