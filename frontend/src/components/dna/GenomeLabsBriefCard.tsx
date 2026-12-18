import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { formatServerDate } from '../../lib/dnaInsights'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../common/controls'
import {
  BriefInsightDialog,
  type BriefExplanationMetric,
  type BriefInsightExplanation,
} from './BriefInsightDialog'

export type { BriefExplanationMetric, BriefInsightExplanation }

export interface BriefHighlight {
  category: string
  headline: string
  detail: string
}

export interface BriefCitation {
  label: string
  url: string
  kind?: string
}

export interface GenomeLabsBrief {
  id?: number | null
  apoe_included: boolean
  engine: 'agy' | 'anthropic' | 'gemini' | 'fallback' | string
  model?: string | null
  title: string
  summary_md: string
  highlights: BriefHighlight[]
  explanations?: BriefInsightExplanation[]
  citations: BriefCitation[]
  inputs_hash?: string | null
  status: 'ready' | 'generating' | 'error' | string
  error?: string | null
  generated_at?: string | null
  has_research_avi?: boolean
}

export interface GenomeLabsBriefResponse {
  brief: GenomeLabsBrief | null
  status: 'ready' | 'generating' | 'error' | 'none' | string
  error?: string | null
  stale: boolean
  apoe_included: boolean
  agy_available: boolean
  can_generate: boolean
}

export const GENOME_BRIEF_QUERY_KEY = ['genome', 'brief'] as const

async function fetchGenomeBrief(): Promise<GenomeLabsBriefResponse> {
  const res = await fetch('/api/genome/brief', { credentials: 'include' })
  if (!res.ok) throw new Error(`genome brief ${res.status}`)
  return res.json()
}

async function triggerGenomeBriefGenerate(): Promise<GenomeLabsBriefResponse> {
  const res = await fetch('/api/genome/brief/generate', {
    method: 'POST',
    credentials: 'include',
    headers: { 'X-Requested-With': 'fetch' },
  })
  if (!res.ok) {
    let detail = `Failed (${res.status})`
    try {
      const body = await res.json()
      if (body && typeof body.detail === 'string') detail = body.detail
    } catch {
      /* ignore non-JSON body */
    }
    throw new Error(detail)
  }
  return res.json()
}

const INSIGHT_REF_RE = /^#insight:([a-z0-9][a-z0-9_-]{0,63})$/

/** Validate an inline insight explanation trigger (`#insight:<slug>`).
 *  Returns the normalized slug or null for anything else. */
export function parseInsightRef(raw: string): string | null {
  const m = INSIGHT_REF_RE.exec(raw.trim())
  return m ? m[1] : null
}

/** Validate link URLs strictly: allow only https:// or safe single-slash
 *  relative app paths. Never allow javascript:, data:, http:, //, or ASCII control chars. */
export function safeHref(raw: string): { kind: 'external' | 'internal'; href: string } | null {
  const u = raw.trim()
  if (!u || /[\s<>"'\\\x00-\x1f\x7f]/.test(u)) return null
  if (u.startsWith('/') && !u.startsWith('//')) {
    return { kind: 'internal', href: u }
  }
  try {
    const parsed = new URL(u)
    if (parsed.protocol === 'https:' && parsed.hostname) {
      return { kind: 'external', href: parsed.toString() }
    }
  } catch {
    return null
  }
  return null
}

const LINK_CLS =
  'underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid transition-colors'

const INSIGHT_BTN_CLS =
  'inline text-left text-neutral-900 dark:text-white underline decoration-dotted decoration-neutral-400 dark:decoration-neutral-500 underline-offset-[3px] hover:decoration-solid hover:decoration-neutral-900 dark:hover:decoration-white transition-colors cursor-pointer'

export function InlineInfoGlyph() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      className="w-[14px] h-[14px] inline align-[-0.18em] ml-1 text-neutral-500 dark:text-neutral-400"
    >
      <circle cx="8" cy="8" r="6.25" />
      <path d="M8 7.25v3.5" />
      <circle cx="8" cy="4.9" r="0.6" fill="currentColor" stroke="none" />
    </svg>
  )
}

/** Collect all valid `#insight:<slug>` IDs referenced in Markdown prose. */
export function collectLinkedInsightIds(md: string): Set<string> {
  const ids = new Set<string>()
  const linkRe = /\[[^\]]+\]\(([^)\s]+)\)/g
  let m: RegExpExecArray | null
  while ((m = linkRe.exec(md)) !== null) {
    const slug = parseInsightRef(m[1])
    if (slug) ids.add(slug)
  }
  return ids
}

/** Safe inline Markdown parser (links, `#insight:<slug>` triggers, **bold**, *italic*, `code`).
 *  Supports bold+link combinations in either order with bounded recursion and never nests
 *  interactive elements. Produces pure React elements — never uses dangerouslySetInnerHTML. */
function renderInline(
  text: string,
  keyPrefix: string,
  explanationsById?: ReadonlyMap<string, BriefInsightExplanation>,
  onSelectInsight?: (exp: BriefInsightExplanation) => void,
  depth = 0,
  allowInteractive = true,
): ReactNode[] {
  const nodes: ReactNode[] = []
  const tokenRe = /(\[([^\]]+)\]\(([^)\s]+)\)|\*\*([^*]+)\*\*|`([^`]+)`|\*([^*]+)\*)/g
  let lastIndex = 0
  let match: RegExpExecArray | null
  let idx = 0

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index))
    }
    const key = `${keyPrefix}-${idx++}`
    if (match[2] !== undefined && match[3] !== undefined) {
      const labelNodes =
        depth < 2
          ? renderInline(match[2], `${key}-l`, explanationsById, onSelectInsight, depth + 1, false)
          : [match[2]]
      const insightSlug = allowInteractive ? parseInsightRef(match[3]) : null
      const matchedExplanation = insightSlug ? explanationsById?.get(insightSlug) : undefined
      if (matchedExplanation && onSelectInsight) {
        nodes.push(
          <button
            key={key}
            type="button"
            aria-haspopup="dialog"
            data-insight-id={matchedExplanation.id}
            onClick={() => onSelectInsight(matchedExplanation)}
            className={INSIGHT_BTN_CLS}
          >
            {labelNodes}
            <InlineInfoGlyph />
          </button>,
        )
      } else if (allowInteractive && !insightSlug) {
        const safe = safeHref(match[3])
        if (safe?.kind === 'external') {
          nodes.push(
            <a
              key={key}
              href={safe.href}
              target="_blank"
              rel="noopener noreferrer"
              className={LINK_CLS}
            >
              {labelNodes}
            </a>,
          )
        } else if (safe?.kind === 'internal') {
          nodes.push(
            <Link key={key} to={safe.href} className={LINK_CLS}>
              {labelNodes}
            </Link>,
          )
        } else {
          nodes.push(...labelNodes)
        }
      } else {
        // Dangling #insight:<slug> or nested inside an interactive element -> unwrap safely to plain text
        nodes.push(...labelNodes)
      }
    } else if (match[4] !== undefined) {
      const inner =
        depth < 2
          ? renderInline(
              match[4],
              `${key}-b`,
              explanationsById,
              onSelectInsight,
              depth + 1,
              allowInteractive,
            )
          : [match[4]]
      nodes.push(
        <strong key={key} className="font-semibold text-neutral-900 dark:text-white">
          {inner}
        </strong>,
      )
    } else if (match[5] !== undefined) {
      nodes.push(
        <code
          key={key}
          className="px-1 py-0.5 rounded bg-neutral-100 dark:bg-neutral-800 text-[0.9em] font-mono text-neutral-800 dark:text-neutral-200"
        >
          {match[5]}
        </code>,
      )
    } else if (match[6] !== undefined) {
      nodes.push(
        <em key={key} className="italic">
          {match[6]}
        </em>,
      )
    }
    lastIndex = tokenRe.lastIndex
  }
  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex))
  }
  return nodes
}

type MdBlock =
  | { type: 'heading'; level: number; text: string }
  | { type: 'paragraph'; text: string }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: string[] }

function parseMarkdownBlocks(md: string): MdBlock[] {
  const lines = md.replace(/\r\n/g, '\n').split('\n')
  const blocks: MdBlock[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i].trim()
    if (!line) {
      i++
      continue
    }
    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(line)
    if (headingMatch) {
      blocks.push({ type: 'heading', level: headingMatch[1].length, text: headingMatch[2].trim() })
      i++
      continue
    }
    if (/^[-*•]\s+/.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ''))
        i++
      }
      blocks.push({ type: 'ul', items })
      continue
    }
    if (/^\d+[.)]\s+/.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^\d+[.)]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+[.)]\s+/, ''))
        i++
      }
      blocks.push({ type: 'ol', items })
      continue
    }
    const paraLines: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^#{1,4}\s+/.test(lines[i].trim()) &&
      !/^[-*•]\s+/.test(lines[i].trim()) &&
      !/^\d+[.)]\s+/.test(lines[i].trim())
    ) {
      paraLines.push(lines[i].trim())
      i++
    }
    if (paraLines.length) {
      blocks.push({ type: 'paragraph', text: paraLines.join(' ') })
    }
  }
  return blocks
}

interface MdSection {
  heading?: string
  blocks: Exclude<MdBlock, { type: 'heading' }>[]
}

function groupMarkdownSections(blocks: MdBlock[]): MdSection[] {
  const sections: MdSection[] = []
  let current: MdSection | null = null
  for (const b of blocks) {
    if (b.type === 'heading') {
      current = { heading: b.text, blocks: [] }
      sections.push(current)
    } else {
      if (!current) {
        current = { blocks: [] }
        sections.push(current)
      }
      current.blocks.push(b)
    }
  }
  return sections
}

export function SafeMarkdownBody({
  markdown,
  explanationsById,
  onSelectInsight,
}: {
  markdown: string
  explanationsById?: ReadonlyMap<string, BriefInsightExplanation>
  onSelectInsight?: (exp: BriefInsightExplanation) => void
}) {
  const sections = groupMarkdownSections(parseMarkdownBlocks(markdown))
  return (
    <div className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 space-y-6">
      {sections.map((sec, sIdx) => (
        <div
          key={`sec-${sIdx}`}
          className="pt-5 first:pt-0 border-t first:border-t-0 border-neutral-100 dark:border-neutral-800/80 space-y-3"
        >
          {sec.heading && (
            <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              {renderInline(sec.heading, `h-${sIdx}`, explanationsById, onSelectInsight)}
            </h3>
          )}
          <div className="max-w-[68ch] space-y-3.5">
            {sec.blocks.map((b, idx) => {
              if (b.type === 'ul') {
                return (
                  <ul
                    key={`ul-${sIdx}-${idx}`}
                    className="list-disc pl-5 space-y-3.5 marker:text-neutral-400 dark:marker:text-neutral-500"
                  >
                    {b.items.map((item, j) => (
                      <li key={`uli-${sIdx}-${idx}-${j}`}>
                        {renderInline(
                          item,
                          `uli-${sIdx}-${idx}-${j}`,
                          explanationsById,
                          onSelectInsight,
                        )}
                      </li>
                    ))}
                  </ul>
                )
              }
              if (b.type === 'ol') {
                return (
                  <ol
                    key={`ol-${sIdx}-${idx}`}
                    className="list-decimal pl-5 space-y-3.5 marker:font-mono marker:text-xs marker:text-neutral-400 dark:marker:text-neutral-500"
                  >
                    {b.items.map((item, j) => (
                      <li key={`oli-${sIdx}-${idx}-${j}`}>
                        {renderInline(
                          item,
                          `oli-${sIdx}-${idx}-${j}`,
                          explanationsById,
                          onSelectInsight,
                        )}
                      </li>
                    ))}
                  </ol>
                )
              }
              return (
                <p key={`p-${sIdx}-${idx}`}>
                  {renderInline(b.text, `p-${sIdx}-${idx}`, explanationsById, onSelectInsight)}
                </p>
              )
            })}
          </div>
        </div>
      ))}
    </div>
  )
}

function safeErrorCopy(code?: string | null): string {
  if (!code) return 'Could not generate your summary right now.'
  if (code === 'no_engine_configured' || code === 'engine_disabled') {
    return 'Brief synthesis is not configured on this server yet.'
  }
  if (code === 'already_generating') {
    return 'A summary refresh is already in progress.'
  }
  return 'Could not refresh your summary right now. Please try again in a moment.'
}

export function GenomeLabsBriefCard({
  defaultExpanded = true,
}: {
  /** The Daily Brief starts it collapsed: it changes only when labs or the
   *  genome do, so it shouldn't push Findings down every day (HUD-548). */
  defaultExpanded?: boolean
} = {}) {
  const qc = useQueryClient()
  const [expanded, setExpanded] = useState(defaultExpanded)
  const [mutationError, setMutationError] = useState<string | null>(null)
  const [activeExplanationId, setActiveExplanationId] = useState<string | null>(null)

  const query = useQuery<GenomeLabsBriefResponse>({
    queryKey: GENOME_BRIEF_QUERY_KEY,
    queryFn: fetchGenomeBrief,
    refetchInterval: (q) => (q.state.data?.status === 'generating' ? 3000 : false),
    staleTime: 60_000,
  })

  const generate = useMutation({
    mutationFn: triggerGenomeBriefGenerate,
    onMutate: () => {
      setMutationError(null)
    },
    onSuccess: (data) => {
      qc.setQueryData(GENOME_BRIEF_QUERY_KEY, data)
      setExpanded(true)
    },
    onError: (err: Error) => {
      setMutationError(err.message || 'Could not start summary generation.')
    },
  })

  const brief = query.data?.brief ?? null

  const explanations = useMemo<BriefInsightExplanation[]>(() => {
    const raw = brief?.explanations
    if (!Array.isArray(raw)) return []
    return raw.filter(
      (item): item is BriefInsightExplanation =>
        Boolean(item && typeof item.id === 'string' && item.id.trim() && item.title),
    )
  }, [brief?.explanations])

  const explanationsById = useMemo(() => {
    const map = new Map<string, BriefInsightExplanation>()
    for (const exp of explanations) {
      map.set(exp.id.trim(), exp)
    }
    return map
  }, [explanations])

  const activeExplanation = activeExplanationId
    ? (explanationsById.get(activeExplanationId) ?? null)
    : null

  useEffect(() => {
    if (activeExplanationId && !explanationsById.has(activeExplanationId)) {
      setActiveExplanationId(null)
    }
  }, [activeExplanationId, explanationsById])

  const unlinkedExplanations = useMemo(() => {
    if (!explanations.length || !brief?.summary_md) return []
    const linkedIds = collectLinkedInsightIds(brief.summary_md)
    return explanations.filter((exp) => !linkedIds.has(exp.id.trim()))
  }, [explanations, brief?.summary_md])

  if (query.isLoading) {
    return (
      <section
        aria-label="Genome and Labs Summary"
        className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 animate-pulse"
      >
        <div className="h-3 w-36 bg-neutral-200 dark:bg-neutral-800 rounded" />
        <div className="mt-3 h-5 w-64 bg-neutral-200 dark:bg-neutral-800 rounded" />
        <div className="mt-4 space-y-2">
          <div className="h-3.5 w-full bg-neutral-100 dark:bg-neutral-800/70 rounded" />
          <div className="h-3.5 w-5/6 bg-neutral-100 dark:bg-neutral-800/70 rounded" />
        </div>
      </section>
    )
  }

  if (query.isError || !query.data) {
    return (
      <section
        aria-label="Genome and Labs Summary"
        className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 flex items-center justify-between gap-3 flex-wrap"
      >
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          Couldn&apos;t load your Genome &amp; Labs Brief.
        </p>
        <button
          type="button"
          onClick={() => void query.refetch()}
          className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0`}
        >
          Try again
        </button>
      </section>
    )
  }

  const { status, stale, can_generate, error } = query.data
  const isGenerating = status === 'generating' || generate.isPending
  const hasBrief = Boolean(brief && brief.summary_md && brief.summary_md.trim())
  const hasErrorBanner = Boolean(mutationError || (status === 'error' && !hasBrief))
  const showBodyBelowHeader = isGenerating || hasErrorBanner || !hasBrief || expanded
  const generatedOn = formatServerDate(brief?.generated_at ?? null)
  const validCitations = (brief?.citations ?? [])
    .map((c) => ({ ...c, safe: safeHref(c.url) }))
    .filter(
      (c): c is BriefCitation & { safe: { kind: 'external' | 'internal'; href: string } } =>
        c.safe !== null,
    )

  const showAviDisclaimer =
    Boolean(brief?.has_research_avi) || validCitations.some((c) => c.kind === 'alphagenome')

  return (
    <section
      aria-label="Genome and Labs Summary"
      className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black overflow-hidden"
    >
      {/* Header */}
      <div
        className={`px-5 py-4 sm:px-6 sm:py-5 flex flex-wrap items-start justify-between gap-3 ${
          showBodyBelowHeader ? 'border-b border-neutral-100 dark:border-neutral-800/80' : ''
        }`}
      >
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Genome &amp; Labs Brief
            </span>
            {stale && !isGenerating && (
              <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-200 border border-amber-200/80 dark:border-amber-800/60">
                Update available
              </span>
            )}
          </div>
          <h2 className="font-body text-lg sm:text-[20px] font-semibold tracking-tight text-neutral-900 dark:text-white">
            {hasBrief ? brief!.title : 'Your Genome & Labs Brief'}
          </h2>
          {generatedOn && hasBrief && (
            <p className="text-xs text-neutral-500 dark:text-neutral-400">
              Updated {generatedOn}
            </p>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0 print:hidden">
          {can_generate && (
            <button
              type="button"
              onClick={() => generate.mutate()}
              disabled={isGenerating}
              className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0 disabled:opacity-50 disabled:cursor-not-allowed`}
            >
              {isGenerating
                ? 'Generating…'
                : hasBrief
                  ? 'Refresh summary'
                  : 'Generate summary'}
            </button>
          )}
          {hasBrief && (
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={expanded}
              className="inline-flex items-center justify-center !min-h-[44px] sm:!min-h-0 px-2.5 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              {expanded ? 'Collapse' : 'Expand'}
            </button>
          )}
        </div>
      </div>

      {/* Status / Error banners */}
      {isGenerating && (
        <div className="px-5 py-2.5 sm:px-6 bg-neutral-50 dark:bg-neutral-950 border-b border-neutral-100 dark:border-neutral-800 text-xs text-neutral-600 dark:text-neutral-300 flex items-center gap-2">
          <span className="inline-block h-2 w-2 rounded-full bg-neutral-900 dark:bg-white animate-pulse" />
          <span>Writing your plain-English genome and labs summary…</span>
        </div>
      )}

      {hasErrorBanner && (
        <div className="px-5 py-3 sm:px-6 bg-red-50/70 dark:bg-red-950/30 border-b border-red-200/70 dark:border-red-900/50 text-xs text-red-700 dark:text-red-300">
          {mutationError || safeErrorCopy(error)}
        </div>
      )}

      {/* Empty CTA when no brief exists yet */}
      {!hasBrief && !isGenerating && (
        <div className="px-5 py-6 sm:px-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400">
            Generate a clear, plain-English summary connecting your DNA findings, medication
            sensitivities, and latest blood tests — with practical next steps.
          </p>
          {can_generate ? (
            <button
              type="button"
              onClick={() => generate.mutate()}
              className={`${ACTION_PILL_CLS} self-start sm:self-center !min-h-[44px] sm:!min-h-0`}
            >
              Generate summary
            </button>
          ) : (
            <span className="text-xs text-neutral-500 dark:text-neutral-400">
              Summary synthesis is unavailable right now.
            </span>
          )}
        </div>
      )}

      {/* Expanded Brief Content */}
      {hasBrief && expanded && (
        <div className="px-5 py-5 sm:px-6 sm:py-6 space-y-6">
          {/* Editorial Markdown Prose with inline clickable insight explanations */}
          <SafeMarkdownBody
            markdown={brief!.summary_md}
            explanationsById={explanationsById}
            onSelectInsight={(exp) => setActiveExplanationId(exp.id.trim())}
          />

          {/* Fallback deep-dive buttons only for explanations not already linked inline */}
          {unlinkedExplanations.length > 0 && (
            <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800 flex flex-wrap items-center gap-2 print:hidden">
              <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 mr-1">
                Explain
              </span>
              {unlinkedExplanations.map((exp) => (
                <button
                  key={`exp-${exp.id}`}
                  type="button"
                  aria-haspopup="dialog"
                  data-insight-id={exp.id}
                  onClick={() => setActiveExplanationId(exp.id.trim())}
                  className="inline-flex items-center min-h-[44px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-1 rounded-full font-body text-[13px] max-w-full break-words border border-neutral-200 dark:border-neutral-800 text-neutral-800 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
                >
                  <span>{exp.title}</span>
                  <InlineInfoGlyph />
                </button>
              ))}
            </div>
          )}

          {/* Validated Citations */}
          {validCitations.length > 0 && (
            <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800 flex flex-wrap items-center gap-2">
              <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 mr-1">
                Sources
              </span>
              {validCitations.map((c, idx) =>
                c.safe.kind === 'external' ? (
                  <a
                    key={`cit-${idx}`}
                    href={c.safe.href}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center min-h-[36px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-0.5 rounded-full text-[11px] max-w-full break-words border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
                  >
                    {c.label} ↗
                  </a>
                ) : (
                  <Link
                    key={`cit-${idx}`}
                    to={c.safe.href}
                    className="inline-flex items-center min-h-[36px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-0.5 rounded-full text-[11px] max-w-full break-words border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
                  >
                    {c.label}
                  </Link>
                ),
              )}
            </div>
          )}

          {/* Informational & Non-Diagnostic Disclaimer Footer (always shown on expanded brief) */}
          <p className="pt-3 border-t border-neutral-100 dark:border-neutral-800 prose-body !max-w-none text-[13px] text-neutral-500 dark:text-neutral-400">
            For informational purposes only — not a medical diagnosis. Review genetic results,
            labs, and medication guidance with a qualified doctor or pharmacist, and never start,
            stop, or change prescriptions on your own.
            {showAviDisclaimer && (
              <>
                {' '}
                Early-stage AI research notes (AlphaGenome) estimate possible molecular or
                regulatory effects and are not medical findings.
              </>
            )}
          </p>
        </div>
      )}

      {/* Insight Explanation Dialog */}
      {activeExplanation && (
        <BriefInsightDialog
          explanation={activeExplanation}
          onClose={() => setActiveExplanationId(null)}
        />
      )}
    </section>
  )
}
