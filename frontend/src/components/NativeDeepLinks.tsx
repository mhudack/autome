import { useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { App } from '@capacitor/app'
import { Browser } from '@capacitor/browser'
import { finishNativeConnect, isDevice } from '../lib/deviceConnect'
import { IS_NATIVE } from '../lib/config'
import { getLaunchNonce } from '../lib/widgetBridge'

// Marks which native-launch nonce we've already consumed the launch URL for.
// localStorage (not sessionStorage) so it survives the very webview reload we
// guard against.
const CONSUMED_NONCE_KEY = 'fulldna_consumed_launch_nonce'

/** Routes custom-scheme deep links (fulldna://<path>?<query>) into the
 * in-app router. Today the home-screen food widget opens
 * `fulldna://food?add=1[&meal=…]`; the auth callback during login is handled
 * separately in mobileAuth.ts, so we deliberately ignore the `auth` host here.
 *
 * Renders nothing — it just wires native URL events to navigate(). Mounted
 * once inside the Router so it has routing context. */
export function NativeDeepLinks() {
  const navigate = useNavigate()

  useEffect(() => {
    if (!IS_NATIVE) return

    function handle(rawUrl: string) {
      if (!rawUrl.startsWith('fulldna://')) return
      let url: URL
      try {
        url = new URL(rawUrl)
      } catch {
        return
      }
      // `fulldna://food?add=1` → host='food', search='?add=1'
      if (url.host === 'auth') return // login flow owns this one
      // Host 'home' (or none) is the dashboard.
      const host = url.host === 'home' ? '' : url.host
      const path = host + (url.pathname === '/' ? '' : url.pathname)
      // A device sign-in finishing in the in-app browser: close the browser
      // it was in, then confirm (or report the error) and show the result.
      // The confirm code is used once here and never put in the URL.
      const device = url.searchParams.get('device')
      if (isDevice(device) && (url.searchParams.has('confirm') || url.searchParams.has('error'))) {
        void Browser.close().catch(() => {})
        void finishNativeConnect(device, url.searchParams).then(q => navigate(`/${path}?${q}`))
        return
      }
      navigate(`/${path}${url.search}`)
    }

    // Cold launch: the app was opened *by* the link before this listener
    // existed — replay it, but only ONCE per real native launch. iOS can
    // jettison the WKWebView in the background and reload it on foreground;
    // App.getLaunchUrl() then keeps returning the original launch URL, which
    // would re-navigate to /food on every reopen and trap the user there
    // (HUD-13). A per-launch nonce (stamped natively in didFinishLaunching)
    // lets us replay the launch URL on a genuine launch but ignore it on a
    // mere webview reload.
    ;(async () => {
      try {
        const res = await App.getLaunchUrl()
        if (!res?.url) return
        const nonce = await getLaunchNonce()
        if (nonce) {
          if (localStorage.getItem(CONSUMED_NONCE_KEY) === nonce) return // reload replay — ignore
          localStorage.setItem(CONSUMED_NONCE_KEY, nonce)
        }
        handle(res.url)
      } catch {
        /* no launch URL / plugin unavailable — nothing to replay */
      }
    })()

    // Warm opens while the app is already running. These are genuine user
    // actions (tapping the widget while the app is alive), so always handle —
    // and stamp the current nonce consumed so the cold-launch replay above
    // doesn't fire the same URL again after a subsequent reload.
    const listener = App.addListener('appUrlOpen', ({ url }) => {
      getLaunchNonce()
        .then((nonce) => { if (nonce) localStorage.setItem(CONSUMED_NONCE_KEY, nonce) })
        .catch(() => {})
      handle(url)
    })
    return () => {
      listener.then((l) => l.remove()).catch(() => {})
    }
  }, [navigate])

  return null
}
