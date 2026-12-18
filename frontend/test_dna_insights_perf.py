#!/usr/bin/env python3
"""HUD-546: DNA Insights loading-speed, parallel-prefetch & APOE-safety guards.

Verifies:
  1. `lib/dnaPrefetch.ts` stays free of React components, NEVER prefetches
     `/api/genome/apoe`, short-circuits for `has_genome === false`, and fires
     `dna/insights`, `prior-phenotype`, `genome/qc`, and `preferences` in parallel.
  2. `DnaInsightsTab.tsx` triggers `prefetchDnaInsights(queryClient, { eager: true })`
     on mount while keeping `<GenomeGate>`, `<ApoeChoice />`, and `<InsightsSection />`.
  3. `pages/Insights.tsx` prefetches chunk + data on hover/focus of the DNA Insights
     tab and warms DNA Insights on idle only when `genome-connect` confirms a genome.
  4. `components/dna/Insights.tsx` uses `DNA_INSIGHTS_STALE_MS`, defers `/api/actions`
     until a finding drawer is requested (`findingParam != null`), memoizes body-system
     directory sorting (`domainSummaries`), and renders `ModuleSkeleton` while loading.
  5. `GenesVsRealityCard.tsx` reserves `ModuleSkeleton` while `!compact && isLoading`.
  6. Runtime esbuild+node tests on `prefetchDnaInsights` covering no-genome short-circuit,
     eager parallel wave, speculative confirmed/unconfirmed genome checks, and zero APOE fetch.

Plain Python, no pytest: `python3 frontend/test_dna_insights_perf.py`.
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
    dna_prefetch = strip_comments(read("lib/dnaPrefetch.ts"))
    dna_insights = strip_comments(read("lib/dnaInsights.ts"))
    dna_tab = strip_comments(read("components/dna/DnaInsightsTab.tsx"))
    insights_page = strip_comments(read("pages/Insights.tsx"))
    insights_comp = strip_comments(read("components/dna/Insights.tsx"))
    gvr = strip_comments(read("components/dna/GenesVsRealityCard.tsx"))
    dna_page = strip_comments(read("pages/DNA.tsx"))
    prefetch_boot = strip_comments(read("lib/prefetchBoot.ts"))
    route_prefetch = strip_comments(read("lib/routePrefetch.ts"))

    check(
        "dnaPrefetch.ts stays free of React and NEVER prefetches /api/genome/apoe",
        "from 'react'" not in dna_prefetch
        and "/api/genome/apoe" not in dna_prefetch
        and "APOE_QUERY_KEY" not in dna_prefetch
        and "has_genome === false" in dna_prefetch,
    )
    check(
        "dnaInsights.ts exports DNA_INSIGHTS_STALE_MS and passes AbortSignal to fetchInsights",
        "export const DNA_INSIGHTS_STALE_MS" in dna_insights
        and "signal: ctx?.signal" in dna_insights,
    )
    check(
        "DnaInsightsTab.tsx runs eager parallel prefetch while keeping GenomeGate + ApoeChoice + InsightsSection",
        "prefetchDnaInsights(queryClient, { eager: true })" in dna_tab
        and "<GenomeGate>" in dna_tab
        and "<ApoeChoice />" in dna_tab
        and "<InsightsSection />" in dna_tab,
    )
    check(
        "pages/Insights.tsx prefetches DNA Insights chunk + queries on hover/focus and genome-gated idle",
        "prefetchDnaInsights(queryClient)" in insights_page
        and "onConfirmedGenome" in insights_page
        and "requestIdleCallback" in insights_page
        and "onPointerEnter={() => prefetchTab(tab.id)}" in insights_page,
    )
    check(
        "components/dna/Insights.tsx uses DNA_INSIGHTS_STALE_MS, defers /api/actions, memoizes domainSummaries, and uses ModuleSkeleton",
        "staleTime: DNA_INSIGHTS_STALE_MS" in insights_comp
        and "useHealthActions(hasInsightsLoaded && findingParam != null)" in insights_comp
        and "const domainSummaries = useMemo(" in insights_comp
        and "const drawerSystemLists = useMemo(" in insights_comp
        and 'title="What stands out for you"' in insights_comp,
    )
    check(
        "GenesVsRealityCard.tsx renders calm ModuleSkeleton while loading non-compact view",
        "if (!compact && isLoading && rows.length === 0)" in gvr
        and 'title="Genes vs. Reality"' in gvr,
    )
    check(
        "pages/DNA.tsx warms Medications tab queries on hover/focus and reuses DNA_INSIGHTS_STALE_MS",
        "staleTime: DNA_INSIGHTS_STALE_MS" in dna_page
        and "queryClient.prefetchQuery" in dna_page,
    )
    check(
        "prefetchBoot.ts and routePrefetch.ts stay free of fetch() and dnaPrefetch",
        "fetch(" not in prefetch_boot
        and "dnaPrefetch" not in prefetch_boot
        and "fetch(" not in route_prefetch
        and "dnaPrefetch" not in route_prefetch,
    )


def test_runtime_prefetch_contract() -> None:
    print("\ntest_runtime_prefetch_contract")
    if not ESBUILD.exists():
        check("esbuild available", False, f"missing {ESBUILD}")
        return

    entry = r"""
import { prefetchDnaInsights, GENOME_CONNECT_QUERY_KEY } from './src/lib/dnaPrefetch'

function makeMockQc(initial = new Map(), fetchResult = { has_genome: true }) {
  const prefetched = []
  const fetched = []
  const qc = {
    getQueryData(key) {
      return initial.get(JSON.stringify(key))
    },
    prefetchQuery(opts) {
      prefetched.push(opts.queryKey)
      return Promise.resolve()
    },
    fetchQuery(opts) {
      fetched.push(opts.queryKey)
      return Promise.resolve(fetchResult)
    },
  }
  return { qc, prefetched, fetched }
}

async function main() {
  const out = {}

  // Case 1: Cached has_genome === false -> 0 calls even when eager=true
  {
    const initial = new Map([[JSON.stringify(GENOME_CONNECT_QUERY_KEY), { available: true, has_genome: false }]])
    const { qc, prefetched, fetched } = makeMockQc(initial)
    let confirmed = false
    prefetchDnaInsights(qc, { eager: true, onConfirmedGenome: () => { confirmed = true } })
    await Promise.resolve()
    out.cachedNoGenome = { prefetched, fetched, confirmed }
  }

  // Case 2: Eager mount with empty cache -> parallel wave, zero APOE
  {
    const { qc, prefetched, fetched } = makeMockQc()
    prefetchDnaInsights(qc, { eager: true })
    await Promise.resolve()
    out.eagerCold = { prefetched, fetched }
  }

  // Case 3: Speculative hover with empty cache + server says has_genome: false -> only genome-connect
  {
    const { qc, prefetched, fetched } = makeMockQc(new Map(), { available: true, has_genome: false })
    let confirmed = false
    prefetchDnaInsights(qc, { eager: false, onConfirmedGenome: () => { confirmed = true } })
    await new Promise((r) => setTimeout(r, 10))
    out.speculativeNoGenome = { prefetched, fetched, confirmed }
  }

  // Case 4: Speculative hover with empty cache + server says has_genome: true -> fires DNA wave, zero APOE
  {
    const { qc, prefetched, fetched } = makeMockQc(new Map(), { available: true, has_genome: true })
    let confirmed = false
    prefetchDnaInsights(qc, { eager: false, onConfirmedGenome: () => { confirmed = true } })
    await new Promise((r) => setTimeout(r, 10))
    out.speculativeHasGenome = { prefetched, fetched, confirmed }
  }

  process.stdout.write(JSON.stringify(out))
}

main()
"""
    with tempfile.TemporaryDirectory() as d:
        bundle = pathlib.Path(d) / "prefetch.cjs"
        subprocess.run(
            [
                str(ESBUILD),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--loader=ts",
                "--log-level=error",
                f"--outfile={bundle}",
            ],
            input=entry,
            text=True,
            check=True,
            cwd=ROOT,
        )
        res = subprocess.run(["node", str(bundle)], check=True, capture_output=True, text=True)
        data = json.loads(res.stdout)

    c1 = data["cachedNoGenome"]
    check(
        "cached has_genome=false short-circuits completely (0 prefetches, 0 fetches)",
        c1["prefetched"] == [] and c1["fetched"] == [] and not c1["confirmed"],
        str(c1),
    )

    c2 = data["eagerCold"]
    keys2 = [tuple(k) for k in c2["prefetched"]]
    check(
        "eager cold mount fires genome-connect, dna/insights, prior-phenotype, genome/qc, and preferences in parallel",
        ("genome-connect",) in keys2
        and ("dna", "insights") in keys2
        and ("genome", "prior-phenotype") in keys2
        and ("genome", "qc") in keys2
        and ("preferences",) in keys2,
        str(keys2),
    )
    check(
        "eager cold mount NEVER prefetches APOE",
        ("genome", "apoe") not in keys2,
        str(keys2),
    )

    c3 = data["speculativeNoGenome"]
    check(
        "speculative prefetch for no-genome user stops after genome-connect (0 DNA calls)",
        [tuple(k) for k in c3["fetched"]] == [("genome-connect",)]
        and c3["prefetched"] == []
        and not c3["confirmed"],
        str(c3),
    )

    c4 = data["speculativeHasGenome"]
    keys4 = [tuple(k) for k in c4["prefetched"]]
    check(
        "speculative prefetch for genome user confirms genome and fires DNA wave without APOE",
        c4["confirmed"]
        and ("dna", "insights") in keys4
        and ("genome", "prior-phenotype") in keys4
        and ("genome", "qc") in keys4
        and ("genome", "apoe") not in keys4,
        str(c4),
    )


def main() -> int:
    test_source_guards()
    test_runtime_prefetch_contract()
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
