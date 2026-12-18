/**
 * Get back in after a crash on launch.
 *
 * An app that dies while opening cannot be fixed from inside itself: every
 * diagnostic, every setting, every toggle is behind a screen that is never
 * reached. That happened — a HealthKit permission sheet ended up on the
 * launch path — and the only escape was a new build.
 *
 * So the app now notices. A marker is written synchronously before anything
 * risky starts and cleared once the UI is up. If a launch begins and the
 * marker is still there, the previous launch did not survive to become
 * interactive, and this one skips everything optional: no HealthKit, no
 * background pushes, nothing native that is not needed to draw a screen.
 *
 * The result is that the second launch always works, and whatever is wrong
 * can be read and switched off from Settings rather than from Xcode.
 *
 * localStorage, and synchronous: an async write loses the race against the
 * very crash it exists to record.
 */

const LAUNCHING = 'launch_in_progress'
const SAFE = 'safe_mode_active'

let safe = false

/** Call first thing at startup, before anything that can take the app down. */
export function beginLaunch(): void {
  try {
    safe = localStorage.getItem(LAUNCHING) === 'true'
    if (safe) localStorage.setItem(SAFE, new Date().toISOString())
    localStorage.setItem(LAUNCHING, 'true')
  } catch {
    // No storage means no protection, which is the behavior we already had.
    safe = false
  }
}

/** Call once the app is up and drawing. Anything after this point is a crash
 *  a person can navigate away from, not one that locks them out. */
export function launchSucceeded(): void {
  try {
    localStorage.removeItem(LAUNCHING)
  } catch {
    // Nothing to do.
  }
}

/** True when the previous launch crashed before the UI appeared. */
export function isSafeMode(): boolean {
  return safe
}

/** When safe mode last engaged, for Settings to show. */
export function safeModeSince(): string | null {
  try {
    return localStorage.getItem(SAFE)
  } catch {
    return null
  }
}

export function clearSafeMode(): void {
  try {
    localStorage.removeItem(SAFE)
  } catch {
    // Nothing to do.
  }
}
