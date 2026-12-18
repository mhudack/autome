#!/usr/bin/env python3
"""HUD-534: Wiki client performance, batching, caching, cancellation, and code-splitting tests.

Verifies:
  * Same-tick typed wikilink resolutions coalesce into a single `POST /api/wiki/resolve-batch`
    (deduped, chunked at 50, null -> `not_found`, 404/405 rolling-deploy fallback, single-item fast path,
    and per-waiter/all-waiters AbortSignal semantics);
  * `prefetchWikiPage` warms page + backlinks + concept-context + properties/day-location in parallel,
    and `schedulePrefetchWikiPage` / `cancelScheduledPrefetch` debounce rapid hover sweeps;
  * `wikiDrafts.ts` keeps synchronous in-memory reads while coalescing localStorage writes and
    flushing on `flushDraftStorage()`;
  * Cache invalidation on delete/rename drops stale page/property entries;
  * Bundle-splitting and render-memoization guards (`Wiki.tsx`, `CollectionGate.tsx`,
    `PlaceVisits.tsx`, `WikiSidebar.tsx`, `Outliner.tsx`, `WikiDocEditor.tsx`, `WeatherLine.tsx`).

Run: `python3 frontend/test_wiki_perf.py`
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:260]}"))
    if not cond:
        failures.append(name)


def _run_node_suite() -> dict:
    entry = r"""
import { QueryClient } from '@tanstack/react-query'
import {
  resolveWikiLinkBatched,
  prefetchWikiPage,
  schedulePrefetchWikiPage,
  cancelScheduledPrefetch,
} from './src/hooks/useWiki'
import {
  persistDraft,
  peekDraft,
  confirmSaved,
  flushDraftStorage,
} from './src/lib/wikiDrafts'

// Minimal in-memory localStorage mock for wikiDrafts coalescing check.
const storageWrites: string[] = []
const store = new Map<string, string>()
;(globalThis as any).localStorage = {
  getItem: (k: string) => store.get(k) ?? null,
  setItem: (k: string, v: string) => { storageWrites.push(v); store.set(k, v) },
  removeItem: (k: string) => { store.delete(k) },
}

const fetchCalls: Array<{ url: string; method: string; body?: any; aborted?: boolean }> = []
let mode: 'batch' | 'fallback404' | 'slowAbort' = 'batch'
let slowSignal: AbortSignal | undefined

;(globalThis as any).fetch = async (url: string, init: RequestInit = {}) => {
  const method = (init.method || 'GET').toUpperCase()
  const parsedBody = init.body ? JSON.parse(String(init.body)) : undefined
  const rec: { url: string; method: string; body?: any; aborted?: boolean } = { url, method, body: parsedBody }
  fetchCalls.push(rec)

  if (mode === 'slowAbort') {
    slowSignal = init.signal ?? undefined
    return new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => {
        rec.aborted = true
        const err = new Error('aborted')
        err.name = 'AbortError'
        reject(err)
      })
    })
  }

  if (url === '/api/wiki/resolve-batch' && method === 'POST') {
    if (mode === 'fallback404') {
      return { ok: false, status: 404, json: async () => ({ detail: 'not found' }) }
    }
    const items = parsedBody.items as Array<{ type: string; q: string }>
    const results = items.map((it) =>
      it.q === 'Missing'
        ? null
        : { type: it.type, id: it.q, title: it.q, href: `/${it.type}/${it.q}` },
    )
    return { ok: true, status: 200, json: async () => ({ results }) }
  }

  if (url.startsWith('/api/wiki/resolve?')) {
    const u = new URL(url, 'http://localhost')
    const q = u.searchParams.get('q') || ''
    const type = u.searchParams.get('type') || 'book'
    if (q === 'Missing') {
      return { ok: false, status: 404, json: async () => ({ detail: 'not found' }) }
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({ type, id: q, title: q, href: `/${type}/${q}` }),
    }
  }

  return { ok: true, status: 200, json: async () => ({ ok: true }) }
}

async function main() {
  // 1. Coalesce + dedupe concurrent same-tick resolves into ONE POST /resolve-batch
  fetchCalls.length = 0
  const [r1, r2, rDup, rMiss] = await Promise.allSettled([
    resolveWikiLinkBatched('book', 'Outlive'),
    resolveWikiLinkBatched('supp', 'Magnesium'),
    resolveWikiLinkBatched('book', 'Outlive'),
    resolveWikiLinkBatched('gene', 'Missing'),
  ])
  const batchTest = {
    callCount: fetchCalls.length,
    url: fetchCalls[0]?.url,
    method: fetchCalls[0]?.method,
    itemCount: fetchCalls[0]?.body?.items?.length,
    r1Ok: r1.status === 'fulfilled' && r1.value.title === 'Outlive',
    r2Ok: r2.status === 'fulfilled' && r2.value.title === 'Magnesium',
    rDupOk: rDup.status === 'fulfilled' && rDup.value.title === 'Outlive',
    rMissNotFound: rMiss.status === 'rejected' && rMiss.reason.message === 'not_found',
  }

  // 2. Single lone item uses GET /api/wiki/resolve directly
  fetchCalls.length = 0
  const single = await resolveWikiLinkBatched('book', 'Solo')
  const singleTest = {
    callCount: fetchCalls.length,
    method: fetchCalls[0]?.method,
    url: fetchCalls[0]?.url,
    title: single.title,
  }

  // 3. Chunks >50 items into batches of <= 50
  fetchCalls.length = 0
  const manyPromises = Array.from({ length: 65 }, (_, i) =>
    resolveWikiLinkBatched('book', `Book-${i}`),
  )
  const manyRes = await Promise.all(manyPromises)
  const chunkTest = {
    callCount: fetchCalls.length,
    sizes: fetchCalls.map((c) => c.body?.items?.length),
    resolvedCount: manyRes.length,
  }

  // 4. Rolling-deploy 404 fallback to single GET /api/wiki/resolve
  fetchCalls.length = 0
  mode = 'fallback404'
  const [fb1, fb2] = await Promise.all([
    resolveWikiLinkBatched('book', 'FallbackA'),
    resolveWikiLinkBatched('supp', 'FallbackB'),
  ])
  mode = 'batch'
  const fallbackTest = {
    urls: fetchCalls.map((c) => `${c.method} ${c.url}`),
    ok: fb1.title === 'FallbackA' && fb2.title === 'FallbackB',
  }

  // 5. AbortSignal: pre-aborted skips network; aborting all callers aborts batch request
  fetchCalls.length = 0
  const preAborted = new AbortController()
  preAborted.abort()
  const preRes = await Promise.allSettled([
    resolveWikiLinkBatched('book', 'NeverSent', preAborted.signal),
  ])
  const preSkipped = fetchCalls.length === 0 && preRes[0].status === 'rejected'

  mode = 'slowAbort'
  const c1 = new AbortController()
  const c2 = new AbortController()
  const p1 = resolveWikiLinkBatched('book', 'SlowA', c1.signal)
  const p2 = resolveWikiLinkBatched('book', 'SlowB', c2.signal)
  await new Promise((r) => setTimeout(r, 10))
  c1.abort()
  const abortedAfterOne = !!slowSignal?.aborted
  c2.abort()
  const abortedAfterAll = !!slowSignal?.aborted
  await Promise.allSettled([p1, p2])
  mode = 'batch'
  const abortTest = { preSkipped, abortedAfterOne, abortedAfterAll }

  // 6. Prefetch warms companion queries in parallel + hover debounce cancels sweeps
  const qc = new QueryClient()
  fetchCalls.length = 0
  prefetchWikiPage(qc, 'Health Stack')
  await new Promise((r) => setTimeout(r, 15))
  const topicPrefetchUrls = fetchCalls.map((c) => c.url).sort()

  fetchCalls.length = 0
  prefetchWikiPage(qc, '2026-12-07')
  await new Promise((r) => setTimeout(r, 15))
  const dailyPrefetchUrls = fetchCalls.map((c) => c.url).sort()

  fetchCalls.length = 0
  schedulePrefetchWikiPage(qc, 'Cancelled Sweep', 40)
  cancelScheduledPrefetch()
  await new Promise((r) => setTimeout(r, 70))
  const cancelledCount = fetchCalls.length

  // 7. wikiDrafts coalesces rapid keystroke writes while staying synchronous in memory
  storageWrites.length = 0
  for (let i = 0; i < 10; i++) {
    persistDraft(999, `draft-${i}`, 'Test Page')
  }
  const syncPeek = peekDraft(999)?.content
  const writesBeforeFlush = storageWrites.length
  flushDraftStorage()
  const writesAfterFlush = storageWrites.length
  confirmSaved(999, 'draft-9')
  const clearedAfterConfirm = peekDraft(999) === undefined
  const draftsTest = { syncPeek, writesBeforeFlush, writesAfterFlush, clearedAfterConfirm }

  process.stdout.write(JSON.stringify({
    batchTest,
    singleTest,
    chunkTest,
    fallbackTest,
    abortTest,
    topicPrefetchUrls,
    dailyPrefetchUrls,
    cancelledCount,
    draftsTest,
  }))
}

main().catch((err) => { console.error(err); process.exit(1) })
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
    out = _run_node_suite()

    bt = out["batchTest"]
    check(
        "resolveWikiLinkBatched coalesces + dedupes same-tick typed links into 1 POST /resolve-batch",
        bt["callCount"] == 1
        and bt["url"] == "/api/wiki/resolve-batch"
        and bt["method"] == "POST"
        and bt["itemCount"] == 3
        and bt["r1Ok"] and bt["r2Ok"] and bt["rDupOk"] and bt["rMissNotFound"],
        bt,
    )
    st = out["singleTest"]
    check(
        "resolveWikiLinkBatched uses single GET /api/wiki/resolve for a lone item",
        st["callCount"] == 1 and st["method"] == "GET" and "/api/wiki/resolve?" in st["url"] and st["title"] == "Solo",
        st,
    )
    ct = out["chunkTest"]
    check(
        "resolveWikiLinkBatched chunks >50 items into batches <= 50",
        ct["callCount"] == 2 and ct["sizes"] == [50, 15] and ct["resolvedCount"] == 65,
        ct,
    )
    ft = out["fallbackTest"]
    check(
        "resolveWikiLinkBatched falls back to single GET /resolve on 404",
        ft["ok"] and len(ft["urls"]) == 3 and ft["urls"][0] == "POST /api/wiki/resolve-batch",
        ft,
    )
    at = out["abortTest"]
    check(
        "resolveWikiLinkBatched honors AbortSignal without cancelling live siblings",
        at["preSkipped"] and (not at["abortedAfterOne"]) and at["abortedAfterAll"],
        at,
    )
    check(
        "prefetchWikiPage warms page, backlinks, concept-context, and properties in parallel for topics",
        out["topicPrefetchUrls"] == [
            "/api/wiki/backlinks/Health%20Stack",
            "/api/wiki/concept-context/Health%20Stack",
            "/api/wiki/page/Health%20Stack",
            "/api/wiki/page/Health%20Stack/properties",
        ],
        out["topicPrefetchUrls"],
    )
    check(
        "prefetchWikiPage warms page, backlinks, concept-context, and day-location in parallel for daily notes",
        out["dailyPrefetchUrls"] == [
            "/api/wiki/backlinks/2026-12-07",
            "/api/wiki/concept-context/2026-12-07",
            "/api/wiki/day/2026-12-07/location",
            "/api/wiki/page/2026-12-07",
        ],
        out["dailyPrefetchUrls"],
    )
    check(
        "schedulePrefetchWikiPage + cancelScheduledPrefetch drops rapid hover sweeps",
        out["cancelledCount"] == 0,
        out["cancelledCount"],
    )
    dt = out["draftsTest"]
    check(
        "wikiDrafts keeps synchronous in-memory drafts while coalescing localStorage writes",
        dt["syncPeek"] == "draft-9"
        and dt["writesBeforeFlush"] == 0
        and dt["writesAfterFlush"] == 1
        and dt["clearedAfterConfirm"],
        dt,
    )

    # Static architectural & bundle-splitting guards
    use_wiki = (SRC / "hooks/useWiki.ts").read_text(encoding="utf-8")
    wiki_page = (SRC / "pages/Wiki.tsx").read_text(encoding="utf-8")
    place_visits = (SRC / "components/wiki/PlaceVisits.tsx").read_text(encoding="utf-8")
    sidebar = (SRC / "components/wiki/WikiSidebar.tsx").read_text(encoding="utf-8")
    outliner = (SRC / "components/wiki/Outliner.tsx").read_text(encoding="utf-8")
    doc_editor = (SRC / "components/wiki/WikiDocEditor.tsx").read_text(encoding="utf-8")
    weather = (SRC / "components/wiki/WeatherLine.tsx").read_text(encoding="utf-8")

    check(
        "useWiki passes AbortSignal through fetchJson, keys useWikiTodayFull by localDay, and cleans cache on delete & rename",
        "async function fetchJson<T>(url: string, signal?: AbortSignal)" in use_wiki
        and "qc.removeQueries({ queryKey: ['wiki-page', title] })" in use_wiki
        and "qc.removeQueries({ queryKey: ['wiki-page-properties', title] })" in use_wiki
        and "export function useWikiTodayFull(day: string = localDay())" in use_wiki
        and "queryKey: ['wiki-today-full', day]" in use_wiki,
    )
    check(
        "Wiki.tsx uses useWikiTodayFull (no render-phase setQueryData), parallelizes companion queries, and lazy-loads Collection",
        "useWikiTodayFull()" in wiki_page
        and "qc.setQueryData" not in wiki_page
        and "from '../components/wiki/CollectionGate'" in wiki_page
        and "useWikiBacklinks(title)" in wiki_page
        and "useConceptContext(title)" in wiki_page,
    )
    check(
        "PlaceVisits.tsx has zero static Leaflet imports and lazy-loads PlaceVisitsMap only when place exists",
        "react-leaflet" not in place_visits
        and "leaflet/dist/leaflet.css" not in place_visits
        and "import('./PlaceVisitsMap')" in place_visits,
    )
    check(
        "WikiSidebar memoizes CalendarSpine with stable todayKey (no new Date() in useMemo deps)",
        "const CalendarSpine = memo(" in sidebar
        and "const Sidebar = memo(" in sidebar
        and "[present, today]" not in sidebar,
    )
    check(
        "Outliner memoizes BlockRow & RenderedBlockContent with focusedBranch scoping and zero onChange debug spam",
        "const BlockRow = memo(" in outliner
        and "export const RenderedBlockContent = memo(" in outliner
        and "focusedBranch" in outliner
        and "console.debug('[wiki autocomplete] onChange" not in outliner,
    )
    check(
        "WikiDocEditor hoists static extensions and deduplicates popover state updates",
        "const DOC_EDITOR_EXTENSIONS" in doc_editor
        and "setPopoverIfChanged" in doc_editor,
    )
    check(
        "WeatherLine skips legacy weather and daily-location queries when dayLoc.has_fixes is true",
        "const needsLegacy = enabled && !dayLocLoading && !dayLoc?.has_fixes" in weather,
    )


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
