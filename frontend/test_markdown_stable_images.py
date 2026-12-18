#!/usr/bin/env python3
"""Markdown that can show a picture keeps its element types stable (HUD-465).

ReactMarkdown uses whatever is in `components` as element types. Written inline
as `components={{ img: ... }}`, each render makes new functions, so React
remounts the element and everything under it, and that includes an `img` nested
in an inline `p` override. AuthedImage starts empty on mount and fetches its
bytes again, so pictures blink out and back. In a wiki outline, Enter moves
focus to another row, which re-renders every row, so every picture on the page
blinked on every new line.

scripts/wiki_images_e2e.mjs shows it in a browser; this runs in the suite.
"""

import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
IMAGE_RENDERERS = ("WikiImage", "AuthedImage")

failures = []


def components_values(source):
    """Yield (line, value) for each `components=` prop, brace-matched."""
    for m in re.finditer(r"\bcomponents=\s*\{", source):
        depth, i = 1, m.end()
        while i < len(source) and depth:
            depth += {"{": 1, "}": -1}.get(source[i], 0)
            i += 1
        yield source.count("\n", 0, m.start()) + 1, source[m.end():i - 1].strip()


def is_module_level(name, source):
    declared = re.search(rf"^(?:export\s+)?const\s+{re.escape(name)}\b", source, re.M)
    imported = re.search(rf"^import\b[^\n;]*\b{re.escape(name)}\b", source, re.M)
    return bool(declared or imported)


def unstable_components(source):
    """Lines where a file that can draw a picture hands ReactMarkdown a map
    that isn't one module-level name. Anything else can change identity
    between renders: an inline object, a local const, a useMemo."""
    if "ReactMarkdown" not in source:
        return []
    if not any(re.search(rf"\b{name}\b", source) for name in IMAGE_RENDERERS):
        return []
    return [
        line
        for line, value in components_values(source)
        if not (re.fullmatch(r"[A-Za-z_$][\w$]*", value) and is_module_level(value, source))
    ]


PICTURE = "import { WikiImage } from './WikiImage'\nimport ReactMarkdown from 'react-markdown'\n"
SHOULD_FAIL = {
    "inline object": "<ReactMarkdown components={{ img: () => <WikiImage /> }} />",
    "spaced inline object": "<ReactMarkdown components={ { img: () => <WikiImage /> } } />",
    "local const": "function A() {\n  const local = { img: Picture }\n  return <ReactMarkdown components={local} />\n}",
    "useMemo map": "function A() {\n  const m = useMemo(() => ({ img: Picture }), [x])\n  return <ReactMarkdown components={m} />\n}",
    "inline p over a stable map": "const S = {}\n<ReactMarkdown components={{ ...S, p: P }} />",
    "}} inside a string": "<ReactMarkdown components={{ a: '}}', img: () => <WikiImage /> }} />",
}
SHOULD_PASS = {
    "module-level const": "const STABLE = {}\n<ReactMarkdown components={STABLE} />",
    "exported const": "export const STABLE = {}\n<ReactMarkdown components={STABLE} />",
    "imported map": "import { STABLE } from './maps'\n<ReactMarkdown components={STABLE} />",
}


def check_the_detector():
    for name, code in SHOULD_FAIL.items():
        if not unstable_components(PICTURE + code):
            failures.append(f"detector misses: {name}")
    for name, code in SHOULD_PASS.items():
        if unstable_components(PICTURE + code):
            failures.append(f"detector flags code that is fine: {name}")
    if unstable_components("import ReactMarkdown from 'react-markdown'\n<ReactMarkdown components={{ img: () => null }} />"):
        failures.append("detector flags a renderer that cannot draw a picture")


def check_the_source():
    guarded = set()
    for root, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".tsx"):
                continue
            path = os.path.join(root, name)
            with open(path, encoding="utf-8") as f:
                source = f.read()
            if "components=" in source and "ReactMarkdown" in source and any(n in source for n in IMAGE_RENDERERS):
                guarded.add(name)
            for line in unstable_components(source):
                failures.append(
                    f"{os.path.relpath(path, SRC)}:{line}: ReactMarkdown components must be "
                    "one module-level name, or pictures remount and refetch"
                )
    for name in ("Outliner.tsx", "Wiki.tsx", "SupplementDetail.tsx"):
        if name not in guarded:
            failures.append(f"{name}: expected to be guarded, but the scan did not see it")


def _run():
    check_the_detector()
    check_the_source()
    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("ok: markdown image renderers are stable")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
