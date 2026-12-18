#!/usr/bin/env python3
"""HUD-367 step 1: the DNA page fixes.

The variant page's back link reads where you came from; the insights fetch
has an error state; a failed run never shows the server's error_message; the
insight title, verdict and lead sizes; the PharmGKB browser and CPIC rows at
phone width.

Static checks over the source. `python frontend/test_dna_ia_fixes.py`.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
THEME = (ROOT.parent / "THEME.md").read_text()
failures = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def block(text, start, end):
    """The source between two markers, or '' if either is missing."""
    i = text.find(start)
    j = text.find(end, i + 1) if i >= 0 else -1
    return text[i:j] if i >= 0 and j > i else ""


def back_link():
    lib = (SRC / "lib/backLink.ts").read_text()
    variant = (SRC / "pages/VariantDetail.tsx").read_text()
    insights = (SRC / "components/dna/InsightRow.tsx").read_text()

    header = block(variant, "function VariantHeader", "\n}\n")
    check("VariantHeader reads location.state", "const { state } = useLocation()" in header and "readBackLink(state, BACK_FALLBACK)" in header)
    check("VariantHeader follows back with its own way back (HUD-367 step 4)", "state={backThen(state)}" in header)
    check("back link goes to the state's path", "to={back.to}" in header)
    check("back link shows the state's label", "‹ {back.label}" in header)
    check("back link is no longer hard-coded to /browser", 'to="/browser"' not in variant)
    check("'Back to browser' is gone", "Back to browser" not in variant)
    check("fallback is '‹ DNA' to /dna",
          re.search(r"BACK_FALLBACK = \{ to: '/dna', label: 'DNA' \}", variant) is not None)

    # State is untrusted: only an in-app path, never //host or /\host.
    # Behavior is pinned in test_back_link.py (run in node); these only
    # keep the two guards from being dropped together.
    check("isInAppPath rejects control chars, whitespace, backslash",
          "/[\\u0000-\\u001F\\u007F\\s\\\\]/" in lib)
    check("isInAppPath checks the resolved origin", "new URL(p, PROBE_ORIGIN).origin === PROBE_ORIGIN" in lib)
    check("backLink.ts has no imports (runs in node)", "\nimport " not in lib)

    cite = block(insights, "to={`/variant/${s.rsid}`}", "</Link>")
    check("insight citations pass back state", "state={citationState}" in cite)
    check("citation state labels 'Insights' and returns to the insight",
          "backState(citationBackPath(location.pathname, location.search, insight.id), 'Insights')" in insights)


def error_states():
    insights = (SRC / "components/dna/Insights.tsx").read_text()
    empty = (SRC / "components/common/EmptyState.tsx").read_text()

    check("InsightsSection reads isError", "const { data, isLoading, isError, isFetching, refetch } = useInsights()" in insights)
    err = block(insights, "if ((isError || retrying) && !data)", "\n  }\n")
    check("fetch error renders EmptyState bare", "<EmptyState" in err and "bare" in err)
    check("fetch error title is the fixed sentence", "title={INSIGHTS_COPY.loadFailed}" in err)
    check("Try again refetches", "onClick: () => { setRetrying(true); void refetch() }" in err)
    check("Try again reads Loading… while retrying",
          "label: retrying ? INSIGHTS_COPY.retrying : INSIGHTS_COPY.retry" in err)
    check("Try again is disabled while retrying", "disabled: retrying" in err)
    check("a retry keeps the error state, not the loading line", "if (isLoading && !retrying) {" in insights)
    check("retrying ends when the fetch settles", "if (!isFetching) setRetrying(false)" in insights)
    check("copy: Loading…", "retrying: 'Loading…'" in insights)
    check("Try again is outlined", "outline: true" in err)
    check("error state comes before the empty state",
          0 < insights.find("if ((isError || retrying) && !data)") < insights.find("title={INSIGHTS_COPY.emptyTitle}"))
    check("copy: Insights didn't load.", "loadFailed: \"Insights didn't load.\"" in insights)
    check("copy: Try again", "retry: 'Try again'" in insights)
    run_err = (SRC / "components/common/RunErrorLine.tsx").read_text()
    check("copy: Generation didn't finish. (no Try again)", "failed: \"Generation didn't finish.\"," in run_err)
    check("copy: sign-in expired", "signinExpired: 'Your Claude sign-in expired. Reconnect Claude in'," in run_err)
    check("sign-in copy links Settings", "<Link to={CLAUDE_SETTINGS_PATH}" in run_err and "CLAUDE_SETTINGS_PATH = '/settings#claude'" in run_err)
    check("a cancel shows no line", "if (!code || code === 'cancelled') return null" in run_err)

    check("EmptyState has an outline option", "outline?: boolean" in empty)
    check("EmptyState actions can be disabled", "disabled={a.disabled}" in empty)
    check("an outline action is never the filled pill",
          "i === 0 && !a.outline ? ACTION_PILL_CLS : SECONDARY_PILL_CLS" in empty)

    # error_message may be declared on the type and named in comments, but
    # nothing renders it.
    code = "\n".join(
        ln for ln in insights.splitlines()
        if not ln.strip().startswith(("//", "*", "/*", "{/*"))
    )
    uses = [ln.strip() for ln in code.splitlines() if "error_message" in ln and "error_message: string | null" not in ln]
    check("no error_message is rendered: " + "; ".join(uses), not uses)
    check("'Generation failed:' prefix is gone", "Generation failed:" not in insights)
    failed = insights[insights.find("data?.status === 'failed' && <RunErrorLine"):][:120]
    check("failed run keys RunErrorLine on error_code", "<RunErrorLine code={data.error_code ?? 'failed'} />" in failed)
    # HUD-367 step 2: with no insights the empty state always shows (it
    # holds Generate), so a cancelled first run is never a blank tab.
    check("a cancelled first run shows the empty state, not a blank tab",
          "{!hasInsights && !generating && (\n        <EmptyState" in insights)
    life = (SRC / "pages/LifeInsights.tsx").read_text()
    check("life insights keys RunErrorLine on error_code", "<RunErrorLine code={data.run.error_code ?? 'failed'} />" in life)
    check("life insights no longer renders run.error", "data.run.error}" not in life and "run.error &&" not in life)


def sizes():
    insights = (SRC / "components/dna/InsightRow.tsx").read_text()
    row = insights[insights.index("export function InsightRow"):]

    title = re.search(r'<span data-row="title" className="([^"]*)">\s*\{insight\.title\}', row)
    tcls = title.group(1).split() if title else []
    check("title is text-[17px] leading-snug font-semibold",
          all(c in tcls for c in ("text-[17px]", "leading-snug", "font-semibold")))
    check("title is mono (no font-body / prose-body)", "font-body" not in tcls and "prose-body" not in tcls)
    check("title has no other size", not any(re.fullmatch(r"text-(xs|sm|base|lg|\[\d+px\])", c) and c != "text-[17px]" for c in tcls))

    verdict = re.search(r"<p className=\{`([^`]*)`\}>\s*\{insight\.verdict\}\s*</p>", row)
    vcls = verdict.group(1) if verdict else ""
    check("verdict is text-[15px]", "text-[15px]" in vcls.split())
    check("verdict keeps the confidence weights", "${CONFIDENCE_CLS[insight.confidence]}" in vcls)
    check("verdict is no longer text-sm", "text-sm" not in vcls.split())
    # HUD-367 step 2 (geneticist): preliminary moved 400 -> 500; it read as disabled.
    check("CONFIDENCE_CLS keeps its weight order", all(s in insights for s in (
        "established: 'text-neutral-900 dark:text-white font-semibold'",
        "likely: 'text-neutral-600 dark:text-neutral-300 font-medium'",
        "preliminary: 'text-neutral-500 dark:text-neutral-400'",
    )))

    lead = re.search(r'<p [^>]*className="([^"]*)">\{insight\.summary\}</p>', row)
    lcls = lead.group(1).split() if lead else []
    check("lead is 15px Geist Sans", "prose-body" in lcls and "text-[15px]" in lcls)
    check("lead is neutral-700 / dark:neutral-300",
          "text-neutral-700" in lcls and "dark:text-neutral-300" in lcls)
    check("lead is no longer neutral-800", "text-neutral-800" not in lcls)

    flat = " ".join(THEME.split())
    check("THEME.md records the title size", "title (`text-[17px] leading-snug font-semibold`, mono, ink)" in flat)
    check("THEME.md records the verdict size", "the verdict under them at `text-[15px]`, weighted by confidence" in flat)
    check("THEME.md records the lead color", "the lead at 15px Geist Sans regular in `text-neutral-700 dark:text-neutral-300`" in flat)
    check("THEME.md drops the old 15px title line", "title (`text-[15px]` semibold)" not in THEME)
    check("THEME.md records the back link", "A detail page goes back where you came from" in THEME)


def phone_width():
    pgx = (SRC / "pages/Pharmacogenomics.tsx").read_text()
    bp = (SRC / "components/common/BrowserPage.tsx").read_text()

    header = block(pgx, "const header = (", "\n  )\n")
    check("PharmGKB header wraps below lg", "flex flex-wrap lg:flex-nowrap" in header)
    check("PharmGKB header has no sm:/md: classes (switches at lg)", "sm:" not in header and "md:" not in header)
    fixed = re.findall(r'className="[^"]*(?<![:\w-])(w-\d+)\b', header)
    check("PharmGKB header has no fixed width below lg: " + ", ".join(fixed), not fixed)
    check("Effect header is hidden below lg (rows stack)", 'className="hidden lg:block flex-1 min-w-0 pr-3">Effect' in header)

    check("PharmGKB rows pick the narrow layout below lg", "if (narrow) {" in pgx and "useNarrow('lg')" in pgx)
    check("PharmGKB rows set a phone row height", "rowHeight={narrow ? PGKB_ROW_NARROW : PGKB_ROW}" in pgx)
    narrow_row = block(pgx, "if (narrow) {", "\n          }\n")
    for needle in ("item.drug", "item.gene", "{evidence}", "{effect || '—'}", "item.phenotype_category", "{filing}"):
        check(f"phone row keeps {needle}", needle in narrow_row)
    check("phone row has no fixed column widths", re.search(r"(?<![:\w-])w-\d+\b", narrow_row) is None)
    check("BrowserPage re-measures on a row-height change", "virtualizer.measure()" in bp and "[rowHeight, virtualizer]" in bp)

    # The CPIC panel moved to /dna (HUD-367 step 3); its phone row is pinned
    # in test_pgx_single_variant.py.
    cpic_src = (SRC / "components/genome/CpicDiplotypes.tsx").read_text()
    cpic = block(cpic_src, "function slashBreaks", "const STATUS_LABEL")
    check("diplotype breaks only after a slash", "<wbr />" in cpic)
    check("diplotype renders through slashBreaks", "{g.diplotype ? slashBreaks(g.diplotype) : '—'}" in cpic_src)
    dip = re.search(r'<span className="([^"]*)"\s*title=\{g\.diplotype', cpic_src)
    dcls = dip.group(1).split() if dip else []
    check("diplotype has its own grid column below sm (col-start-2, min-w-0, never flex-1)",
          "col-start-2" in dcls and "min-w-0" in dcls and "flex-1" not in dcls)
    check("diplotype truncates from sm", "sm:truncate" in dcls)


def browse_back_links():
    """The SNPedia, Clinical and PharmGKB lists pass their own pill label and
    the current path and query, so back returns to the list you came from."""
    hook = (SRC / "hooks/useBackHere.ts").read_text()
    sources = (SRC / "lib/dnaSources.ts").read_text()
    dna = (SRC / "pages/DNA.tsx").read_text()
    check("useBackHere reads the current location", "useLocation()" in hook)
    check("useBackHere builds the path with pathHere", "backState(pathHere(pathname, search), label, carry)" in hook)
    for key, label in (("browse", "SNPedia"), ("clinical", "Clinical"), ("drugs", "Drugs")):
        check(f"pill label {key} is {label}", f"{{ id: '{key}', label: '{label}'," in sources)
    check("DNA.tsx pills read the shared labels", "const sourceTabs = SOURCE_TABS" in dna)

    for rel, n, key in (("pages/VariantBrowser.tsx", 1, "browse"), ("pages/ClinicalFindings.tsx", 2, "clinical"),
                        ("pages/Pharmacogenomics.tsx", 2, "drugs")):
        text = (SRC / rel).read_text()
        links = re.findall(r"<Link\b[^>]*?\bto=\{[^\n]*?/variant/[^>]*>", text, re.S)
        missing = [ln[:60] for ln in links if "state={backHere}" not in ln]
        check(f"{rel}: {len(links)} variant link(s) found (expected {n})", len(links) == n)
        check(f"{rel}: every variant link passes back state: " + "; ".join(missing), not missing)
        check(f"{rel}: back state names the source ({key})", f"useBackHere(SOURCE_LABEL.{key})" in text)
        check(f"{rel}: no generic Browse label", "BROWSE_LABEL" not in text)

    insights = (SRC / "components/dna/InsightRow.tsx").read_text()
    check("insight citations keep the Insights label", "'Insights')" in insights)
    check("THEME.md records the source labels", "pass their own pill label" in THEME)


def _run():
    back_link()
    browse_back_links()
    error_states()
    sizes()
    phone_width()


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
