#!/usr/bin/env python3
"""HUD-278: the questionnaire's numbered dots stay on one row.

PHQ-9's nine dots wrapped to two rows on a phone. No DOM test setup exists
here, so this pins the markup: the one form every questionnaire shares (HUD-303; ASRM wraps
QuestionnaireForm) lays the dots in a non-wrapping row that scrolls
sideways when it runs out of room (SHAPS has 14), and the dots shrink rather
than carry a fixed width.
"""

import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src/pages/Mood.tsx"


def _navs():
    src = SRC.read_text()
    parts = src.split("{/* Question navigation */}")[1:]
    return [
        (
            re.search(r'<div className="([^"]*)"[^>]*>', p).group(1).split(),
            re.search(r"className=\{`([^ ]+(?: [^ $`]+)*)", p).group(1).split(),
        )
        for p in parts
    ]


def test_both_forms_have_the_nav():
    assert len(_navs()) == 1  # HUD-303: one shared form, ASRM wraps it


def test_row_does_not_wrap_and_scrolls():
    for row, _ in _navs():
        assert "flex-wrap" not in row, row
        assert "flex" in row and "overflow-x-auto" in row, row


def test_dots_shrink_instead_of_fixed_width():
    for _, dot in _navs():
        assert "flex-1" in dot and "aspect-square" in dot, dot
        assert not [c for c in dot if re.fullmatch(r"w-\d+", c)], dot


def _run():
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e!r}")
    print("all passed" if not failed else f"{failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
