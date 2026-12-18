"""Nothing pinned to the bottom of the screen hides under the phone bottom bar.

The bottom navigation bar (Layout.tsx, `data-mobile-bottom-bar`) is fixed to
the bottom below `md` in the native iOS app (`IS_NATIVE`; mobile web uses the
header hamburger instead). Anything else fixed or sticky at the bottom must
branch on `IS_NATIVE`, with the native side setting its own `bottom-*`, or it
ends up underneath: the workout rest timer and the Settings save bar did
(HUD-485). Whole files are scanned, so a className split across lines counts.

`python frontend/test_bottom_bar_clearance.py`.
"""

import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
PINNED_POS = re.compile(r"\b(?:fixed|sticky)\b")
PINNED_BOTTOM = re.compile(r"(?<![\w:-])bottom-(?:\d|\[)")
# A whole className attribute, across lines: className="…" or className={`…`}.
CLASS_ATTR = re.compile(r'className=(?:"([^"]*)"|\{`(.*?)`\})', re.S)
# The only accepted clearance: an IS_NATIVE branch whose native side sets bottom.
NATIVE_BOTTOM = re.compile(r"IS_NATIVE\s*\?\s*'[^']*(?<![\w:-])bottom-(?:\d|\[)")


def offenders():
    found = []
    for root, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith((".tsx", ".ts")):
                continue
            path = os.path.join(root, name)
            rel = os.path.relpath(path, SRC)
            if rel == os.path.join("components", "layout", "Layout.tsx"):
                continue  # the bar itself
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for m in CLASS_ATTR.finditer(text):
                cls = m.group(1) if m.group(1) is not None else (m.group(2) or "")
                if not (PINNED_POS.search(cls) and PINNED_BOTTOM.search(cls)):
                    continue
                if NATIVE_BOTTOM.search(cls):
                    continue
                found.append(f"{rel}:{text.count(chr(10), 0, m.start()) + 1}")
    return found


def test_pinned_elements_clear_the_bar():
    bad = offenders()
    assert not bad, "bottom-pinned without clearing the native bottom bar (branch on IS_NATIVE): " + ", ".join(bad)


def test_the_bar_is_still_there():
    with open(os.path.join(SRC, "components", "layout", "Layout.tsx"), encoding="utf-8") as fh:
        assert "data-mobile-bottom-bar" in fh.read(), "bottom bar moved; update this test"


def _run():
    failed = 0
    for t in (test_pinned_elements_clear_the_bar, test_the_bar_is_still_there):
        try:
            t()
            print(f"  ok   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {t.__name__}  {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
