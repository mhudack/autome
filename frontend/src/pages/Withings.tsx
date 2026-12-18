import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'

import {
  BODY_TREND_HISTORY_DAYS,
  useWithingsSummary,
  useWithingsWeightTrend,
  useWithingsFatRatioTrend,
  useWithingsAuthStatus,
  useWithingsConnect,
  useWithingsSync,
  useWithingsSyncStatus,
} from '../hooks/useWithings'
import { EmptyState } from '../components/common/EmptyState'
import { SkeletonBlock } from '../components/common/ModuleSkeleton'
import { ConnectNotice, isJustConnected } from '../components/devices/ConnectNotice'
import { reportSyncRetry } from '../lib/deviceConnect'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../components/common/controls'
import { ProgressPhotosSection, useProgressPhotosList } from '../components/body/ProgressPhotos'
import { SegmentalBodyComp } from '../components/body/SegmentalBodyComp'
import { BodyCompCharts, RANGE_OPTIONS, type PhotoMarker } from '../components/body/BodyCompCharts'
import { localDay, shiftDay } from '../hooks/useToday'
import { relativeTime } from '../lib/datetime'
import { useUnits } from '../hooks/useUnits'
import { useCalorieBalance } from '../hooks/useFood'
import { useVitalsSummary } from '../hooks/useAppleHealth'
import { useZone2 } from '../hooks/useOura'
import { useDailyTonnage } from '../hooks/useWorkouts'
import { bodyPanels } from '../lib/bodyTrend'
import { MAINT_WINDOW_DAYS, type DriverInput } from '../lib/bodyDrivers'

const DEFAULT_RANGE = 90
/** The driver lanes reach back a year; balance fetches an extra 8 weeks of
 *  warm-up so the leftmost weeks of the 1 yr range still have an estimated
 *  maintenance figure. */
const DRIVER_DAYS = 365
const BALANCE_DAYS = DRIVER_DAYS + MAINT_WINDOW_DAYS

/** The window, from `?range=` (30d, 90d, 6mo, 1yr, all) so a view can be linked. */
function rangeFromParam(v: string | null): number {
  const hit = RANGE_OPTIONS.find((o) => o.label.replace(/\s/g, '').toLowerCase() === (v ?? '').toLowerCase())
  return hit?.value ?? DEFAULT_RANGE
}

function BodySkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading body composition" className="space-y-4 sm:space-y-6">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-px rounded-2xl overflow-hidden border border-neutral-100 dark:border-neutral-800" aria-hidden="true">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="bg-white dark:bg-black px-3 py-2.5 space-y-1.5">
            <SkeletonBlock className="h-2.5 w-16" />
            <SkeletonBlock className="h-6 w-20" />
          </div>
        ))}
      </div>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4 space-y-3" aria-hidden="true">
        <SkeletonBlock className="h-3 w-20" />
        <SkeletonBlock className="h-[248px] w-full rounded-lg" />
        <SkeletonBlock className="h-[64px] w-full rounded-lg" />
      </div>
    </div>
  )
}

/** What moves the scale, a year of it by day, for the lanes under the
 *  chart (HUD-560). Each loads on its own; a lane appears when its data does. */
function useBodyDrivers(): {
  drivers: DriverInput[]
  ouraBurnByDate: Map<string, number | null>
  proteinGoal: number | null
  zone2Goal: number | null
} {
  const balance = useCalorieBalance(BALANCE_DAYS).data
  const vitals = useVitalsSummary(DRIVER_DAYS).data
  const zone2 = useZone2(DRIVER_DAYS).data
  const lifted = useDailyTonnage(DRIVER_DAYS).data
  const today = localDay()
  return useMemo(() => {
    // Today is half a day of eating and walking: left out of the averages.
    const from = shiftDay(today, -(DRIVER_DAYS - 1))
    const done = <T,>(rows: T[] | undefined, day: (r: T) => string, v: (r: T) => number | null) =>
      new Map((rows ?? []).filter((r) => day(r) !== today).map((r) => [day(r), v(r)] as [string, number | null]))
    const all = <T,>(rows: T[] | undefined, day: (r: T) => string, v: (r: T) => number | null) =>
      new Map((rows ?? []).map((r) => [day(r), v(r)] as [string, number | null]))
    const drivers: DriverInput[] = [
      // Calories eaten on days logged enough to count (net_goal's own rule).
      { key: 'balance' as const, from, byDate: done(balance?.daily, (d) => d.date, (d) => (d.net_goal == null ? null : d.consumed)) },
      { key: 'protein' as const, from, byDate: done(balance?.daily, (d) => d.date, (d) => (d.net_goal == null ? null : d.protein)) },
      { key: 'steps' as const, from, byDate: done(vitals?.data, (d) => d.day, (d) => d.steps?.value ?? null) },
      { key: 'zone2' as const, from, byDate: all(zone2?.daily, (d) => d.date, (d) => d.minutes) },
      { key: 'lifted' as const, from, byDate: all(lifted?.daily, (d) => d.date, (d) => d.tonnage_kg) },
    ]
    const ouraBurnByDate = done(balance?.daily, (d) => d.date, (d) => d.burned)
    return {
      drivers,
      ouraBurnByDate,
      proteinGoal: balance?.protein_goal ?? null,
      zone2Goal: zone2?.weekly_goal_minutes ?? null,
    }
  }, [balance, vitals, zone2, lifted, today])
}

function DashboardTab({
  days,
  onDays,
  rangeLabel,
  photos,
  onSelectPhoto,
}: {
  days: number
  onDays: (days: number) => void
  rangeLabel: string
  photos: PhotoMarker[]
  onSelectPhoto: (id: number) => void
}) {
  const { data: summary, isLoading: summaryLoading } = useWithingsSummary()
  // Always the full history: the noise band is a trailing year of the user's
  // own residuals whatever range is shown, and the trend needs its warm-up.
  const { data: weightTrend, isLoading: trendLoading } = useWithingsWeightTrend(BODY_TREND_HISTORY_DAYS)
  const { data: fatTrend } = useWithingsFatRatioTrend(BODY_TREND_HISTORY_DAYS)
  const units = useUnits()
  const wu = units.body_weight
  const { drivers, ouraBurnByDate, proteinGoal, zone2Goal } = useBodyDrivers()

  if (summaryLoading || trendLoading) return <BodySkeleton />
  if (!summary || summary.total_measurements === 0) return <WithingsEmpty />

  return (
    <BodyCompCharts
      weight={weightTrend?.data}
      fatPct={fatTrend?.data}
      today={localDay()}
      range={days}
      onRangeChange={onDays}
      rangeLabel={rangeLabel}
      wu={wu}
      lu={units.lifting}
      drivers={drivers}
      ouraBurnByDate={ouraBurnByDate}
      proteinGoal={proteinGoal}
      zone2Goal={zone2Goal}
      photos={photos}
      onSelectPhoto={onSelectPhoto}
      footer={
        <div className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          {summary.total_measurements} measurements · {fmtDay(summary.first_date)} — {fmtDay(summary.last_date)}
        </div>
      }
    />
  )
}

function fmtDay(day: string | null | undefined): string {
  if (!day) return ''
  const d = new Date(day.length <= 10 ? day + 'T00:00:00' : day)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('en-US', { day: 'numeric', month: 'short', year: 'numeric' })
}

/** No measurements at all: connect, or — connected — sync. */
function WithingsEmpty() {
  const { data: authStatus } = useWithingsAuthStatus()
  const { data: syncStatus } = useWithingsSyncStatus()
  const connect = useWithingsConnect()
  const sync = useWithingsSync()
  if (!authStatus?.connected) {
    return (
      <EmptyState
        title="Connect Withings"
        body="Weight, body fat and muscle mass from your scale; blood pressure from a cuff."
        actions={[{ label: 'Connect Withings', onClick: () => connect.mutate('empty_state') }]}
      >
        {connect.error && <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-300">{(connect.error as Error).message}</p>}
      </EmptyState>
    )
  }
  const syncing = syncStatus?.running || sync.isPending
  // A just-connected scale's first import is shown by the notice above.
  if (syncing && isJustConnected('withings', syncStatus)) return null
  return (
    <EmptyState
      title={syncing ? 'Syncing your Withings data' : 'No measurements yet'}
      body={syncing ? (syncStatus?.progress || 'Connecting to Withings…') : 'Weight and body composition appear here after your first weigh-in syncs.'}
      actions={syncing ? [] : [{ label: 'Sync now', onClick: () => { reportSyncRetry('withings', 'no_data'); sync.mutate(undefined) } }]}
    />
  )
}

/** Back from Withings' sign-in: what happened, and the first import's progress. */
function WithingsNotice() {
  const { data: syncStatus } = useWithingsSyncStatus()
  const sync = useWithingsSync()
  return <ConnectNotice device="withings" sync={syncStatus} onSyncNow={() => sync.mutate(undefined)} />
}

/** Clean page header: title, Withings connection/sync status, and Sync action.
 *  Date-range controls are attached directly to the modules they manipulate
 *  (BodyCompCharts and SegmentalBodyComp) so Progress Photos has no misleading global picker. */
function PageHeader() {
  const { data: authStatus, isLoading: authLoading } = useWithingsAuthStatus()
  const { data: syncStatus } = useWithingsSyncStatus()
  const connectMutation = useWithingsConnect()
  const syncMutation = useWithingsSync()

  const isConnected = authStatus?.connected
  const isSyncing = syncStatus?.running || syncMutation.isPending
  const synced = relativeTime(authStatus?.last_sync)

  const syncControl = authLoading ? (
    <SkeletonBlock className="h-[27px] w-[72px] rounded-full" />
  ) : isConnected ? (
    <button
      onClick={() => { reportSyncRetry('withings', 'manual'); syncMutation.mutate(undefined) }}
      disabled={isSyncing}
      className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
    >
      {isSyncing ? 'Syncing' : 'Sync'}
    </button>
  ) : (
    <button
      onClick={() => connectMutation.mutate('device_page')}
      disabled={connectMutation.isPending}
      className={`${ACTION_PILL_CLS} disabled:opacity-50`}
    >
      Connect Withings
    </button>
  )

  return (
    <div className="flex items-start justify-between gap-3">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span
            className={`inline-block h-2 w-2 rounded-full shrink-0 ${
              authLoading ? 'bg-neutral-300 dark:bg-neutral-700 animate-pulse'
                : isConnected ? 'bg-green-500' : 'bg-neutral-300 dark:bg-neutral-700'
            }`}
            title={isConnected ? 'Connected to Withings' : 'Not connected'}
          />
          <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            Body Comp
          </h1>
        </div>
        <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          {isConnected ? (synced ? `Withings · synced ${synced}` : 'Withings connected') : 'Withings not connected'}
          {isSyncing && <span> · syncing</span>}
        </p>
      </div>
      <div className="flex items-center shrink-0">
        {/* Disconnect deletes every reading; it lives in Settings →
            Devices, where it says so and asks first. */}
        {syncControl}
      </div>
    </div>
  )
}

export function Withings() {
  const [params, setParams] = useSearchParams()
  const [selectedPhotoId, setSelectedPhotoId] = useState<number | null>(null)
  const days = rangeFromParam(params.get('range'))
  const setDays = (d: number) => {
    const label = RANGE_OPTIONS.find((o) => o.value === d)?.label.replace(/\s/g, '').toLowerCase()
    setParams((p) => {
      const next = new URLSearchParams(p)
      if (d === DEFAULT_RANGE || !label) next.delete('range')
      else next.set('range', label)
      return next
    }, { replace: true })
  }
  const range = useMemo(() => {
    const end = new Date()
    const start = new Date()
    start.setDate(end.getDate() - days)
    return days >= 3650 ? 'All readings' : `${fmtDay(localDay(start))} — ${fmtDay(localDay(end))}`
  }, [days])

  const { data: photoList } = useProgressPhotosList()
  const { data: weightTrend } = useWithingsWeightTrend(BODY_TREND_HISTORY_DAYS)
  const { data: fatTrend } = useWithingsFatRatioTrend(BODY_TREND_HISTORY_DAYS)
  const units = useUnits()
  const today = localDay()

  const photoMarkers = useMemo<PhotoMarker[]>(
    () =>
      (photoList ?? []).map((p) => {
        let rangeLabel: string | null = null
        if (p.bf_low != null && p.bf_high != null) {
          const lo = Math.min(p.bf_low, p.bf_high).toFixed(0)
          const hi = Math.max(p.bf_low, p.bf_high).toFixed(0)
          rangeLabel = lo === hi ? `${lo}%` : `${lo}–${hi}%`
        } else if (p.estimated_bf_pct != null) {
          rangeLabel = `${p.estimated_bf_pct.toFixed(0)}%`
        }
        return {
          id: p.id,
          date: p.photo_date,
          rangeLabel,
          bfLow: p.bf_low,
          bfHigh: p.bf_high,
          bfMid: p.estimated_bf_pct ?? (p.bf_low != null && p.bf_high != null ? (p.bf_low + p.bf_high) / 2 : null),
          firstMarker: p.markers?.[0] ?? null,
        }
      }),
    [photoList],
  )

  // Scale trend by date so Progress Photos cards and Compare modal carry weight & BF context
  // (excluding interpolated >10d gap days so photos during a scale hiatus don't show fabricated figures).
  const trendByDate = useMemo(() => {
    const p = bodyPanels(weightTrend?.data, fatTrend?.data, today, 90, units.body_weight)
    const wMap = new Map(p.weight.all.filter((r) => r.trend != null && !r.gap).map((r) => [r.date, r.trend as number]))
    const fMap = new Map(p.pct.all.filter((r) => r.trend != null && !r.gap).map((r) => [r.date, r.trend as number]))
    return { weight: wMap, fat: fMap, wu: units.body_weight }
  }, [weightTrend, fatTrend, today, units.body_weight])

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHeader />
      <WithingsNotice />
      <DashboardTab
        days={days}
        onDays={setDays}
        rangeLabel={range}
        photos={photoMarkers}
        onSelectPhoto={setSelectedPhotoId}
      />
      {/* Segmental body composition (Withings Body Scan): interactive 3D human body + trend graph + regional training load. */}
      <SegmentalBodyComp initialDays={days} wu={units.body_weight} lu={units.lifting} />
      {/* The other body-composition instrument: photos with ghost-matched
          framing and range-based estimates, cross-checking the scale. */}
      <ProgressPhotosSection
        trendByDate={trendByDate}
        selectedPhotoId={selectedPhotoId}
        onClearSelectedPhoto={() => setSelectedPhotoId(null)}
      />
    </div>
  )
}
