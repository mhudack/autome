import { App as CapApp } from '@capacitor/app'
import { IS_NATIVE } from './config'

/**
 * Resolve once the native app is in the foreground (HUD-406).
 *
 * Location capture's significant-change and visit wakes relaunch the app in
 * the background, and with a storyboard root that boots the webview and this
 * whole bundle. Without a gate, every such wake ran the launch: features,
 * analytics, push, the widget session, the HealthKit syncs and a full
 * Dashboard render, dozens of times a day, for nobody to look at.
 *
 * The listener goes on before the state is read, so a `didBecomeActive` that
 * lands between the two can't be missed. A cold launch from the home screen
 * can read as not active for a moment (iOS is still `.inactive`); it gets the
 * event a beat later and goes on as before.
 *
 * Web: resolves at once. A browser tab has no background launch.
 */
let active: Promise<void> | null = null

export function whenAppActive(): Promise<void> {
  if (!IS_NATIVE) return Promise.resolve()
  if (active) return active
  active = new Promise<void>((resolve) => {
    let done = false
    const handle = CapApp.addListener('appStateChange', ({ isActive }) => {
      if (isActive) finish()
    })
    function finish() {
      if (done) return
      done = true
      resolve()
      void handle.then((h) => h.remove()).catch(() => {})
    }
    CapApp.getState()
      .then(({ isActive }) => { if (isActive) finish() })
      // A plugin that can't answer isn't a reason never to start.
      .catch(() => finish())
  })
  return active
}
