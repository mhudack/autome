#!/usr/bin/env python3
"""Guards for GenomeLabsBriefCard and BriefInsightDialog:

  * Internal engine/tooling badge pill ("Antigravity + Science Skills", `engineLabel`) is removed;
  * Duplicate top highlight boxes are removed in favor of inline clickable insights;
  * Safe Markdown rendering has zero `dangerouslySetInnerHTML`, `safeHref` blocks unsafe schemes,
    and `parseInsightRef` strictly validates `#insight:<slug>` triggers;
  * Inline clickable insights render native `<button type="button" aria-haspopup="dialog">` inside
    prose (including bold+link combinations) and safely unwrap dangling slugs to plain text;
  * Multi-paragraph sections (e.g. Medications to Flag) render distinct `<p>` blocks;
  * `BriefInsightDialog` uses native `<dialog>` via `<ModalDialog mobileSheet>`, `<h1>` heading
    linked via `ariaLabelledBy`, `>=44px` mobile close target, `safeHref` link validation, and
    preserves the non-diagnostic disclaimer.

Run: `python3 frontend/test_genome_brief_card.py`
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
CARD_PATH = FRONTEND / "src" / "components" / "dna" / "GenomeLabsBriefCard.tsx"
DIALOG_PATH = FRONTEND / "src" / "components" / "dna" / "BriefInsightDialog.tsx"
ESBUILD = FRONTEND / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:260]}"))
    if not cond:
        failures.append(name)


def _run_node_checks() -> dict:
    entry = r"""
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import {
  safeHref,
  parseInsightRef,
  collectLinkedInsightIds,
  SafeMarkdownBody,
} from './src/components/dna/GenomeLabsBriefCard'
import { BriefInsightDialog } from './src/components/dna/BriefInsightDialog'

const hrefs = {
  internal: safeHref('/dna?tab=medications'),
  https: safeHref('https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA'),
  js: safeHref('javascript:alert(1)'),
  data: safeHref('data:text/html,<script>alert(1)</script>'),
  http: safeHref('http://example.com/foo'),
  protoRel: safeHref('//evil.example/path'),
  ctrl: safeHref('https://example.com/\x00bad'),
  backslash: safeHref('/dna\\evil'),
  insightRef: safeHref('#insight:ugt1a1-bilirubin'),
}

const refs = {
  validHyphen: parseInsightRef('#insight:ugt1a1-bilirubin'),
  validUnderscore: parseInsightRef('#insight:pgx_statins_1'),
  empty: parseInsightRef('#insight:'),
  upper: parseInsightRef('#insight:UGT1A1'),
  traversal: parseInsightRef('#insight:../etc/passwd'),
  js: parseInsightRef('javascript:alert(1)'),
  path: parseInsightRef('/dna?tab=medications'),
  https: parseInsightRef('https://example.com/#insight:foo'),
}

const explanations = new Map([
  [
    'ugt1a1-bilirubin',
    {
      id: 'ugt1a1-bilirubin',
      category: 'Labs & Genes',
      title: 'DNA explains your high bilirubin',
      summary: 'Your total bilirubin sits above the standard lab range because of a benign inherited variant in UGT1A1.',
      paragraphs: [
        'This pattern, often called Gilbert syndrome, slows how the liver clears bilirubin without causing liver injury.',
        'Your core liver enzymes (ALT and AST) are comfortably in range, which supports a benign explanation.',
      ],
      metrics: [
        { label: 'Latest total bilirubin', value: '1.8 mg/dL', note: 'Reference 0.2–1.2 mg/dL' },
        { label: 'Liver enzymes', value: 'ALT 22 U/L · AST 24 U/L', note: 'Within reference range' },
      ],
      what_to_do: 'Mention this inherited pattern to any new clinician so mildly elevated bilirubin is not mistaken for liver disease.',
      link: { label: 'View bilirubin trend', url: '/blood?biomarker=bilirubin' },
    },
  ],
  [
    'pgx-statins-reflux',
    {
      id: 'pgx-statins-reflux',
      category: 'Medications',
      title: 'Your DNA flags statins and reflux drugs',
      summary: 'Your genetics affect how your body handles select statins and acid-reflux medicines.',
      paragraphs: ['Share this summary before starting a new statin or proton pump inhibitor.'],
    },
  ],
])

const sampleMd = [
  '### The Bottom Line',
  'Your LDL cholesterol is 148 mg/dL (above the <100 mg/dL target), while your blood sugar and liver enzymes look steady.',
  '',
  '### What Stands Out',
  '- **[DNA explains your high bilirubin](#insight:ugt1a1-bilirubin):** Your total bilirubin measured 1.8 mg/dL against a 0.2–1.2 mg/dL range.',
  '- [**Your DNA flags statins and reflux drugs**](#insight:pgx-statins-reflux): Worth sharing before starting a new prescription.',
  '- **[Dangling link](#insight:does-not-exist):** Should render as plain text without a button.',
  '',
  '### Medications to Flag',
  'Your liver clears certain statins more slowly than usual, which can raise the chance of muscle aches at standard doses.',
  '',
  'You also process some acid-reflux medicines differently, so a doctor or pharmacist may adjust the dose or pick an alternative.',
].join('\n')

const linkedIds = Array.from(collectLinkedInsightIds(sampleMd)).sort()

const bodyHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(SafeMarkdownBody, {
      markdown: sampleMd,
      explanationsById: explanations,
      onSelectInsight: () => {},
    }),
  ),
)

const dialogHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(BriefInsightDialog, {
      explanation: explanations.get('ugt1a1-bilirubin')!,
      onClose: () => {},
    }),
  ),
)

const unsafeDialogHtml = renderToStaticMarkup(
  React.createElement(
    MemoryRouter,
    null,
    React.createElement(BriefInsightDialog, {
      explanation: {
        id: 'unsafe-link',
        title: 'Unsafe link check',
        summary: 'Summary text.',
        paragraphs: ['Body paragraph.'],
        link: { label: 'Click evil', url: 'javascript:alert(1)' },
      },
      onClose: () => {},
    }),
  ),
)

process.stdout.write(
  JSON.stringify({ hrefs, refs, linkedIds, bodyHtml, dialogHtml, unsafeDialogHtml }),
)
"""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "bundle.cjs"
        subprocess.run(
            [
                str(ESBUILD),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--jsx=automatic",
                "--loader=tsx",
                "--log-level=error",
                f"--outfile={out}",
            ],
            input=entry,
            text=True,
            check=True,
            cwd=FRONTEND,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout)


def _run() -> None:
    card_src = CARD_PATH.read_text(encoding="utf-8")
    dialog_src = DIALOG_PATH.read_text(encoding="utf-8")

    check(
        'no "Antigravity + Science Skills" or engineLabel badge pill in GenomeLabsBriefCard.tsx',
        "Antigravity" not in card_src
        and "Science Skills" not in card_src
        and "engineLabel" not in card_src
        and not re.search(r"brief\?\.engine", card_src),
    )
    check(
        "duplicate top highlight boxes are removed from GenomeLabsBriefCard.tsx",
        "brief!.highlights" not in card_src
        and "hl-" not in card_src
        and "chl-" not in card_src,
    )
    check(
        "zero dangerouslySetInnerHTML prop usage in GenomeLabsBriefCard.tsx and BriefInsightDialog.tsx",
        not re.search(r"dangerouslySetInnerHTML\s*=", card_src)
        and not re.search(r"dangerouslySetInnerHTML\s*=", dialog_src),
    )
    check(
        "card title uses proportional font-body and SafeMarkdownBody uses grouped sections + 68ch measure",
        'className="font-body text-lg sm:text-[20px]' in card_src
        and "groupMarkdownSections" in card_src
        and "prose-body !max-w-none" in card_src
        and "max-w-[68ch]" in card_src,
    )
    check(
        "mobile header controls preserve >=44px tap targets and external links use noopener noreferrer",
        card_src.count("!min-h-[44px] sm:!min-h-0") >= 3
        and 'rel="noopener noreferrer"' in card_src,
    )
    check(
        "informational non-diagnostic disclaimer footer is preserved",
        "For informational purposes only — not a medical diagnosis." in card_src
        and "For informational purposes only — not a medical diagnosis." in dialog_src,
    )
    check(
        "active insight dialog tracks explanation ID against current brief (auto-closes on APOE hide/refresh)",
        "useState<string | null>(null)" in card_src
        and "explanationsById.get(activeExplanationId)" in card_src
        and "useState<BriefInsightExplanation | null>" not in card_src
        and "!explanationsById.has(activeExplanationId)" in card_src,
    )
    check(
        "BriefInsightDialog uses ModalDialog mobileSheet with native dialog semantics (no manual role/aria-modal)",
        "<ModalDialog" in dialog_src
        and "mobileSheet" in dialog_src
        and "ariaLabelledBy={titleId}" in dialog_src
        and 'role="dialog"' not in dialog_src
        and "aria-modal" not in dialog_src
        and "!min-h-[44px] sm:!min-h-0" in dialog_src,
    )

    out = _run_node_checks()
    hrefs = out["hrefs"]
    refs = out["refs"]
    body_html = out["bodyHtml"]
    dialog_html = out["dialogHtml"]
    unsafe_dialog_html = out["unsafeDialogHtml"]

    check(
        "safeHref accepts internal /dna paths and https:// URLs",
        hrefs["internal"] == {"kind": "internal", "href": "/dna?tab=medications"}
        and hrefs["https"] is not None
        and hrefs["https"]["kind"] == "external",
        hrefs,
    )
    check(
        "safeHref rejects javascript:, data:, http:, //, control chars, backslashes, and #insight: refs",
        all(
            hrefs[k] is None
            for k in ("js", "data", "http", "protoRel", "ctrl", "backslash", "insightRef")
        ),
        hrefs,
    )
    check(
        "parseInsightRef accepts valid #insight:<slug> IDs and rejects invalid/malicious targets",
        refs["validHyphen"] == "ugt1a1-bilirubin"
        and refs["validUnderscore"] == "pgx_statins_1"
        and all(
            refs[k] is None
            for k in ("empty", "upper", "traversal", "js", "path", "https")
        ),
        refs,
    )
    check(
        "SafeMarkdownBody renders clickable native <button> triggers for bold+link insight items",
        'data-insight-id="ugt1a1-bilirubin"' in body_html
        and 'data-insight-id="pgx-statins-reflux"' in body_html
        and 'aria-haspopup="dialog"' in body_html
        and "DNA explains your high bilirubin" in body_html
        and "Your DNA flags statins and reflux drugs" in body_html,
        body_html[:300],
    )
    check(
        "SafeMarkdownBody unwraps dangling #insight slugs safely to plain text without a button or link",
        "Dangling link" in body_html
        and "does-not-exist" not in body_html,
        body_html,
    )
    check(
        "SafeMarkdownBody renders multiple paragraphs cleanly in Medications to Flag",
        body_html.count("<p>") >= 3
        and "Your liver clears certain statins more slowly than usual" in body_html
        and "You also process some acid-reflux medicines differently" in body_html,
        body_html,
    )
    check(
        "BriefInsightDialog renders native <dialog>, <h1>, metrics <dl>, paragraphs, what_to_do, and safe link",
        "<dialog " in dialog_html
        and "<h1 " in dialog_html
        and "DNA explains your high bilirubin" in dialog_html
        and "<dl " in dialog_html
        and "1.8 mg/dL" in dialog_html
        and "What to do" in dialog_html
        and 'href="/blood?biomarker=bilirubin"' in dialog_html,
        dialog_html[:400],
    )
    check(
        "BriefInsightDialog strips unsafe javascript: links",
        "Click evil" not in unsafe_dialog_html
        and "javascript:" not in unsafe_dialog_html,
        unsafe_dialog_html,
    )


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
