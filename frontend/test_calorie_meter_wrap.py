#!/usr/bin/env python3
"""HUD-275: the calorie meter's header wraps on a phone.

"2,301 / 2,301 (3,001)  Target −700 kcal · 7-day avg −711" sat on one
unwrappable line, 61px wider than a 375px screen, so the whole dashboard could
be dragged sideways (and HUD-243 before it). Measured with Playwright against
the built CSS; there is no DOM test setup in this repo, so this pins the
markup that fixed it: the row wraps, and the aside breaks only between its
" · " parts, never inside one.
"""

import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src/components/common/CalorieMeter.tsx"


def test_header_row_wraps():
    src = SRC.read_text()
    row = re.search(r'<div className="([^"]*)">\s*(?:\{/\*(?:(?!\*/).)*\*/\}\s*)*<span className="text-xl', src, re.S)
    assert row, "meter header row not found"
    assert "flex-wrap" in row.group(1).split(), row.group(1)


def test_labels_and_burn_wraps_as_a_unit():
    src = SRC.read_text()
    sec = "text-sm font-normal text-neutral-500 dark:text-neutral-400"
    outer = re.search(r'<span className="(text-xl[^"]*)">', src)
    assert outer, "intake span not found"
    cls = outer.group(1).split()
    assert {"text-xl", "sm:text-2xl", "font-bold"} <= set(cls), cls
    assert not {"whitespace-nowrap", "truncate", "overflow-hidden"} & set(cls), cls
    assert re.search(r'\{\' / \'\}\{fmt\(goal\)\} Goal', src), "goal label missing"
    # The break opportunity is the space between the two parts, and it must sit
    # outside any nowrap span or the parenthetical can never drop to its own line.
    assert "{hasBurn && ' '}" in src, "separating space missing or inside a nowrap span"
    assert re.search(
        r'whitespace-nowrap ' + re.escape(sec) + r'">\s*\(\{fmt\(burn!\)\} Total Burn\)', src
    ), "burn parenthetical lost its label or its secondary styling"


def test_aside_breaks_only_between_parts():
    src = SRC.read_text()
    # The class list is a template (HUD-479: the estimate's layout differs on
    # a phone), so read every class the aside can carry from the whole of it.
    # This only pins that the parts exist; which branch carries which class is
    # checked on the rendered markup in test_end_of_day_goal_estimate.py.
    aside = re.search(r'<span\s+data-meter-aside\s+className=\{`([^`]*)`\}', src)
    assert aside, "the aside lost its data-meter-aside marker"
    cls = re.findall(r"[\w:.-]+", aside.group(1))
    assert "whitespace-nowrap" not in cls, "the whole aside is unbreakable again"
    assert "min-w-0" in cls and "ml-auto" in cls and "sm:ml-auto" in cls, cls
    assert ".split(' · ')" in src and '<span className="whitespace-nowrap">' in src


def test_demo_aside_joins_with_the_same_separator():
    # The meter splits on " · "; DemoOverview builds the deficit aside that
    # feeds it, so confirm it joins with the same separator.
    demo = (SRC.parents[2] / "demo/pages/DemoOverview.tsx").read_text()
    block = demo[demo.index("const deficitAside ="):]
    block = block[: block.index("\n\n")]
    assert ".join(' · ')" in block, "DemoOverview deficitAside no longer joins with ' · '"


def test_remaining_summary_wraps():
    src = SRC.read_text()
    p = re.search(r'<p className="([^"]*)">\s*<span className="text-xl', src, re.S)
    assert p, "remaining summary paragraph not found"
    cls = p.group(1).split()
    assert not {"whitespace-nowrap", "truncate", "overflow-hidden"} & set(cls), cls


def _run():
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
