import { useMemo, useState } from 'react'
import {
  usePelotonWorkoutDetail,
  type HeartRateSeries,
  type PelotonPerformanceGraph,
  type PelotonWorkoutDetail,
} from '../../hooks/useWorkouts'
import { useUnits } from '../../hooks/useUnits'
import { formatDay } from '../../lib/datetime'
import { formatDistanceLong, formatPace, formatSpeed } from '../../lib/units'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { ModalDialog } from '../common/ModalDialog'
import { togglePillCls } from '../common/controls'
import { getActivityName } from './WorkoutRow'

function formatDuration(seconds: number | null | undefined): string {
  if (!seconds) return '--'
  const mins = Math.round(seconds / 60)
  if (mins < 60) return `${mins}m`
  const hours = Math.floor(mins / 60)
  const rem = mins % 60
  return rem ? `${hours}h ${rem}m` : `${hours}h`
}

function formatTime(timeStr: string | null | undefined, tz?: string | null): string {
  if (!timeStr) return '--'
  try {
    return new Date(timeStr).toLocaleTimeString('en-US', {
      hour: '2-digit',
      minute: '2-digit',
      ...(tz ? { timeZone: tz } : {}),
    })
  } catch {
    return '--'
  }
}

function sourceDisplayLabel(src: string): string {
  if (src === 'peloton') return 'Peloton'
  if (src === 'healthkit' || src === 'apple_health') return 'Apple Health'
  if (src === 'oura') return 'Oura'
  return src
}

function StatTile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="bg-neutral-50 dark:bg-neutral-900 rounded-xl border border-neutral-100 dark:border-neutral-800/80 p-2.5 sm:p-3">
      <div className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
        {label}
      </div>
      <div className="mt-0.5 text-base sm:text-lg font-semibold tabular-nums text-neutral-900 dark:text-white leading-tight">
        {value}
      </div>
      {sub && (
        <div className="mt-0.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 truncate">
          {sub}
        </div>
      )}
    </div>
  )
}

type MetricKey = 'output' | 'cadence' | 'resistance'

function PelotonMetricsChart({
  graph,
  hrSeries,
  durationSeconds,
  zone2Range,
  isRunning = false,
}: {
  graph: PelotonPerformanceGraph | null
  hrSeries: HeartRateSeries | null
  durationSeconds: number | null | undefined
  zone2Range?: { min_bpm: number; max_bpm: number } | null
  isRunning?: boolean
}) {
  const cadenceUnit = isRunning ? 'spm' : 'rpm'
  const availableMetrics = useMemo(() => {
    const list: { key: MetricKey; label: string; unit: string }[] = []
    if (graph?.output?.some((v) => v != null && v > 0)) {
      list.push({ key: 'output', label: 'Output', unit: 'W' })
    }
    if (graph?.cadence?.some((v) => v != null && v > 0)) {
      list.push({ key: 'cadence', label: 'Cadence', unit: cadenceUnit })
    }
    if (graph?.resistance?.some((v) => v != null && v > 0)) {
      list.push({ key: 'resistance', label: 'Resistance', unit: '%' })
    }
    return list
  }, [graph, cadenceUnit])

  const [activeMetric, setActiveMetric] = useState<MetricKey>(availableMetrics[0]?.key ?? 'output')
  const metricInfo = availableMetrics.find((m) => m.key === activeMetric) ?? availableMetrics[0] ?? null

  const hrPts = hrSeries?.samples ?? []
  const secs = graph?.seconds ?? []
  const rawVals = metricInfo ? graph?.[metricInfo.key] ?? [] : []
  const metricPts: Array<{ s: number; v: number }> = []
  for (let i = 0; i < Math.min(secs.length, rawVals.length); i++) {
    const v = rawVals[i]
    if (v != null && Number.isFinite(v)) metricPts.push({ s: secs[i], v })
  }

  const hasMetric = !!metricInfo && metricPts.length >= 2
  const hasHr = hrPts.length >= 2

  if (!hasMetric && !hasHr) return null

  const W = 560
  const H = 160
  const PAD_L = 8
  const PAD_R = 8
  const PAD_T = 10
  const PAD_B = 10
  const plotW = W - PAD_L - PAD_R
  const plotH = H - PAD_T - PAD_B

  const maxSec = Math.max(
    durationSeconds ?? 0,
    secs.length ? secs[secs.length - 1] : 0,
    hrPts.length ? hrPts[hrPts.length - 1].second : 0,
    60,
  )

  const xOf = (s: number) => PAD_L + (Math.min(maxSec, Math.max(0, s)) / maxSec) * plotW

  const metricMax = metricPts.length ? Math.max(...metricPts.map((p) => p.v), 1) : 1
  const rawMetricYMax = Math.ceil(metricMax * 1.1)
  const metricYMax = metricInfo?.key === 'resistance' ? Math.min(100, Math.max(metricMax, rawMetricYMax)) : rawMetricYMax
  const yMetric = (v: number) => PAD_T + plotH - (v / metricYMax) * plotH

  const metricPath =
    metricPts.length >= 2
      ? metricPts.map((p, idx) => `${idx === 0 ? 'M' : 'L'}${xOf(p.s).toFixed(1)},${yMetric(p.v).toFixed(1)}`).join(' ')
      : ''
  const metricArea =
    metricPts.length >= 2
      ? `${metricPath} L${xOf(metricPts[metricPts.length - 1].s).toFixed(1)},${(PAD_T + plotH).toFixed(1)} L${xOf(metricPts[0].s).toFixed(1)},${(PAD_T + plotH).toFixed(1)} Z`
      : ''

  // Heart rate series (Peloton / Apple Health / Oura)
  const hrMin = hasHr ? Math.max(40, Math.floor((Math.min(...hrPts.map((p) => p.bpm)) - 10) / 10) * 10) : 60
  const hrMax = hasHr ? Math.ceil((Math.max(...hrPts.map((p) => p.bpm)) + 10) / 10) * 10 : 180
  const hrSpan = Math.max(20, hrMax - hrMin)
  const yHr = (bpm: number) => PAD_T + plotH - ((bpm - hrMin) / hrSpan) * plotH

  const hrPath = hasHr
    ? hrPts.map((p, idx) => `${idx === 0 ? 'M' : 'L'}${xOf(p.second).toFixed(1)},${yHr(p.bpm).toFixed(1)}`).join(' ')
    : ''

  const z2Top = zone2Range && hasHr ? Math.max(PAD_T, Math.min(PAD_T + plotH, yHr(zone2Range.max_bpm))) : null
  const z2Bot = zone2Range && hasHr ? Math.max(PAD_T, Math.min(PAD_T + plotH, yHr(zone2Range.min_bpm))) : null

  const totalMins = Math.round(maxSec / 60)

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          Performance &amp; heart rate
        </div>
        {availableMetrics.length > 1 && (
          <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
            {availableMetrics.map((m) => (
              <button
                key={m.key}
                type="button"
                onClick={() => setActiveMetric(m.key)}
                className={`${togglePillCls(metricInfo?.key === m.key)} min-h-[44px] sm:min-h-0 shrink-0`}
              >
                {m.label}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/50 dark:bg-neutral-950 p-2.5 sm:p-3">
        {/* Crisp HTML scale headers instead of scaled micro-text inside SVG (THEME.md) */}
        <div className="flex items-center justify-between gap-2 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 mb-1">
          <span>
            {hasMetric && metricInfo ? `0–${metricYMax} ${metricInfo.unit}` : ''}
          </span>
          <span className="text-red-600/90 dark:text-red-400/90">
            {hasHr ? `${hrMin}–${hrMax} bpm` : ''}
          </span>
        </div>

        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto block" role="img" aria-label="Workout performance and heart rate chart">
          {z2Top != null && z2Bot != null && z2Bot > z2Top && (
            <rect
              x={PAD_L}
              y={z2Top}
              width={plotW}
              height={z2Bot - z2Top}
              className="fill-green-500/10 dark:fill-green-400/10"
            />
          )}

          <line x1={PAD_L} x2={PAD_L + plotW} y1={PAD_T + plotH} y2={PAD_T + plotH} className="stroke-neutral-200 dark:stroke-neutral-800" strokeWidth="1" />
          <line x1={PAD_L} x2={PAD_L + plotW} y1={PAD_T + plotH / 2} y2={PAD_T + plotH / 2} className="stroke-neutral-200/70 dark:stroke-neutral-800/70" strokeWidth="1" strokeDasharray="3 3" />

          {metricArea && <path d={metricArea} className="fill-neutral-900/[0.07] dark:fill-white/[0.08]" />}
          {metricPath && (
            <path d={metricPath} fill="none" className="stroke-neutral-900 dark:stroke-white" strokeWidth="1.75" strokeLinejoin="round" />
          )}

          {hrPath && (
            <path d={hrPath} fill="none" className="stroke-red-500 dark:stroke-red-400" strokeWidth="1.6" strokeLinejoin="round" />
          )}
        </svg>

        <div className="mt-1 flex items-center justify-between text-[11px] tabular-nums text-neutral-400 dark:text-neutral-500">
          <span>0m</span>
          <span>{Math.round(totalMins / 2)}m</span>
          <span>{totalMins}m</span>
        </div>

        <div className="mt-2 pt-2 border-t border-neutral-100 dark:border-neutral-800/80 flex items-center gap-3 flex-wrap text-[11px] text-neutral-500 dark:text-neutral-400">
          {hasMetric && metricInfo && (
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block w-2.5 h-0.5 bg-neutral-900 dark:bg-white" />
              {metricInfo.label} ({metricInfo.unit})
            </span>
          )}
          {hasHr && hrSeries && (
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block w-2.5 h-0.5 bg-red-500 dark:bg-red-400" />
              HR from {sourceDisplayLabel(hrSeries.source)}
            </span>
          )}
          {zone2Range && hasHr && (
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block w-2.5 h-2 bg-green-500/20 rounded-sm" />
              Z2 {zone2Range.min_bpm}–{zone2Range.max_bpm} bpm
            </span>
          )}
        </div>
      </div>
    </div>
  )
}

export function PelotonDetailBody({ data }: { data: PelotonWorkoutDetail }) {
  const du = useUnits().distance
  const { workout, peloton, performance_graph, matched_sources, matched_healthkit, matched_oura, heart_rate_series, zone2_range } = data

  const rankPct =
    peloton.leaderboard_rank && peloton.total_leaderboard_users && peloton.total_leaderboard_users > 0
      ? Math.max(1, Math.round((peloton.leaderboard_rank / peloton.total_leaderboard_users) * 100))
      : null

  const isRunning =
    (workout.activity_type || '').toLowerCase() === 'running' ||
    (peloton.fitness_discipline || '').toLowerCase() === 'running'
  const cadenceUnit = isRunning ? 'spm' : 'rpm'
  const paceSecPerKm =
    isRunning && peloton.avg_speed_kmh && peloton.avg_speed_kmh > 0
      ? 3600 / peloton.avg_speed_kmh
      : null

  const hasMatchedBreakdown = Boolean(matched_healthkit || matched_oura)

  return (
    <div className="space-y-5">
      {/* Matched source provenance strip */}
      <div className="flex items-center gap-1.5 flex-wrap">
        {(matched_sources ?? ['peloton']).map((src) => (
          <span
            key={src}
            className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400"
          >
            {sourceDisplayLabel(src)}
          </span>
        ))}
        {peloton.is_total_work_personal_record && (
          <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-[0.12em] bg-green-600/10 text-green-700 dark:bg-green-400/15 dark:text-green-400">
            PR
          </span>
        )}
      </div>

      {/* KPI Grid (2-up mobile, 3/4-up desktop) */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 sm:gap-2.5">
        <StatTile label="Duration" value={formatDuration(workout.duration_seconds)} />
        {peloton.total_work_kj != null && (
          <StatTile
            label="Total Output"
            value={`${Math.round(peloton.total_work_kj).toLocaleString('en-US')} kJ`}
          />
        )}
        {peloton.avg_output_watts != null && (
          <StatTile
            label="Avg Output"
            value={`${Math.round(peloton.avg_output_watts)} W`}
            sub={peloton.max_output_watts != null ? `${Math.round(peloton.max_output_watts)} W max` : undefined}
          />
        )}
        {workout.average_heart_rate != null && (
          <StatTile
            label="Avg HR"
            value={`${Math.round(workout.average_heart_rate)} bpm`}
            sub={workout.max_heart_rate != null ? `${workout.max_heart_rate} bpm max` : undefined}
          />
        )}
        {workout.zone2_minutes != null && (
          <StatTile label="Zone 2+" value={`${workout.zone2_minutes} min`} />
        )}
        {workout.calories != null && (
          <StatTile label="Calories" value={`${Math.round(workout.calories).toLocaleString('en-US')} kcal`} />
        )}
        {workout.distance != null && workout.distance > 0 && (
          <StatTile
            label="Distance"
            value={formatDistanceLong(workout.distance, du)}
            sub={
              paceSecPerKm != null
                ? formatPace(paceSecPerKm, du)
                : peloton.avg_speed_kmh != null
                  ? formatSpeed(peloton.avg_speed_kmh, du)
                  : undefined
            }
          />
        )}
        {peloton.avg_cadence != null && (
          <StatTile
            label="Avg Cadence"
            value={`${Math.round(peloton.avg_cadence)} ${cadenceUnit}`}
            sub={peloton.max_cadence != null ? `${Math.round(peloton.max_cadence)} max` : undefined}
          />
        )}
        {peloton.avg_resistance != null && (
          <StatTile
            label="Avg Resistance"
            value={`${Math.round(peloton.avg_resistance)}%`}
            sub={peloton.max_resistance != null ? `${Math.round(peloton.max_resistance)}% max` : undefined}
          />
        )}
        {peloton.leaderboard_rank != null && (
          <StatTile
            label="Leaderboard"
            value={`#${peloton.leaderboard_rank.toLocaleString('en-US')}`}
            sub={
              peloton.total_leaderboard_users
                ? `of ${peloton.total_leaderboard_users.toLocaleString('en-US')}${rankPct != null && rankPct <= 50 ? ` · top ${rankPct}%` : ''}`
                : undefined
            }
          />
        )}
        {peloton.strive_score != null && (
          <StatTile label="Strive Score" value={peloton.strive_score.toFixed(1)} />
        )}
      </div>

      {/* Integrated performance + heart-rate chart */}
      <PelotonMetricsChart
        graph={performance_graph}
        hrSeries={heart_rate_series}
        durationSeconds={workout.duration_seconds}
        zone2Range={zone2_range}
        isRunning={isRunning}
      />

      {/* Matched sources breakdown */}
      {hasMatchedBreakdown && (
        <div className="space-y-2">
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Matched sources
          </div>
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden text-xs">
            <div className="px-3 py-2.5 flex items-baseline justify-between gap-3">
              <div className="min-w-0">
                <div className="font-medium text-neutral-900 dark:text-white">Peloton</div>
                <div className="text-[11px] text-neutral-500 dark:text-neutral-400 truncate">
                  {peloton.title || getActivityName(workout.activity_type)}
                </div>
              </div>
              <div className="shrink-0 text-right tabular-nums text-neutral-600 dark:text-neutral-300">
                {[
                  formatDuration(workout.duration_seconds),
                  peloton.total_work_kj != null ? `${Math.round(peloton.total_work_kj)} kJ` : null,
                  peloton.average_heart_rate != null ? `${Math.round(peloton.average_heart_rate)} bpm avg` : null,
                  peloton.calories != null ? `${Math.round(peloton.calories)} kcal` : null,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </div>
            </div>

            {matched_healthkit && (
              <div className="px-3 py-2.5 flex items-baseline justify-between gap-3">
                <div className="min-w-0">
                  <div className="font-medium text-neutral-900 dark:text-white">
                    Apple Health
                    {matched_healthkit.source_app ? ` (${matched_healthkit.source_app})` : ''}
                  </div>
                  <div className="text-[11px] text-neutral-500 dark:text-neutral-400 truncate">
                    {matched_healthkit.hr_sample_count > 0
                      ? `${matched_healthkit.hr_sample_count.toLocaleString('en-US')} HR samples`
                      : matched_healthkit.name || 'Imported session'}
                  </div>
                </div>
                <div className="shrink-0 text-right tabular-nums text-neutral-600 dark:text-neutral-300">
                  {[
                    formatDuration(matched_healthkit.duration_seconds),
                    matched_healthkit.average_heart_rate != null
                      ? `${Math.round(matched_healthkit.average_heart_rate)} bpm avg`
                      : null,
                    matched_healthkit.calories != null ? `${Math.round(matched_healthkit.calories)} kcal` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </div>
              </div>
            )}

            {matched_oura && (
              <div className="px-3 py-2.5 flex items-baseline justify-between gap-3">
                <div className="min-w-0">
                  <div className="font-medium text-neutral-900 dark:text-white">Oura</div>
                  <div className="text-[11px] text-neutral-500 dark:text-neutral-400 truncate">
                    {[
                      getActivityName(matched_oura.activity),
                      matched_oura.intensity
                        ? `${matched_oura.intensity.charAt(0).toUpperCase()}${matched_oura.intensity.slice(1)} intensity`
                        : null,
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </div>
                </div>
                <div className="shrink-0 text-right tabular-nums text-neutral-600 dark:text-neutral-300">
                  {[
                    formatDuration(matched_oura.duration_seconds),
                    matched_oura.average_heart_rate != null
                      ? `${Math.round(matched_oura.average_heart_rate)} bpm avg`
                      : null,
                    matched_oura.calories != null ? `${Math.round(matched_oura.calories)} kcal` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export function PelotonWorkoutDetailSheet({
  workoutId,
  onClose,
}: {
  workoutId: string
  onClose: () => void
}) {
  const { data, isLoading, isError } = usePelotonWorkoutDetail(workoutId)

  if (isLoading) {
    return (
      <ModalDialog mobileSheet onClose={onClose} ariaLabel="Loading Peloton workout">
        <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl p-8">
          <LoadingSpinner size="lg" />
        </div>
      </ModalDialog>
    )
  }

  if (isError || !data) {
    return (
      <ModalDialog mobileSheet onClose={onClose} ariaLabel="Workout unavailable" className="w-full sm:w-[calc(100%-2rem)] max-w-md">
        <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 space-y-3">
          <div className="flex items-start justify-between gap-3">
            <h2 className="font-body text-base font-semibold text-neutral-900 dark:text-white">
              Workout unavailable
            </h2>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close"
              className="min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 inline-flex items-center justify-center text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none"
            >
              &times;
            </button>
          </div>
          <p className="text-sm text-neutral-500 dark:text-neutral-400">
            Couldn&apos;t load this Peloton workout right now.
          </p>
        </div>
      </ModalDialog>
    )
  }

  const { workout, peloton } = data
  const title = peloton.title || workout.name || 'Peloton Workout'
  const subtitleParts = [
    peloton.instructor_name,
    getActivityName(workout.activity_type),
    formatDay(workout.date, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' }),
    workout.start_time ? formatTime(workout.start_time, workout.timezone) : null,
  ].filter(Boolean)

  return (
    <ModalDialog
      mobileSheet
      onClose={onClose}
      ariaLabel={title}
      className="w-full sm:w-[calc(100%-2rem)] max-w-2xl"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full max-h-[90vh] overflow-hidden flex flex-col">
        <div className="p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="font-body text-base sm:text-lg font-semibold text-neutral-900 dark:text-white leading-snug">
              {title}
            </h2>
            <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400">
              {subtitleParts.join(' · ')}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 inline-flex items-center justify-center text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none shrink-0"
          >
            &times;
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-4">
          <PelotonDetailBody data={data} />
        </div>
      </div>
    </ModalDialog>
  )
}
