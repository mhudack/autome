import { lazy, memo, Suspense, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import ReactMarkdown, { type Components } from 'react-markdown'
import { safeUrlTransform, wikiTypedTarget } from '../lib/safeMarkdown'
import { WikiImage } from '../components/wiki/WikiImage'
import {
  useWikiPage,
  useWikiTodayFull,
  useWikiBacklinks,
  useConceptContext,
  usePageProperties,
  useDayLocation,
  useUpsertWikiPage,
  useDeleteWikiPage,
  useSetWikiMode,
  prefetchWikiPage,
  prefetchWikiPages,
  schedulePrefetchWikiPage,
  cancelScheduledPrefetch,
  type Backlink,
  type BacklinkMatch,
} from '../hooks/useWiki'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { MoodPicker } from '../components/wiki/MoodPicker'
import { formatDailyTitle } from '../lib/dailyTitle'
import { Outliner, SaveStatusBadge } from '../components/wiki/Outliner'
import { WikiLink } from '../components/wiki/WikiLink'
import { resolveMetric } from '../components/wiki/MetricEmbed'
import { DayLocation } from '../components/wiki/DayLocation'
import { useFeatures } from '../hooks/useFeatures'
import { ConceptContext } from '../components/wiki/ConceptContext'
import { PageCollection, PageFields } from '../components/wiki/CollectionGate'
import { AiNotesList, AiNotesSection, ClaudeNoteRow, aiNoteEntries } from '../components/wiki/AiNotes'
import { WeatherLine } from '../components/wiki/WeatherLine'
import { GratitudeItems } from '../components/gratitude/GratitudeCard'
import { shownItems } from '../lib/gratitude'
import { markError, markSaving, markSettled } from '../lib/wikiDrafts'
import { Switch } from '../components/common/Switch'
import { MobileWikiHeader, Sidebar } from '../components/wiki/WikiSidebar'
import { AliasesPanel, RenameButton, MergeButton, MergeUncreatedButton } from '../components/wiki/WikiPageActions'
import {
  aiNotesView,
  sortByTime,
  parseTreatment,
  readLocal,
  writeLocal,
  DEFAULT_TREATMENT,
  DIARY_ON_KEY,
  DIARY_TREATMENT_KEY,
  type AgentTreatment,
} from '../lib/agentDiary'

const WikiDocEditor = lazy(() =>
  import('../components/wiki/WikiDocEditor').then((m) => ({ default: m.WikiDocEditor }))
)
const PlaceVisits = lazy(() =>
  import('../components/wiki/PlaceVisits').then((m) => ({ default: m.PlaceVisits }))
)
const MetricPanel = lazy(() =>
  import('../components/wiki/MetricPanel').then((m) => ({ default: m.MetricPanel }))
)

// ─── Routes ───────────────────────────────────────────────────────

/** /wiki — redirects to today's daily note. Fetches `?include=full` and warms
 *  the sidebar + companion queries in parallel so `/wiki/:today` renders in
 *  one wave with zero duplicate `/page/:today` round-trip. */
export function WikiToday() {
  const qc = useQueryClient()
  const today = useWikiTodayFull()
  const title = today.data?.title
  useEffect(() => {
    prefetchWikiPages(qc)
  }, [qc])
  useEffect(() => {
    if (title) prefetchWikiPage(qc, title)
  }, [qc, title])
  if (today.isLoading) {
    return <div className="flex justify-center py-12"><LoadingSpinner /></div>
  }
  if (title) {
    return <Navigate to={`/wiki/${encodeURIComponent(title)}`} replace />
  }
  return <div className="p-6 text-sm text-red-500">Failed to load today's note.</div>
}

// A stray '%' in the path (hand-typed URL, an old link) makes
// decodeURIComponent throw URIError, which without a catch takes the whole
// page down rather than 404ing the one title.
function decodeParam(raw: string | undefined): string {
  if (!raw) return ''
  try {
    return decodeURIComponent(raw)
  } catch {
    return raw
  }
}

/** /wiki/:title — page view + edit. */
export default function Wiki() {
  const { title: rawTitle } = useParams<{ title: string }>()
  const title = useMemo(() => decodeParam(rawTitle), [rawTitle])

  return (
    // minmax(0, …), not a bare 1fr: a 1fr track is at least as wide as its
    // content, so a wide table on a page pushed the whole page sideways
    // instead of scrolling inside its own box.
    <div className="max-w-7xl mx-auto grid grid-cols-[minmax(0,1fr)] lg:grid-cols-[260px_minmax(0,1fr)] gap-6">
      <div className="hidden lg:block">
        <Sidebar activeTitle={title} />
      </div>
      <div className="min-w-0">
        <MobileWikiHeader />
        <PagePane title={title} />
      </div>
    </div>
  )
}

// ─── Page pane ────────────────────────────────────────────────────

function PagePane({ title }: { title: string }) {
  const mikeOnly = !!useFeatures().data?.mike_only  // place visits are location tracking (HUD-90)
  const isDateTitle = /^\d{4}-\d{2}-\d{2}$/.test(title)
  const { data: page, isLoading, error } = useWikiPage(title)
  // Fire companion queries in parallel with `useWikiPage` on route entry so
  // backlinks, concept context, properties, and day-location never queue
  // behind the main page round-trip (eliminates the 3-wave waterfall).
  useWikiBacklinks(title)
  useConceptContext(title)
  usePageProperties(title, !isDateTitle)
  useDayLocation(isDateTitle ? title : undefined)
  const upsert = useUpsertWikiPage()
  const del = useDeleteWikiPage()
  const setMode = useSetWikiMode()
  const navigate = useNavigate()

  // "Show AI" controls Claude's personal AI notes on wiki pages (HUD-260):
  // on a daily note they interleave among bullets; elsewhere, in a list below.
  const [diaryOn, setDiaryOnState] = useState(() => readLocal(DIARY_ON_KEY) === '1')
  const setDiaryOn = (on: boolean) => { setDiaryOnState(on); writeLocal(DIARY_ON_KEY, on ? '1' : null) }
  const treatment = useAgentTreatment()
  const showAi = mikeOnly && diaryOn
  const aiView = aiNotesView({ mikeOnly, showAi, items: page?.ai_note_items, blob: page?.ai_notes?.content })
  const dayEntries = useMemo(
    () => (page?.is_daily && showAi ? aiNoteEntries(page?.ai_note_items) : undefined),
    [page?.is_daily, page?.ai_note_items, showAi],
  )

  const notFound = error?.message === 'not_found'

  // If the URL points at an alias rather than the canonical title (the
  // backend resolves aliases server-side), bounce to the canonical URL so
  // the address bar and inbound links match what's rendered.
  useEffect(() => {
    if (page && page.title !== title) {
      navigate(`/wiki/${encodeURIComponent(page.title)}`, { replace: true })
    }
  }, [page, title, navigate])

  // Markdown pages save from the editor as you type; the status shows in
  // the same badge the outliner uses.
  const onSave = (content: string) => {
    markSaving()
    upsert.mutate({ title, content }, { onSuccess: () => markSettled(), onError: () => markError() })
  }
  const createNow = async (mode: 'markdown' | 'outline' = 'outline') => {
    const p = await upsert.mutateAsync({ title, content: '' })
    if (p.mode !== mode) await setMode.mutateAsync({ title, mode })
  }
  const onDelete = async () => {
    if (!window.confirm(`Delete page "${title}"?`)) return
    await del.mutateAsync(title)
    navigate('/wiki', { replace: true })
  }
  const onToggleMode = async () => {
    if (!page) return
    const next = page.mode === 'outline' ? 'markdown' : 'outline'
    if (!window.confirm(
      next === 'markdown'
        ? 'Convert to markdown? Your blocks will be flattened to a markdown bullet list.'
        : 'Convert to outline? Each non-empty line becomes a top-level block.',
    )) return
    await setMode.mutateAsync({ title, mode: next })
  }

  if (isLoading && !notFound) {
    return (
      <div className="space-y-6">
        <ModuleSkeleton minHeightClass="min-h-[280px]" lines={5} />
        <ModuleSkeleton title="Linked references" minHeightClass="min-h-[160px]" lines={2} />
      </div>
    )
  }

  // If the page title matches a known metric (HRV, Resting HR, Blood
  // Pressure, plus aliases), pin a chart panel above the page content.
  const metric = resolveMetric(title)

  if (notFound) {
    // The page doesn't exist as a wiki_pages row yet — but other pages
    // may already link to this title (e.g. tags on a bookmark), so render
    // the backlinks panel below the create CTA. Tag pages are useful as
    // aggregations even before they're explicitly authored. The third
    // CTA (Merge into…) is for the case where the linked title is just
    // a synonym for an existing page — pick it as the merge target and
    // every [[title]] reference resolves there.
    return (
      <article className="space-y-6">
        {metric && (
          <Suspense fallback={<div className="mb-4 h-72 rounded-lg border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black" />}>
            <MetricPanel metric={metric} />
          </Suspense>
        )}
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
          <h1 className="text-xl sm:text-2xl font-bold text-neutral-900 dark:text-white mb-2">{title}</h1>
          <p className="text-sm text-neutral-500 dark:text-neutral-400 mb-4">This page doesn't exist yet.</p>
          <div className="flex gap-2 flex-wrap">
            <button
              onClick={() => createNow('outline')}
              className="px-4 py-1.5 text-[11px] uppercase tracking-[0.14em] font-medium bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80"
            >
              Create as outline
            </button>
            <button
              onClick={() => createNow('markdown')}
              className="px-4 py-1.5 text-sm border border-neutral-300 dark:border-neutral-700 rounded-lg text-neutral-700 dark:text-neutral-200 hover:bg-neutral-50 dark:hover:bg-neutral-700"
            >
              Create as markdown
            </button>
            <MergeUncreatedButton sourceTitle={title} />
          </div>
        </div>
        <BacklinksPanel title={title} />
      </article>
    )
  }

  if (!page) return null

  return (
    <article className="space-y-6">
      {metric && (
        <Suspense fallback={<div className="mb-4 h-72 rounded-lg border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black" />}>
          <MetricPanel metric={metric} />
        </Suspense>
      )}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
        <header className="flex items-start justify-between gap-3 mb-4 flex-wrap">
          <div className="min-w-0">
            {/* A phone gives the title a column about 20 characters wide, so
                a page named for a person or a place wrapped to three lines
                and pushed the writing off the screen. Full size from `sm` up,
                where the width is there to spend. */}
            <h1 className="flex items-center gap-2 text-xl sm:text-2xl font-bold text-neutral-900 dark:text-white">
              {page.is_daily && <MoodPicker title={page.title} current={page.mood} />}
              {formatDailyTitle(page.title) ? (
                <span className="text-base sm:text-xl uppercase tracking-[0.14em]">
                  {formatDailyTitle(page.title)}
                </span>
              ) : (
                <span>{page.title}</span>
              )}
            </h1>
            {page.is_daily && (
              <div className="min-h-[22px]">
                <DayLocation title={page.title} />
                <WeatherLine title={page.title} />
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 min-w-0">
            {mikeOnly && (
              <label className="flex items-center gap-2 cursor-pointer select-none">
                <span className="text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">Show AI</span>
                <Switch checked={diaryOn} onChange={setDiaryOn} label="Show AI notes" />
              </label>
            )}
            <button
              onClick={onToggleMode}
              title={`Switch to ${page.mode === 'outline' ? 'markdown' : 'outline'} mode`}
              className="px-2 py-1 text-xs rounded border border-neutral-300 dark:border-neutral-700 text-neutral-600 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700"
            >
              {page.mode === 'outline' ? '☰ Outline' : '¶ Markdown'}
            </button>
            {!page.is_daily && <RenameButton currentTitle={page.title} aliases={page.aliases ?? []} />}
            {!page.is_daily && <MergeButton sourceTitle={page.title} />}
          </div>
        </header>

        {/* Below the header, not inside it. The header is a flex row that
            shares its width with the Outline / Rename / Merge buttons, so a
            map placed in there got the title's column — 287 of 676 points —
            and read as a thumbnail somebody had squeezed in. This is the full
            content width, which is what a map wants.

            Renders only when the page IS a named place; ordinary pages ask and
            get nothing back, which is the cheap common case. */}
        {page.is_daily && shownItems(page.gratitude).length > 0 && (
          <div className="mb-4">
            <span className="block mb-1 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">Gratitude</span>
            <GratitudeItems items={page.gratitude} />
          </div>
        )}

        {!page.is_daily && mikeOnly && <Suspense fallback={null}><PlaceVisits title={page.title} /></Suspense>}

        {!page.is_daily && <AliasesPanel pageTitle={page.title} aliases={page.aliases ?? []} />}

        {/* A page in a collection (an idea under "business ideas") carries its
            fields above the writing; a collection page lists its members
            under it. Ordinary pages get neither. */}
        {!page.is_daily && <PageFields title={page.title} />}

        {page.mode === 'outline' ? (
          <Outliner
            title={page.title}
            blocks={page.blocks}
            placeholder={page.is_daily ? 'How did today go? Link people, places and ideas with [[ ]].' : undefined}
            agentEntries={dayEntries}
            agentTreatment={treatment}
            showTimes={!!page.is_daily}
          />
        ) : (
          <>
            <SaveStatusBadge />
            {/* Keyed on the page: switching pages starts a fresh editor, and a
                refetch of this one never resets the caret under you. */}
            <Suspense fallback={<div className="py-6 flex justify-center"><LoadingSpinner /></div>}><WikiDocEditor key={page.title} initial={page.content} onSave={onSave} /></Suspense>
            {/* A markdown page has no bullets to interleave with, so the
                entries follow it, in time order. */}
            {dayEntries && dayEntries.length > 0 && (
              <div className="mt-4">
                {sortByTime(dayEntries)
                  .map(e => (
                    <ClaudeNoteRow key={`ai-${e.id}`} entry={e} title={page.title} treatment={treatment} timed={!!page.is_daily} />
                  ))}
              </div>
            )}
          </>
        )}

        {!page.is_daily && <PageCollection title={page.title} />}

        {/* AI notes on this page, below the user's and set apart from them. */}
        {aiView === 'section' && <AiNotesSection page={page} />}
        {aiView === 'rows' && !page.is_daily && <AiNotesList page={page} treatment={treatment} />}

        {/* Destructive action lives at the foot of the page, away from the
            edit controls it used to sit beside. Outlined and muted until you
            reach for it, then red — so it reads as available rather than
            as a standing warning. */}
        <div className="mt-6 pt-3 border-t border-neutral-100 dark:border-neutral-900 flex justify-end">
          <button
            onClick={onDelete}
            className="px-3 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors"
          >
            Delete page
          </button>
        </div>
      </div>

      <BacklinksPanel title={title} />
    </article>
  )
}

/** Which treatment sets AI note rows apart. A `?agentStyle=a|b|c` in the URL
 *  picks one and is remembered on this device; otherwise the remembered one,
 *  otherwise the rule. */
function useAgentTreatment(): AgentTreatment {
  const [params] = useSearchParams()
  const fromUrl = parseTreatment(params.get('agentStyle'))
  useEffect(() => { if (fromUrl) writeLocal(DIARY_TREATMENT_KEY, fromUrl) }, [fromUrl])
  return fromUrl ?? parseTreatment(readLocal(DIARY_TREATMENT_KEY)) ?? DEFAULT_TREATMENT
}

// ─── Backlinks ────────────────────────────────────────────────────

function BacklinksPanel({ title }: { title: string }) {
  const { data, isLoading } = useWikiBacklinks(title)
  const { data: concept, isLoading: conceptLoading } = useConceptContext(title)
  // Wait for both backlinks and concept-context before revealing the list so
  // ConceptContext never mounts above Linked references after it has painted.
  if (isLoading || conceptLoading) {
    return (
      <ModuleSkeleton
        title="Linked references"
        minHeightClass="min-h-[160px]"
        lines={3}
      />
    )
  }
  const hasConcept = !!(
    concept?.concept &&
    (concept.path.length > 0 || concept.members.length > 0 || concept.children.length > 0 || concept.related.length > 0)
  )
  if (!data || data.length === 0) {
    return (
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5">
        {hasConcept && <ConceptContext title={title} />}
        <h2 className="text-sm font-semibold text-neutral-500 dark:text-neutral-400 mb-2">Linked references</h2>
        <p className="text-xs text-neutral-400">Nothing links here yet. Use <code>[[{title}]]</code> on another page or block.</p>
      </section>
    )
  }
  const totalMatches = data.reduce((n, b) => n + b.matches.length, 0)
  return (
    <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5">
      {hasConcept && <ConceptContext title={title} />}
      <h2 className="text-sm font-semibold text-neutral-500 dark:text-neutral-400 mb-3">
        Linked references — {totalMatches} {totalMatches === 1 ? 'item' : 'items'} from {data.length} {data.length === 1 ? 'page' : 'pages'}
      </h2>
      <ul className="space-y-4">
        {data.map(b => (
          <BacklinkItem key={b.page.id} backlink={b} />
        ))}
      </ul>
    </section>
  )
}

function PrefetchWikiLink({ to, className, children }: { to: string; className: string; children: ReactNode }) {
  const qc = useQueryClient()
  const targetTitle = to.startsWith('/wiki/') && !to.startsWith('/wiki/graph')
    ? decodeParam(to.slice('/wiki/'.length))
    : ''
  return (
    <Link
      to={to}
      className={className}
      onMouseEnter={targetTitle ? () => schedulePrefetchWikiPage(qc, targetTitle) : undefined}
      onMouseLeave={targetTitle ? cancelScheduledPrefetch : undefined}
      onFocus={targetTitle ? () => prefetchWikiPage(qc, targetTitle) : undefined}
    >
      {children}
    </Link>
  )
}

const BacklinkItem = memo(function BacklinkItem({ backlink }: { backlink: Backlink }) {
  return (
    <li>
      <div className="text-[11px] uppercase tracking-wider text-neutral-400 dark:text-neutral-500 mb-1">
        from{' '}
        <PrefetchWikiLink
          to={`/wiki/${encodeURIComponent(backlink.page.title)}`}
          className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
        >
          {backlink.page.title}
        </PrefetchWikiLink>
      </div>
      <div className="space-y-2 pl-2 border-l-2 border-neutral-200 dark:border-neutral-800">
        {backlink.matches.map((m, i) => (
          m.kind === 'block'
            ? <BacklinkBlockMatch key={`b${m.id}`} match={m} />
            : m.kind === 'ai'
              // A link from that page's AI notes: Claude's, so it says so.
              ? <div key={`a${i}`}>
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400">AI notes</span>
                  <BacklinkMarkdownMatch snippet={m.snippet} />
                </div>
              : <BacklinkMarkdownMatch key={`m${i}`} snippet={m.snippet} />
        ))}
      </div>
    </li>
  )
})

function BacklinkBlockMatch({ match }: { match: Extract<BacklinkMatch, { kind: 'block' }> }) {
  return (
    <div className="text-sm text-neutral-800 dark:text-neutral-100">
      <BlockLine content={match.content} />
      {match.children.length > 0 && (
        <div className="ml-4 mt-1 space-y-1 text-[13px] text-neutral-600 dark:text-neutral-300">
          {match.children.map(c => <BlockLine key={c.id} content={c.content} />)}
        </div>
      )}
    </div>
  )
}

/** Outside the components on purpose: a new function on each render remounts
 *  the element, and a remounted WikiImage goes blank and fetches again
 *  (HUD-465). */
const BACKLINK_MARKDOWN: Components = {
  img: ({ src, alt }) => (src ? <WikiImage src={src} alt={alt || ''} /> : null),
  a: ({ href, children }) => {
    if (href?.startsWith('wiki-typed:')) {
      const raw = wikiTypedTarget(href)
      return raw === null ? <span>{children}</span> : <WikiLink raw={raw} />
    }
    if (href?.startsWith('/wiki/')) {
      return (
        <PrefetchWikiLink
          to={href}
          className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
        >
          {children}
        </PrefetchWikiLink>
      )
    }
    return (
      <a href={href} target="_blank" rel="noopener noreferrer"
         className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid break-all">
        {children}
      </a>
    )
  },
}

const BLOCK_LINE_MARKDOWN: Components = {
  ...BACKLINK_MARKDOWN,
  p: ({ children }) => <span>{children}</span>,
}

/** Render a block's content line with [[wikilinks]] / typed chips /
 *  markdown links / bare URLs. Same renderer the outliner uses, so
 *  embedded references look identical to the source. */
function BlockLine({ content }: { content: string }) {
  const processed = useMemo(() => preprocessBlockLine(content), [content])
  return (
    <div className="prose-body diary-markdown">
      <ReactMarkdown
        urlTransform={safeUrlTransform}
        components={BLOCK_LINE_MARKDOWN}
      >
        {processed}
      </ReactMarkdown>
    </div>
  )
}

function preprocessBlockLine(md: string): string {
  let out = md.replace(/\[\[([^\[\]\n]{1,500})\]\]/g, (_full, target: string) => {
    const t = target.trim()
    if (/^(book|song|album|artist|supp|metric|gene|exercise|workout):/i.test(t)) {
      return `[${t}](wiki-typed:${encodeURIComponent(t)})`
    }
    return `[${t}](/wiki/${encodeURIComponent(t)})`
  })
  out = out.replace(/(?<![\w<(])((?:https?|ftp):\/\/[^\s)<>]+)(?![\w>)])/g, '<$1>')
  return out
}

function BacklinkMarkdownMatch({ snippet }: { snippet: string }) {
  // Previously rendered with `text-xs italic` and no component overrides, so
  // wikilinks inside the snippet came through as inert tags and the whole
  // match read like a faded annotation rather than a backlink. Render with
  // the same look + interactive links as block matches.
  const processed = useMemo(() => preprocessBlockLine(snippet), [snippet])
  return (
    <div className="prose-body diary-markdown text-neutral-800 dark:text-neutral-100">
      <ReactMarkdown
        urlTransform={safeUrlTransform}
        components={BACKLINK_MARKDOWN}
      >
        {processed}
      </ReactMarkdown>
    </div>
  )
}
