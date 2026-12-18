#!/usr/bin/env python3
"""Static checks on inline link rendering and proportional typography in LifeInsights & UnifiedFindingCard."""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + (f" ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


def _run():
    src = (SRC / "pages/LifeInsights.tsx").read_text()
    card = (SRC / "components/insights/UnifiedFindingCard.tsx").read_text()
    theme = (ROOT.parent / "THEME.md").read_text()
    check("narrative uses renderNarrativeParagraph", "{renderNarrativeParagraph(para)}" in src)
    check("never uses dangerouslySetInnerHTML", "dangerouslySetInnerHTML" not in src and "dangerouslySetInnerHTML" not in card)
    check("checks safe internal path prefix allowlist", "SAFE_NARRATIVE_PREFIXES" in src and "isSafeNarrativePath" in src)
    check("rejects protocol-relative paths", "path.startsWith('//')" in src)
    check("renders React Router Link", "<Link" in src and "to={href}" in src)
    check("blood and dna prefixes allowlisted", "'/blood'" in src and "'/dna'" in src)

    # HUD-528 / HUD-539: proportional typography on Daily Narrative and unified multi-paragraph findings
    check("daily narrative uses prose-body at 15px-16px with 1.65 leading",
          'className="prose-body mb-5 last:mb-0 break-inside-avoid text-[15px] sm:text-[16px] !leading-[1.65] text-neutral-700 dark:text-neutral-300 text-pretty"' in src)
    check("unified finding headline uses proportional font-body",
          'className="font-body normal-nums max-w-[68ch] text-[16px] sm:text-[17px] font-semibold leading-snug text-neutral-900 dark:text-white text-balance"' in card)
    check("UnifiedFindingCard splits insight.body on newlines into spaced multi-paragraph blocks",
          "const bodyParagraphs = splitParagraphs(insight.body)" in card
          and '<div className="space-y-3">' in card
          and 'className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 text-pretty"' in card)
    check("THEME.md lists daily narrative (/insights) under narrative typography",
          "daily narrative (`/insights`" in theme)

    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
