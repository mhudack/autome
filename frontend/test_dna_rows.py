#!/usr/bin/env python3
"""HUD-367 step 2: collapsed insight rows and the header consolidation.

Static checks over the source. What the collapsed row shows is pinned by
rendering it in test_insight_row.py; this pins the structure around it:
the native disclosure, ?highlight= opening its row, the desktop grid, the
insights date on the coverage line, Regenerate at the foot, the evidence
filter as the last pill, and THEME.md.

`python frontend/test_dna_rows.py`.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
THEME = (ROOT.parent / "THEME.md").read_text()
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:200]}'}")
    if not cond:
        failures.append(name)


def row():
    r = (SRC / "components/dna/InsightRow.tsx").read_text()
    check("each insight is a native <details>", "<details\n      ref={ref}" in r and "</details>\n    </div>\n  )\n}" in r)
    # Heading navigation: an <h3> per insight, outside the summary (a
    # summary is a button; headings inside one are flattened away).
    check("each insight has an h3", '<h3 className="sr-only">{insight.title}</h3>' in r)
    check("the h3 is outside the summary", r.index('<h3 className="sr-only">') < r.index("<details\n      ref={ref}"))
    check("its <summary> is the collapsed row", '<summary\n        data-row="summary"' in r)
    check("the browser's own marker is hidden for the ▸", "list-none [&::-webkit-details-marker]:hidden" in r)
    check("the ▸ turns when open", "group-open:rotate-90" in r)
    check("the summary has a visible focus ring", "focus-visible:outline" in r)

    summary = r[r.index('<summary\n        data-row="summary"'):r.index('</summary>')]
    check("no heading inside the summary", "<h3" not in summary)
    for needle, what in (("{insight.title}", "title"), ("{insight.verdict}", "verdict"), ("<TierBadge", "tier badge"),
                         (">Early research</span>", "early research"), ("{insight.confidence}", "confidence"),
                         ('data-qualifier="depth"', "depth caveat"), ('data-qualifier="call"', "call qualifiers"),
                         ("{insight.summary}", "lead")):
        check(f"{what} is in the summary", needle in summary)
    detail = r[r.index('</summary>'):]
    for needle, what in (("{insight.body}", "body"), ("<FactList", "facts"),
                         ("{insight.technical_detail}", "technical detail"), ("state={citationState}", "citations"),
                         ("<ReportProblem", "report a problem")):
        check(f"{what} is inside the disclosure", needle in detail)
    check("depthWarning is the shared rule", "depthWarning(insight.min_depth)" in r)
    check("rowQualifiers is the shared rule", "const qualifiers = rowQualifiers(insight.sources)" in r)
    check("the lead is never clamped", "line-clamp" not in r and "truncate" not in summary)
    check("T3 rows are not dimmed as a whole", "opacity-80" not in r)
    check("preliminary is neutral-500", "preliminary: 'text-neutral-500 dark:text-neutral-400'," in r)

    # ?highlight= opens the row and scrolls to it, through the DOM so the
    # reader can still close it.
    eff = r[r.index("useEffect(() => {"):r.index("}, [highlighted])")]
    check("highlight opens the row", "ref.current.open = true" in eff)
    check("highlight scrolls its top into view", "scrollIntoView({ behavior: 'smooth', block: 'start' })" in eff)
    check("not centered", "block: 'center'" not in r)
    check("the row's scroll margin clears the sticky header",
          "scroll-mt-[calc(3.5rem+env(safe-area-inset-top)+12px)] sm:scroll-mt-[calc(4rem+env(safe-area-inset-top)+12px)]" in r
          and "${ROW_SCROLL_MT}" in r)
    hdr = "".join(p.read_text() for p in (SRC / "components/layout").glob("*.tsx"))
    check("…and matches the header's height (h-14 sm:h-16, safe-area top)",
          "h-14 sm:h-16" in hdr and "pt-[env(safe-area-inset-top)]" in hdr)
    check("open is not a controlled prop", re.search(r"<details[^>]*\bopen=", r) is None)

    # Phone: title and ▸, then marks, verdict, caveat. From lg: columns.
    check("phone grid: title | ▸", "grid grid-cols-[minmax(0,1fr)_auto]" in summary)
    check("lg grid: title | verdict | marks | ▸", "lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)_auto_auto]" in summary)
    check("marks on their own line on a phone, column 3 from lg",
          "col-span-2 row-start-2 lg:col-span-1 lg:col-start-3 lg:row-start-1 lg:justify-self-end" in summary)
    check("verdict under the marks on a phone, column 2 from lg",
          "col-span-2 row-start-3 lg:col-span-1 lg:col-start-2 lg:row-start-1" in summary)
    check("the ▸ beside the title, last column from lg", "col-start-2 row-start-1 lg:col-start-4 justify-self-end" in summary)
    # Order in the DOM, for a screen reader: title, marks, verdict, caveat.
    order = [summary.index(n) for n in ("{insight.title}", "<TierBadge", "{insight.verdict}", "data-qualifier-slot",
                                         "{insight.summary}")]
    check("summary reads title, marks, verdict, qualifiers, lead", order == sorted(order), order)
    check("qualifier slot under the verdict", "col-span-2 row-start-4 lg:col-span-1 lg:col-start-2 lg:row-start-2" in summary)
    check("lead across the row", "col-span-2 row-start-5 lg:col-span-4 lg:col-start-1 lg:row-start-3" in summary)

    ins = (SRC / "components/dna/Insights.tsx").read_text()
    check("InsightRow stays intact in its own file", "export function InsightRow" in (SRC / "components/dna/InsightRow.tsx").read_text())
    check("permalink finding/highlight param is parsed safely", "parseHighlight(searchParams.get('finding') ?? searchParams.get('highlight'))" in ins)


def header():
    ins = (SRC / "components/dna/Insights.tsx").read_text()
    dna = (SRC / "pages/DNA.tsx").read_text()

    check("no 'Generated' line above the list", "`Generated ${generatedOn}`" not in ins and "formatServerDate" not in ins)
    check("the insights date is on the coverage line", "const dateTail = generatedOn ? ` · Insights ${generatedOn}` : ''" in dna)
    check("WGS coverage line carries it", "{genome.build_original || 'GRCh38'}{dateTail}" in dna)
    check("chip coverage line carries it", "→ GRCh38{dateTail}" in dna)
    check("only on the Medications tab",
          "<GenomeSourceHeader insightsDate={activeTab === 'medications'} />" in dna)
    hdr = dna[dna.index("function GenomeSourceHeader"):]
    check("without a coverage line the date stands alone",
          hdr.index("return <CoverageLabel>Insights {generatedOn}</CoverageLabel>") < hdr.index("if (!genome?.source || !data) return null"))
    check("the date reads the section's own query (no second request)",
          bool(re.search(
              r"useQuery\(\{\s*queryKey:\s*INSIGHTS_QUERY_KEY,\s*queryFn:\s*fetchInsights,\s*enabled:\s*insightsDate\b",
              dna,
          ))
          and bool(re.search(
              r"useQuery\(\{\s*queryKey:\s*INSIGHTS_QUERY_KEY,\s*queryFn:\s*fetchInsights\b",
              ins,
          )))

    check("'Showing all evidence.' is gone", "Showing all evidence." not in ins)
    check("no Regenerate button on Brief", "INSIGHTS_COPY.regenerate" not in ins and "{hasInsights ? 'Regenerate' : 'Generate insights'}" not in ins)
    check("Cancel lives in the progress card",
          ins.index("{generating && (") < ins.index("{stopping ? 'Stopping…' : 'Cancel'}") < ins.index("data?.status === 'failed'"))
    check("Generate insights is the empty state's action",
          "label: regenerate.isPending ? INSIGHTS_COPY.starting : INSIGHTS_COPY.generate" in ins)
    check("empty-state copy keeps the old words",
          "emptyTitle: 'No insights yet'," in ins and "emptyBody: 'Generation takes a few minutes.'," in ins)


def theme():
    check("THEME.md has the collapsed finding row", "**Collapsed finding row" in THEME)
    check("…with the qualifier rule", "Every mark that qualifies the verdict stays on the collapsed row" in THEME)
    check("…and the test that holds it", "test_insight_row.py" in THEME)
    check("THEME.md: Regenerate at the foot", "Regenerate is a quiet text button at the foot" in THEME)
    flat = " ".join(THEME.split())
    check("THEME.md: the lead is on the row because leads carry hedges", "the lead is on the row, whole, because leads carry hedges" in flat.lower())
    check("THEME.md: confirmation and call quality ride the row", "unconfirmed; needs clinical confirmation" in flat
          and "call's quality label" in flat)
    check("THEME.md: preliminary is neutral-500", "`preliminary` is `text-neutral-500" in flat)


def _run():
    row()
    header()
    theme()


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
