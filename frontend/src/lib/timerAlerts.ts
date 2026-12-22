import { Capacitor, registerPlugin } from '@capacitor/core'
import { IS_NATIVE } from './config'

/**
 * Tactile & audio completion cues for the workout set/rest timer.
 *
 * - On Android / web browsers supporting the Vibration API: fires a crisp
 *   triple-pulse vibration pattern via `navigator.vibrate`.
 * - On the native iOS Capacitor app: calls the optional `TimerHaptics` native
 *   plugin (when compiled into the iOS binary) for hardware Taptic Engine
 *   vibration and lock-screen local notifications, while failing silently on
 *   older binaries.
 * - On all browsers (including iOS Safari, where WebKit omits `navigator.vibrate`):
 *   plays a subtle ascending Web Audio chime when unlocked by the user's Start
 *   tap and not muted.
 */

interface TimerHapticsPlugin {
  notifyTimerDone(): Promise<void>
  tapImpact(): Promise<void>
  scheduleAlert(opts: { seconds: number; title: string; body: string }): Promise<void>
  cancelAlert(): Promise<void>
}

const TimerHaptics = registerPlugin<TimerHapticsPlugin>('TimerHaptics')

function hasNativeTimerHaptics(): boolean {
  return IS_NATIVE && Capacitor.isPluginAvailable('TimerHaptics')
}

let sharedAudioCtx: AudioContext | null = null

function getAudioContext(): AudioContext | null {
  if (typeof window === 'undefined') return null
  const Ctor =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  if (!Ctor) return null
  if (!sharedAudioCtx || sharedAudioCtx.state === 'closed') {
    sharedAudioCtx = new Ctor()
  }
  return sharedAudioCtx
}

/** Unlock the Web Audio context inside a user gesture (Start / Resume / preset tap). */
export function unlockTimerAudio(): void {
  try {
    const ctx = getAudioContext()
    if (!ctx) return
    if (ctx.state === 'suspended') {
      void ctx.resume().catch(() => {})
    }
  } catch {
    /* audio unavailable */
  }
}

function scheduleChimeTones(ctx: AudioContext): void {
  const now = ctx.currentTime
  // Clean, unobtrusive 3-note ascending chime (C6 → E6 → G6)
  const tones = [
    { freq: 1046.5, start: 0, dur: 0.14 },
    { freq: 1318.5, start: 0.16, dur: 0.14 },
    { freq: 1568.0, start: 0.32, dur: 0.26 },
  ]
  for (const tone of tones) {
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = 'sine'
    osc.frequency.setValueAtTime(tone.freq, now + tone.start)
    gain.gain.setValueAtTime(0.0001, now + tone.start)
    gain.gain.exponentialRampToValueAtTime(0.18, now + tone.start + 0.015)
    gain.gain.exponentialRampToValueAtTime(0.0001, now + tone.start + tone.dur)
    osc.connect(gain)
    gain.connect(ctx.destination)
    osc.start(now + tone.start)
    osc.stop(now + tone.start + tone.dur + 0.02)
  }
}

function playCompletionChime(): void {
  try {
    const ctx = getAudioContext()
    if (!ctx) return
    if (ctx.state === 'suspended') {
      void ctx
        .resume()
        .then(() => scheduleChimeTones(ctx))
        .catch(() => {})
      return
    }
    scheduleChimeTones(ctx)
  } catch {
    /* audio blocked or unsupported */
  }
}

/** Distinct 3-pulse vibration cue (plus optional chime) when the countdown hits 0:00. */
export function triggerTimerCompleteCue(opts: { sound: boolean }): void {
  if (hasNativeTimerHaptics()) {
    void TimerHaptics.notifyTimerDone().catch(() => {})
  }
  try {
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
      navigator.vibrate([260, 120, 260, 120, 420])
    }
  } catch {
    /* ignore */
  }
  if (opts.sound) {
    playCompletionChime()
  }
}

/** Subtle tactile tick when adjusting or pausing the timer. */
export function triggerTimerTapHaptic(): void {
  if (hasNativeTimerHaptics()) {
    void TimerHaptics.tapImpact().catch(() => {})
  }
  try {
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
      navigator.vibrate(15)
    }
  } catch {
    /* ignore */
  }
}

/** Schedule a native local notification if the native plugin is available. */
export function scheduleNativeTimerAlert(seconds: number, title: string, body: string): void {
  if (!hasNativeTimerHaptics() || seconds <= 0) return
  void TimerHaptics.scheduleAlert({ seconds: Math.ceil(seconds), title, body }).catch(() => {})
}

/** Cancel any pending native local notification for this timer. */
export function cancelNativeTimerAlert(): void {
  if (!hasNativeTimerHaptics()) return
  void TimerHaptics.cancelAlert().catch(() => {})
}
