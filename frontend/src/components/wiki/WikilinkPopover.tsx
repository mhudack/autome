import { useEffect, useMemo, useState } from 'react'
import { useWikiSuggest, type Suggestion } from '../../hooks/useWiki'
import { METRIC_SUGGESTIONS } from './MetricEmbed'
import { AuthedImage } from '../common/AuthedImage'

const TYPE_ICON: Record<Suggestion['type'], string> = {
  page: '📓',
  book: '📚',
  song: '🎵',
  album: '💿',
  artist: '🎤',
  supp: '💊',
  metric: '📊',
  gene: '🧬',
  exercise: '🏋️',
  workout: '💪',
}

interface WikilinkPopoverProps {
  /** Substring between the open `[[` and the caret. */
  query: string
  /** Pixel position of the caret in viewport coords. */
  anchor: { left: number; top: number }
  onPick: (suggestion: Suggestion) => void
  onClose: () => void
}

/** A floating list of [[…]] suggestions. The parent owns query state and
 *  caret position; this component just renders + handles arrow/Enter/Esc. */
export function WikilinkPopover({ query, anchor, onPick, onClose }: WikilinkPopoverProps) {
  const typed = useMemo(() => parseTypedPrefix(query), [query])
  // Metric suggestions are a fixed local list — no backend roundtrip
  // when the user has typed the `metric:` prefix. When no prefix is
  // typed, we also fold any alias-matching metrics into the backend
  // result list so `[[hrv` surfaces the HRV metric without having to
  // know about the `metric:` convention.
  const isMetric = typed.type === 'metric'
  const { data: backendSuggestions, isLoading } = useWikiSuggest(typed.q, {
    type: typed.type === 'metric' ? undefined : typed.type,
    enabled: !isMetric,
  })
  const metricMatches = useMemo<Suggestion[]>(() => {
    const q = typed.q.toLowerCase().trim()
    return METRIC_SUGGESTIONS
      .filter(m => {
        if (!q) return isMetric  // empty query: only show the full list when prefixed
        if (m.title.toLowerCase().includes(q)) return true
        if (m.subtitle.toLowerCase().includes(q)) return true
        return m.aliases.some(a => a.toLowerCase().includes(q))
      })
      .map(m => ({
        type: 'metric' as const,
        label: m.title,
        subtitle: m.subtitle,
        insert: `metric:${m.title}`,
        cover_url: null,
      }))
  }, [isMetric, typed.q])
  const suggestions = useMemo<Suggestion[] | undefined>(() => {
    if (isMetric) return metricMatches
    if (!backendSuggestions) return metricMatches.length > 0 ? metricMatches : undefined
    // Prepend metric matches (most users won't have a wiki page named
    // "HRV" or "Sleep" — these are first-class entities of their own).
    const seen = new Set(metricMatches.map(m => m.label.toLowerCase()))
    return [
      ...metricMatches,
      ...backendSuggestions.filter(s => !seen.has(s.label.toLowerCase())),
    ]
  }, [isMetric, metricMatches, backendSuggestions])
  const [active, setActive] = useState(0)

  useEffect(() => { setActive(0) }, [query])

  // Global key handler — installed while the popover is open. We listen on
  // document in capture phase so we run before React's delegated handlers
  // at the root container; stopPropagation then prevents the textarea's
  // onKeyDown from also seeing Enter/Tab/Arrow/Escape and falling through
  // to the new-block branch on a stale closure.
  useEffect(() => {
    const swallow = (e: KeyboardEvent) => {
      e.preventDefault()
      e.stopPropagation()
    }
    const onKey = (e: KeyboardEvent) => {
      if (!suggestions || suggestions.length === 0) {
        if (e.key === 'Escape') {
          swallow(e)
          onClose()
        }
        // Don't let Enter/Tab fall through to the textarea — without
        // suggestions the popover is still open, so an Enter that
        // bubbled would create a new bullet under the user's caret.
        if (e.key === 'Enter' || e.key === 'Tab') {
          swallow(e)
        }
        return
      }
      if (e.key === 'ArrowDown') {
        swallow(e)
        setActive(i => (i + 1) % suggestions.length)
      } else if (e.key === 'ArrowUp') {
        swallow(e)
        setActive(i => (i - 1 + suggestions.length) % suggestions.length)
      } else if (e.key === 'Enter' || e.key === 'Tab') {
        swallow(e)
        onPick(suggestions[active])
      } else if (e.key === 'Escape') {
        swallow(e)
        onClose()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [suggestions, active, onPick, onClose])

  // Position the popover below the caret; clamp to the visible viewport.
  const style: React.CSSProperties = useMemo(() => {
    const desiredTop = anchor.top + 22
    const top = Math.max(8, Math.min(desiredTop, window.innerHeight - 320))
    const left = Math.max(8, Math.min(anchor.left, window.innerWidth - 328))
    return { position: 'fixed', top, left, zIndex: 60, width: 320 }
  }, [anchor.left, anchor.top])

  return (
    <div
      style={style}
      className="bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-xl overflow-hidden"
      onMouseDown={(e) => e.preventDefault() /* keep textarea focused */}
    >
      {isLoading && (!suggestions || suggestions.length === 0) ? (
        <div className="px-3 py-2 text-xs text-neutral-400">Searching…</div>
      ) : !suggestions || suggestions.length === 0 ? (
        <div className="px-3 py-2 text-xs text-neutral-400">
          No matches. Press Enter to create page <span className="font-medium">{query || '(empty)'}</span>
        </div>
      ) : (
        <ul className="max-h-72 overflow-auto">
          {suggestions.map((s, i) => (
            <li key={`${s.type}:${s.insert}:${i}`}>
              <button
                type="button"
                onMouseEnter={() => setActive(i)}
                onClick={() => onPick(s)}
                className={`w-full flex items-center gap-2 px-3 py-2 text-left text-sm ${
                  i === active
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : 'text-neutral-800 dark:text-neutral-100 hover:bg-neutral-100 dark:hover:bg-neutral-700'
                }`}
              >
                {s.cover_url ? (
                  s.cover_url.startsWith('/api/') || s.cover_url.startsWith('/wiki-images/') ? (
                    <AuthedImage
                      src={s.cover_url}
                      alt=""
                      className="w-6 h-6 rounded object-cover shrink-0"
                      placeholder={<span className="w-6 text-center shrink-0">{TYPE_ICON[s.type]}</span>}
                      fallback={<span className="w-6 text-center shrink-0">{TYPE_ICON[s.type]}</span>}
                    />
                  ) : (
                    <img src={s.cover_url} alt="" className="w-6 h-6 rounded object-cover shrink-0" />
                  )
                ) : (
                  <span className="w-6 text-center shrink-0">{TYPE_ICON[s.type]}</span>
                )}
                <span className="min-w-0 flex-1 truncate">{s.label}</span>
                <span className="text-[10px] text-neutral-400 shrink-0">{s.subtitle}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function parseTypedPrefix(q: string): { type?: Suggestion['type']; q: string } {
  const m = /^(book|song|album|artist|page|supp|metric|gene|exercise|workout):(.*)$/i.exec(q)
  if (m) return { type: m[1].toLowerCase() as Suggestion['type'], q: m[2].trim() }
  return { q: q.trim() }
}
