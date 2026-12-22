import { useEffect, useId, useRef, useState } from 'react'
import { App as CapApp } from '@capacitor/app'
import { IS_NATIVE } from '../../lib/config'
import {
  REST_PRESETS,
  adjustTimer,
  createRunningTimer,
  elapsedSecondsAt,
  formatCountdown,
  formatPresetLabel,
  markTimerDone,
  pauseTimer,
  progressFractionAt,
  readTimerSoundEnabled,
  remainingMsAt,
  remainingSecondsAt,
  restartTimer,
  resumeTimer,
  savePreferredRestSeconds,
  saveTimerSoundEnabled,
  type SetTimerRequest,
  type SetTimerState,
} from '../../lib/restTimer'
import {
  cancelNativeTimerAlert,
  scheduleNativeTimerAlert,
  triggerTimerCompleteCue,
  triggerTimerTapHaptic,
  unlockTimerAudio,
} from '../../lib/timerAlerts'
import { ModalDialog } from '../common/ModalDialog'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS, togglePillCls } from '../common/controls'

const RING_SIZE = 224
const RING_STROKE = 6
const RING_RADIUS = (RING_SIZE - RING_STROKE) / 2
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS

/**
 * Front-and-center per-set / rest countdown timer for WorkoutLogger.
 *
 * Isolates all per-tick state inside this component so ActiveWorkoutView never
 * re-renders while the countdown ticks (HUD-406 battery contract). Anchored to
 * an absolute `endAtMs` wall-clock deadline so phone lock/sleep never causes
 * drift, vibrates (+ optional chime) at 0:00, and auto-expands back to center
 * screen if minimized when time expires.
 */
export function WorkoutSetTimer({
  request,
  onClose,
  onSaveSetDuration,
}: {
  request: SetTimerRequest | null
  onClose: () => void
  onSaveSetDuration?: (setId: number, seconds: number) => void
}) {
  const titleId = useId()
  const [timer, setTimer] = useState<SetTimerState | null>(null)
  const [minimized, setMinimized] = useState(false)
  const [nowMs, setNowMs] = useState(() => Date.now())
  const [soundEnabled, setSoundEnabled] = useState<boolean>(() => readTimerSoundEnabled())

  // Track which trigger fired completion so vibration/chime fires exactly once per run.
  const completedEndAtRef = useRef<number | null>(null)
  const soundEnabledRef = useRef(soundEnabled)
  soundEnabledRef.current = soundEnabled

  const contextLabel = request?.exerciseName
    ? request.setNumber != null
      ? `${request.exerciseName} · Set ${request.setNumber}${request.totalSets ? ` of ${request.totalSets}` : ''}`
      : request.exerciseName
    : 'Workout'

  const modeTitle = timer?.mode === 'set' ? 'Set timer' : 'Rest timer'

  // Start or restart whenever a new request arrives.
  useEffect(() => {
    if (!request) {
      setTimer(null)
      setMinimized(false)
      cancelNativeTimerAlert()
      return
    }
    const now = Date.now()
    const next = createRunningTimer(request.seconds, request.mode, now)
    completedEndAtRef.current = null
    setTimer(next)
    setMinimized(false)
    setNowMs(now)
    unlockTimerAudio()
    scheduleNativeTimerAlert(
      next.totalSeconds,
      request.mode === 'set' ? 'Set complete' : 'Rest complete',
      request.mode === 'set' ? 'Set timer finished.' : 'Time for your next set.',
    )
    return () => {
      cancelNativeTimerAlert()
    }
  }, [request])

  // Tick smoothly only while running; immediately stop ticking when paused or done.
  useEffect(() => {
    if (!timer || timer.status !== 'running') return

    const tick = () => {
      const now = Date.now()
      setNowMs(now)
      if (timer.endAtMs != null && now >= timer.endAtMs) {
        if (completedEndAtRef.current !== timer.endAtMs) {
          completedEndAtRef.current = timer.endAtMs
          setTimer((prev) => (prev ? markTimerDone(prev, now) : null))
          setMinimized(false)
          cancelNativeTimerAlert()
          triggerTimerCompleteCue({ sound: soundEnabledRef.current })
        }
      }
    }

    tick()
    const id = window.setInterval(tick, 100)
    const onResume = () => {
      if (document.visibilityState !== 'hidden') tick()
    }
    document.addEventListener('visibilitychange', onResume)
    window.addEventListener('focus', onResume)
    const nativeSub = IS_NATIVE
      ? CapApp.addListener('appStateChange', ({ isActive }) => {
          if (isActive) tick()
        })
      : null

    return () => {
      window.clearInterval(id)
      document.removeEventListener('visibilitychange', onResume)
      window.removeEventListener('focus', onResume)
      void nativeSub?.then((h) => h.remove()).catch(() => {})
    }
  }, [timer?.status, timer?.endAtMs])

  if (!request || !timer) return null

  const remSeconds = remainingSecondsAt(timer, nowMs)
  const completedSetSeconds = elapsedSecondsAt(timer, nowMs)
  const progress = progressFractionAt(timer, nowMs)
  const isDone = timer.status === 'done' || remSeconds === 0
  const isPaused = timer.status === 'paused'
  const dashOffset = RING_CIRCUMFERENCE * (1 - progress)

  const syncNativeAlert = (next: SetTimerState, now: number) => {
    if (next.status === 'running') {
      const secs = Math.ceil(remainingMsAt(next, now) / 1000)
      scheduleNativeTimerAlert(
        secs,
        next.mode === 'set' ? 'Set complete' : 'Rest complete',
        next.mode === 'set' ? 'Set timer finished.' : 'Time for your next set.',
      )
    } else {
      cancelNativeTimerAlert()
    }
  }

  const handleAdjust = (delta: number) => {
    unlockTimerAudio()
    triggerTimerTapHaptic()
    const now = Date.now()
    const next = adjustTimer(timer, delta, now)
    setNowMs(now)
    setTimer(next)
    if (timer.status !== 'done' && next.status === 'done') {
      completedEndAtRef.current = now
      cancelNativeTimerAlert()
      triggerTimerCompleteCue({ sound: soundEnabledRef.current })
    } else if (next.status !== 'done') {
      completedEndAtRef.current = null
      syncNativeAlert(next, now)
    }
  }

  const handleTogglePause = () => {
    unlockTimerAudio()
    triggerTimerTapHaptic()
    const now = Date.now()
    const next = timer.status === 'running' ? pauseTimer(timer, now) : resumeTimer(timer, now)
    setNowMs(now)
    setTimer(next)
    if (timer.status !== 'done' && next.status === 'done') {
      completedEndAtRef.current = now
      cancelNativeTimerAlert()
      triggerTimerCompleteCue({ sound: soundEnabledRef.current })
    } else {
      completedEndAtRef.current = null
      syncNativeAlert(next, now)
    }
  }

  const handleRestart = (seconds?: number) => {
    unlockTimerAudio()
    triggerTimerTapHaptic()
    const now = Date.now()
    if (seconds != null && timer.mode === 'rest') {
      savePreferredRestSeconds(seconds)
    }
    const next = restartTimer(timer, now, seconds)
    completedEndAtRef.current = null
    setNowMs(now)
    setTimer(next)
    syncNativeAlert(next, now)
  }

  const handleToggleSound = () => {
    setSoundEnabled((prev) => {
      const next = !prev
      saveTimerSoundEnabled(next)
      if (next) unlockTimerAudio()
      return next
    })
  }

  const handleStop = () => {
    cancelNativeTimerAlert()
    onClose()
  }

  const handleSaveDuration = () => {
    if (request.setId != null && onSaveSetDuration) {
      onSaveSetDuration(request.setId, completedSetSeconds)
    }
    handleStop()
  }

  // Minimized floating pill — lets the user scroll/edit sets while keeping
  // the countdown visible; tapping anywhere on the pill brings it front & center.
  if (minimized && !isDone) {
    return (
      <div
        role="status"
        aria-live="off"
        className={`fixed ${IS_NATIVE ? 'bottom-[calc(4.5rem+env(safe-area-inset-bottom))] md:bottom-4' : 'bottom-[max(1rem,env(safe-area-inset-bottom))]'} left-1/2 -translate-x-1/2 z-40 max-w-[calc(100vw-1.5rem)] bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full border border-neutral-800 dark:border-neutral-200 px-3 py-1 flex items-center gap-2`}
      >
        <button
          type="button"
          onClick={() => setMinimized(false)}
          aria-label="Expand countdown timer"
          className="flex items-center gap-2.5 min-h-[44px] sm:min-h-[36px] min-w-0 pl-1 pr-1 text-left"
        >
          <span
            aria-hidden="true"
            className={`h-2 w-2 rounded-full shrink-0 ${
              isPaused
                ? 'bg-neutral-400 dark:bg-neutral-500'
                : 'bg-green-400 dark:bg-green-600 animate-pulse'
            }`}
          />
          <span className="font-bold tabular-nums text-lg leading-none">
            {formatCountdown(remSeconds)}
          </span>
          <span className="text-[11px] opacity-75 truncate max-w-[9rem] sm:max-w-[14rem]">
            {contextLabel}
          </span>
        </button>
        <button
          type="button"
          onClick={() => handleAdjust(15)}
          aria-label="Add 15 seconds"
          className="min-h-[44px] sm:min-h-[36px] px-2.5 rounded-full text-[11px] font-medium tabular-nums border border-white/25 dark:border-black/25 hover:opacity-75 shrink-0"
        >
          +15s
        </button>
        <button
          type="button"
          onClick={handleStop}
          aria-label="Stop timer"
          className="min-h-[44px] min-w-[44px] sm:min-h-[36px] sm:min-w-[36px] inline-flex items-center justify-center rounded-full border border-white/25 dark:border-black/25 hover:opacity-75 text-xs shrink-0"
        >
          ✕
        </button>
      </div>
    )
  }

  // Front-and-center modal countdown clock.
  // Tapping the backdrop while running minimizes rather than discarding your rest;
  // tapping the backdrop once finished dismisses cleanly.
  return (
    <ModalDialog
      onClose={isDone ? handleStop : () => setMinimized(true)}
      ariaLabelledBy={titleId}
      className="w-[calc(100%-2rem)] max-w-sm"
    >
      <div className="bg-white dark:bg-black rounded-3xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6 w-full flex flex-col items-center text-center">
        {/* Top bar: mode + context + sound / minimize / close */}
        <div className="w-full flex items-start justify-between gap-2">
          <div className="min-w-0 text-left">
            <p
              id={titleId}
              className="text-[10px] font-semibold uppercase tracking-[0.18em] text-neutral-400 dark:text-neutral-500"
            >
              {isDone ? (timer.mode === 'set' ? 'Set complete' : "Time's up") : modeTitle}
            </p>
            <p className="mt-0.5 text-sm font-semibold text-neutral-900 dark:text-white truncate">
              {contextLabel}
            </p>
          </div>
          <div className="flex items-center gap-1 shrink-0 -mr-1 -mt-1">
            <button
              type="button"
              onClick={handleToggleSound}
              aria-label={soundEnabled ? 'Mute timer chime' : 'Enable timer chime'}
              title={soundEnabled ? 'Chime on' : 'Chime muted'}
              className="min-h-[44px] min-w-[44px] sm:min-h-[36px] sm:min-w-[36px] inline-flex items-center justify-center rounded-full text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              {soundEnabled ? (
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M11 5L6 9H3v6h3l5 4V5zM15.54 8.46a5 5 0 010 7.07M19.07 4.93a10 10 0 010 14.14" />
                </svg>
              ) : (
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M11 5L6 9H3v6h3l5 4V5zM22 9l-6 6M16 9l6 6" />
                </svg>
              )}
            </button>
            {!isDone && (
              <button
                type="button"
                onClick={() => setMinimized(true)}
                aria-label="Minimize timer"
                title="Minimize"
                className="min-h-[44px] min-w-[44px] sm:min-h-[36px] sm:min-w-[36px] inline-flex items-center justify-center rounded-full text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M19 9l-7 7-7-7" />
                </svg>
              </button>
            )}
            <button
              type="button"
              onClick={handleStop}
              aria-label="Close timer"
              title="Close"
              className="min-h-[44px] min-w-[44px] sm:min-h-[36px] sm:min-w-[36px] inline-flex items-center justify-center rounded-full text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
        </div>

        {/* Hero circular countdown dial — front and center */}
        <div className="relative my-5 flex items-center justify-center">
          <svg
            width={RING_SIZE}
            height={RING_SIZE}
            viewBox={`0 0 ${RING_SIZE} ${RING_SIZE}`}
            className="-rotate-90"
            aria-hidden="true"
          >
            <circle
              cx={RING_SIZE / 2}
              cy={RING_SIZE / 2}
              r={RING_RADIUS}
              fill="none"
              strokeWidth={RING_STROKE}
              className="stroke-neutral-100 dark:stroke-neutral-800"
            />
            <circle
              cx={RING_SIZE / 2}
              cy={RING_SIZE / 2}
              r={RING_RADIUS}
              fill="none"
              strokeWidth={RING_STROKE}
              strokeLinecap="round"
              strokeDasharray={RING_CIRCUMFERENCE}
              strokeDashoffset={isDone ? 0 : dashOffset}
              className={
                isDone
                  ? 'stroke-green-600 dark:stroke-green-400 transition-[stroke-dashoffset,stroke] duration-200'
                  : isPaused
                    ? 'stroke-neutral-400 dark:stroke-neutral-500 transition-[stroke-dashoffset] duration-150'
                    : 'stroke-neutral-900 dark:stroke-white transition-[stroke-dashoffset] duration-100 ease-linear'
              }
            />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center px-4">
            <div
              role="timer"
              aria-live={isDone ? 'assertive' : 'off'}
              className={`text-6xl font-bold tabular-nums tracking-tight leading-none ${
                isDone
                  ? 'text-green-600 dark:text-green-400'
                  : 'text-neutral-900 dark:text-white'
              }`}
            >
              {formatCountdown(remSeconds)}
            </div>
            <div className="mt-2 text-[11px] uppercase tracking-[0.16em] tabular-nums text-neutral-500 dark:text-neutral-400">
              {isDone
                ? timer.mode === 'set'
                  ? 'Done'
                  : 'Go'
                : isPaused
                  ? `Paused · ${formatCountdown(timer.totalSeconds)}`
                  : `of ${formatCountdown(timer.totalSeconds)}`}
            </div>
          </div>
        </div>

        {/* Primary controls */}
        {isDone ? (
          <div className="w-full space-y-2.5">
            {timer.mode === 'set' && request.setId != null && onSaveSetDuration ? (
              <button
                type="button"
                onClick={handleSaveDuration}
                className={`${ACTION_PILL_CLS} w-full !py-3 !text-xs min-h-[44px]`}
              >
                Save {formatCountdown(completedSetSeconds)} &amp; close
              </button>
            ) : (
              <button
                type="button"
                onClick={handleStop}
                className={`${ACTION_PILL_CLS} w-full !py-3 !text-xs min-h-[44px]`}
              >
                Start next set
              </button>
            )}
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => handleAdjust(30)}
                className={`${SECONDARY_PILL_CLS} w-full !py-2.5 min-h-[44px]`}
              >
                +30s
              </button>
              <button
                type="button"
                onClick={() => handleRestart()}
                className={`${SECONDARY_PILL_CLS} w-full !py-2.5 min-h-[44px]`}
              >
                Restart
              </button>
            </div>
          </div>
        ) : (
          <div className="w-full space-y-4">
            <div className="grid grid-cols-3 gap-2">
              <button
                type="button"
                onClick={() => handleAdjust(-15)}
                aria-label="Subtract 15 seconds"
                className={`${SECONDARY_PILL_CLS} w-full !py-2.5 min-h-[44px] tabular-nums`}
              >
                −15s
              </button>
              <button
                type="button"
                onClick={handleTogglePause}
                className={`${ACTION_PILL_CLS} w-full !py-2.5 min-h-[44px]`}
              >
                {isPaused ? 'Resume' : 'Pause'}
              </button>
              <button
                type="button"
                onClick={() => handleAdjust(15)}
                aria-label="Add 15 seconds"
                className={`${SECONDARY_PILL_CLS} w-full !py-2.5 min-h-[44px] tabular-nums`}
              >
                +15s
              </button>
            </div>

            {/* Quick duration presets */}
            <div className="flex items-center justify-center gap-1.5 flex-wrap">
              {REST_PRESETS.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => handleRestart(preset)}
                  className={`${togglePillCls(timer.totalSeconds === preset)} min-h-[36px] tabular-nums`}
                >
                  {formatPresetLabel(preset)}
                </button>
              ))}
            </div>

            {/* Secondary footer row */}
            <div className="pt-2 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => handleRestart()}
                className="min-h-[44px] sm:min-h-[36px] px-2 text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                Restart
              </button>
              <button
                type="button"
                onClick={handleStop}
                className="min-h-[44px] sm:min-h-[36px] px-2 text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                {timer.mode === 'set' ? 'Stop' : 'Skip rest'}
              </button>
            </div>
          </div>
        )}
      </div>
    </ModalDialog>
  )
}
