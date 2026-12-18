#!/usr/bin/env python3
"""HUD-329: long-form descriptions are Geist Sans; everything else stays Geist Mono.

Static checks over the source. `python frontend/test_prose_body_font.py`.
"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
failures = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def _run():
    css = (SRC / "index.css").read_text()
    tw = (ROOT / "tailwind.config.js").read_text()
    pkg = json.loads((ROOT / "package.json").read_text())
    lock = (ROOT / "package-lock.json").read_text()

    check("index.css imports geist variable font", "@fontsource-variable/geist" in css)
    check("index.css imports geist-mono variable font", "@fontsource-variable/geist-mono" in css)
    check("geist variable font is a dependency", "@fontsource-variable/geist" in pkg["dependencies"])
    check("geist variable font is locked", "node_modules/@fontsource-variable/geist" in lock)

    rule = re.search(r"^\.prose-body\s*\{(.*?)\}", css, re.S | re.M)
    check(".prose-body is defined outside any @layer", rule is not None)
    body = rule.group(1) if rule else ""
    check(".prose-body uses font-body", "font-body" in body)
    check(".prose-body is 68ch wide", "max-w-[68ch]" in body)
    check(".prose-body has line-height 1.6", re.search(r"line-height:\s*1\.6", body) is not None)

    check("font-body is Geist Sans", re.search(r"body:\s*\['Geist Variable'", tw) is not None)
    check("sans stays Geist Mono", re.search(r"sans:\s*\['Geist Mono Variable'", tw) is not None)
    check("mono stays Geist Mono", re.search(r"mono:\s*\['Geist Mono Variable'", tw) is not None)

    for rel, needle in [
        ("components/dna/InsightRow.tsx", "{insight.summary}"),
        ("components/dna/InsightRow.tsx", "{insight.body}"),
        ("components/dna/InsightRow.tsx", "{insight.technical_detail}"),
        ("pages/VariantDetail.tsx", "{variant.summary}"),
    ]:
        text = (SRC / rel).read_text()
        i = text.index(needle)
        check(f"{rel}: {needle} sits in .prose-body", "prose-body" in text[max(0, i - 300):i])
    fc = (SRC / "components/genome/FindingCard.tsx").read_text()
    check("Fact honors the prose prop", "prose ? 'prose-body " in fc)
    # HUD-366: prose runs a step above the mono sizes (17/15/13px); Geist Sans
    # reads small at text-xs and text-sm.
    small = []
    for f in SRC.rglob("*.tsx"):
        for n, ln in enumerate(f.read_text().splitlines(), 1):
            if "prose-body" in ln and re.search(r"\btext-(xs|sm)\b", ln.replace("'text-sm leading-relaxed'", "")):
                small.append(f"{f.relative_to(SRC)}:{n}")
    check("no .prose-body is set at text-xs or text-sm: " + ", ".join(small), not small)

    _narrative_surfaces(css)


# HUD-375: narrative text app-wide. Each entry is a known narrative surface
# (file, a needle unique to it): the element that renders it must carry
# .prose-body. The needle is the rendered value or a phrase from the class
# list; the check looks back from it to the start of its element's className.
SURFACES = [
    # Wiki and daily notes: the markdown renderers are the high-leverage spots.
    ("components/wiki/WikiDocEditor.tsx", "wiki-doc prose-body diary-markdown"),
    ("components/wiki/Outliner.tsx", "placeholder-neutral-400 outline-none resize-none"),  # the bullet's textarea
    ("components/wiki/Outliner.tsx", "cursor-text min-h-[1.6em]"),  # the bullet's reading view
    ("components/wiki/AgentDiary.tsx", "const TEXT_CLS"),
    ("pages/Wiki.tsx", "function BlockLine"),
    ("pages/Wiki.tsx", "function BacklinkMarkdownMatch"),
    ("demo/pages/DemoAnswers.tsx", "<ReactMarkdown"),
    # Insights, actions, explanations
    ("pages/LifeInsights.tsx", "{renderNarrativeParagraph(para)}"),
    ("components/insights/UnifiedFindingCard.tsx", "{paragraph}"),
    ("components/insights/UnifiedFindingCard.tsx", "{insight.action}"),
    ("components/insights/UnifiedFindingCard.tsx", "{corrPara}"),
    ("components/insights/UnifiedFindingCard.tsx", "{finding.caveat}"),
    ("components/dashboard/CorrelationsCard.tsx", "{f.summary}"),
    ("components/dashboard/CorrelationsCard.tsx", "{cardPara}"),
    ("components/dashboard/CorrelationsCard.tsx", "{f.caveat}"),
    ("components/actions/ActionsSection.tsx", "{a.detail}"),
    ("components/dna/PrsDrawerBody.tsx", "{exp.whatItMeans}"),
    ("components/labs/LabsDrawer.tsx", "{item.whyCare}"),
    ("components/labs/LabsDrawer.tsx", "{item.meaning}"),
    ("pages/BloodTests.tsx", "{item.briefSummary}"),
    ("components/workouts/WorkoutsDrawer.tsx", "{pillar.whyCare}"),
    ("components/workouts/WorkoutsDrawer.tsx", "{pillar.meaning}"),
    ("pages/Workouts.tsx", "{pillar.summary}"),
    ("components/common/BrowserPage.tsx", "{description}"),
    ("pages/GeneDetail.tsx", "{p.summary}"),
    ("components/import/GenomeImport.tsx", "gVCF: a .genome bundle"),
    # Terms, privacy, landing
    ("pages/TermsOfService.tsx", "These Terms govern your access"),
    ("pages/PrivacyPolicy.tsx", "Autome is an open-source personal health and genomics platform"),
    ("pages/Login.tsx", "Drop a native 30x VCF"),
    ("pages/Login.tsx", "If you paid for 30x whole-genome sequencing"),
    ("pages/Login.tsx", "{row.summary}"),
    ("pages/Login.tsx", "{activeMed.guidance}"),
    ("pages/Login.tsx", "{item.body}"),
    ("pages/Login.tsx", "{item.detail}"),
    ("pages/Login.tsx", "{item.a}"),
    ("pages/landing/Visuals.tsx", "{ex.paragraphs.map"),
    ("pages/landing/Visuals.tsx", "Read tools stay fast and automatic"),
    ("pages/landing/Visuals.tsx", "Slept badly again"),
    ("pages/landing/Visuals.tsx", "{f.finding}"),
    ("pages/Waitlist.tsx", "We'll email {effectiveEmail} when there's a place for you."),
    ("pages/Waitlist.tsx", "{verified} isn't on the invitation list."),
    ("pages/Waitlist.tsx", "Four questions."),
    ("demo/pages/DemoJournal.tsx", "{p.body}"),
    # Empty states and setup steps
    ("components/common/EmptyState.tsx", "{body}</p>"),
    ("components/dashboard/SetupChecklist.tsx", "{s.body}"),
    ("components/onboarding/ConnectAI.tsx", "Separate from the MCP connection above."),
    ("components/onboarding/ConnectAI.tsx", "Pick the AI app you use below"),
    ("components/onboarding/McpSetup.tsx", "const STEP_LIST_CLS"),
    ("pages/ClaudeSetup.tsx", "{ALWAYS_ALLOW}"),
    ("components/dashboard/SetupChecklist.tsx", "{next.body}"),
    # Written notes, messages, reports
    ("components/support/SupportKit.tsx", "export function MessageText"),
    ("pages/WorkoutDetail.tsx", "{w.notes}"),
    ("pages/WorkoutDetail.tsx", "{ex.notes}"),
    ("components/WorkoutDetailSheet.tsx", "{exercise.notes}"),
    ("pages/ExerciseDetail.tsx", "{sess.notes.map((n, i) => ("),  # its label span stays mono
    ("pages/ExerciseDetail.tsx", "{b.content}"),
    ("pages/GeneDetail.tsx", "{b.content}"),
    ("pages/WorkoutDetail.tsx", "{b.content}"),
    ("components/health-history/HealthNotesSection.tsx", "{note.content}"),
    ("components/health-history/MedicalDocumentsSection.tsx", "{doc.body}"),
    ("components/health-history/PersonalConditionsSection.tsx", "{c.notes}</p>"),
    ("pages/Books.tsx", "{book.notes}"),
    ("pages/Links.tsx", "{bookmark.description}"),
    ("pages/Supplements.tsx", "{supplement.notes}"),
    ("components/gratitude/GratitudeCard.tsx", "export function GratitudeItems"),
    ("pages/SupplementDetail.tsx", "{period.notes}"),
    ("pages/SupplementDetail.tsx", "function Snippet"),
    ("pages/Supplements.tsx", "every period and the notes page stay on file"),
    ("pages/Glp1.tsx", "{r.missed_dose}"),
    ("pages/Glp1.tsx", "{d.note}"),
    ("components/imaging/ImagingStudyCard.tsx", "{study.report_findings}"),
    ("components/imaging/ImagingStudyCard.tsx", "{study.report_impression}"),
    ("components/imaging/DicomViewer.tsx", "{study.report_findings}"),
    ("components/imaging/DicomViewer.tsx", "{study.report_impression}"),
    ("components/dna/GenomeLabsBriefCard.tsx", "export function SafeMarkdownBody"),
    ("components/dna/GenomeLabsBriefCard.tsx", "Generate a clear, plain-English summary"),
    ("components/dna/GenomeLabsBriefCard.tsx", "For informational purposes only — not a medical diagnosis."),
    ("components/dna/BriefInsightDialog.tsx", "{explanation.summary}"),
    ("components/dna/BriefInsightDialog.tsx", "{explanation.what_to_do}"),
    ("components/dna/BriefInsightDialog.tsx", "Discuss genetic findings"),
    ("components/workouts/FitnessBriefCard.tsx", "Generate a plain-English fitness brief"),
    ("components/workouts/FitnessBriefCard.tsx", "{h.detail}"),
    ("components/workouts/FitnessBriefCard.tsx", "{FITNESS_BRIEF_DISCLAIMER}"),
]

# Styled like a paragraph (paragraph leading or a prose measure) at a body
# size, without .prose-body: a new narrative surface set in mono. The sweep
# can only find a paragraph by those classes; one styled some other way has
# to be listed in SURFACES. Lookarounds rather than \b, which never matches
# after a `]`.
PARAGRAPH_STYLE = re.compile(
    r"(?<![\w-])(leading-relaxed|leading-loose|leading-6|leading-7|leading-\[1\.[5-9]\d*\]|max-w-prose)(?![\w-])")
SMALL = re.compile(r"(?<![\w-])text-(xs|\[9px\]|\[10px\]|\[11px\])(?![\w-])")
PROSE_CLASS = re.compile(r"(?<![\w-])prose-body(?![\w-])")
# A form field: the line interpolates a *FIELD* class constant.
FIELD_USE = re.compile(r"\$\{[A-Z_]*FIELD[A-Z_]*\}")
# Looked at and kept mono: (file, a phrase from the line, why). An entry that
# matches no flagged line fails, like a stale SURFACES needle.
KEPT_MONO = [
    ("pages/Glp1.tsx", "font-semibold leading-relaxed", "clinician prompts: one-sentence alerts in semibold"),
    ("pages/CostAdmin.tsx", '<dl className="px-4 pb-4 space-y-2 text-sm leading-[1.75]">', "an admin list of cost definitions beside figures"),
    ("components/wiki/Collection.tsx", "const CELL_TEXT", "a table cell"),
    ("components/wiki/Collection.tsx", "placeholder:text-neutral-300", "a table cell's field"),
    ("components/dashboard/WorkoutsCard.tsx", "leading-7 sm:leading-7 font-bold tabular-nums", "a dashboard figure"),
]
# HUD-367 owns these and already sets its long-form text in .prose-body.
NOT_OURS = ("components/dna/", "components/genome/", "pages/DNA.tsx", "pages/VariantDetail.tsx", "pages/Pharmacogenomics.tsx")


FORWARD = ("function ", "export function ", "tab ===", "const ", "{sess.notes.map")


def _class_window(text, needle):
    """The class list that styles the element the needle points at: for a
    function or constant, the first class list after it; otherwise the
    nearest one before it (the needle's own element or its wrapper)."""
    i = text.index(needle)
    if needle.startswith(FORWARD):
        start = text.find("'", i) if needle.startswith("const ") else text.find("className=", i)
        return text[start:start + 300] if start >= 0 else ""
    end = i + len(needle)
    j = max(text.rfind("className=", 0, end), text.rfind("class: '", 0, end))
    return text[j:end] if j >= 0 else ""


def _narrative_surfaces(css):
    for rel, needle in SURFACES:
        text = (SRC / rel).read_text()
        if needle not in text:
            check(f"{rel}: {needle!r} still exists (update SURFACES if the code moved)", False)
            continue
        check(f"{rel}: {needle!r} sits in .prose-body", "prose-body" in _class_window(text, needle))

    # Rendered markdown keeps its headings, code and tables in mono.
    check(".prose-body sets headings, code and tables back to mono",
          re.search(r"\.prose-body :is\([^)]*h1[^)]*code[^)]*table\)\s*\{\s*@apply font-mono;", css) is not None)
    md = re.search(r"^\.diary-markdown \{([^}]*)\}", css, re.M)
    check(".diary-markdown is 15px at 1.6", md is not None and "font-size: 15px" in md.group(1) and "line-height: 1.6" in md.group(1))

    # The outliner's edit and read views must match or a tapped bullet jumps;
    # the agent rows, time column and glyph sit on the same 1.6 line (24px
    # from sm, 25.6px on a phone), and the bullet on its x-height.
    diary = (SRC / "components/wiki/AgentDiary.tsx").read_text()
    outliner = (SRC / "components/wiki/Outliner.tsx").read_text()
    check("no 1.75 leading left in the outliner or agent rows",
          "leading-[1.75]" not in outliner + diary and "26.25px" not in diary)
    check("BlockTime sits on a 24px first line", re.search(r"w-16 shrink-0 text-right text-\[11px\] leading-\[24px\]", diary) is not None)
    check("the agent glyph sits on a 25.6px / 24px first line", "text-[9px] leading-[25.6px] sm:leading-[24px]" in diary)
    check("BlockBullet centers on the first line's x-height", "mt-[10px] sm:mt-[9px] w-1.5 h-1.5 rounded-full" in diary)
    shared = 'prose-body text-base sm:text-[15px]'
    ta = re.search(r'className="prose-body w-full bg-transparent text-base sm:text-\[15px\] ', outliner)
    rv = re.search(r'className="prose-body text-base sm:text-\[15px\] text-neutral-900 dark:text-neutral-100 cursor-text', outliner)
    check(f"the outliner textarea and reading view share {shared}", ta is not None and rv is not None)

    flagged = []
    for f in sorted(SRC.rglob("*.tsx")):
        rel = str(f.relative_to(SRC))
        if rel.startswith(NOT_OURS):
            continue
        for n, ln in enumerate(f.read_text().splitlines(), 1):
            if PROSE_CLASS.search(ln) or FIELD_USE.search(ln):
                continue
            if PARAGRAPH_STYLE.search(ln) and not SMALL.search(ln):
                flagged.append((rel, n, ln))
    used = set()
    found = []
    for rel, n, ln in flagged:
        hit = [i for i, (kr, phrase, _why) in enumerate(KEPT_MONO) if kr == rel and phrase in ln]
        used.update(hit)
        if not hit:
            found.append(f"{rel}:{n}")
    stale = [f"{KEPT_MONO[i][0]}: {KEPT_MONO[i][1]!r}" for i in range(len(KEPT_MONO)) if i not in used]
    check("every KEPT_MONO entry matches a flagged line: " + "; ".join(stale), not stale)
    check("no paragraph-styled text outside .prose-body (or KEPT_MONO): " + ", ".join(found), not found)

if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
