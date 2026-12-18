#!/usr/bin/env python3
"""HUD-533 / HUD-539: Consolidated Insights (/insights) page, Daily nav, redirects & lazy bundle checks.

Verifies:
  1. Daily nav has ONE consolidated Insights item at /insights (first in dailyItems),
     with no separate /narrative or /correlations entries.
  2. AppRoutes renders Insights at /insights and redirects /narrative -> /insights
     and /correlations -> /insights?view=statistical#findings (or ?category=<cat>#findings)
     via pure safe redirect helpers.
  3. Insights.tsx locks shared chrome across 3 sibling tabs (Narrative, Genome & Labs Brief,
     DNA Insights — no separate Correlations tab), uses accessible underline tabs (>=44px
     mobile tap targets), lazy-loads Brief & DNA Insights via React.lazy + Suspense, and
     stays Recharts-free.
  4. LifeInsights.tsx hosts the Daily Narrative + unified Findings feed with inline folded
     correlations, single-row filter rail, window selector, Regenerate/Cancel, Refresh stats,
     and unified Pin/Dismiss.
  5. Dashboard links (CorrelationsCard, DailyHealthSection) point to /insights (pre-filtered
     into #findings for correlations); prefetchBoot.ts & routePrefetch.ts prefetch Insights
     without importing any removed Correlations page or calling fetch.
  6. Runtime unit tests (esbuild + node) on src/lib/insightsNav.ts covering 3-tab resolution,
     backward-compatible /correlations and ?tab=correlations filter resolution, scroll triggers,
     legacy ?tab=<category> upgrades, and open-redirect safety.

Plain Python, no pytest: `python frontend/test_insights_consolidation.py`.
"""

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


def test_source_guards() -> None:
    print("\ntest_source_guards")
    layout = strip_comments(read("components/layout/Layout.tsx"))
    icons = strip_comments(read("components/layout/NavIcons.tsx"))
    routes = strip_comments(read("AppRoutes.tsx"))
    insights = strip_comments(read("pages/Insights.tsx"))
    life = strip_comments(read("pages/LifeInsights.tsx"))
    unified_card = strip_comments(read("components/insights/UnifiedFindingCard.tsx"))
    prefetch = strip_comments(read("lib/prefetchBoot.ts"))
    route_prefetch = strip_comments(read("lib/routePrefetch.ts"))
    card = strip_comments(read("components/dashboard/CorrelationsCard.tsx"))
    daily = strip_comments(read("components/dashboard/DailyHealthSection.tsx"))

    # 1. Single Daily nav item: Insights at /insights, first in dailyItems
    m_daily = re.search(r"const dailyItems: NavItem\[\] = \[(.*?)\]", layout, re.S)
    daily_block = m_daily.group(1) if m_daily else ""
    paths = re.findall(r"path:\s*'([^']+)'", daily_block)
    check(
        "dailyItems leads with single /insights item (no /narrative or /correlations)",
        bool(paths)
        and paths[0] == "/insights"
        and "/narrative" not in paths
        and "/correlations" not in paths
        and "label: 'Insights'" in daily_block,
        f"paths={paths}",
    )
    check(
        "NavIcons supports 'insights' icon name",
        "'insights'" in icons and "case 'insights':" in icons,
    )

    # 2. Canonical /insights route + query-preserving redirects
    check(
        "AppRoutes lazy-loads pages/Insights (and not LifeInsights/Correlations directly)",
        "import('./pages/Insights')" in routes
        and "import('./pages/LifeInsights')" not in routes
        and "import('./pages/Correlations')" not in routes,
    )
    check(
        "AppRoutes maps /insights to <Insights /> and redirects /narrative and /correlations",
        'path="/insights"' in routes
        and "<Insights />" in routes
        and 'path="/narrative"' in routes
        and "buildNarrativeRedirect(search, hash)" in routes
        and 'path="/correlations"' in routes
        and "buildCorrelationsRedirect(search, hash)" in routes,
    )

    # 3. Tabbed Insights.tsx has 2 tabs (Daily Brief, DNA Insights). HUD-548 folded
    #    the Genome & Labs and Fitness briefs into the Daily Brief as sections.
    sections = strip_comments(read("components/insights/DailyBriefSections.tsx"))
    check(
        "Insights.tsx defines exactly 2 underline tabs (Daily Brief, DNA Insights)",
        "id: 'narrative', label: 'Daily Brief'" in insights
        and "id: 'dna', label: 'DNA Insights'" in insights
        and "id: 'brief'" not in insights
        and "id: 'fitness'" not in insights
        and "id: 'correlations'" not in insights
        and "label: 'Correlations'" not in insights
        and insights.index("id: 'narrative'") < insights.index("id: 'dna'"),
    )
    check(
        "Insights.tsx lazy-loads DNA Insights; DailyBriefSections lazy-loads both briefs (no Correlations page import)",
        "import('../components/dna/DnaInsightsTab')" in insights
        and "<Suspense" in insights
        and "<DnaInsightsTab />" in insights
        and "import('./Correlations')" not in insights
        and "import Correlations" not in insights
        and "GenomeLabsBriefCard" not in insights
        and "<DailyBriefSections section={briefSection} scrollKey={locationKey} />" in insights
        and "resolveBriefSection(searchParams, hash)" in insights
        and "import('../dna/GenomeLabsBriefCard')" in sections
        and "import('../workouts/FitnessBriefCard')" in sections
        and "<Suspense" in sections
        and "IntersectionObserver" in sections
        and "{afterNarrative}" in life,
    )
    dna_tab = strip_comments(read("components/dna/DnaInsightsTab.tsx"))
    check(
        "DnaInsightsTab wraps InsightsSection + ApoeChoice in GenomeGate",
        "<GenomeGate>" in dna_tab
        and "<ApoeChoice />" in dna_tab
        and "<InsightsSection />" in dna_tab,
    )
    dna_page = strip_comments(read("pages/DNA.tsx"))
    check(
        "DNA.tsx removes GenomeLabsBriefCard and InsightsSection and redirects legacy insights links via buildDnaInsightsRedirect",
        "GenomeLabsBriefCard" not in dna_page
        and "<InsightsSection" not in dna_page
        and "buildDnaInsightsRedirect(searchParams, hash)" in dna_page
        and "id: 'browse', label: 'Browser'" in dna_page,
    )
    vb = strip_comments(read("pages/VariantBrowser.tsx"))
    imp = strip_comments(read("pages/ImportantFindings.tsx"))
    check(
        "VariantBrowser and ImportantFindings hide wide Repute/rsID columns below sm/md to prevent mobile overlap",
        "hidden sm:block w-20 shrink-0" in vb
        and "hidden md:block w-56 shrink-0" in vb
        and "useNarrow('md')" in vb
        and "hidden sm:block w-20 shrink-0" in imp
        and "hidden md:block w-56 shrink-0" in imp
        and "useNarrow('md')" in imp,
    )
    check(
        "Insights.tsx has locked header + accessible underline tablist with >=44px mobile tap targets",
        'role="tablist"' in insights
        and 'role="tab"' in insights
        and 'role="tabpanel"' in insights
        and "min-h-[44px]" in insights
        and "after:border-b-2" in insights
        and "resolveInsightsTab(searchParams)" in insights,
    )
    check(
        "Insights.tsx, LifeInsights.tsx, and UnifiedFindingCard.tsx stay Recharts-free and have zero dangerouslySetInnerHTML",
        all(
            "recharts" not in src.lower()
            and "panelKit" not in src
            and "dangerouslySetInnerHTML" not in src
            for src in (insights, life, unified_card)
        ),
    )

    # 4. Unified Narrative + Findings feed in LifeInsights.tsx
    check(
        "LifeInsights.tsx hosts unified Findings feed with Regenerate/Cancel, window toggle, Refresh stats, and unified Pin/Dismiss",
        'to="/correlations"' not in life
        and "Correlations →" not in life
        and "<h1" not in life
        and "Regenerate" in life
        and "Cancel" in life
        and 'id="findings"' in life
        and "buildUnifiedFindings(" in life
        and "resolveFindingsFilter(searchParams)" in life
        and "resolveFindingsWindow(searchParams)" in life
        and "shouldScrollToFindings(searchParams, hash)" in life
        and "/api/insights/life/state" in life
        and "Refresh stats" in life
        and "<UnifiedFindingCard" in life,
    )

    # 5. Dashboard links, prefetchBoot, and routePrefetch
    check(
        "CorrelationsCard links directly into /insights unified Findings (#findings) with category deep-links",
        'to="/insights?view=statistical#findings"' in card
        and "to={`/insights?category=${f.category}#findings`}" in card
        and 'to="/correlations"' not in card
        and "tab=correlations" not in card,
    )
    check(
        "DailyHealthSection InsightsLine links to /insights",
        'to="/insights"' in daily and 'to="/narrative"' not in daily,
    )
    check(
        "prefetchBoot.ts handles /insights (including brief, fitness, dna tab chunks), /narrative, /correlations without removed Correlations chunk or fetch",
        "import('../pages/Insights')" in prefetch
        and "import('../components/workouts/FitnessBriefCard')" in prefetch
        and "import('../pages/Correlations')" not in prefetch
        and "fetch(" not in prefetch,
    )
    check(
        "routePrefetch.ts maps /insights, /narrative, and /correlations to Insights without fetch",
        "'/insights': () => import('../pages/Insights')" in route_prefetch
        and "'/narrative': () => import('../pages/Insights')" in route_prefetch
        and "'/correlations': () => import('../pages/Insights')" in route_prefetch
        and "fetch(" not in route_prefetch,
    )


def test_runtime_insights_nav() -> None:
    print("\ntest_runtime_insights_nav")
    if not ESBUILD.exists():
        check("esbuild available", False, f"missing {ESBUILD}")
        return

    nav_path = json.dumps(str(SRC / "lib" / "insightsNav.ts"))
    script = f"""
import {{
  resolveInsightsTab,
  resolveBriefSection,
  resolveCorrelationCategory,
  resolveFindingsFilter,
  resolveFindingsWindow,
  shouldScrollToFindings,
  buildNarrativeRedirect,
  buildCorrelationsRedirect,
  buildDnaInsightsRedirect,
  buildWorkoutsInsightsRedirect,
}} from {nav_path};

function assert(cond: boolean, msg: string) {{
  if (!cond) throw new Error(msg);
}}

// resolveInsightsTab (4 tabs; legacy tab=correlations resolves to unified narrative tab)
assert(resolveInsightsTab(new URLSearchParams("")) === "narrative", "default tab is narrative");
assert(resolveInsightsTab(new URLSearchParams("tab=narrative")) === "narrative", "explicit narrative");
assert(resolveInsightsTab(new URLSearchParams("tab=brief")) === "narrative", "legacy brief tab resolves to the Daily Brief");
assert(resolveInsightsTab(new URLSearchParams("tab=fitness")) === "narrative", "legacy fitness tab resolves to the Daily Brief");
assert(resolveBriefSection(new URLSearchParams("tab=brief")) === "genome-labs", "legacy brief tab opens Genome & Labs");
assert(resolveBriefSection(new URLSearchParams("tab=fitness")) === "training", "legacy fitness tab opens Training");
assert(resolveBriefSection(new URLSearchParams(""), "#training") === "training", "#training hash");
assert(resolveBriefSection(new URLSearchParams(""), "#genome-labs") === "genome-labs", "#genome-labs hash");
assert(resolveBriefSection(new URLSearchParams("tab=dna"), "") === null, "dna tab has no brief section");
assert(resolveBriefSection(new URLSearchParams(""), "#findings") === null, "#findings is not a brief section");
assert(resolveInsightsTab(new URLSearchParams("tab=dna")) === "dna", "dna tab");
assert(resolveInsightsTab(new URLSearchParams("tab=correlations")) === "narrative", "legacy correlations tab resolves to narrative");
assert(resolveInsightsTab(new URLSearchParams("tab=unknown")) === "narrative", "unknown tab falls back to narrative");

// resolveFindingsFilter
assert(resolveFindingsFilter(new URLSearchParams("")) === "all", "default filter is all");
assert(resolveFindingsFilter(new URLSearchParams("tab=correlations")) === "statistical", "legacy tab=correlations selects statistical");
assert(resolveFindingsFilter(new URLSearchParams("tab=correlations&category=labs_longitudinal")) === "labs_longitudinal", "legacy tab=correlations + category selects category");
assert(resolveFindingsFilter(new URLSearchParams("tab=correlations&category=genetics_clinical")) === "genetics_clinical", "legacy tab=correlations + genetics selects genetics_clinical");
assert(resolveFindingsFilter(new URLSearchParams("tab=correlations&category=fast_moving")) === "fast_moving", "legacy tab=correlations + fast_moving selects fast_moving");
assert(resolveFindingsFilter(new URLSearchParams("view=statistical")) === "statistical", "view=statistical");
assert(resolveFindingsFilter(new URLSearchParams("view=actionable")) === "actionable", "view=actionable");
assert(resolveFindingsFilter(new URLSearchParams("view=pinned")) === "pinned", "view=pinned");
assert(resolveFindingsFilter(new URLSearchParams("category=labs_longitudinal&view=actionable")) === "labs_longitudinal", "category takes precedence over view");
assert(resolveFindingsFilter(new URLSearchParams("view=evil&category=bad")) === "all", "invalid filter params fall back to all");

// resolveFindingsWindow
assert(resolveFindingsWindow(new URLSearchParams("")) === 180, "default window 180");
assert(resolveFindingsWindow(new URLSearchParams("window=90")) === 90, "window 90");
assert(resolveFindingsWindow(new URLSearchParams("window=365")) === 365, "window 365");
assert(resolveFindingsWindow(new URLSearchParams("window=999")) === 180, "invalid window falls back to 180");

// shouldScrollToFindings
assert(shouldScrollToFindings(new URLSearchParams(""), "") === false, "plain /insights does not auto-scroll");
assert(shouldScrollToFindings(new URLSearchParams("tab=correlations"), "") === true, "legacy tab=correlations scrolls to findings");
assert(shouldScrollToFindings(new URLSearchParams("view=statistical"), "") === true, "view=statistical scrolls to findings");
assert(shouldScrollToFindings(new URLSearchParams("category=labs_longitudinal"), "") === true, "category scrolls to findings");
assert(shouldScrollToFindings(new URLSearchParams(""), "#findings") === true, "#findings hash scrolls to findings");
assert(shouldScrollToFindings(new URLSearchParams("tab=dna&category=labs_longitudinal"), "#findings") === false, "non-narrative tab never scrolls to findings");
assert(shouldScrollToFindings(new URLSearchParams("tab=fitness&category=labs_longitudinal"), "#findings") === false, "fitness tab never scrolls to findings");
assert(shouldScrollToFindings(new URLSearchParams("tab=brief&view=statistical"), "#findings") === false, "brief tab never scrolls to findings");

// buildWorkoutsInsightsRedirect (HUD-545)
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("")) === null, "plain /workouts stays on /workouts");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=overview")) === null, "/workouts?tab=overview stays on /workouts");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=strength")) === null, "/workouts?tab=strength stays on /workouts");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=muscles")) === null, "/workouts?tab=muscles stays on /workouts");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=cardio")) === null, "/workouts?tab=cardio stays on /workouts");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=log")) === null, "/workouts?tab=log stays on /workouts");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=insights")) === "/insights?tab=fitness", "legacy /workouts?tab=insights redirects to literal /insights?tab=fitness");
assert(buildWorkoutsInsightsRedirect(new URLSearchParams("tab=insights&next=//evil.example")) === "/insights?tab=fitness", "legacy /workouts?tab=insights ignores extra untrusted params (no open redirect)");

// buildDnaInsightsRedirect
assert(buildDnaInsightsRedirect(new URLSearchParams("")) === null, "plain /dna stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=browse")) === null, "/dna?tab=browse stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=gwas")) === null, "/dna?tab=gwas stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=scores")) === null, "/dna?tab=scores stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=scores&domain=medications")) === null, "/dna?tab=scores&domain=medications stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=medications&med=clopidogrel")) === null, "/dna?tab=medications stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=ancestry")) === null, "/dna?tab=ancestry stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("domain=medications")) === null, "legacy domain=medications stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=insights&domain=medications&highlight=12")) === null, "legacy tab=insights&domain=medications stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=overview&domain=medications")) === null, "legacy tab=overview&domain=medications stays on /dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=insights")) === "/insights?tab=dna", "legacy tab=insights redirects to /insights?tab=dna");
assert(
  buildDnaInsightsRedirect(new URLSearchParams("tab=insights&domain=heart-metabolic&highlight=42"), "#sec")
    === "/insights?tab=dna&domain=heart-metabolic&highlight=42#sec",
  "legacy tab=insights preserves domain, highlight, and safe hash",
);
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=findings")) === "/insights?tab=dna", "legacy tab=findings redirects to /insights?tab=dna");
assert(buildDnaInsightsRedirect(new URLSearchParams("tab=overview")) === "/insights?tab=dna", "legacy tab=overview redirects to /insights?tab=dna");
assert(
  buildDnaInsightsRedirect(new URLSearchParams("domain=brain&highlight=12")) === "/insights?tab=dna&domain=brain&highlight=12",
  "bare domain+highlight deep-link redirects to /insights?tab=dna",
);
assert(buildDnaInsightsRedirect(new URLSearchParams("finding=9")) === "/insights?tab=dna&finding=9", "bare finding deep-link redirects");
assert(buildDnaInsightsRedirect(new URLSearchParams("system=heart-metabolic")) === "/insights?tab=dna&system=heart-metabolic", "bare system deep-link redirects");
assert(buildDnaInsightsRedirect(new URLSearchParams("rec=ldl")) === "/insights?tab=dna&rec=ldl", "bare rec deep-link redirects");
assert(buildDnaInsightsRedirect(new URLSearchParams("apoe=1")) === "/insights?tab=dna&apoe=1", "bare apoe deep-link redirects");
assert(buildDnaInsightsRedirect(new URLSearchParams("gvr=ldl_prs")) === "/insights?tab=dna&gvr=ldl_prs", "bare gvr deep-link redirects");
assert(
  buildDnaInsightsRedirect(new URLSearchParams("tab=insights"), "//evil.example") === "/insights?tab=dna",
  "rejects non-# hash in DNA redirect",
);

// resolveCorrelationCategory
assert(resolveCorrelationCategory(new URLSearchParams("")) === "all", "default category is all");
assert(resolveCorrelationCategory(new URLSearchParams("category=fast_moving")) === "fast_moving", "fast_moving");
assert(resolveCorrelationCategory(new URLSearchParams("category=labs_longitudinal")) === "labs_longitudinal", "labs_longitudinal");
assert(resolveCorrelationCategory(new URLSearchParams("category=genetics_clinical")) === "genetics_clinical", "genetics_clinical");
assert(resolveCorrelationCategory(new URLSearchParams("category=evil")) === "all", "invalid category falls back to all");

// buildNarrativeRedirect
assert(buildNarrativeRedirect("", "") === "/insights", "plain /narrative -> /insights");
assert(buildNarrativeRedirect("?from=dash", "#top") === "/insights?from=dash#top", "preserves search and hash");
assert(buildNarrativeRedirect("?next=https://evil.example", "") === "/insights?next=https%3A%2F%2Fevil.example", "never open-redirects");
assert(buildNarrativeRedirect("", "//evil.example") === "/insights", "rejects non-# hash");
assert(buildNarrativeRedirect("", "#bad\\nline") === "/insights", "rejects control chars in hash");

// buildCorrelationsRedirect (HUD-539: redirects into unified /insights Findings with #findings anchor)
assert(
  buildCorrelationsRedirect("", "") === "/insights?view=statistical#findings",
  "plain /correlations -> /insights?view=statistical#findings",
);
assert(
  buildCorrelationsRedirect("?window=90&q=sleep", "#sec") === "/insights?view=statistical&window=90&q=sleep#sec",
  "preserves window, q, and explicit safe hash",
);
assert(
  buildCorrelationsRedirect("?tab=fast_moving&window=365", "") === "/insights?category=fast_moving&window=365#findings",
  "upgrades legacy ?tab=<category> to category with #findings anchor",
);
assert(
  buildCorrelationsRedirect("?tab=fast_moving&category=labs_longitudinal", "") === "/insights?category=labs_longitudinal#findings",
  "explicit category wins over legacy tab",
);
assert(
  buildCorrelationsRedirect("?tab=all&window=90", "") === "/insights?view=statistical&window=90#findings",
  "legacy tab=all maps cleanly to view=statistical",
);
assert(
  buildCorrelationsRedirect("?tab=evil&window=90", "") === "/insights?view=statistical&window=90#findings",
  "invalid legacy tab does not pollute category",
);
const evilRedirect = buildCorrelationsRedirect("?redirect=//evil.example", "//evil.example");
assert(
  evilRedirect.startsWith("/insights?view=statistical") && evilRedirect.endsWith("#findings") && !evilRedirect.startsWith("//"),
  "strictly rooted at /insights with safe #findings hash (no open redirect)",
);

console.log("ok");
"""
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "entry.ts"
        out = pathlib.Path(tmp) / "entry.cjs"
        entry.write_text(script, encoding="utf-8")
        subprocess.run(
            [
                str(ESBUILD),
                str(entry),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--log-level=error",
                f"--outfile={out}",
            ],
            check=True,
            cwd=ROOT,
        )
        res = subprocess.run(["node", str(out)], capture_output=True, text=True)
    check(
        "insightsNav pure helpers pass all redirect, query-param, and security assertions",
        res.returncode == 0 and res.stdout.strip() == "ok",
        (res.stderr or res.stdout).strip(),
    )


def _run() -> None:
    test_source_guards()
    test_runtime_insights_nav()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
