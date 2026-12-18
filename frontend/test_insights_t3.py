#!/usr/bin/env python3
"""T3 insights classification & early-research separation (HUD-332 / HUD-445).
Static checks over lib/dnaInsights.ts, InsightRow.tsx, DnaDrawer.tsx, and Insights.tsx.

`python frontend/test_insights_t3.py`.
"""

import pathlib
import sys

_SRC = pathlib.Path(__file__).resolve().parent / "src"
SRC = "\n".join((_SRC / p).read_text() for p in (
    "components/dna/Insights.tsx",
    "components/dna/InsightRow.tsx",
    "components/dna/DnaDrawer.tsx",
    "lib/dnaInsights.ts",
))
DRAWER = (_SRC / "components/dna/DnaDrawer.tsx").read_text()
failures = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def _run():
    check("the old hide-by-default key is gone", "insights.showT3" not in SRC)
    check("a missing tier counts as T3", "(i.evidence_tier ?? 'T3') === 'T3'" in SRC)
    check("a highlighted early insight is revealed under visibleInsights",
          "strongOnly ? allEarly.filter((i) => i.id === highlighted?.id) : allEarly" in SRC)
    check("InsightRow labels early research", ">Early research</span>" in SRC)
    check("BodySystemDrawerBody splits strong findings before collapsible Early research",
          0 < DRAWER.find("strong.map(") < DRAWER.find("Early research") < DRAWER.find("early.map("))
    check("Brief excludes T3 from Body System notable previews", ".filter((i) => !isT3(i))" in SRC)


if __name__ == "__main__":
    _run()
    sys.exit(1 if failures else 0)
