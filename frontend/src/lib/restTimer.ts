/**
 * Pure timestamp-anchored countdown state for the workout per-set & rest timer.
 *
 * Anchoring a running countdown to an absolute `endAtMs` wall-clock deadline
 * ensures the timer never drifts or freezes when a phone locks or the tab
 * backgrounds — returning immediately snaps to the true remaining time.
 */

export const REST_PRESETS = [30, 60, 90, 120, 180] as const
export const DEFAULT_REST_SECONDS = 90
export const DEFAULT_TIMED_SET_SECONDS = 60
export const MIN_TIMER_SECONDS = 5
export const MAX_TIMER_SECONDS = 3600

const REST_SECONDS_KEY = 'autome-workout-rest-seconds'
const TIMER_SOUND_KEY = 'autome-workout-timer-sound'

export type TimerMode = 'rest' | 'set'
export type TimerStatus = 'running' | 'paused' | 'done'

export interface SetTimerRequest {
  /** Monotonic trigger ID so clicking the same set twice always restarts. */
  id: number
  mode: TimerMode
  seconds: number
  exerciseName?: string
  setNumber?: number
  totalSets?: number
  setId?: number
}

export interface SetTimerState {
  mode: TimerMode
  totalSeconds: number
  status: TimerStatus
  /** Wall-clock deadline (ms since epoch) while `status === 'running'`. */
  endAtMs: number | null
  /** Wall-clock start of the current active run segment (ms since epoch). */
  runStartedAtMs: number | null
  /** Active elapsed milliseconds accumulated across prior segments (excluding pauses). */
  elapsedMs: number
  /** Frozen remaining milliseconds while `status === 'paused'`. */
  pausedRemainingMs: number
}

export function clampTimerSeconds(seconds: number): number {
  if (!Number.isFinite(seconds)) return DEFAULT_REST_SECONDS
  return Math.max(MIN_TIMER_SECONDS, Math.min(MAX_TIMER_SECONDS, Math.round(seconds)))
}

export function createRunningTimer(
  seconds: number,
  mode: TimerMode,
  nowMs: number,
): SetTimerState {
  const totalSeconds = clampTimerSeconds(seconds)
  return {
    mode,
    totalSeconds,
    status: 'running',
    endAtMs: nowMs + totalSeconds * 1000,
    runStartedAtMs: nowMs,
    elapsedMs: 0,
    pausedRemainingMs: totalSeconds * 1000,
  }
}

export function remainingMsAt(state: SetTimerState, nowMs: number): number {
  if (state.status === 'done') return 0
  if (state.status === 'paused') return Math.max(0, state.pausedRemainingMs)
  if (state.endAtMs == null) return 0
  return Math.max(0, state.endAtMs - nowMs)
}

/** Active elapsed milliseconds up to `nowMs` (capped at `endAtMs` if the run finished). */
export function elapsedMsAt(state: SetTimerState, nowMs: number): number {
  if (state.status !== 'running' || state.runStartedAtMs == null) {
    return Math.max(0, state.elapsedMs)
  }
  const effectiveNow = state.endAtMs != null ? Math.min(nowMs, state.endAtMs) : nowMs
  return Math.max(0, state.elapsedMs + Math.max(0, effectiveNow - state.runStartedAtMs))
}

/** Total active duration in whole seconds (used when saving a completed timed set). */
export function elapsedSecondsAt(state: SetTimerState, nowMs: number): number {
  const ms = elapsedMsAt(state, nowMs)
  if (ms <= 0) return state.totalSeconds
  return Math.max(1, Math.round(ms / 1000))
}

/** Whole seconds to display on the countdown clock (ceil so 0:00 appears strictly at 0ms). */
export function remainingSecondsAt(state: SetTimerState, nowMs: number): number {
  const ms = remainingMsAt(state, nowMs)
  if (ms <= 0) return 0
  return Math.ceil(ms / 1000)
}

/** Fraction of countdown remaining in [0, 1] for the circular progress ring. */
export function progressFractionAt(state: SetTimerState, nowMs: number): number {
  const totalMs = state.totalSeconds * 1000
  if (totalMs <= 0) return 0
  const rem = remainingMsAt(state, nowMs)
  return Math.max(0, Math.min(1, rem / totalMs))
}

export function pauseTimer(state: SetTimerState, nowMs: number): SetTimerState {
  if (state.status !== 'running') return state
  const elapsed = elapsedMsAt(state, nowMs)
  const rem = remainingMsAt(state, nowMs)
  if (rem <= 0) {
    return {
      ...state,
      status: 'done',
      endAtMs: null,
      runStartedAtMs: null,
      elapsedMs: elapsed,
      pausedRemainingMs: 0,
    }
  }
  return {
    ...state,
    status: 'paused',
    endAtMs: null,
    runStartedAtMs: null,
    elapsedMs: elapsed,
    pausedRemainingMs: rem,
  }
}

export function resumeTimer(state: SetTimerState, nowMs: number): SetTimerState {
  if (state.status !== 'paused') return state
  const rem = Math.max(1000, state.pausedRemainingMs)
  return {
    ...state,
    status: 'running',
    endAtMs: nowMs + rem,
    runStartedAtMs: nowMs,
    pausedRemainingMs: rem,
  }
}

export function adjustTimer(
  state: SetTimerState,
  deltaSeconds: number,
  nowMs: number,
): SetTimerState {
  const deltaMs = Math.round(deltaSeconds * 1000)
  if (state.status === 'done') {
    if (deltaMs <= 0) return state
    const addedSec = clampTimerSeconds(deltaSeconds)
    return {
      ...state,
      totalSeconds: addedSec,
      status: 'running',
      endAtMs: nowMs + addedSec * 1000,
      runStartedAtMs: nowMs,
      pausedRemainingMs: addedSec * 1000,
    }
  }

  const elapsed = elapsedMsAt(state, nowMs)
  const currentRem = remainingMsAt(state, nowMs)
  const nextRem = Math.max(0, Math.min(MAX_TIMER_SECONDS * 1000, currentRem + deltaMs))
  if (nextRem <= 0) {
    return {
      ...state,
      status: 'done',
      endAtMs: null,
      runStartedAtMs: null,
      elapsedMs: elapsed,
      pausedRemainingMs: 0,
    }
  }

  const nextTotal = Math.max(state.totalSeconds, Math.ceil(nextRem / 1000))
  if (state.status === 'paused') {
    return {
      ...state,
      totalSeconds: nextTotal,
      pausedRemainingMs: nextRem,
    }
  }
  return {
    ...state,
    totalSeconds: nextTotal,
    endAtMs: nowMs + nextRem,
    runStartedAtMs: nowMs,
    elapsedMs: elapsed,
    pausedRemainingMs: nextRem,
  }
}

export function restartTimer(
  state: SetTimerState,
  nowMs: number,
  overrideSeconds?: number,
): SetTimerState {
  return createRunningTimer(overrideSeconds ?? state.totalSeconds, state.mode, nowMs)
}

export function markTimerDone(state: SetTimerState, nowMs: number = Date.now()): SetTimerState {
  if (state.status === 'done') return state
  return {
    ...state,
    status: 'done',
    endAtMs: null,
    runStartedAtMs: null,
    elapsedMs: elapsedMsAt(state, nowMs),
    pausedRemainingMs: 0,
  }
}

export function formatCountdown(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds))
  const mins = Math.floor(safe / 60)
  const secs = safe % 60
  return `${mins}:${String(secs).padStart(2, '0')}`
}

export function formatPresetLabel(seconds: number): string {
  if (seconds < 60) return `${seconds}s`
  const mins = Math.floor(seconds / 60)
  const secs = seconds % 60
  return secs === 0 ? `${mins}m` : `${mins}:${String(secs).padStart(2, '0')}`
}

export function readPreferredRestSeconds(): number {
  try {
    const raw = window.localStorage.getItem(REST_SECONDS_KEY)
    if (!raw) return DEFAULT_REST_SECONDS
    const parsed = Number.parseInt(raw, 10)
    if (!Number.isFinite(parsed) || parsed < MIN_TIMER_SECONDS || parsed > MAX_TIMER_SECONDS) {
      return DEFAULT_REST_SECONDS
    }
    return parsed
  } catch {
    return DEFAULT_REST_SECONDS
  }
}

export function savePreferredRestSeconds(seconds: number): void {
  try {
    window.localStorage.setItem(REST_SECONDS_KEY, String(clampTimerSeconds(seconds)))
  } catch {
    /* private mode or storage unavailable */
  }
}

export function readTimerSoundEnabled(): boolean {
  try {
    const raw = window.localStorage.getItem(TIMER_SOUND_KEY)
    if (raw === null) return true
    return raw !== '0'
  } catch {
    return true
  }
}

export function saveTimerSoundEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(TIMER_SOUND_KEY, enabled ? '1' : '0')
  } catch {
    /* ignore */
  }
}
