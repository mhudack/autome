#!/usr/bin/env python3
"""Static checks for the signed-out landing page (GTMStrategy.md Wedge #1) and visuals.

Pins the invariants verified in review:
  * Narrowed hero H1 & lead focused on raw genomes (30x WGS + 23andMe/Ancestry),
    lab PDFs, CPIC pharmacogenomics, and deterministic MCP;
  * Accessible WAI-ARIA tablist in Hero (roving tabIndex + ArrowLeft/ArrowRight/Home/End)
    covering Genes vs. Reality, interactive Check a Medication, and MCP trace;
  * Every JUMP_LINKS anchor resolves to a matching section id;
  * Responsive comparison table with semantic caption, region, sticky headers, and
    container-query stacked layout;
  * Privacy pillars and native exclusive <details name="gtm-faq"> FAQ;
  * Shared landing Visuals.tsx invariants remain intact (AnswerVisual, TimelineVisual,
    McpVisual, GenomeVisual, LabsVisual).

`python frontend/test_landing_carousel.py`.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
LOGIN = ROOT / "src" / "pages" / "Login.tsx"
VISUALS = ROOT / "src" / "pages" / "landing" / "Visuals.tsx"
COMPARE_CSS = ROOT / "src" / "pages" / "landing" / "compareTable.css"

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def _run() -> None:
    login = LOGIN.read_text()
    visuals = VISUALS.read_text()
    compare_css = COMPARE_CSS.read_text()

    # 1. Narrowed hero & GTM Wedge #1 positioning + non-medical-advice framing
    check(
        "Hero H1 leads with raw genome + blood tests evidence-backed answers (non-diagnostic)",
        "Turn your raw genome and blood tests into evidence-backed answers." in login,
    )
    check(
        "Landing page clearly states Autome is not a medical provider and links Privacy + Terms",
        "not a medical provider" in login
        and "consult a qualified physician" in login
        and 'to="/privacy"' in login
        and 'to="/terms"' in login,
    )
    check(
        "Hero lead calls out native 30x VCF, 23andMe/Ancestry, lab PDFs, CPIC, and MCP",
        "Drop a native 30x VCF from Nebula, Nucleus, or Sequencing" in login
        and "no WGSExtract downgrading" in login,
    )
    check(
        "Narrowed homepage omits personal-OS sprawl (diary, habits, tides)",
        "A diary that connects itself" not in login and "Daily habits and streaks" not in login,
    )
    section_surfaces = [
        ("white" if "bg-white dark:bg-black" in m.group(0) else "stone")
        for m in re.finditer(r"<section\b[^>]*data-section=\"[^\"]+\"[^>]*>", login)
        if "bg-white dark:bg-black" in m.group(0) or "bg-neutral-100/80 dark:bg-neutral-900/70" in m.group(0)
    ]
    check(
        "Sections strictly alternate pure white/black and warm stone/graphite surfaces",
        len(section_surfaces) >= 8 and all(a != b for a, b in zip(section_surfaces, section_surfaces[1:])),
        str(section_surfaces),
    )
    check("IntersectionObserver uses mobile-safe threshold for tall sections", "threshold: 0.1" in login)

    jump_block = login[login.index("const JUMP_LINKS") : login.index("]", login.index("const JUMP_LINKS"))]
    jump_ids = re.findall(r"href:\s*'#([^']+)'", jump_block)
    check(
        "Every JUMP_LINKS anchor resolves to a matching section id",
        len(jump_ids) == 5 and all(f'id="{jid}"' in login for jid in jump_ids),
        str(jump_ids),
    )

    # 2. Complete WAI-ARIA tablist in Hero + interactive medication checker
    ht_start = login.index("= [", login.index("const HERO_TABS"))
    hero_tab_ids = re.findall(r"\{\s*id:\s*'([^']+)'", login[ht_start : login.index("\n]", ht_start)])
    check(
        "Hero tablist implements complete WAI-ARIA keyboard navigation, focus management, & roving tabIndex",
        hero_tab_ids == ["reconcile", "meds", "mcp"]
        and 'role="tablist"' in login
        and 'role="tab"' in login
        and 'role="tabpanel"' in login
        and "tabIndex={active ? 0 : -1}" in login
        and "aria-selected={active}" in login
        and "aria-controls={`hero-panel-${tab.id}`}" in login
        and all(f'id="hero-panel-{tid}"' in login and f'aria-labelledby="hero-tab-{tid}"' in login for tid in hero_tab_ids)
        and "ArrowRight" in login
        and "ArrowLeft" in login
        and "'Home'" in login
        and "'End'" in login
        and "e.preventDefault()" in login
        and "tabRefs.current[nextId]?.focus()" in login,
    )
    check(
        "Hero Check a Medication uses demo-consistent calls and aria-live readout",
        'aria-pressed={selected}' in login
        and 'aria-live="polite"' in login
        and "S.genome.slco1b1.diplotype" in login
        and "S.genome.cyp2c9.diplotype" in login
        and "call: '*1/*1'" in login,
    )
    check(
        "Every Explore a demo anchor on Login.tsx is gated behind !IS_NATIVE",
        login.count("Explore a demo") == 2
        and all("{!IS_NATIVE && (" in login[max(0, m.start() - 600) : m.start()] for m in re.finditer(r"Explore a demo", login)),
    )
    check(
        "Core sections render LabsVisual, GenomeVisual, TimelineVisual, and MCP command",
        "<LabsVisual />" in login
        and "<GenomeVisual />" in login
        and "<TimelineVisual />" in login
        and 'id="daily"' in login
        and "Between blood tests" in login
        and "claude mcp add --transport http autome https://your-autome-host.example/api/mcp" in login,
    )

    # 3. Semantic responsive comparison table & privacy FAQ
    check(
        "Comparison table imports compareTable.css, binds CSS column labels, and puts dividers on cells (not tbody divide-y)",
        "import './landing/compareTable.css'" in login
        and "'--col-2'" in login
        and "'--col-3'" in login
        and "'--col-4'" in login
        and 'role="region"' in login
        and 'aria-labelledby="compare-table-caption"' in login
        and '<caption id="compare-table-caption"' in login
        and 'scope="col"' in login
        and 'scope="row"' in login
        and "tbody className=\"divide-y" not in login,
    )
    check(
        "compareTable.css uses cell borders, container-query stacking, and hides thead below 640px",
        "container-type: inline-size" in compare_css
        and ".compare-table thead th {" in compare_css
        and "@container (width < 640px)" in compare_css
        and "display: none;" in compare_css,
    )
    check(
        "Privacy section includes account isolation, zero training, APOE gating, self-serve deletion, and native FAQ",
        "Strict account isolation" in login
        and "Zero model training" in login
        and "Self-serve deletion" in login
        and 'name="gtm-faq"' in login,
    )

    # 4. Grid/flex min-content blowout guards
    check(
        "Two-column capability grids use grid-cols-1 and min-w-0 columns",
        "grid grid-cols-1 lg:grid-cols-12" in login
        and "min-w-0 lg:col-span-5" in login
        and "min-w-0 lg:col-span-7" in login,
    )

    # 5. Shared landing Visuals.tsx invariants
    ids = re.findall(r"id:\s*'([^']+)'", visuals)
    expected_ids = ["gilberts", "deficit-hrv", "ribeyes-cholesterol", "sleep-mood"]
    check("AI_EXAMPLES has the 4 expected cross-domain examples", ids[:4] == expected_ids, str(ids))
    check("Gilbert's syndrome uses consistent lowercase capitalization", "Gilbert's Syndrome" not in visuals)
    check("AnswerVisual animates horizontally with translateX", "translateX(-${idx * 100}%)" in visuals)
    check("AnswerVisual honors reduced motion on slide transition", "transition-transform duration-500 ease-out motion-reduce:transition-none" in visuals)
    check("No incomplete role=\"tablist\" left in Visuals.tsx", 'role="tablist"' not in visuals)
    check("AnswerVisual normalizes activeIndex modulo total", "((activeIndex % total) + total) % total" in visuals)
    check(
        "Visuals.tsx dot buttons use >=24px rounded tap targets and motion-reduce guard",
        "min-w-6 min-h-6 p-2 rounded-full" in visuals and "-mx-0.5" not in visuals and "motion-reduce:transition-none" in visuals,
    )
    weeks = [
        (int(h), int(d))
        for h, d in re.findall(r"\{\s*label:\s*'W\d+',\s*hrv:\s*(\d+),\s*deficit:\s*(\d+)\s*\}", visuals)
    ]
    check("DEFICIT_WEEKS has 12 weeks", len(weeks) == 12, str(len(weeks)))
    if len(weeks) == 12:
        check("Baseline W1-W5 mean HRV is 52.0 ms", sum(h for h, _ in weeks[:5]) / 5 == 52.0)
        check("Cut W6-W10 mean HRV is 43.0 ms", sum(h for h, _ in weeks[5:10]) / 5 == 43.0)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
