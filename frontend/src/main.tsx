import { DEMO_PAGE } from './demo/installGuard' // first: the demo's network guard (HUD-30)
import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { ThemeProvider, applyStoredTheme } from './contexts/ThemeContext'
import { AuthProvider } from './contexts/AuthContext'
import App from './App'
import './index.css'
import { installTimeZoneHeader } from './lib/timezone'
import { installErrorRecorder } from './lib/lastError'
import { beginLaunch, launchSucceeded } from './lib/safeMode'
import { initAnalytics } from './lib/analytics'
import { takeInviteFromAddress } from './lib/channel'
import { IS_NATIVE } from './lib/config'
import { prefetchDemoData } from './demo/prefetch'
import { startEarlyAuthStatus, startEarlyNativeToken } from './lib/earlyAuth'
import { prefetchBootChunks } from './lib/prefetchBoot'

// The public demo (HUD-30): installGuard, imported first above, decided demo
// mode from the load path and put the network guard in place before any
// other module ran. The rest of this file's setup — the native bearer patch,
// the time-zone header, location sync, the real app's providers — never runs
// on a demo page. Entering and leaving the demo are full page loads, so the
// two never share a page.
const DEMO = import.meta.env.VITE_NATIVE_BUILD !== '1' && DEMO_PAGE

// Before anything renders: Tailwind's dark mode is a class on the root, so
// a dark machine flashes white until it is set. Doing it here rather than
// in an inline script keeps it inside `script-src 'self'`.
applyStoredTheme()

// First, so it catches anything the rest of this file can throw.
installErrorRecorder()

function startDemo() {
  if (import.meta.env.VITE_NATIVE_BUILD === '1') return
  // As in the app: an invite code never stays in the address where
  // analytics could read it (HUD-56), even on a demo link.
  takeInviteFromAddress()
  // Kick off the entry demo JSON requests in parallel with the DemoRoot chunk
  // so /demo doesn't wait for a second waterfall after JS lands.
  prefetchDemoData()
  // After first paint, in its own chunk, as for the app (lib/analytics).
  initAnalytics()
  void import('./demo/DemoRoot').then(({ default: DemoRoot }) => {
    ReactDOM.createRoot(document.getElementById('root')!).render(
      <React.StrictMode>
        <DemoRoot />
      </React.StrictMode>,
    )
  })
}

function startApp() {
  // Hand the native capture plugin the current bearer token and origin. It
  // uploads on its own schedule from the background, so it needs a session it
  // can use when the webview isn't running. First, and on every boot: this is
  // the one thing a background wake is for.
  //
  // A location wake boots this bundle in the background (HUD-406). Nothing
  // else runs until the app is on screen: not the safe-mode marker (a
  // background process iOS kills would leave the next launch in safe mode),
  // not the render, the requests, analytics or HealthKit. The web starts at
  // once, as before, without loading Capacitor / HealthKit modules.
  if (IS_NATIVE) {
    void import('./lib/locationCapture').then(({ syncLocationSession }) => syncLocationSession())
    void import('./lib/appActive').then(({ whenAppActive }) => whenAppActive().then(launchApp))
  } else {
    void launchApp()
  }
}

async function launchApp() {
  // Second: if the last launch never finished, this one skips the optional
  // native work rather than repeating whatever killed it.
  beginLaunch()

  // An invite link's code leaves the address bar before analytics, the router
  // or any request can read it (HUD-56); sign-in carries it in a POST body.
  takeInviteFromAddress()

  // Native (Capacitor) builds: route relative /api calls to the deployed
  // backend + attach the bearer token, and lock the viewport synchronously
  // (inlined here to avoid waiting on an extra dynamic chunk before render).
  // Overlap token read and local JS chunk prefetching in parallel so
  // AuthContext + AppRoutes + current page don't serialize. The location
  // feature-flag check is fed from the shared React Query /api/me/features
  // response (hooks/useFeatures.ts) instead of firing a duplicate request.
  if (IS_NATIVE) {
    const meta = document.querySelector('meta[name="viewport"]')
    if (meta) {
      meta.setAttribute(
        'content',
        'width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover',
      )
    }
    startEarlyNativeToken()
    prefetchBootChunks(window.location.pathname, { force: true })
    const { installNativeFetch } = await import('./lib/nativeFetch')
    installNativeFetch()
  }
  // Outside the native patch, so it sees the relative URL and native still
  // gets its rewrite underneath. Every /api call now says which zone this
  // device is in, so the server stops answering "what day is it" in London.
  installTimeZoneHeader()
  // Overlap /api/auth/status and static route-chunk download with React boot
  // on web (non-native). Native prefetched chunks & token above once active.
  if (!IS_NATIVE) {
    startEarlyAuthStatus()
    prefetchBootChunks(window.location.pathname)
  }
  // After first paint, in its own chunk; see lib/analytics.
  initAnalytics()

  // Two frames after mount the UI is up; a crash after this is one a person
  // can navigate away from rather than one that locks them out.
  requestAnimationFrame(() => requestAnimationFrame(() => launchSucceeded()))

  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <BrowserRouter>
        <AuthProvider>
          <ThemeProvider>
            <App />
          </ThemeProvider>
        </AuthProvider>
      </BrowserRouter>
    </React.StrictMode>,
  )
}

if (DEMO) startDemo()
else startApp()
