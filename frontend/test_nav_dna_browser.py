#!/usr/bin/env python3
"""HUD-547: Regression checks for DNA Browser nav rename and /dna tab reorder.

Verifies:
  1. `bodyItems` in Layout.tsx maps `/dna` to `'DNA Browser'` with icon `'dna'`
     (and no legacy `label: 'DNA'` entry remains in `bodyItems`).
  2. Both the desktop `Body` `NavDropdown` and the mobile drawer `Body` section
     render from `bodyItems` (single source of truth).
  3. No other navigation menu tree in `Layout.tsx` or `UserMenu.tsx` hardcodes
     `/dna` with label `'DNA'`.
  4. `NavIcons.tsx` provides the `'dna'` icon referenced by `bodyItems`.
  5. `DNA.tsx` orders top-level tabs `Polygenic Scores | Medications | Ancestry | Browser`,
     defaults `/dna` to `'scores'`, clears `?tab=` on `'scores'`, sets `{ tab: activeSource }`
     on `'browse'` and `{ tab: source }` on source pills, and keeps `buildDnaInsightsRedirect`.
  6. Runtime esbuild+node check of `resolveDnaTab(searchParams)` across default,
     `?tab=scores`, `?tab=browse`, every `SOURCE_IDS` sub-tab, `?tab=medications`,
     `?domain=medications`, and `?tab=ancestry`.
  7. `prefetchBoot.ts` warms `GenomeMap` for default `/dna` and `?tab=scores` and
     `VariantBrowser` for `?tab=browse` / source tabs without calling `fetch`.

Plain Python, no pytest: `.venv/bin/python frontend/test_nav_dna_browser.py`.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def test_nav_dna_browser() -> None:
    print("\ntest_nav_dna_browser")
    layout = strip_comments(read("components/layout/Layout.tsx"))
    user_menu = strip_comments(read("components/auth/UserMenu.tsx"))
    icons = strip_comments(read("components/layout/NavIcons.tsx"))

    # 1. bodyItems maps /dna -> 'DNA Browser' (icon: 'dna')
    m_body = re.search(r"const bodyItems: NavItem\[\] = \[(.*?)\]", layout, re.S)
    body_block = m_body.group(1) if m_body else ""
    dna_entries = re.findall(
        r"\{\s*path:\s*'/dna'\s*,\s*label:\s*'([^']+)'\s*,\s*icon:\s*'([^']+)'\s*\}",
        body_block,
    )
    check(
        "bodyItems maps /dna to 'DNA Browser' with icon 'dna'",
        dna_entries == [("DNA Browser", "dna")],
        f"dna_entries={dna_entries}",
    )
    check(
        "bodyItems has no legacy label: 'DNA' entry",
        "label: 'DNA'" not in body_block and 'label: "DNA"' not in body_block,
        body_block,
    )

    # 2. Both desktop Body NavDropdown and mobile drawer Body section consume bodyItems
    check(
        "Desktop Body NavDropdown is backed by bodyItems",
        '<NavDropdown label="Body" items={bodyItems} />' in layout,
    )
    m_mobile_body = re.search(
        r"Body\s*</div>\s*<div className=\"grid grid-cols-2[^\"]*\">\s*\{bodyItems\.map\(",
        layout,
        re.S,
    )
    check(
        "Mobile drawer Body 2-column grid is backed by bodyItems",
        m_mobile_body is not None,
    )

    # 3. No hardcoded '/dna' link with label 'DNA' anywhere in Layout.tsx or UserMenu.tsx
    check(
        "Layout.tsx has no other '/dna' item labeled 'DNA'",
        re.search(r"path:\s*['\"]/dna['\"][^}]*label:\s*['\"]DNA['\"]", layout) is None
        and re.search(r"to=['\"]/dna['\"][^>]*>\s*(?:<[^>]+>\s*)*DNA\s*<", layout) is None,
    )
    check(
        "UserMenu.tsx does not hardcode a '/dna' menu item",
        "/dna" not in user_menu,
    )

    # 4. NavIcons supports 'dna' icon
    check(
        "NavIcons supports 'dna' icon",
        "'dna'" in icons and "case 'dna':" in icons,
    )


def test_dna_tab_order_and_prefetch() -> None:
    print("\ntest_dna_tab_order_and_prefetch")
    dna = strip_comments(read("pages/DNA.tsx"))
    prefetch = strip_comments(read("lib/prefetchBoot.ts"))

    m_tabs = re.search(r"const mainTabs[^=]*= \[(.*?)\n\]", dna, re.S)
    tabs_block = m_tabs.group(1) if m_tabs else ""
    tab_pairs = re.findall(r"id:\s*'([^']+)',\s*label:\s*'([^']+)'", tabs_block)
    check(
        "DNA.tsx mainTabs order is Polygenic Scores | Medications | Ancestry | Browser",
        tab_pairs == [
            ("scores", "Polygenic Scores"),
            ("medications", "Medications"),
            ("ancestry", "Ancestry"),
            ("browse", "Browser"),
        ],
        f"tab_pairs={tab_pairs}",
    )

    check(
        "handleTabChange clears ?tab= for scores and sets { tab: activeSource } for browse",
        "if (tab === 'scores') {\n      setSearchParams({})" in dna
        and "else if (tab === 'browse') {\n      setSearchParams({ tab: activeSource })" in dna,
    )
    check(
        "handleSourceChange preserves ?tab=source (including browse) instead of clearing to default scores",
        "const handleSourceChange = (source: SourceTab) => {\n    setLastSource(source)\n    setSearchParams({ tab: source })" in dna,
    )
    check(
        "DNA.tsx keeps legacy buildDnaInsightsRedirect guard",
        "const insightsRedirect = buildDnaInsightsRedirect(searchParams, hash)" in dna
        and "if (insightsRedirect) {\n    return <Navigate to={insightsRedirect} replace />\n  }" in dna,
    )

    check(
        "prefetchBoot.ts warms GenomeMap on default /dna and VariantBrowser on browse/source tabs without fetch",
        "import('../components/genome/GenomeMap')" in prefetch
        and "import('../pages/VariantBrowser')" in prefetch
        and "tab === 'scores'" in prefetch
        and "tab === 'browse'" in prefetch
        and "fetch(" not in prefetch,
    )

    if not ESBUILD.exists():
        check("esbuild available", False, f"missing {ESBUILD}")
        return

    entry = (
        'import { resolveDnaTab } from "./src/pages/DNA"\n'
        'import { buildDnaInsightsRedirect } from "./src/lib/insightsNav"\n'
        'const cases = [\n'
        '  ["", "scores"],\n'
        '  ["?tab=scores", "scores"],\n'
        '  ["?tab=unknown", "scores"],\n'
        '  ["?tab=browse", "browse"],\n'
        '  ["?tab=important", "browse"],\n'
        '  ["?tab=clinical", "browse"],\n'
        '  ["?tab=traits", "browse"],\n'
        '  ["?tab=drugs", "browse"],\n'
        '  ["?tab=gwas", "browse"],\n'
        '  ["?tab=clingen", "browse"],\n'
        '  ["?tab=medications", "medications"],\n'
        '  ["?domain=medications", "medications"],\n'
        '  ["?tab=ancestry", "ancestry"],\n'
        ']\n'
        'const resolved = cases.map(([q, want]) => [q, resolveDnaTab(new URLSearchParams(q)), want])\n'
        'const redirectInsights = buildDnaInsightsRedirect(new URLSearchParams("tab=insights"))\n'
        'const redirectBrowse = buildDnaInsightsRedirect(new URLSearchParams("tab=browse"))\n'
        'const redirectDefault = buildDnaInsightsRedirect(new URLSearchParams(""))\n'
        'process.stdout.write(JSON.stringify({ resolved, redirectInsights, redirectBrowse, redirectDefault }), () => process.exit(0))\n'
    )
    with tempfile.TemporaryDirectory() as d:
        out = pathlib.Path(d) / "entry.cjs"
        subprocess.run(
            [
                str(ESBUILD),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--loader=ts",
                "--log-level=error",
                '--define:import.meta.env={"MODE":"test"}',
                f"--outfile={out}",
            ],
            input=entry,
            text=True,
            check=True,
            cwd=ROOT,
        )
        res = json.loads(
            subprocess.run(["node", str(out)], check=True, capture_output=True, text=True, timeout=60).stdout
        )

    mismatches = [row for row in res["resolved"] if row[1] != row[2]]
    check("resolveDnaTab matches all expected tabs across default, scores, browse/sources, medications, ancestry", not mismatches, str(mismatches))
    check(
        "buildDnaInsightsRedirect still redirects ?tab=insights -> /insights?tab=dna and leaves /dna and ?tab=browse alone",
        res["redirectInsights"] == "/insights?tab=dna"
        and res["redirectBrowse"] is None
        and res["redirectDefault"] is None,
        str(res),
    )


def main() -> int:
    test_nav_dna_browser()
    test_dna_tab_order_and_prefetch()
    print(f"\n{'PASS' if not failures else 'FAIL'}: {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
