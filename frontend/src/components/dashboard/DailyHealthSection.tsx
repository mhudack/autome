import { lazy, Suspense } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useOuraScores, useOuraAuthStatus } from '../../hooks/useOura'
import { useWithingsAuthStatus, useWithingsSummary, useWithingsLatest, useBodyTrendHeadlines } from '../../hooks/useWithings'
import { useVitalsSummary, type VitalsDay } from '../../hooks/useAppleHealth'
import { Metric, MetricSlab } from '../common/Metric'
import { SkeletonBlock } from '../common/ModuleSkeleton'
import { ActionsLine } from '../actions/ActionsSection'
import { formatDay } from '../../lib/datetime'
import { localDay, shiftDay } from '../../hooks/useToday'
import { useUnits } from '../../hooks/useUnits'
import { bodyWeightParts, formatBodyWeightDelta } from '../../lib/units'
import { measuredLabel, isOutOfDate } from '../../lib/freshness'
import { headlineFigures } from '../../lib/bodyTrend'
import { useSetupHidden } from '../../hooks/useSetupHidden'

const NextSetupStepCard = lazy(() =>
  import('./SetupChecklist').then(m => ({ default: m.NextSetupStepCard })),
)

/** Seconds → "7h 42m", the compact form that fits under a score. */
function sleepDuration(seconds: number | null | undefined): string | undefined {
  if (!seconds) return undefined
  const h = Math.floor(seconds / 3600)
  const m = Math.round((seconds % 3600) / 60)
  return `${h}h ${String(m).padStart(2, '0')}m`
}

/** Where the Apple Health figures on the strip came from, as one line:
 *  "Apple Health · sleep: Apple Watch · steps: iPhone, Apple Watch". Only the
 *  figures actually drawn from Apple Health are named; Oura's and Withings'
 *  are the strip's usual sources and go unlabeled, as before. */
function appleSourceLine(parts: { label: string; names: (string | null | undefined)[] }[]): string | null {
  const bits = parts
    .map(({ label, names }) => {
      const uniq = [...new Set(names.filter((n): n is string => !!n))]
      return uniq.length ? `${label}: ${uniq.join(', ')}` : label
    })
  return bits.length ? `Apple Health · ${bits.join(' · ')}` : null
}

/** This metric from Apple Health on the newest day within `within` days of
 *  today (1 = today only), or null. Rows are newest first and skip empty days,
 *  so the day is checked rather than the position. */
function latestApple(days: VitalsDay[] | undefined, metric: keyof Omit<VitalsDay, 'day'>, within: number) {
  const oldest = shiftDay(localDay(), -(within - 1))
  for (const d of days ?? []) {
    if (d.day < oldest) break
    const f = d[metric]
    if (f && f.source === 'apple_health') return { day: d.day, figure: f }
  }
  return null
}

/** This metric from Apple Health on exactly this day, or null. */
function appleOn(days: VitalsDay[] | undefined, metric: keyof Omit<VitalsDay, 'day'>, day: string) {
  const f = days?.find(d => d.day === day)?.[metric]
  return f && f.source === 'apple_health' ? { day, figure: f } : null
}

function shortDay(day: string): string {
  return formatDay(day, { weekday: 'short', month: 'short', day: 'numeric' })
}

// Oura's own labels for these bands are Optimal / Good / Pay attention. The
// middle one is GOOD — it is the ordinary state of a healthy week — and
// painting it amber made a 79 read as a warning the data never gave. So the
// middle band carries no colour at all, which is THEME.md's rule applied
// rather than bent: green when a score is genuinely optimal, red when it
// genuinely wants attention, ink for the ordinary case in between.
function getScoreColor(score: number | null): string {
  if (score === null) return 'text-neutral-400 dark:text-neutral-500'
  if (score >= 85) return 'text-green-600 dark:text-green-400'
  if (score >= 70) return 'text-neutral-900 dark:text-neutral-100'
  return 'text-red-600 dark:text-red-400'
}

// Daily health section (Oura + Withings body composition)
export function DailyHealthSection() {
  const units = useUnits()
  const { data: ouraAuth, isLoading: ouraAuthLoading } = useOuraAuthStatus()
  // Share the 30-day query key with BiometricsSection so Dashboard fires one
  // /api/oura/scores?days=30 request instead of both days=7 and days=30.
  const { data: scores, isLoading: ouraLoading } = useOuraScores(30)
  const { data: withingsAuth, isLoading: withingsAuthLoading } = useWithingsAuthStatus()
  const { data: withingsSummary } = useWithingsSummary()
  const { data: withingsLatest } = useWithingsLatest()
  const bodyTrend = useBodyTrendHeadlines()

  const { data: vitals, isLoading: vitalsLoading } = useVitalsSummary(7)

  const ouraConnected = ouraAuth?.connected
  const withingsConnected = withingsAuth?.connected
  // Apple Health counts as connected here once anything from it is on the
  // server: the strip is drawn from server data, on the web as on the phone.
  const appleHas = !!vitals?.data?.some(d =>
    (['sleep', 'steps', 'active_energy', 'hrv', 'resting_heart_rate', 'body_mass'] as const)
      .some(m => d[m]?.source === 'apple_health'))

  const anyConnected = Boolean(ouraConnected || withingsConnected || appleHas)
  const connectionLoading = !anyConnected && (ouraAuthLoading || withingsAuthLoading || vitalsLoading)

  // Nothing connected: the setup checklist at the top asks for both, so
  // this section steps aside — unless the checklist was hidden. While
  // connection status is still loading, reserve the Today slab height instead
  // of collapsing to null (prevents +214px layout shift on Food/Workouts).
  const [setupHidden] = useSetupHidden()
  if (connectionLoading || (ouraLoading && ouraConnected)) {
    return (
      <div
        aria-busy="true"
        aria-label="Loading Today"
        className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4 min-h-[214px] lg:min-h-[172px]"
      >
        <div className="mb-2.5 sm:mb-4">
          <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Today</span>
        </div>
        <MetricSlab className="grid-cols-3 lg:grid-cols-6">
          {['Sleep', 'Readiness', 'Activity', 'Weight', 'Body Fat', 'Bio Age'].map((label) => (
            <div key={label} className="px-2.5 py-2 sm:px-3.5 sm:py-3 space-y-2">
              <span className="block text-[9px] sm:text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                {label}
              </span>
              <SkeletonBlock className="h-6 w-12" />
              <SkeletonBlock className="h-3 w-16" />
            </div>
          ))}
        </MetricSlab>
        <div className="mt-3 flex items-baseline gap-4 border-t border-neutral-100 dark:border-neutral-800 pt-3 min-h-[33px]" aria-hidden="true">
          <SkeletonBlock className="h-3.5 w-2/3" />
        </div>
      </div>
    )
  }

  if (!anyConnected && !setupHidden) return null
  if (!anyConnected) {
    // Only load SetupChecklist + fire useSetupSteps() when the user actually has
    // no devices connected and hid the top setup wizard.
    return (
      <Suspense fallback={null}>
        <NextSetupStepCard />
      </Suspense>
    )
  }

  const today = scores?.data?.[0]
  const yesterday = scores?.data?.[1]

  // Body composition data — same 5-day half-life EWMA trend as Body comp (/scales),
  // so Dashboard and Body comp never disagree. Only fall back to the raw latest
  // reading once the trend query has settled with no series.
  const body = headlineFigures(bodyTrend, {
    weight: withingsLatest?.weight ?? withingsSummary?.latest_weight,
    fatRatio: withingsLatest?.fat_ratio ?? withingsSummary?.latest_fat_ratio,
    weightChange: withingsSummary?.weight_change_30d,
    fatChange: withingsSummary?.fat_ratio_change_30d,
  })
  const withingsWeight = body.weight

  // Apple Health fills a cell only where the strip's usual source has nothing
  // (HUD-25). Oura stays primary for sleep and HRV, Withings for weight; the
  // server picks per metric, and these take its pick only when it says Apple.
  const appleSleep = today?.sleep_score == null ? latestApple(vitals?.data, 'sleep', 1) : null
  const appleHrv = today?.readiness_score == null ? latestApple(vitals?.data, 'hrv', 2) : null
  // Yesterday's whole day, as the Oura Activity cell shows: today's count is
  // a partial day and would read as a low one.
  const appleSteps = yesterday?.activity_score == null ? appleOn(vitals?.data, 'steps', shiftDay(localDay(), -1)) : null
  const appleEnergy = appleSteps ? vitals?.data?.find(d => d.day === appleSteps.day)?.active_energy : null
  // Not while the trend is still loading, or Apple's weight flashes up first.
  const appleWeight = !body.loading && withingsWeight == null ? latestApple(vitals?.data, 'body_mass', 7) : null
  const weight = withingsWeight ?? appleWeight?.figure.value
  const sourceLine = appleSourceLine([
    ...(appleSleep ? [{ label: 'sleep', names: [appleSleep.figure.detail?.device_name ?? appleSleep.figure.detail?.source_name] }] : []),
    ...(appleHrv ? [{ label: 'HRV', names: [] }] : []),
    ...(appleSteps ? [{ label: 'steps', names: appleSteps.figure.detail?.sources ?? [] }] : []),
    ...(appleWeight ? [{ label: 'weight', names: [] }] : []),
  ])
  const weightChange = body.weightDelta
  const fatRatio = body.fat
  const fatRatioChange = body.fatDelta
  const fatDeltaShown = fatRatioChange != null ? (Math.abs(fatRatioChange) < 0.05 ? 0 : fatRatioChange) : null
  // When the scale last weighed in (HUD-340): a figure past 30 days is marked, never read as current.
  const weighedOn = withingsLatest?.date ?? withingsSummary?.last_date ?? null
  const weightStale = withingsWeight != null && isOutOfDate('weight', weighedOn)
  const weighedLabel = measuredLabel('weight', weighedOn)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4 min-h-[214px] lg:min-h-[172px]">
      <div className="mb-2.5 sm:mb-4">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Today</h2>
      </div>

      {/* One divided slab rather than six bordered tiles: Nothing's widgets
          group readings inside a single surface and let hairlines separate
          them, which is both denser and quieter than six competing outlines.
          Colour survives only on the score figures, where it means something. */}
      <MetricSlab className="grid-cols-3 lg:grid-cols-6">
        {appleSleep ? (
          <Metric
            label="Sleep"
            value={sleepDuration(appleSleep.figure.value) ?? null}
            sub={appleSleep.figure.detail?.in_bed_seconds ? `${sleepDuration(appleSleep.figure.detail.in_bed_seconds as number)} in bed` : undefined}
          />
        ) : (
          <Metric
            to="/oura?tab=sleep"
            label="Sleep"
            value={today?.sleep_score ?? null}
            valueClass={getScoreColor(today?.sleep_score ?? null)}
            sub={sleepDuration(today?.total_sleep_duration)}
          />
        )}
        {appleHrv ? (
          <Metric
            label="HRV"
            value={Math.round(appleHrv.figure.value)}
            unit="ms"
            sub={appleHrv.figure.measure === 'sdnn' ? 'SDNN' : 'RMSSD'}
          />
        ) : (
          <Metric
            to="/oura?tab=readiness"
            label="Readiness"
            value={today?.readiness_score ?? null}
            valueClass={getScoreColor(today?.readiness_score ?? null)}
            sub={today?.average_hrv != null ? `${Math.round(today.average_hrv)} ms HRV` : undefined}
          />
        )}
        {appleSteps ? (
          <Metric
            label="Steps"
            value={Math.round(appleSteps.figure.value).toLocaleString('en-US')}
            sub={appleEnergy?.value != null
              ? `${Math.round(appleEnergy.value).toLocaleString('en-US')} cal · ${shortDay(appleSteps.day)}`
              : shortDay(appleSteps.day)}
          />
        ) : (
          <Metric
            to="/oura?tab=activity"
            label="Activity"
            value={yesterday?.activity_score ?? null}
            valueClass={getScoreColor(yesterday?.activity_score ?? null)}
            sub={yesterday?.active_calories ? `${yesterday.active_calories.toLocaleString('en-US')} cal` : yesterday?.day ? shortDay(yesterday.day) : undefined}
          />
        )}
        <Metric
          to="/scales"
          label="Weight"
          value={weight != null ? bodyWeightParts(weight, units.body_weight).value : null}
          unit={bodyWeightParts(weight, units.body_weight).unit}
          sub={
            weightStale
              ? weighedLabel
              : weightChange != null
                ? `${formatBodyWeightDelta(weightChange, units.body_weight)} · 4w`
                : appleWeight
                  ? shortDay(appleWeight.day)
                  : weighedLabel
          }
        />
        <Metric
          to="/scales"
          label="Body Fat"
          value={fatRatio != null ? fatRatio.toFixed(1) : null}
          unit="%"
          sub={
            weightStale
              ? weighedLabel
              : fatDeltaShown != null
                ? `${fatDeltaShown > 0 ? '+' : ''}${fatDeltaShown.toFixed(1)} pts · 4w`
                : fatRatio != null
                  ? weighedLabel
                  : undefined
          }
          subClass={weightStale || !body.fatTone || !fatDeltaShown ? undefined : body.fatTone === 'bad' ? 'text-red-600 dark:text-red-400' : 'text-green-600 dark:text-green-400'}
        />
        <BiologicalAgeCard />
      </MetricSlab>
      {sourceLine && (
        <p className="mt-2 text-[10px] text-neutral-400 dark:text-neutral-500 truncate">{sourceLine}</p>
      )}
      {/* One line under the readings: the sentence, then the action count.
          min-h-[33px] holds the 1-line footnote slot steady while async
          insights/actions resolve. */}
      <div className="mt-3 flex items-baseline gap-4 border-t border-neutral-100 dark:border-neutral-800 pt-3 min-h-[33px]">
        <InsightsLine />
        <ActionsLine />
      </div>
    </div>
  )
}

// Resting HR + HRV trend sections backed by Oura. The 7-day moving
// average is rendered alongside the daily values so short blips don't
// dominate the eye.

/**
 * One line from the insights, on the dashboard.
 *
 * The opening sentence of the narrative rather than a count: "12 insights"
 * tells you nothing about whether to look, and the narrative's first sentence
 * is written to be read on its own.
 */
function InsightsLine() {
  const { data } = useQuery({
    queryKey: ['life-insights', 'summary'],
    queryFn: async () => {
      const r = await fetch('/api/insights/life/summary', { credentials: 'include' })
      if (!r.ok) throw new Error(`insights ${r.status}`)
      return r.json() as Promise<{
        count: number
        generated_at: string | null
        headline: string | null
      }>
    },
  })

  if (!data?.count) return null

  // One line, truncated. The label went: the sentence is plainly a sentence
  // and the arrow is plainly a link, so "INSIGHTS →" above it was a heading
  // for a single line of text.
  return (
    <Link
      to="/insights"
      title={data.headline ?? undefined}
      className="min-w-0 flex-1 truncate text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
    >
      {data.headline ?? `${data.count} insights`} →
    </Link>
  )
}

// Biological age as a Daily grid card rather than its own full-width
// tile — same shape as Weight/Body Fat so it reads as one more daily number.
function BiologicalAgeCard() {
  const { data } = useQuery({
    queryKey: ['phenoage'],
    queryFn: async () => {
      const r = await fetch('/api/health/phenoage')
      if (!r.ok) throw new Error('phenoage')
      return r.json()
    },
  })
  return (
    <Metric
      to="/biological-age"
      label="Bio Age"
      value={data?.available ? data.phenoage : null}
      unit="yrs"
      sub={
        data?.available
          ? `${data.delta > 0 ? '+' : ''}${data.delta} vs ${data.chronological_age} · ${measuredLabel('labs', data.as_of_date)}`
          : data
            ? 'needs bloods'
            : undefined
      }
      subClass={
        data?.available
          ? data.delta <= 0
            ? 'text-green-600 dark:text-green-400'
            : 'text-red-600 dark:text-red-400'
          : undefined
      }
    />
  )
}
