#!/usr/bin/env python3
"""HUD-498: the Dashboard Nutrition card on a phone.

Long targets wrapped at 390px and abbreviated day counts were unclear.
The original layout was measured with
scripts/snap-ui.mjs against the built bundle; there is no DOM test setup in
this repo, so this pins the markup: the protein goal is off the header line
(the Protein chart carries it), its separators are guarded, the demo's copy
matches, and the day counts are spelled out and leave out today, which is
still in progress.
"""

import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
CARD = SRC / "components/dashboard/BiometricsAndBody.tsx"
PANEL = SRC / "components/charts/CaltrackPanel.tsx"


def _header():
    src = CARD.read_text()
    start = src.index("Nutrition\n        </Link>")
    return src[start:src.index("{hasFood ?", start)]


def test_header_line_has_no_protein_goal():
    head = _header()
    assert "{proteinGoal}" not in head and "g protein goal" not in head, head
    assert "kcal target" in head and "avg " in head, head


def test_header_line_can_still_wrap_at_320():
    # Without the protein goal the line fits at 390px on its own. At 320px it
    # is wider than the card, so a nowrap would push the page sideways.
    row = re.search(r'</Link>\s*<div className="([^"]*)">', _header())
    assert row, "header summary row not found"
    assert "whitespace-nowrap" not in row.group(1).split(), row.group(1)


def test_separators_are_guarded():
    # No leading, trailing or doubled " · " for any mix of target, unset
    # goals and average, on a phone or wider.
    head = _header()
    assert """{todayGoal != null && <span className="hidden sm:inline">{' · '}</span>}""" in head, head
    assert "{(todayGoal != null || goalsUnset) && ' · '}" in head, head
    assert head.count("' · '") == 2, head


def test_demo_header_matches():
    demo = (SRC / "demo/pages/DemoOverviewCharts.tsx").read_text()
    assert "g protein goal" not in demo
    assert "{todayGoal != null && ' · '}" in demo


def test_unset_goals_keep_the_line_short_on_a_phone():
    # "set your goals" beside the target would push the line past 390px, so a
    # phone shows the link in place of the default target.
    head = _header()
    assert "goalsUnset ? 'hidden sm:inline' : undefined" in head, head
    assert "set your goals" in head, head


def test_day_counts_are_spelled_out():
    src = PANEL.read_text()
    assert "${stats.deficitDays} of ${stats.balCount} days ${useBurn ? 'in deficit' : 'under goal'}" in src
    assert "{hits} of {trackedCount} days ≥ {goal} g" in src
    assert not re.search(r"\}/\$?\{(stats\.balCount|trackedCount)\}", src), "an N/M day count is back"


def test_captions_count_finished_days_only():
    # Today's half-logged intake read as a deficit day and a missed protein
    # day. The header average already leaves today out (balanceAverages), and
    # both use the same "today".
    src = PANEL.read_text()
    stats = src[src.index("const stats = useMemo"):src.index("return {", src.index("const stats = useMemo"))]
    assert "const today = balanceToday()" in stats, stats
    assert "const past = days.filter((d) => d.date !== today)" in stats, stats
    for line in ("past.map((d) => d.consumed)", "past.map((d) => d.protein)", "past.map((d) => d.fiber)",
                 "past\n      .map((d) => (useBurn ? d.net_burn : d.net_goal))", "const macroDays = past.filter("):
        assert line in stats, line
    # Every stat derives from `past`; `days` appears only where `past` is made.
    assert stats.count("days.") == 1 and "days[" not in stats and "balanceSeries" not in stats, stats
    chart = (SRC / "components/charts/DeficitSurplusChart.tsx").read_text()
    assert "const today = balanceToday()" in chart[chart.index("export function balanceAverages"):]


def test_the_protein_chart_still_shows_the_goal():
    # The header dropped it only because this caption carries it.
    src = PANEL.read_text()
    assert "days ≥ {goal} g" in src and "{trackedCount === 0 && `-- ${goal} g`}" in src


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
