import { memo } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  useResolvedLink,
  prefetchWikiPage,
  schedulePrefetchWikiPage,
  cancelScheduledPrefetch,
  type WikiLinkType,
} from '../../hooks/useWiki'
import { MetricEmbed } from './MetricEmbed'
import { useUnits } from '../../hooks/useUnits'
import { formatLift } from '../../lib/units'
import { AuthedImage } from '../common/AuthedImage'

const TYPED_PREFIX_RE = /^(book|song|album|artist|supp|metric|gene|exercise|workout):(.+)$/i

/** Parse a [[…]] target into either a typed entity link or a plain page link. */
export function parseWikilink(raw: string): { kind: 'typed'; type: WikiLinkType; query: string } | { kind: 'page'; title: string } {
  const m = TYPED_PREFIX_RE.exec(raw.trim())
  if (m) {
    return { kind: 'typed', type: m[1].toLowerCase() as WikiLinkType, query: m[2].trim() }
  }
  return { kind: 'page', title: raw.trim() }
}

/** Render a single [[link]] — either a wiki page link or a typed chip
 *  for book/song/album. Click stops propagation so it doesn't bubble up
 *  to the surrounding "click to edit" handler in outliner blocks. */
export const WikiLink = memo(function WikiLink({ raw, onClick }: { raw: string; onClick?: (e: React.MouseEvent) => void }) {
  const qc = useQueryClient()
  const parsed = parseWikilink(raw)

  if (parsed.kind === 'page') {
    return (
      <Link
        to={`/wiki/${encodeURIComponent(parsed.title)}`}
        onClick={onClick}
        onMouseEnter={() => schedulePrefetchWikiPage(qc, parsed.title)}
        onMouseLeave={cancelScheduledPrefetch}
        onFocus={() => prefetchWikiPage(qc, parsed.title)}
        className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
      >
        {parsed.title}
      </Link>
    )
  }
  // Metric is a fixed local set — bypass the entity resolver and render
  // a small chip linking to the matching wiki page (the chart lives on
  // that page via MetricPanel).
  if (parsed.type === 'metric') {
    return <MetricEmbed query={parsed.query} onClick={onClick} />
  }
  return <TypedChip type={parsed.type} query={parsed.query} onClick={onClick} />
})

// A small uppercase type tag instead of a pictogram — same reasoning as the
// meal chips and habits: the label says what the emoji was gesturing at, and
// reads at any size.
const TYPE_LABEL: Record<WikiLinkType, string> = {
  book: 'book',
  song: 'song',
  album: 'album',
  artist: 'artist',
  supp: 'supp',
  metric: 'metric',
  gene: 'gene',
  exercise: 'exercise',
  workout: 'workout',
}

function TypeTag({ type }: { type: WikiLinkType }) {
  return (
    <span className="text-[9px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
      {TYPE_LABEL[type]}
    </span>
  )
}

function TypedChip({ type, query, onClick }: { type: WikiLinkType; query: string; onClick?: (e: React.MouseEvent) => void }) {
  const { data, isLoading, error } = useResolvedLink(type, query)
  const lu = useUnits().lifting
  const notFound = error?.message === 'not_found'

  if (isLoading) {
    return (
      <span className="inline-flex items-baseline gap-1.5 px-1.5 py-0.5 rounded border border-neutral-200 dark:border-neutral-800 text-sm text-neutral-400 align-baseline">
        <TypeTag type={type} />
        <span className="opacity-60">{query}</span>
      </span>
    )
  }

  if (notFound || !data) {
    // Clicking a missing chip opens the relevant tab with the query
    // pre-filled so the user can find what they meant.
    const fallbackHref =
      type === 'book'     ? `/books?search=${encodeURIComponent(query)}` :
      type === 'song'     ? `/search?q=${encodeURIComponent(query)}` :
      type === 'artist'   ? `/search?q=${encodeURIComponent(query)}` :
      type === 'gene'     ? `/dna?tab=browse` :
      type === 'exercise' ? `/workouts?exercise=${encodeURIComponent(query)}` :
      type === 'workout'  ? `/workouts` :
                            `/search?q=${encodeURIComponent(query)}`
    return (
      <Link
        to={fallbackHref}
        onClick={onClick}
        title={`No ${type} matched "${query}" in your library — click to search`}
        className="inline-flex items-baseline gap-1.5 px-1.5 py-0.5 rounded border border-red-500/40 text-sm text-red-600 dark:text-red-400 hover:border-red-500 align-baseline"
      >
        <TypeTag type={type} />
        <span>{query}</span>
        <span className="text-[9px] uppercase tracking-[0.12em] opacity-70">missing</span>
      </Link>
    )
  }

  // Subtitle picks the most specific identifier we have for this kind.
  const subtitle =
    data.type === 'supp'
      ? (data.dose || data.status)
      : data.type === 'gene'
      ? (data.variant_count != null
          ? `${data.variant_count} variant${data.variant_count === 1 ? '' : 's'}`
              + (data.max_magnitude != null ? ` · max mag ${data.max_magnitude.toFixed(1)}` : '')
          : null)
      : data.type === 'exercise'
      ? (data.workout_count != null
          ? `${data.workout_count} workout${data.workout_count === 1 ? '' : 's'}`
              + (data.max_weight != null ? ` · max ${formatLift(data.max_weight, lu)}` : '')
          : null)
      : data.type === 'workout'
      ? [
          data.workout_date,
          data.set_count != null ? `${data.set_count} sets` : null,
          data.duration_minutes != null ? `${Math.round(data.duration_minutes)} min` : null,
        ].filter(Boolean).join(' · ') || null
      : (data.author || data.artist || (data.album && data.album !== data.title ? data.album : null))

  const inner = (
    <span className="inline-flex items-baseline gap-1.5 px-1.5 py-0.5 rounded text-sm border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-900 text-neutral-800 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white align-baseline">
      {data.cover_url ? (
        data.cover_url.startsWith('/api/') || data.cover_url.startsWith('/wiki-images/') ? (
          <AuthedImage
            src={data.cover_url}
            alt=""
            className="w-4 h-4 rounded object-cover"
            fallback={<TypeTag type={type} />}
          />
        ) : (
          <img src={data.cover_url} alt="" className="w-4 h-4 rounded object-cover" />
        )
      ) : (
        <TypeTag type={type} />
      )}
      <span className="font-medium">{data.title}</span>
      {subtitle && (
        <span className="text-[11px] opacity-70 hidden sm:inline">· {subtitle}</span>
      )}
    </span>
  )

  // Internal links (book → /books) use react-router; external (Spotify URLs)
  // open in a new tab.
  if (data.href.startsWith('/')) {
    return <Link to={data.href} onClick={onClick}>{inner}</Link>
  }
  return (
    <a
      href={data.href}
      onClick={onClick}
      target="_blank"
      rel="noopener noreferrer"
    >
      {inner}
    </a>
  )
}
