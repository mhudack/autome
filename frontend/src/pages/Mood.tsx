import { useState, useMemo, useEffect, useRef } from 'react'
import {
  ComposedChart,
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  ReferenceLine,
  Scatter,
} from 'recharts'
import { useStateOfMindDaily, useQuestionnaireDraft, useSaveDraftAnswer, type QuestionnaireKind } from '../hooks/useMood'
import { EmptyState } from '../components/common/EmptyState'
import {
  type DiaryEntry,
  type MoodLevel,
} from '../hooks/useDiary'
import { useWikiPages } from '../hooks/useWiki'
import { Metric, MetricSlab } from '../components/common/Metric'
import { ModuleSkeleton, SkeletonBlock } from '../components/common/ModuleSkeleton'
import { Band, Swatch, usePanelChrome, PALETTE, SCORE_COLORS, REFERENCE, PanelTooltip, movingAverage, panelAxis, longAxis } from '../components/charts/panelKit'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS, togglePillCls } from '../components/common/controls'
import { formatDay } from '../lib/datetime'
import { shiftDay } from '../hooks/useToday'
import { MOOD_CHECKS, MOOD_CHECK_BY_KEY, scoreWithBand, type MoodCheckKey } from '../lib/moodChecks'
import {
  useMoodSummary,
  usePHQ9History,
  useGAD7History,
  useASRMHistory,
  useSHAPSHistory,
  useSubmitPHQ9,
  useSubmitGAD7,
  useSubmitASRM,
  useSubmitSHAPS,
  PHQ9_QUESTIONS,
  GAD7_QUESTIONS,
  ASRM_ITEMS,
  SHAPS_QUESTIONS,
  ANSWER_OPTIONS,
  SHAPS_ANSWER_OPTIONS,
  getPHQ9Severity,
  getGAD7Severity,
  getASRMSeverity,
  getSHAPSSeverity,
  getSeverityColor,
  type PHQ9Create,
  type GAD7Create,
  type ASRMCreate,
  type SHAPSCreate,
  type ASRMItem,
} from '../hooks/useMood'

type ActiveForm = null | 'diary' | 'phq9' | 'gad7' | 'asrm' | 'shaps'

const DEFAULT_LEAD_IN = 'Over the last 2 weeks, how often have you been bothered by:'
const ASRM_LEAD_IN = 'Compared to how you usually feel, over the past 7 days:'
const SHAPS_LEAD_IN =
  'Over the past 7 days, please indicate how much you would have agreed or disagreed with each statement:'

const MOOD_VALUES: Record<MoodLevel, number> = {
  awful: 1,
  bad: 2,
  meh: 3,
  good: 4,
  excellent: 5,
}

/** The 1–5 scale as words. Emoji are out of chrome per the theme — a label
 *  says what the pictogram was gesturing at and survives at 10px. */
const MOOD_LABEL_BY_VALUE: Record<number, string> = {
  1: 'awful',
  2: 'bad',
  3: 'meh',
  4: 'good',
  5: 'excellent',
}

// ─── Chart Components ────────────────────────────────────────────

// Apple "State of Mind" valence (−1..+1) → the 1–5 emoji scale, so it
// shares the diary mood axis.
function valenceToMood(v: number): number {
  return Math.min(5, Math.max(1, (v + 1) / 2 * 4 + 1))
}

const MOOD_RANGES = [30, 90, 365] as const

function MoodChart({ entries }: { entries: DiaryEntry[] }) {
  const { axisStroke, ink, cursorFill } = usePanelChrome()
  const [range, setRange] = useState<(typeof MOOD_RANGES)[number]>(90)
  // Pull Apple State of Mind for the window the diary entries cover.
  const dates = entries.filter(e => e.mood).map(e => e.entry_date).sort()
  const start = dates[0]
  const end = dates[dates.length - 1]
  const { data: appleDaily } = useStateOfMindDaily(start, end)

  // Every calendar day from the first reading to the last, so a missing day
  // is a gap and the 7-day mean covers 7 days, not 7 readings. One value a
  // day: the diary's mood, else Apple's valence on the same scale.
  const { rows, hasApple, hasDiary } = useMemo(() => {
    const diary = new Map<string, number>()
    entries.filter(e => e.mood).forEach(e => diary.set(e.entry_date, MOOD_VALUES[e.mood!]))
    const apple = new Map<string, number>()
    ;(Array.isArray(appleDaily) ? appleDaily : []).forEach(d => apple.set(d.day, valenceToMood(d.avg_valence)))
    const keys = [...diary.keys(), ...apple.keys()].sort()
    if (!keys.length) return { rows: [], hasApple: false, hasDiary: false }
    const all: { date: string; mood: number | null }[] = []
    const last = keys[keys.length - 1]
    for (let d = keys[0]; d <= last; d = shiftDay(d, 1)) {
      all.push({ date: d, mood: diary.get(d) ?? apple.get(d) ?? null })
    }
    const ma = movingAverage(all, r => r.mood, 7, 4)
    const withMa = all.map((r, i) => ({ ...r, ma: ma[i] }))
    return {
      rows: withMa.slice(-range),
      hasApple: [...apple.keys()].some(k => !diary.has(k)),
      hasDiary: diary.size > 0,
    }
  }, [entries, appleDaily, range])

  if (rows.filter(r => r.mood != null).length < 2) return null
  const source = [hasDiary && 'diary', hasApple && 'Apple Health'].filter(Boolean).join(', ')

  return (
    <div>
      <div className="mb-2 mt-3 flex gap-1.5">
        {MOOD_RANGES.map(r => (
          <button key={r} type="button" className={togglePillCls(r === range)} onClick={() => setRange(r)}>
            {r}d
          </button>
        ))}
      </div>
      <Band
        title="Daily mood"
        height="h-40"
        meta={
          <span className="inline-flex items-center gap-2 flex-wrap justify-end">
            <span className="inline-flex items-center gap-1">
              <span className="inline-block h-1.5 w-1.5 rounded-full bg-neutral-900/40 dark:bg-white/40" />daily
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="inline-block h-px w-3 bg-neutral-900 dark:bg-white" />7-day avg
            </span>
            {source && <span>· {source}</span>}
          </span>
        }
      >
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={rows} margin={{ top: 5, right: 10, left: 0, bottom: 0 }}>
            {range <= 31 ? panelAxis(axisStroke) : longAxis(axisStroke, rows.map(r => r.date))}
            <YAxis
              domain={[0.8, 5.2]}
              ticks={[1, 3, 5]}
              tickFormatter={(v: number) => MOOD_LABEL_BY_VALUE[v] ?? ''}
              tick={{ fontSize: 10 }}
              stroke={axisStroke}
              tickLine={false}
              axisLine={false}
              width={52}
            />
            <Tooltip
              cursor={{ stroke: cursorFill }}
              content={
                <PanelTooltip
                  rows={(d: { mood: number | null; ma: number | null }) => (
                    <>
                      <div>{d.mood == null ? 'No reading' : MOOD_LABEL_BY_VALUE[Math.round(d.mood)]}</div>
                      {d.ma != null && <div className="text-neutral-500 dark:text-neutral-400">7-day avg {d.ma.toFixed(1)}</div>}
                    </>
                  )}
                />
              }
            />
            {/* A dot a day, faint, and the 7-day mean in ink: nine months of
                3s and 4s drawn as bars from zero was a solid wall (HUD-227). */}
            <Scatter
              dataKey="mood"
              isAnimationActive={false}
              shape={(p: { cx?: number; cy?: number }) =>
                p.cx == null || p.cy == null ? <g /> : <circle cx={p.cx} cy={p.cy} r={2} fill={ink} fillOpacity={0.3} />
              }
            />
            <Line
              type="monotone"
              dataKey="ma"
              stroke={ink}
              strokeWidth={1.75}
              dot={false}
              connectNulls={false}
              isAnimationActive={false}
            />
          </ComposedChart>
        </ResponsiveContainer>
      </Band>
    </div>
  )
}

// Four overlaid series, told apart by hue — the case the theme allows it. Same
// palette as the dashboard's Biometrics scores band: three come straight from
// SCORE_COLORS, and the fourth is the next entry in the shared palette, since
// four instruments need one more than there are scores.
const SERIES = [
  { key: 'phq9', label: MOOD_CHECK_BY_KEY.phq9.name, color: SCORE_COLORS.sleep },
  { key: 'gad7', label: MOOD_CHECK_BY_KEY.gad7.name, color: SCORE_COLORS.readiness },
  { key: 'asrm', label: MOOD_CHECK_BY_KEY.asrm.name, color: PALETTE[3] },
  { key: 'shaps', label: MOOD_CHECK_BY_KEY.shaps.name, color: SCORE_COLORS.activity },
] as const

/** Low mood / anxiety severity thresholds, drawn as the chart's interpretive frame. */
const REF_BANDS = [
  { y: 5, label: 'mild' },
  { y: 10, label: 'moderate' },
  { y: 15, label: 'severe' },
]

/**
 * Fit the top of the axis to the data.
 *
 * It was pinned to 42 — SHAPS's maximum — while the scores live in the low
 * teens, so two thirds of the height was empty and every line was squashed
 * into the bottom third. Fitting to the data alone would be wrong the other
 * way, though: the severity rules are what make a score readable, so the
 * ceiling also keeps the next threshold above the peak in frame. Zero stays,
 * because zero is a real reading on a symptom score.
 */
function fitAssessmentDomain(values: number[]): number {
  const peak = values.length ? Math.max(...values) : 0
  // The lowest rule that still sits above where the data reaches — so a good
  // month shows `mild`, and a bad one shows `severe`.
  const topRule = REF_BANDS.find((b) => b.y >= peak)?.y ?? peak
  return Math.ceil((Math.max(peak, topRule) + 3) / 5) * 5
}

function AssessmentTrendChart() {
  const { axisStroke } = usePanelChrome()
  const { data: phq9History } = usePHQ9History(24)
  const { data: gad7History } = useGAD7History(24)
  const { data: asrmHistory } = useASRMHistory(24)
  const { data: shapsHistory } = useSHAPSHistory(24)

  const chartData = useMemo(() => {
    const phq9List = Array.isArray(phq9History) ? phq9History : []
    const gad7List = Array.isArray(gad7History) ? gad7History : []
    const asrmList = Array.isArray(asrmHistory) ? asrmHistory : []
    const shapsList = Array.isArray(shapsHistory) ? shapsHistory : []
    const dates = new Set<string>()
    phq9List.forEach((r) => dates.add(r.response_date))
    gad7List.forEach((r) => dates.add(r.response_date))
    asrmList.forEach((r) => dates.add(r.response_date))
    shapsList.forEach((r) => dates.add(r.response_date))

    const sortedDates = Array.from(dates).sort()

    return sortedDates.map((date) => {
      const phq9 = phq9List.find((r) => r.response_date === date)
      const gad7 = gad7List.find((r) => r.response_date === date)
      const asrm = asrmList.find((r) => r.response_date === date)
      const shaps = shapsList.find((r) => r.response_date === date)
      return {
        date: formatDay(date, { day: 'numeric', month: 'short', year: '2-digit' }),
        fullDate: date,
        phq9: phq9?.total_score ?? null,
        gad7: gad7?.total_score ?? null,
        asrm: asrm?.total_score ?? null,
        shaps: shaps?.total_score ?? null,
      }
    })
  }, [phq9History, gad7History, asrmHistory, shapsHistory])

  const yMax = useMemo(
    () =>
      fitAssessmentDomain(
        chartData
          .flatMap((r) => SERIES.map((s) => r[s.key]))
          .filter((v): v is number => v != null),
      ),
    [chartData],
  )

  if (chartData.length === 0) return null

  return (
    <Band
      title="Assessment trends"
      height="h-48"
      meta={
        <span className="inline-flex items-center gap-2 flex-wrap justify-end">
          {SERIES.map((s) => (
            <Swatch key={s.key} color={s.color} label={s.label} />
          ))}
        </span>
      }
    >
      <ResponsiveContainer width="100%" height="100%">
          <LineChart data={chartData} margin={{ top: 5, right: 20, left: 0, bottom: 5 }}>
            <XAxis dataKey="date" tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} minTickGap={24} />
            <YAxis tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} domain={[0, yMax]} allowDecimals={false} />
            <Tooltip
              contentStyle={{ fontSize: 12 }}
              formatter={(value: number, name: string) => {
                const check = MOOD_CHECK_BY_KEY[name as MoodCheckKey]
                const band = check ? ASSESSMENTS.find((a) => a.key === name)?.severity(value) : null
                return [band ? scoreWithBand(value, band.label) : value, check?.name ?? name]
              }}
            />
            {/* Only the rules inside the fitted axis — one drawn at or past the
                ceiling is a label with no line under it. The high mood & energy check's own cutoff of 6
                isn't here: it sat one pixel above `mild`, and the two labels
                overlapped into an unreadable smudge. */}
            {REF_BANDS.filter((b) => b.y < yMax).map((b) => (
              <ReferenceLine
                key={b.y}
                y={b.y}
                stroke={REFERENCE}
                strokeDasharray="3 3"
                strokeWidth={1}
                label={{ value: b.label, position: 'insideTopRight', fill: REFERENCE, fontSize: 9 }}
              />
            ))}
            {SERIES.map((s) => (
              <Line
                key={s.key}
                type="monotone"
                dataKey={s.key}
                stroke={s.color}
                strokeWidth={2}
                dot={false}
                connectNulls
                name={s.key}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
    </Band>
  )
}

// ─── Assessment Score Cards ──────────────────────────────────────

// The four screens, described once. This was four near-identical inline blocks
// that had already drifted apart in small ways.
const ASSESSMENTS = [
  { key: 'phq9', label: MOOD_CHECK_BY_KEY.phq9.name, max: MOOD_CHECK_BY_KEY.phq9.max, latestKey: 'latest_phq9', daysKey: 'days_since_phq9', severity: getPHQ9Severity },
  { key: 'gad7', label: MOOD_CHECK_BY_KEY.gad7.name, max: MOOD_CHECK_BY_KEY.gad7.max, latestKey: 'latest_gad7', daysKey: 'days_since_gad7', severity: getGAD7Severity },
  { key: 'asrm', label: MOOD_CHECK_BY_KEY.asrm.name, max: MOOD_CHECK_BY_KEY.asrm.max, latestKey: 'latest_asrm', daysKey: 'days_since_asrm', severity: getASRMSeverity },
  { key: 'shaps', label: MOOD_CHECK_BY_KEY.shaps.name, max: MOOD_CHECK_BY_KEY.shaps.max, latestKey: 'latest_shaps', daysKey: 'days_since_shaps', severity: getSHAPSSeverity },
] as const

// Same divided slab as Daily Health on the dashboard: one surface, hairline
// separators, severity carried on the figure rather than as a tinted panel
// behind it.
function AssessmentScoreCards() {
  const { data: summary, isLoading } = useMoodSummary()
  if (isLoading) {
    return (
      <MetricSlab className="grid-cols-2 lg:grid-cols-4">
        {ASSESSMENTS.map((a) => (
          <div key={a.key} className="px-2.5 py-2 sm:px-3.5 sm:py-3 space-y-2" aria-hidden="true">
            <span className="block text-[9px] sm:text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              {a.label}
            </span>
            <SkeletonBlock className="h-6 w-14" />
            <SkeletonBlock className="h-3 w-20" />
          </div>
        ))}
      </MetricSlab>
    )
  }
  if (!ASSESSMENTS.some((a) => summary?.[a.latestKey])) return null

  return (
    <MetricSlab className="grid-cols-2 lg:grid-cols-4">
      {ASSESSMENTS.map((a) => {
        const latest = summary?.[a.latestKey] as { total_score: number } | null | undefined
        const days = summary?.[a.daysKey] as number | null | undefined
        const sev = latest ? a.severity(latest.total_score) : null
        return (
          <Metric
            key={a.key}
            label={a.label}
            value={latest ? latest.total_score : null}
            unit={`/ ${a.max}`}
            valueClass={sev ? getSeverityColor(sev.color) : undefined}
            sub={
              latest
                ? [sev?.label, days != null ? (days === 0 ? 'today' : `${days}d ago`) : null]
                    .filter(Boolean)
                    .join(' · ')
                : 'not taken'
            }
          />
        )
      })}
    </MetricSlab>
  )
}

// ─── Questionnaire Components ────────────────────────────────────

/** "3", "3 and 5", "3, 5 and 7" */
function joinNumbers(nums: number[]): string {
  if (nums.length <= 1) return nums.join('')
  return `${nums.slice(0, -1).join(', ')} and ${nums[nums.length - 1]}`
}

/**
 * The one questionnaire flow (PHQ-9, GAD-7, ASRM, SHAPS). Each answer saves to
 * the server as it is chosen, so a reload or another device opens where the
 * person left off. The dots are the only progress indicator: filled once
 * answered, ringed when current, tappable to jump. Submit is never disabled
 * for gaps; tapping it with items unanswered jumps to the first one.
 */
function QuestionnaireForm({
  kind,
  questions,
  onSubmit,
  isPending,
  maxScore,
  answerOptions = ANSWER_OPTIONS,
  optionsFor,
  leadIn = DEFAULT_LEAD_IN,
  error,
}: {
  kind: QuestionnaireKind
  questions: string[]
  onSubmit: (answers: number[]) => void
  isPending: boolean
  maxScore: number
  answerOptions?: { value: number; label: string }[]
  /** Per-question options, for scales whose statements differ by item (ASRM). */
  optionsFor?: (index: number) => { value: number; label: string }[]
  leadIn?: string
  error?: string | null
}) {
  const draft = useQuestionnaireDraft(kind)
  const saveAnswer = useSaveDraftAnswer(kind)
  const [answers, setAnswers] = useState<number[] | null>(null)
  const [currentQuestion, setCurrentQuestion] = useState(0)
  const [failed, setFailed] = useState<Record<number, number>>({})
  const [gapIndexes, setGapIndexes] = useState<number[]>([])
  const inflight = useRef(new Set<Promise<unknown>>())

  // Seed from the server once; open on the first unanswered item.
  useEffect(() => {
    if (answers !== null || !draft.data) return
    const saved = draft.data.answers
    const seeded = questions.map((_, i) => (saved[i] ?? -1))
    setAnswers(seeded)
    const firstOpen = seeded.findIndex((a) => a < 0)
    setCurrentQuestion(firstOpen < 0 ? questions.length - 1 : firstOpen)
  }, [draft.data, answers, questions])

  if (draft.isError && answers === null) {
    return (
      <p className="text-center text-sm text-red-600 dark:text-red-400">
        Couldn't load your saved answers.{' '}
        <button className="underline" onClick={() => draft.refetch()}>Retry</button>
      </p>
    )
  }
  if (answers === null) {
    return <p className="text-center text-sm text-neutral-500 dark:text-neutral-400">Loading…</p>
  }

  const answeredCount = answers.filter((a) => a >= 0).length
  const missing = answers.flatMap((a, i) => (a < 0 ? [i] : []))
  const allAnswered = missing.length === 0
  const totalScore = answers.reduce((sum, a) => sum + (a >= 0 ? a : 0), 0)
  const options = optionsFor ? optionsFor(currentQuestion) : answerOptions

  const save = (index: number, value: number) => {
    const p = saveAnswer.mutateAsync({ index, value }).then(
      () => setFailed((f) => {
        if (!(index in f)) return f
        const { [index]: _gone, ...rest } = f
        return rest
      }),
      () => setFailed((f) => ({ ...f, [index]: value })),
    )
    inflight.current.add(p)
    void p.finally(() => inflight.current.delete(p))
  }

  const handleAnswer = (index: number, value: number) => {
    const next = [...answers]
    next[index] = value
    setAnswers(next)
    setGapIndexes((g) => g.filter((i) => i !== index))
    save(index, value)
    if (index < questions.length - 1 && answers[index + 1] < 0) {
      setCurrentQuestion(index + 1)
    }
  }

  const handleSubmit = async () => {
    if (!allAnswered) {
      setGapIndexes(missing)
      setCurrentQuestion(missing[0])
      return
    }
    // A save landing after the submit would bring the cleared draft back.
    await Promise.all([...inflight.current])
    onSubmit(answers)
  }

  const gapMessage = gapIndexes.length > 0
    ? `Answer question${gapIndexes.length > 1 ? 's' : ''} ${joinNumbers(gapIndexes.map((i) => i + 1))} to submit`
    : null

  return (
    <div className="space-y-6">
      {/* Question navigation */}
      <div className="flex gap-1.5 overflow-x-auto p-1" role="group" aria-label="Questions">
        {questions.map((_, idx) => {
          const answered = answers[idx] >= 0
          const isGap = gapIndexes.includes(idx)
          return (
            <button
              key={idx}
              data-testid={`q-dot-${idx + 1}`}
              data-answered={answered ? 'true' : 'false'}
              aria-label={`Question ${idx + 1}${answered ? ', answered' : ', not answered'}`}
              aria-current={currentQuestion === idx ? 'step' : undefined}
              onClick={() => setCurrentQuestion(idx)}
              className={`flex-1 min-w-7 max-w-8 aspect-square rounded-full text-sm font-medium transition-colors ${
                answered
                  ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                  : 'border border-neutral-300 dark:border-neutral-600 text-neutral-600 dark:text-neutral-400'
              } ${currentQuestion === idx ? 'ring-2 ring-offset-2 ring-neutral-900 dark:ring-white ring-offset-white dark:ring-offset-black' : ''} ${
                isGap ? '!border-red-600 !text-red-600 dark:!border-red-400 dark:!text-red-400' : ''
              }`}
            >
              {idx + 1}
            </button>
          )
        })}
      </div>

      {/* Current question */}
      <div
        className={`bg-white dark:bg-black rounded-2xl border p-6 ${
          gapIndexes.includes(currentQuestion)
            ? 'border-red-600 dark:border-red-400'
            : 'border-neutral-200 dark:border-neutral-800'
        }`}
      >
        <p className="text-sm text-neutral-500 dark:text-neutral-400 mb-2">
          Question {currentQuestion + 1} of {questions.length}
        </p>
        <p className="text-lg text-neutral-900 dark:text-white mb-6">
          {leadIn}
        </p>
        <p className="text-lg font-medium text-neutral-900 dark:text-white mb-6">
          {questions[currentQuestion]}
        </p>

        <div className="space-y-3">
          {options.map((option) => (
            <button
              key={option.value}
              data-testid={`q-option-${option.value}`}
              onClick={() => handleAnswer(currentQuestion, option.value)}
              className={`w-full text-left px-4 py-3 rounded-xl border transition-colors ${
                answers[currentQuestion] === option.value
                  ? 'border-neutral-900 dark:border-white bg-neutral-900 dark:bg-white text-white dark:text-black'
                  : 'border-neutral-200 dark:border-neutral-800 hover:border-neutral-900 dark:hover:border-white text-neutral-700 dark:text-neutral-300'
              }`}
            >
              <span className="font-medium">{option.value}</span> - {option.label}
            </button>
          ))}
        </div>

        {currentQuestion in failed && (
          <p role="alert" className="mt-3 text-sm text-red-600 dark:text-red-400">
            This answer didn't save.{' '}
            <button className="underline" onClick={() => save(currentQuestion, failed[currentQuestion])}>
              Retry
            </button>
          </p>
        )}

        {gapMessage && (
          <p role="alert" data-testid="gap-message" className="mt-3 text-sm text-red-600 dark:text-red-400">
            {gapMessage}
          </p>
        )}

        {/* Navigation buttons */}
        <div className="flex justify-between mt-6">
          <button
            onClick={() => setCurrentQuestion(Math.max(0, currentQuestion - 1))}
            disabled={currentQuestion === 0}
            className="px-4 py-2 text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white disabled:opacity-50"
          >
            Previous
          </button>
          {currentQuestion < questions.length - 1 ? (
            <button
              onClick={() => setCurrentQuestion(currentQuestion + 1)}
              className="px-4 py-2 bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] rounded-full hover:opacity-80"
            >
              Next
            </button>
          ) : (
            <button
              data-testid="q-submit"
              onClick={handleSubmit}
              disabled={isPending}
              className="px-6 py-2 bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] font-medium rounded-full hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isPending ? 'Submitting...' : 'Submit'}
            </button>
          )}
        </div>
      </div>

      {error && (
        <p className="text-center text-sm text-red-600 dark:text-red-400">Submit failed: {error}</p>
      )}

      {/* Running total */}
      {allAnswered && answeredCount > 0 && (
        <div className="text-center text-neutral-600 dark:text-neutral-400">
          Total Score: <span className="font-bold text-neutral-900 dark:text-white">{totalScore}</span> / {maxScore}
        </div>
      )}
    </div>
  )
}

function ASRMQuestionnaireForm({
  items,
  onSubmit,
  isPending,
  error,
}: {
  items: ASRMItem[]
  onSubmit: (answers: number[]) => void
  isPending: boolean
  error?: string | null
}) {
  return (
    <QuestionnaireForm
      kind="asrm"
      questions={items.map((i) => i.prompt)}
      optionsFor={(idx) => items[idx].options.map((label, value) => ({ value, label }))}
      leadIn={ASRM_LEAD_IN}
      maxScore={items.length * 4}
      onSubmit={onSubmit}
      isPending={isPending}
      error={error}
    />
  )
}

function PHQ9Form({ onDone }: { onDone: () => void }) {
  const submitMutation = useSubmitPHQ9()
  const [submitted, setSubmitted] = useState(false)

  const handleSubmit = async (answers: number[]) => {
    const data: PHQ9Create = {
      q1: answers[0], q2: answers[1], q3: answers[2],
      q4: answers[3], q5: answers[4], q6: answers[5],
      q7: answers[6], q8: answers[7], q9: answers[8],
    }
    try {
      await submitMutation.mutateAsync(data)
      setSubmitted(true)
    } catch {
      // shown via submitMutation.error
    }
  }

  if (submitted && submitMutation.data) {
    const score = submitMutation.data.total_score
    const severity = getPHQ9Severity(score)
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
        <div className="text-center py-6">
          <div className="inline-block rounded-full border border-neutral-200 dark:border-neutral-800 p-6 mb-6">
            <span className={`text-4xl font-bold ${getSeverityColor(severity.color)}`}>{score}</span>
            <span className="text-neutral-500 dark:text-neutral-400"> / 27</span>
          </div>
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">{MOOD_CHECK_BY_KEY.phq9.name} complete</h2>
          <p className={`text-lg font-medium mb-6 ${getSeverityColor(severity.color)}`}>
            {severity.label}
          </p>
          <button
            onClick={onDone}
            className="px-4 py-1.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white"
          >
            Done
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
      <div className="flex items-center justify-between mb-6">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">{MOOD_CHECK_BY_KEY.phq9.name}</h2>
        <button
          onClick={onDone}
          className="text-sm text-neutral-500 hover:text-neutral-700 dark:text-neutral-400 dark:hover:text-neutral-200"
        >
          Cancel
        </button>
      </div>
      <QuestionnaireForm
        kind="phq9"
        questions={PHQ9_QUESTIONS}
        onSubmit={handleSubmit}
        isPending={submitMutation.isPending}
        error={submitMutation.error?.message}
        maxScore={27}
      />
    </div>
  )
}

function GAD7Form({ onDone }: { onDone: () => void }) {
  const submitMutation = useSubmitGAD7()
  const [submitted, setSubmitted] = useState(false)

  const handleSubmit = async (answers: number[]) => {
    const data: GAD7Create = {
      q1: answers[0], q2: answers[1], q3: answers[2],
      q4: answers[3], q5: answers[4], q6: answers[5],
      q7: answers[6],
    }
    try {
      await submitMutation.mutateAsync(data)
      setSubmitted(true)
    } catch {
      // shown via submitMutation.error
    }
  }

  if (submitted && submitMutation.data) {
    const score = submitMutation.data.total_score
    const severity = getGAD7Severity(score)
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
        <div className="text-center py-6">
          <div className="inline-block rounded-full border border-neutral-200 dark:border-neutral-800 p-6 mb-6">
            <span className={`text-4xl font-bold ${getSeverityColor(severity.color)}`}>{score}</span>
            <span className="text-neutral-500 dark:text-neutral-400"> / 21</span>
          </div>
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">{MOOD_CHECK_BY_KEY.gad7.name} complete</h2>
          <p className={`text-lg font-medium mb-6 ${getSeverityColor(severity.color)}`}>
            {severity.label}
          </p>
          <button
            onClick={onDone}
            className="px-4 py-1.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white"
          >
            Done
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
      <div className="flex items-center justify-between mb-6">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">{MOOD_CHECK_BY_KEY.gad7.name}</h2>
        <button
          onClick={onDone}
          className="text-sm text-neutral-500 hover:text-neutral-700 dark:text-neutral-400 dark:hover:text-neutral-200"
        >
          Cancel
        </button>
      </div>
      <QuestionnaireForm
        kind="gad7"
        questions={GAD7_QUESTIONS}
        onSubmit={handleSubmit}
        isPending={submitMutation.isPending}
        error={submitMutation.error?.message}
        maxScore={21}
      />
    </div>
  )
}

function ASRMForm({ onDone }: { onDone: () => void }) {
  const submitMutation = useSubmitASRM()
  const [submitted, setSubmitted] = useState(false)

  const handleSubmit = async (answers: number[]) => {
    const data: ASRMCreate = {
      q1: answers[0], q2: answers[1], q3: answers[2],
      q4: answers[3], q5: answers[4],
    }
    try {
      await submitMutation.mutateAsync(data)
      setSubmitted(true)
    } catch {
      // shown via submitMutation.error
    }
  }

  if (submitted && submitMutation.data) {
    const score = submitMutation.data.total_score
    const severity = getASRMSeverity(score)
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
        <div className="text-center py-6">
          <div className="inline-block rounded-full border border-neutral-200 dark:border-neutral-800 p-6 mb-6">
            <span className={`text-4xl font-bold ${getSeverityColor(severity.color)}`}>{score}</span>
            <span className="text-neutral-500 dark:text-neutral-400"> / 20</span>
          </div>
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">{MOOD_CHECK_BY_KEY.asrm.name} complete</h2>
          <p className={`text-lg font-medium mb-6 ${getSeverityColor(severity.color)}`}>
            {severity.label}
          </p>
          <button
            onClick={onDone}
            className="px-4 py-1.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white"
          >
            Done
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
      <div className="flex items-center justify-between mb-6">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">{MOOD_CHECK_BY_KEY.asrm.name}</h2>
        <button
          onClick={onDone}
          className="text-sm text-neutral-500 hover:text-neutral-700 dark:text-neutral-400 dark:hover:text-neutral-200"
        >
          Cancel
        </button>
      </div>
      <ASRMQuestionnaireForm
        items={ASRM_ITEMS}
        onSubmit={handleSubmit}
        isPending={submitMutation.isPending}
        error={submitMutation.error?.message}
      />
    </div>
  )
}

function SHAPSForm({ onDone }: { onDone: () => void }) {
  const submitMutation = useSubmitSHAPS()
  const [submitted, setSubmitted] = useState(false)

  const handleSubmit = async (answers: number[]) => {
    const data: SHAPSCreate = {
      q1: answers[0], q2: answers[1], q3: answers[2], q4: answers[3],
      q5: answers[4], q6: answers[5], q7: answers[6], q8: answers[7],
      q9: answers[8], q10: answers[9], q11: answers[10], q12: answers[11],
      q13: answers[12], q14: answers[13],
    }
    try {
      await submitMutation.mutateAsync(data)
      setSubmitted(true)
    } catch {
      // shown via submitMutation.error
    }
  }

  if (submitted && submitMutation.data) {
    const score = submitMutation.data.total_score
    const snaith = submitMutation.data.snaith_score
    const severity = getSHAPSSeverity(score)
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
        <div className="text-center py-6">
          <div className="inline-block rounded-full border border-neutral-200 dark:border-neutral-800 p-6 mb-6">
            <span className={`text-4xl font-bold ${getSeverityColor(severity.color)}`}>{score}</span>
            <span className="text-neutral-500 dark:text-neutral-400"> / 42</span>
          </div>
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">{MOOD_CHECK_BY_KEY.shaps.name} complete</h2>
          <p className={`text-lg font-medium mb-2 ${getSeverityColor(severity.color)}`}>
            {severity.label}
          </p>
          <p className="text-sm text-neutral-600 dark:text-neutral-400 mb-6">
            Snaith count: {snaith} (threshold 3)
          </p>
          <button
            onClick={onDone}
            className="px-4 py-1.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white"
          >
            Done
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
      <div className="flex items-center justify-between mb-6">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">{MOOD_CHECK_BY_KEY.shaps.name}</h2>
        <button
          onClick={onDone}
          className="text-sm text-neutral-500 hover:text-neutral-700 dark:text-neutral-400 dark:hover:text-neutral-200"
        >
          Cancel
        </button>
      </div>
      <QuestionnaireForm
        kind="shaps"
        questions={SHAPS_QUESTIONS}
        onSubmit={handleSubmit}
        isPending={submitMutation.isPending}
        error={submitMutation.error?.message}
        maxScore={42}
        answerOptions={SHAPS_ANSWER_OPTIONS}
        leadIn={SHAPS_LEAD_IN}
      />
    </div>
  )
}

// ─── Main Page Component ─────────────────────────────────────────

const FORM_VIEWS = {
  phq9: PHQ9Form,
  gad7: GAD7Form,
  asrm: ASRMForm,
  shaps: SHAPSForm,
} as const

export default function Mood() {
  const [activeForm, setActiveForm] = useState<ActiveForm>(null)

  // Mood data now lives on each daily-note wiki page. Pull the page list
  // (which carries `mood`) and re-shape into the {entry_date, mood} that
  // MoodChart expects.
  const { data: pages, isLoading: pagesLoading } = useWikiPages()
  const moodEntries: DiaryEntry[] = useMemo(() => {
    if (!Array.isArray(pages)) return []
    return pages
      .filter(p => p.is_daily && p.mood)
      .map(p => ({
        entry_date: p.title,
        content: '',
        mood: p.mood as MoodLevel,
        created_at: null,
        updated_at: p.updated_at ?? null,
      }))
  }, [pages])

  // Nothing taken and no daily moods: the module would be a heading over
  // nothing, so it gives way to the two ways of filling it.
  const { data: summary, isLoading: summaryLoading } = useMoodSummary()
  const initialLoading = pagesLoading || summaryLoading
  const empty = !initialLoading
    && !ASSESSMENTS.some((a) => summary?.[a.latestKey])
    && moodEntries.length < 2

  // Four near-identical branches before, each pairing a header with a form.
  const Form = activeForm ? FORM_VIEWS[activeForm as keyof typeof FORM_VIEWS] : undefined
  if (Form) {
    const label = ASSESSMENTS.find((a) => a.key === activeForm)?.label ?? ''
    const subtitle = MOOD_CHECK_BY_KEY[activeForm as MoodCheckKey]?.subtitle
    return (
      <div className="space-y-4 sm:space-y-6">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Mood · {label}
        </h1>
        {subtitle && <p className="text-sm text-neutral-500 dark:text-neutral-400">{subtitle}</p>}
        <Form onDone={() => setActiveForm(null)} />
      </div>
    )
  }

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHeader onStart={setActiveForm} />

      {initialLoading ? (
        <div className="space-y-4 sm:space-y-6" aria-busy="true" aria-label="Loading mood">
          <ModuleSkeleton title="Assessments" minHeightClass="min-h-[380px]" lines={5} />
          <ModuleSkeleton title="About these check-ins" minHeightClass="min-h-[240px]" lines={4} />
        </div>
      ) : (
        <>
          {empty ? (
            <EmptyState
              title="No assessments yet"
              body="The low mood and anxiety checks each ask about the last two weeks. Scores chart here over time, with the daily mood set on each day's wiki page."
              actions={[
                { label: `Start ${MOOD_CHECK_BY_KEY.phq9.name.toLowerCase()}`, onClick: () => setActiveForm('phq9') },
                { label: `Start ${MOOD_CHECK_BY_KEY.gad7.name.toLowerCase()}`, onClick: () => setActiveForm('gad7') },
              ]}
            />
          ) : (
          // One module: the four scores, then each chart as a banded row. The
          // slab goes first in the divide-y stack so the bands after it aren't
          // `:first-child` and keep the `pt-4` that spaces them.
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4 min-h-[260px]">
            <h2 className="mb-3 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Assessments
            </h2>
            <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
              <div className="pb-4">
                <AssessmentScoreCards />
              </div>
              <MoodChart entries={moodEntries} />
              <AssessmentTrendChart />
            </div>
          </div>
          )}

          <AboutCheckIns />
        </>
      )}
    </div>
  )
}

/** What each check-in is, how long it takes and how often to take it. */
function AboutCheckIns() {
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
      <h2 className="mb-1 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        About these check-ins
      </h2>
      <p className="mb-3 text-sm text-neutral-500 dark:text-neutral-400">
        Standard screening questionnaires used by clinicians. They are not a diagnosis.
      </p>
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {MOOD_CHECKS.map((c) => (
          <div key={c.key} className="py-3 first:pt-0 last:pb-0">
            <p className="text-sm font-medium text-neutral-900 dark:text-white">{c.name}</p>
            <p className="text-sm text-neutral-600 dark:text-neutral-300">{c.measures}</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
              {c.questions} questions · about {c.minutes} · covers the {c.window.toLowerCase()} · take {c.cadence.toLowerCase()} · based on the {c.basedOn}
            </p>
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * Title, what's due, and one pill per screen — all on one row.
 *
 * The "assessments due" banner is gone: it was a bordered card with a clock
 * glyph and a sentence, restating what the buttons underneath already offered,
 * and it carried a second set of full-ink pills so eight primary buttons could
 * be on screen at once. Due is now a count in the subhead and an ink pill on
 * the screens that need taking; everything else is outlined. The theme's rule
 * is that a status line beats a banner saying the same thing.
 */
function PageHeader({ onStart }: { onStart: (f: ActiveForm) => void }) {
  const { data: summary } = useMoodSummary()
  const due: Record<string, boolean> = {
    phq9: !!summary?.phq9_due,
    gad7: !!summary?.gad7_due,
    asrm: !!summary?.asrm_due,
    shaps: !!summary?.shaps_due,
  }

  return (
    <div className="flex items-start justify-between gap-x-4 gap-y-2 flex-wrap">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        Mood
      </h1>
      <div className="flex items-center gap-1.5 flex-wrap justify-end">
        {ASSESSMENTS.map((a) => (
          <button
            key={a.key}
            onClick={() => onStart(a.key as ActiveForm)}
            className={due[a.key] ? ACTION_PILL_CLS : SECONDARY_PILL_CLS}
          >
            {a.label}
          </button>
        ))}
      </div>
    </div>
  )
}
