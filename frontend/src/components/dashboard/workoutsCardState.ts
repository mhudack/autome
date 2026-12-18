import { ApiRequestError } from '../../lib/api'
import { shiftDay } from '../../hooks/useToday'
import { formatVolumeFull, type LiftingUnit } from '../../lib/units'

/**
 * The workouts card's decisions, kept free of React so
 * frontend/test_workouts_card.py can bundle and run them under node.
 */

export type WorkoutsCardState =
  | { kind: 'loading' }
  | { kind: 'error' }
  | { kind: 'empty'; connectOura: boolean }
  | { kind: 'data' }

interface HomeLike {
  has_any?: boolean | null
  active?: unknown
  planned_today?: unknown[] | null
  oura_connected?: boolean | null
}

/**
 * Which face the card shows. A failed request with nothing cached is the
 * error state, never zeros (spec criterion 15); a failed background refetch
 * keeps showing what was loaded. "Connect Oura" only when the server says Oura
 * is not connected: an unknown answer offers nothing (criterion 16).
 */
export function workoutsCardState(q: {
  isLoading: boolean
  isError: boolean
  data: HomeLike | null | undefined
}): WorkoutsCardState {
  if (q.data) {
    if (q.data.has_any === false && !q.data.active && !q.data.planned_today?.length) {
      return { kind: 'empty', connectOura: q.data.oura_connected === false }
    }
    return { kind: 'data' }
  }
  if (q.isError) return { kind: 'error' }
  return { kind: 'loading' }
}

export const PARSE_FAILURE = "Couldn't read a workout from that."
export const NETWORK_FAILURE = "Couldn't reach the server. Try again."

/** Codes whose detail is food's sentence for that state: no Claude connected,
 *  busy or over the daily cap, rate limited, the runner down, or no usable
 *  reply. The server's detail never carries model text (S9). */
const SERVER_WORDED = new Set(['claude_not_connected', 'claude_busy', 'rate_limited', 'claude_unavailable', 'claude_failed'])

/** What a failed estimate says. */
export function estimateErrorText(err: unknown): string {
  if (!(err instanceof ApiRequestError)) return NETWORK_FAILURE
  if (err.code && SERVER_WORDED.has(err.code) && err.detail) return err.detail
  // A 5xx with no code is a proxy or a crash, not a reading of the text.
  if (!err.code && err.status >= 500) return NETWORK_FAILURE
  // `unreadable`, `empty`, `too_long`, a 413.
  return PARSE_FAILURE
}

// ---- Trend bands (HUD-141) --------------------------------------------------

/** Weeks the bands draw: the current one and the eleven before it. */
export const TREND_WEEKS = 12

/** Strength's y-axis floor, so one light week isn't drawn full height. */
export const TONNAGE_FLOOR_KG = 1000

/** Hard sets y-axis floor, so one light week isn't drawn full height. */
export const HARD_SETS_FLOOR = 12

/** Mon 0 … Sun 6 for a YYYY-MM-DD day, read as a calendar date (no zone). */
export function mondayIndex(day: string): number {
  const d = new Date(`${day}T00:00:00Z`)
  return (d.getUTCDay() + 6) % 7
}

/** The 12 Mondays ending with this week's, oldest first. */
export function weekStarts(today: string): string[] {
  const monday = shiftDay(today, -mondayIndex(today))
  return Array.from({ length: TREND_WEEKS }, (_, i) => shiftDay(monday, -7 * (TREND_WEEKS - 1 - i)))
}

export interface WeekLike {
  week_start?: string | null
  zone2_minutes?: number | null
  zone2_goal_met?: boolean | null
  strength_sessions?: number | null
  tonnage_kg?: number | null
  /** Hard sets in the week's strength sessions, when /home sends it. */
  hard_sets?: number | null
}

/** One column of both bands. `date` is the week's Monday (the axis key). */
export interface TrendRow {
  date: string
  current: boolean
  /** Zone 2 minutes; null when zone 2 couldn't be read. */
  z2: number | null
  /** The server's verdict against the goal; null with `z2`. */
  z2met: boolean | null
  sessions: number
  /** Hard-set tonnage; null for a gap and for sessions without a counting
   *  set. 0 is sets at bodyweight. */
  tonnage: number | null
  /** Hard sets that week; null when /home didn't say. */
  hardSets: number | null
  /** Strength sessions with nothing to draw a height for (no counting set,
   *  or bodyweight only): a baseline stub, so it differs from a gap. */
  stub: boolean
  /** What the strength bar plots: tonnage, 0 for a stub, null for a gap. */
  strength: number | null
}

const DAY_RE = /^\d{4}-\d{2}-\d{2}$/

/**
 * The bands' rows: one per week, the same 12 in both, so column N is the
 * same week in each. The weeks are /home's (the server's "today"); without
 * them, this week's Monday and the eleven before it, with nothing in them.
 */
export function trendRows(today: string, weeks: WeekLike[] | null | undefined): TrendRow[] {
  const sent = (weeks ?? []).filter((w) => typeof w?.week_start === 'string' && DAY_RE.test(w.week_start))
  const rows: WeekLike[] = sent.length ? sent : weekStarts(today).map((week_start) => ({ week_start }))
  return rows.map((w, i) => {
    const sessions = Math.max(0, Number(w.strength_sessions ?? 0) || 0)
    const t = w.tonnage_kg
    const tonnage = sessions > 0 && typeof t === 'number' && Number.isFinite(t) && t >= 0 ? Math.round(t) : null
    const stub = sessions > 0 && !tonnage
    const h = w.hard_sets
    const hardSets = typeof h === 'number' && Number.isFinite(h) && h >= 0 ? Math.round(h) : null
    const z2 = typeof w.zone2_minutes === 'number' && Number.isFinite(w.zone2_minutes) ? w.zone2_minutes : null
    return {
      date: w.week_start as string,
      current: i === rows.length - 1,
      z2,
      z2met: z2 == null ? null : typeof w.zone2_goal_met === 'boolean' ? w.zone2_goal_met : null,
      sessions,
      tonnage,
      hardSets,
      stub,
      strength: tonnage ? tonnage : stub ? 0 : null,
    }
  })
}

/** Zone 2 is drawn only with a minute in it somewhere: the endpoint can't
 *  tell "no heart-rate source" from "no zone 2", so bare tracks would claim
 *  zeros. */
export function showZone2(rows: TrendRow[]): boolean {
  return rows.some((r) => (r.z2 ?? 0) > 0)
}

/** Strength is drawn only when some week had a strength session. */
export function showStrength(rows: TrendRow[]): boolean {
  return rows.some((r) => r.sessions > 0)
}

/** True when at least one week carries a positive hard-set count. */
export function showHardSets(rows: TrendRow[]): boolean {
  return rows.some((r) => (r.hardSets ?? 0) > 0)
}

/** Strength's y max: its own peak, floored. */
export function strengthMax(rows: TrendRow[]): number {
  return Math.max(TONNAGE_FLOOR_KG, ...rows.map((r) => r.tonnage ?? 0))
}

/** Hard sets y max: its own peak, floored. */
export function hardSetsMax(rows: TrendRow[]): number {
  return Math.max(HARD_SETS_FLOOR, ...rows.map((r) => r.hardSets ?? 0))
}

/** Mean hard sets across the band's weeks (null when none sent). */
export function hardSetsAvg(rows: TrendRow[]): number | null {
  const vals = rows.map((r) => r.hardSets).filter((v): v is number => v != null && Number.isFinite(v))
  if (!vals.length) return null
  const avg = vals.reduce((a, b) => a + b, 0) / vals.length
  return Math.round(avg * 10) / 10
}

/** The strength band's meta: the unit, and how long since the last session. */
export function strengthMeta(daysAgo: number | null | undefined, lu: LiftingUnit = 'kg'): string {
  const lifted = `${lu} lifted`
  if (daysAgo == null || !Number.isFinite(daysAgo) || daysAgo < 0) return lifted
  if (daysAgo === 0) return `${lifted} · last today`
  if (daysAgo === 1) return `${lifted} · last yesterday`
  return `${lifted} · last ${daysAgo} days ago`
}

/** The strength tooltip's line for a week. A week with sessions but no
 *  tonnage is "bodyweight" when its sets carried no weight, "no weighted
 *  sets" when it had hard sets without weight and reps (timed sets), and "no
 *  sets logged" when it had none (an Oura-only session). */
export function strengthTip(r: TrendRow, lu: LiftingUnit = 'kg'): string {
  const soFar = r.current ? ' · so far' : ''
  if (r.sessions === 0) return `No strength${soFar}`
  const n = `${r.sessions} ${r.sessions === 1 ? 'session' : 'sessions'}`
  const sets = r.hardSets ? ` · ${r.hardSets} hard ${r.hardSets === 1 ? 'set' : 'sets'}` : ''
  if (r.tonnage === 0) return `${n}, bodyweight${sets}${soFar}`
  if (r.tonnage == null) {
    return r.hardSets ? `${n}, no weighted sets${sets}${soFar}` : `${n}, no sets logged${soFar}`
  }
  return `${formatVolumeFull(r.tonnage, lu)} · ${n}${sets}${soFar}`
}

/** The headline's frame for a session count. */
export function sessionsFrame(n: number): string {
  return n === 1 ? ' session this week' : ' sessions this week'
}

/** A running session's start, 24h, in this device's zone (the session is
 *  happening where the phone is). Empty when the time is missing. */
export function ongoingClock(iso: string | null | undefined, timeZone?: string): string {
  if (typeof iso !== 'string' || !iso) return ''
  const d = new Date(iso)
  if (isNaN(d.getTime())) return ''
  return d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone })
}

// ---- Training Brief Snapshot (Dashboard Option 2) ---------------------------

export type DeltaTone = 'good' | 'bad' | 'neutral'

/** Same ±3% deadband as the full Fitness Brief so 1-rep variance stays neutral. */
export function liftTone(deltaPct: number | null | undefined): DeltaTone {
  if (deltaPct == null || !Number.isFinite(deltaPct)) return 'neutral'
  if (deltaPct >= 3.0) return 'good'
  if (deltaPct <= -3.0) return 'bad'
  return 'neutral'
}

/** Signed percentage with a real minus glyph (THEME.md). */
export function formatSignedPct(deltaPct: number, decimals = 1): string {
  const rounded = Number(Math.abs(deltaPct).toFixed(decimals))
  if (rounded === 0) return `0${decimals > 0 ? `.${'0'.repeat(decimals)}` : ''}%`
  const sign = deltaPct > 0 ? '+' : '−'
  return `${sign}${Math.abs(deltaPct).toFixed(decimals)}%`
}

export interface DashboardBriefGap {
  id: string
  text: string
  flag: boolean
}

interface MuscleBalanceLike {
  key: string
  label: string
  weekly_sets: number
  total_sets_28d: number
  target_low: number
  status: string
}

interface CardioZonesLike {
  available?: boolean
  vigorous_minutes_28d?: number | null
  days_since_vigorous?: number | null
}

interface LiftLike {
  exercise_name: string
  display_name: string
  delta_90d_pct: number | null
  plateau: boolean
}

export interface FitnessBriefLike {
  muscle_balance?: MuscleBalanceLike[] | null
  cardio_zones?: CardioZonesLike | null
  lifts?: LiftLike[] | null
}

/**
 * Top 1–2 concise Fitness Brief gaps for the homepage callout banner.
 * Mirrors workoutsBrief.ts gap selection so the Dashboard and /workouts agree.
 */
export function dashboardBriefGaps(
  fitness: FitnessBriefLike | null | undefined,
  hasCardioHistory: boolean,
): DashboardBriefGap[] {
  if (!fitness) return []
  const out: DashboardBriefGap[] = []

  const balance = Array.isArray(fitness.muscle_balance) ? fitness.muscle_balance : []
  const hasAnyBalance = balance.some((m) => m.total_sets_28d > 0)
  const lowGroups = hasAnyBalance
    ? balance
        .filter((m) => m.status === 'low' && m.target_low > 0)
        .sort((a, b) => a.weekly_sets / a.target_low - b.weekly_sets / b.target_low)
    : []

  const cz = fitness.cardio_zones
  const hasCardioGap = Boolean(cz?.available && hasCardioHistory && (cz.vigorous_minutes_28d ?? 0) < 10)

  // If both a muscle-balance gap and a Zone 4–5 gap exist, surface one of each
  // so the one-line callout covers both strength and cardio.
  const muscleLimit = hasCardioGap ? 1 : 2
  for (const g of lowGroups.slice(0, muscleLimit)) {
    const shortLabel = g.label.split(' (')[0]
    out.push({
      id: `gap-${g.key}`,
      text: `${shortLabel} at ${g.weekly_sets} / ${g.target_low} sets/wk`,
      flag: true,
    })
  }

  if (hasCardioGap && cz) {
    out.push({
      id: 'gap-z5',
      text:
        cz.days_since_vigorous != null
          ? `No Zone 4–5 block in ${cz.days_since_vigorous} days`
          : 'No Zone 4–5 peak cardio in 28 days',
      flag: true,
    })
  }

  if (out.length < 2) {
    const lifts = Array.isArray(fitness.lifts) ? fitness.lifts : []
    const stalled = lifts.find((l) => l.plateau) ?? lifts.find((l) => (l.delta_90d_pct ?? 0) <= -4)
    if (stalled) {
      const isDecline = (stalled.delta_90d_pct ?? 0) <= -4
      out.push({
        id: `gap-lift-${stalled.exercise_name}`,
        text: isDecline
          ? `${stalled.display_name} ${formatSignedPct(stalled.delta_90d_pct!, 1)} over 90d`
          : `${stalled.display_name} plateaued recently`,
        flag: isDecline,
      })
    }
  }

  return out.slice(0, 2)
}
