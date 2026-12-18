/**
 * Product visuals for the landing page.
 *
 * Drawn, not screenshotted: a screenshot of the real app would put a real
 * person's health data on a public page. These are small components in the
 * app's own idiom — the same type, hairlines, small-caps labels and ink —
 * filled with synthetic data (and demo genome calls from demoStory.ts). They
 * cost a few kilobytes, where images of a dashboard would cost the landing
 * page its speed. No chart library: inline SVG only, so nothing here pulls
 * recharts into the first bundle.
 */
import type { ReactNode } from 'react'
import { useTheme } from '../../contexts/ThemeContext'
import { RANGE_RULE } from '../../components/charts/colors'
import { DEMO_STORY } from './demoStory'

const LABEL = 'text-[10px] uppercase tracking-[0.16em] text-neutral-500 dark:text-neutral-400'
const LINK = 'underline decoration-dotted underline-offset-2'

const S = DEMO_STORY

/** The frame every visual sits in: an app module, hairline-bordered. */
export function Frame({ label, aside, className = '', children }: { label: string; aside?: ReactNode; className?: string; children: ReactNode }) {
  return (
    <div className={`rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 sm:p-6 ${className}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 mb-4">
        <span className={`${LABEL} font-semibold`}>{label}</span>
        {aside && <span className="text-[11px] text-neutral-500 dark:text-neutral-400 tabular-nums text-right">{aside}</span>}
      </div>
      {children}
    </div>
  )
}

// ─── Cross-domain AI examples (hero Q&A carousel) ────────────────

export interface AiExample {
  id: string
  tag: string
  question: string
  sources: string[]
  paragraphs: string[]
}

export const AI_EXAMPLES: AiExample[] = [
  {
    id: 'gilberts',
    tag: 'Labs + DNA',
    question: "Are the high bilirubin levels in my labs due to Gilbert's syndrome?",
    sources: ['Blood panels', 'Whole genome', 'CPIC'],
    paragraphs: [
      'Your last four blood panels all show mildly elevated bilirubin while every other liver marker — ALT, AST, ALP and GGT — has stayed comfortably in the healthy range.',
      "Your whole genome carries the benign UGT1A1*28/*28 promoter variant behind Gilbert's syndrome. It slows bilirubin clearance slightly and often nudges levels higher on fasted mornings or after heavy training.",
      "It's worth confirming with your doctor, and it also stays on file for medication guidance whenever UGT1A1 clearance matters.",
    ],
  },
  {
    id: 'deficit-hrv',
    tag: 'Food + Biometrics',
    question: 'Does my 700 calorie deficit negatively impact my HRV?',
    sources: ['Food log', 'Oura HRV', 'Workouts'],
    paragraphs: [
      'Over twelve tracked weeks, pushing into a 700-calorie deficit pulled your overnight HRV down noticeably and nudged your resting heart rate up compared with milder deficit weeks.',
      "The dip shows up most clearly when a deep deficit lands on a lifting or Zone 2 day, while rest days absorb the cut with much less impact on the next morning's recovery.",
      'Keeping protein high steadied your resting heart rate, and HRV rebounded to your usual baseline within two weeks of bringing calories back up.',
    ],
  },
  {
    id: 'ribeyes-cholesterol',
    tag: 'Food + Labs',
    question: 'Did eating fewer ribeyes have a measurable impact on my cholesterol?',
    sources: ['Food log', 'Blood panels', 'Body comp'],
    paragraphs: [
      'Before your January blood draw, ribeye and other high-fat beef appeared in your food log several times a week. Over the next fourteen weeks you cut that back sharply, cutting daily saturated fat roughly in half.',
      'Your follow-up panel showed a clear, substantial drop in both LDL cholesterol and ApoB, even though total calories, fiber and body weight barely moved.',
      'With no medication changes between draws, dialing back saturated fat stands out as the main driver behind the improvement.',
    ],
  },
  {
    id: 'sleep-mood',
    tag: 'Sleep + Diary',
    question: 'How has my mood changed as my sleep has gotten better?',
    sources: ['Oura sleep', 'Daily diary', 'Mood check-ins'],
    paragraphs: [
      "Over the twelve weeks since you moved bedtime earlier, according to your journal, you've been getting noticeably more deep and REM sleep and waking with steadier sleep scores.",
      'Alongside that shift, days logged as Good or Excellent climbed dramatically, while low-mood entries fell from roughly twice a week to about twice a month.',
      'Bedtime consistency shows the clearest link in your diary: nights asleep before eleven almost always precede a brighter check-in the next day.',
    ],
  },
]

// ─── Energy deficit against HRV: one timeline, two sources ────────

const DEFICIT_WEEKS: { label: string; hrv: number; deficit: number }[] = [
  { label: 'W1', hrv: 53, deficit: 260 },
  { label: 'W2', hrv: 51, deficit: 310 },
  { label: 'W3', hrv: 54, deficit: 290 },
  { label: 'W4', hrv: 52, deficit: 350 },
  { label: 'W5', hrv: 50, deficit: 340 },
  { label: 'W6', hrv: 46, deficit: 710 },
  { label: 'W7', hrv: 43, deficit: 750 },
  { label: 'W8', hrv: 42, deficit: 740 },
  { label: 'W9', hrv: 43, deficit: 700 },
  { label: 'W10', hrv: 41, deficit: 775 },
  { label: 'W11', hrv: 48, deficit: 360 },
  { label: 'W12', hrv: 52, deficit: 310 },
]

export function TimelineVisual() {
  const W = 520, H = 216, top = 14, hrvH = 104, barBase = 190, barMax = 52
  const padL = 16, padR = 16
  const xAt = (i: number) => padL + (i / (DEFICIT_WEEKS.length - 1)) * (W - padL - padR)
  const hrvs = DEFICIT_WEEKS.map(w => w.hrv)
  const lo = Math.min(...hrvs) - 3, hi = Math.max(...hrvs) + 3
  const y = (v: number) => top + (1 - (v - lo) / (hi - lo)) * hrvH
  const maxDef = 850
  const line = DEFICIT_WEEKS.map((w, i) => `${i ? 'L' : 'M'}${xAt(i).toFixed(1)},${y(w.hrv).toFixed(1)}`).join(' ')
  const cutStart = (xAt(4) + xAt(5)) / 2
  const cutEnd = (xAt(9) + xAt(10)) / 2

  return (
    <Frame label="Calorie deficit and HRV" aside="12 weeks" className="h-full flex flex-col">
      <div className="flex flex-wrap items-baseline gap-x-4 sm:gap-x-6 gap-y-2 mb-3">
        <div>
          <div className="text-xl sm:text-2xl font-bold tabular-nums whitespace-nowrap">
            52 → 43 <span className="text-sm font-normal text-neutral-500 dark:text-neutral-400">ms</span>
          </div>
          <div className={LABEL}>HRV during 700 kcal cut</div>
        </div>
        <div>
          <div className="text-xl sm:text-2xl font-bold tabular-nums whitespace-nowrap">
            −310 → −735 <span className="text-sm font-normal text-neutral-500 dark:text-neutral-400">kcal</span>
          </div>
          <div className={LABEL}>Daily deficit vs burn</div>
        </div>
      </div>
      <div className="relative my-auto">
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="w-full h-auto"
          role="img"
          aria-label="Weekly HRV dipping from 52 ms to 43 ms during a five-week 700 calorie deficit block, then rebounding to 52 ms when the deficit eases"
        >
          <rect
            x={cutStart}
            y={top}
            width={cutEnd - cutStart}
            height={barBase - top}
            className="fill-neutral-100/80 dark:fill-neutral-900/70"
          />
          <line x1={cutStart} x2={cutStart} y1={top} y2={barBase} className="stroke-neutral-300 dark:stroke-neutral-700" strokeDasharray="3 3" />
          <line x1={cutEnd} x2={cutEnd} y1={top} y2={barBase} className="stroke-neutral-300 dark:stroke-neutral-700" strokeDasharray="3 3" />
          {/* Baseline (52 ms) and deep-cut (43 ms) mean reference rules */}
          <line x1={padL} x2={cutStart} y1={y(52)} y2={y(52)} className="stroke-neutral-300 dark:stroke-neutral-700" strokeDasharray="2 3" />
          <line x1={cutStart} x2={cutEnd} y1={y(43)} y2={y(43)} className="stroke-neutral-400 dark:stroke-neutral-600" strokeDasharray="2 3" />
          <path d={line} fill="none" className="stroke-neutral-900 dark:stroke-white" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          {DEFICIT_WEEKS.map((w, i) => {
            const h = (w.deficit / maxDef) * barMax
            return (
              <rect
                key={w.label}
                x={xAt(i) - 7}
                width={14}
                y={barBase - h}
                height={h}
                rx={2}
                className="fill-neutral-400/70 dark:fill-neutral-600"
              />
            )
          })}
          <line x1={0} x2={W} y1={barBase} y2={barBase} className="stroke-neutral-200 dark:stroke-neutral-800" />
          {[0, 5, 11].map((idx) => (
            <text
              key={DEFICIT_WEEKS[idx].label}
              x={xAt(idx)}
              y={H - 6}
              textAnchor={idx === 0 ? 'start' : idx === 11 ? 'end' : 'middle'}
              className="fill-neutral-400 dark:fill-neutral-500 text-[12px] sm:text-[10px]"
            >
              {DEFICIT_WEEKS[idx].label}
            </text>
          ))}
        </svg>
        <span
          aria-hidden="true"
          style={{ left: `${((cutStart + cutEnd) / 2 / W) * 100}%`, top: `${(top / H) * 100}%` }}
          className="absolute -translate-x-1/2 pt-1 text-[10px] uppercase tracking-[0.12em] leading-none text-neutral-500 dark:text-neutral-400 whitespace-nowrap"
        >
          700 kcal cut
        </span>
      </div>
      <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-neutral-500 dark:text-neutral-400">
        <span className="inline-flex items-center gap-1.5"><span className="w-4 h-0.5 bg-neutral-900 dark:bg-white" />HRV, weekly mean (Oura)</span>
        <span className="inline-flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-neutral-400/70 dark:bg-neutral-600" />Daily deficit (food vs burn)</span>
      </div>
    </Frame>
  )
}

// ─── Shared optical chevron for external carousel controls ────────

export function CarouselChevron({ direction }: { direction: 'prev' | 'next' }) {
  return (
    <svg
      className="w-4 h-4"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.65}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {direction === 'prev' ? <path d="M15 18l-6-6 6-6" /> : <path d="M9 18l6-6-6-6" />}
    </svg>
  )
}

// ─── Interactive carousel of cross-domain AI answers ──────────────

export function AnswerVisual({
  activeIndex,
  onSelect,
  onHoverChange,
  onFocusChange,
}: {
  activeIndex: number
  onSelect: (index: number) => void
  onHoverChange?: (active: boolean) => void
  onFocusChange?: (active: boolean) => void
}) {
  const total = AI_EXAMPLES.length
  const idx = ((activeIndex % total) + total) % total
  const current = AI_EXAMPLES[idx]
  const prev = () => onSelect((idx - 1 + total) % total)
  const next = () => onSelect((idx + 1) % total)

  return (
    <div
      className="min-w-0 text-left"
      onMouseEnter={() => onHoverChange?.(true)}
      onMouseLeave={() => onHoverChange?.(false)}
      onFocusCapture={() => onFocusChange?.(true)}
      onBlurCapture={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) onFocusChange?.(false)
      }}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') { e.preventDefault(); prev() }
        else if (e.key === 'ArrowRight') { e.preventDefault(); next() }
      }}
    >
      <div className="flex items-center gap-3 sm:gap-4">
        <button
          type="button"
          onClick={prev}
          aria-label="Previous example"
          className="hidden sm:inline-flex shrink-0 w-10 h-10 items-center justify-center rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          <CarouselChevron direction="prev" />
        </button>
        <div className="flex-1 min-w-0">
          <Frame
            label={`Ask · ${current.tag}`}
            aside={`${String(idx + 1).padStart(2, '0')} / ${String(total).padStart(2, '0')}`}
          >
            {/* Bleed clip viewport to Frame's inner border so slides glide cleanly with full card gutters (0 CLS). */}
            <div className="-mx-5 sm:-mx-6 overflow-hidden">
              <div
                className="flex transition-transform duration-500 ease-out motion-reduce:transition-none"
                style={{ transform: `translateX(-${idx * 100}%)` }}
              >
                {AI_EXAMPLES.map((ex, i) => (
                  <div
                    key={ex.id}
                    aria-hidden={i !== idx}
                    className="w-full shrink-0 px-5 sm:px-6 flex flex-col justify-between"
                  >
                    <div>
                      <div className="w-fit ml-auto max-w-[90%] rounded-2xl rounded-br-md bg-neutral-900 dark:bg-white text-white dark:text-black px-4 py-2.5 text-sm">
                        {ex.question}
                      </div>
                      <div className="prose-body !max-w-none mt-4 text-[15px] text-neutral-800 dark:text-neutral-100 space-y-2.5">
                        {ex.paragraphs.map((p, pi) => (
                          <p key={`${ex.id}-${pi}`}>{p}</p>
                        ))}
                      </div>
                    </div>
                    <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800 flex flex-wrap gap-1.5">
                      {ex.sources.map(s => (
                        <span key={s} className="rounded-full border border-neutral-200 dark:border-neutral-800 px-2.5 py-0.5 text-[11px] text-neutral-500 dark:text-neutral-400">{s}</span>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </Frame>
        </div>
        <button
          type="button"
          onClick={next}
          aria-label="Next example"
          className="hidden sm:inline-flex shrink-0 w-10 h-10 items-center justify-center rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          <CarouselChevron direction="next" />
        </button>
      </div>
      {/* Pagination dots (and mobile prev/next arrows) live cleanly outside the card box. */}
      <div className="mt-4 flex items-center justify-center gap-3">
        <button
          type="button"
          onClick={prev}
          aria-label="Previous example"
          className="sm:hidden w-10 h-10 inline-flex items-center justify-center rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          <CarouselChevron direction="prev" />
        </button>
        <div className="flex items-center" role="group" aria-label="Choose example question">
          {AI_EXAMPLES.map((ex, i) => (
            <button
              key={ex.id}
              type="button"
              aria-pressed={i === idx}
              aria-label={`Show example ${i + 1}: ${ex.tag}`}
              onClick={() => onSelect(i)}
              className="min-w-6 min-h-6 p-2 rounded-full inline-flex items-center justify-center group"
            >
              <span
                className={`block h-1.5 rounded-full transition-all motion-reduce:transition-none ${
                  i === idx
                    ? 'w-6 bg-neutral-900 dark:bg-white'
                    : 'w-1.5 bg-neutral-300 dark:bg-neutral-700 group-hover:bg-neutral-500 dark:group-hover:bg-neutral-500'
                }`}
              />
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={next}
          aria-label="Next example"
          className="sm:hidden w-10 h-10 inline-flex items-center justify-center rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          <CarouselChevron direction="next" />
        </button>
      </div>
    </div>
  )
}

// ─── MCP server: real connection command, tool trace & real tools ─

const MCP_HARNESSES = ['Claude Code', 'Claude', 'Codex', 'ChatGPT', 'Cursor', 'Any MCP client']

const MCP_TRACE: { call: string; result: string }[] = [
  { call: 'get_labs(view="trend", biomarker="bilirubin")', result: '4 panels · 1.8–2.3 mg/dL (ref <1.2), ALT/AST normal' },
  { call: 'lookup_variants(mode="search", query="UGT1A1")', result: 'rs8175347 · *28/*28 promoter genotype' },
  { call: 'get_pgx(gene="UGT1A1")', result: 'CPIC guideline attached · benign reduced clearance' },
]

const MCP_READ_TOOLS = [
  'get_labs',
  'lookup_variants',
  'get_pgx',
  'compare_biometrics',
  'get_nutrition',
  'get_workouts',
  'get_diary',
  'query_sql',
]

const MCP_WRITE_TOOLS = ['log_food', 'log_workout', 'update_wiki', 'manage_supplement']

export function McpVisual() {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      <div className="min-w-0 lg:col-span-7">
        <Frame label="Connect in one command" aside="OAuth 2.1 · Zero API keys" className="h-full flex flex-col">
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-3.5 py-3 text-xs leading-relaxed flex items-baseline gap-2">
            <span className="text-pine dark:text-sage-dark font-semibold select-none shrink-0">$</span>
            <code className="min-w-0 text-neutral-900 dark:text-neutral-100 break-words [overflow-wrap:anywhere]">
              claude mcp add --transport http autome https://your-autome-host.example/api/mcp
            </code>
          </div>
          <div className="mt-4 flex flex-wrap gap-1.5">
            {MCP_HARNESSES.map((client) => (
              <span
                key={client}
                className="rounded-full border border-neutral-200 dark:border-neutral-800 px-2.5 py-1 text-[11px] font-medium text-neutral-700 dark:text-neutral-200"
              >
                {client}
              </span>
            ))}
          </div>
          <div className="mt-5 pt-4 border-t border-neutral-100 dark:border-neutral-800">
            <div className={LABEL}>Sample cross-domain trace</div>
            <ul className="mt-3 space-y-2.5 text-xs">
              {MCP_TRACE.map((step) => (
                <li key={step.call} className="min-w-0 flex items-baseline gap-2">
                  <span className="text-pine dark:text-sage-dark shrink-0 select-none" aria-hidden="true">→</span>
                  <div className="min-w-0">
                    <code className="block text-neutral-900 dark:text-neutral-100 font-medium break-words [overflow-wrap:anywhere]">
                      {step.call}
                    </code>
                    <div className="mt-0.5 text-neutral-500 dark:text-neutral-400 tabular-nums">
                      {step.result}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </Frame>
      </div>
      <div className="min-w-0 lg:col-span-5">
        <Frame label="Tool surface" aside="30+ tools + SQL" className="h-full flex flex-col">
          <div>
            <div className={LABEL}>Read · Lookup &amp; query</div>
            <div className="mt-2.5 flex flex-wrap gap-1.5">
              {MCP_READ_TOOLS.map((tool) => (
                <code
                  key={tool}
                  className="rounded-lg border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-2.5 py-1 text-[11px] text-neutral-800 dark:text-neutral-200"
                >
                  {tool}
                </code>
              ))}
            </div>
          </div>
          <div className="mt-5 pt-4 border-t border-neutral-100 dark:border-neutral-800">
            <div className={LABEL}>Write · Log back to your record</div>
            <div className="mt-2.5 flex flex-wrap gap-1.5">
              {MCP_WRITE_TOOLS.map((tool) => (
                <code
                  key={tool}
                  className="rounded-lg border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-2.5 py-1 text-[11px] text-neutral-800 dark:text-neutral-200"
                >
                  {tool}
                </code>
              ))}
            </div>
          </div>
          <p className="prose-body !max-w-none mt-auto pt-5 border-t border-neutral-100 dark:border-neutral-800 text-[15px] text-neutral-600 dark:text-neutral-300">
            Read tools stay fast and automatic; write tools stay explicit so an agent only logs what you ask it to.
          </p>
        </Frame>
      </div>
    </div>
  )
}

// ─── Apple Health bidirectional sync visual ───────────────────────

const HEALTHKIT_SYNC: { direction: string; items: string[] }[] = [
  {
    direction: 'Synced in',
    items: [
      'Workouts, heart rate & training zones',
      'State of Mind & mood check-ins',
      'Active & resting energy burn',
      'Sleep, HRV, weight & body composition',
    ],
  },
  {
    direction: 'Written back',
    items: [
      'Calories & daily nutrition totals',
      'Protein, carbs, fat & fiber from your food log',
      'Dietary caffeine & alcohol entries',
    ],
  },
]

export function AppleHealthVisual() {
  return (
    <Frame label="Apple Health sync" aside="Bidirectional · iOS">
      <div className="grid sm:grid-cols-2 divide-y sm:divide-y-0 sm:divide-x divide-neutral-100 dark:divide-neutral-800">
        {HEALTHKIT_SYNC.map((col, idx) => (
          <div
            key={col.direction}
            className={idx === 0 ? 'pb-5 sm:pb-0 sm:pr-6' : 'pt-5 sm:pt-0 sm:pl-6'}
          >
            <div className="flex items-baseline gap-1.5 text-[10px] uppercase tracking-[0.16em] font-semibold text-neutral-900 dark:text-neutral-50">
              <span aria-hidden="true">{idx === 0 ? '↓' : '↑'}</span>
              <span>{col.direction}</span>
            </div>
            <ul className="mt-3 space-y-2 text-[13px] leading-snug text-neutral-700 dark:text-neutral-200">
              {col.items.map((item) => (
                <li key={item} className="flex items-baseline gap-2">
                  <span className="text-neutral-400 dark:text-neutral-600 shrink-0" aria-hidden="true">·</span>
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </Frame>
  )
}

// ─── Genome findings, with their evidence ─────────────────────────

const FINDINGS = [
  // The call and phenotype are the demo genome's (demoStory.ts), written as
  // the demo writes them: a star-allele diplotype, not one SNP's genotype.
  // buildDemoStory fails the build if either phenotype stops being one this
  // advice was written for.
  { gene: 'SLCO1B1', call: S.genome.slco1b1.diplotype, finding: `${S.genome.slco1b1.phenotype}: higher risk of muscle pain on simvastatin. Another statin or a lower dose is the usual advice.`, evidence: 'CPIC · A' },
  { gene: 'CYP2C9', call: S.genome.cyp2c9.diplotype, finding: `${S.genome.cyp2c9.phenotype}: clears some NSAIDs (celecoxib, ibuprofen) more slowly. Lowest starting dose is the usual advice.`, evidence: 'CPIC · A' },
]

export function GenomeVisual() {
  return (
    <Frame label="Genome findings" aside={`${FINDINGS.length} of ${S.genome.genes}`} className="h-full flex flex-col">
      <ul className="divide-y divide-neutral-100 dark:divide-neutral-900 -my-2 flex-1 flex flex-col justify-center">
        {FINDINGS.map(f => (
          <li key={f.gene} className="py-3 grid grid-cols-[5.5rem_1fr] gap-x-3 gap-y-1">
            <div>
              <div className="text-sm font-bold">{f.gene}</div>
              <div className="text-[11px] text-neutral-500 dark:text-neutral-400 tabular-nums">{f.call}</div>
            </div>
            <div>
              <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-200">{f.finding}</p>
              <span className={`${LABEL} mt-1 inline-block`}>Evidence: {f.evidence}</span>
            </div>
          </li>
        ))}
      </ul>
    </Frame>
  )
}

// ─── A biomarker across years ─────────────────────────────────────

const LDL = [
  { d: "Mar '22", v: 142 }, { d: "Nov '22", v: 138 }, { d: "Jun '23", v: 121 },
  { d: "Jan '24", v: 104 }, { d: "Sep '24", v: 96 }, { d: "Jul '25", v: 88 },
]

export function LabsVisual() {
  const dark = useTheme().theme === 'dark'
  const W = 520, H = 260, padL = 20, padR = 20, top = 26, bottom = 226
  const lo = 80, hi = 148, edge = 100
  const x = (i: number) => padL + (i / (LDL.length - 1)) * (W - padL - padR)
  const y = (v: number) => top + (1 - (v - lo) / (hi - lo)) * (bottom - top)
  return (
    <Frame label="LDL cholesterol" aside="6 reports, 3 labs" className="h-full flex flex-col">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto my-auto" role="img"
        aria-label="LDL cholesterol falling from 142 to 88 mg/dL across six lab reports, ending below the 100 mg/dL limit">
        {/* The healthy range's edge, solid and green, as the app draws it. */}
        <line x1={padL} x2={W - padR} y1={y(edge)} y2={y(edge)} stroke={dark ? RANGE_RULE.dark : RANGE_RULE.light} strokeWidth={1.5} />
        <text x={padL} y={y(edge) - 6} className="fill-neutral-500 dark:fill-neutral-400 text-[18px] sm:text-[11px]">healthy: under 100 mg/dL</text>
        <path d={LDL.map((p, i) => `${i ? 'L' : 'M'}${x(i)},${y(p.v)}`).join(' ')} fill="none"
          className="stroke-neutral-900 dark:stroke-white" strokeWidth={2} strokeLinejoin="round" />
        {LDL.map((p, i) => (
          <g key={p.d}>
            <circle cx={x(i)} cy={y(p.v)} r={4} className="fill-neutral-900 dark:fill-white stroke-white dark:stroke-black" strokeWidth={2} />
            {/* Above the point, or below it once it's under the range line,
                so a value never sits on the line. */}
            <text x={x(i)} y={p.v < edge ? y(p.v) + 18 : y(p.v) - 10} textAnchor="middle"
              className="fill-neutral-700 dark:fill-neutral-300 text-[18px] sm:text-[11px] font-semibold">{p.v}</text>
            <text x={x(i)} y={H - 6} textAnchor={i === 0 ? 'start' : i === LDL.length - 1 ? 'end' : 'middle'}
              className="fill-neutral-400 text-[14px] sm:text-[10px]">{p.d}</text>
          </g>
        ))}
      </svg>
    </Frame>
  )
}

// ─── A daily note that links itself ───────────────────────────────

const NODES = [
  { id: 'note', x: 70, y: 70, label: 'Oct 3', main: true },
  { id: 'sleep', x: 190, y: 30, label: 'sleep' },
  { id: 'running', x: 200, y: 112, label: 'running' },
  { id: 'magnesium', x: 300, y: 64, label: 'magnesium' },
  { id: 'anxiety', x: 108, y: 140, label: 'anxiety' },
]
const EDGES = [['note', 'sleep'], ['note', 'running'], ['note', 'anxiety'], ['sleep', 'magnesium'], ['running', 'sleep']]

export function JournalVisual() {
  const at = (id: string) => NODES.find(n => n.id === id)!
  return (
    <Frame label="Daily note" aside="Oct 3">
      <ul className="prose-body space-y-1.5 text-[15px] text-neutral-800 dark:text-neutral-100 list-disc pl-5 marker:text-neutral-400">
        <li>Slept badly again — third night. Started <span className={LINK}>magnesium</span> before bed.</li>
        <li>Easy 5k <span className={LINK}>running</span> along the river; legs fine.</li>
        <li>Less <span className={LINK}>anxiety</span> than last week. Writing it down helps.</li>
      </ul>
      <svg viewBox="0 0 360 170" className="mt-4 w-full h-auto" role="img"
        aria-label="A small concept map linking the note to sleep, running, magnesium and anxiety">
        {EDGES.map(([a, b]) => (
          <line key={a + b} x1={at(a).x} y1={at(a).y} x2={at(b).x} y2={at(b).y}
            className="stroke-neutral-300 dark:stroke-neutral-700" strokeWidth={1.25} />
        ))}
        {NODES.map(n => (
          <g key={n.id}>
            <circle cx={n.x} cy={n.y} r={n.main ? 9 : 6} className={n.main ? 'fill-neutral-900 dark:fill-white' : 'fill-neutral-400 dark:fill-neutral-500'} />
            <text x={n.x} y={n.y - (n.main ? 14 : 11)} textAnchor="middle"
              className={n.main ? 'fill-neutral-900 dark:fill-white text-[12px] font-bold' : 'fill-neutral-600 dark:fill-neutral-300 text-[11px]'}>{n.label}</text>
          </g>
        ))}
      </svg>
    </Frame>
  )
}
