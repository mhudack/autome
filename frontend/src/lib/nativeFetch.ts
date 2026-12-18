import { IS_NATIVE, API_ORIGIN } from './config'
import { getToken, clearToken, SIGNED_OUT_EVENT } from './mobileAuth'

interface NativeHttpRequestOptions {
  requestId?: string
  url: string
  method?: string
  headers?: Record<string, string>
  body?: string
  timeoutMs?: number
}

interface NativeHttpResponse {
  status: number
  statusText?: string
  headers?: Record<string, string>
  body?: string
}

interface NativeHttpPlugin {
  request(options: NativeHttpRequestOptions): Promise<NativeHttpResponse>
  abort(options: { requestId: string }): Promise<{ aborted: boolean }>
}

interface CapacitorBridgeGlobal {
  isPluginAvailable?: (name: string) => boolean
  registerPlugin?: <T>(name: string) => T
  Plugins?: Record<string, unknown>
}

// Paths that serve binary blobs or streaming bodies (images, PDFs, DICOM,
// account zip downloads, videos, imaging reports). NativeHttp decodes UTF-8
// text responses, so these stay on standard WKWebView fetch.
const BINARY_OR_STREAM_PATH_RE =
  /\/(photos?|images?|attachments?|videos?|thumbnails?|files?|download|report|pdf|dicom|raw|stream)(\/|$|\?)/i

const BINARY_EXT_RE = /\.(png|jpe?g|webp|gif|pdf|zip|dcm|mp4|mov)(\?|$)/i

const NON_TEXT_ACCEPT_RE =
  /\b(text\/event-stream|image\/|video\/|audio\/|application\/(octet-stream|pdf|zip|dicom))/i

let nativeHttpPlugin: NativeHttpPlugin | null = null
let nativeHttpUnsupported = false
let nextRequestSeq = 0

function getCapacitorBridge(): CapacitorBridgeGlobal | undefined {
  return (globalThis as { Capacitor?: CapacitorBridgeGlobal }).Capacitor
}

function getNativeHttpPlugin(): NativeHttpPlugin | null {
  if (nativeHttpPlugin) return nativeHttpPlugin
  const cap = getCapacitorBridge()
  if (!cap?.isPluginAvailable?.('NativeHttp')) return null
  const existing = cap.Plugins?.NativeHttp as NativeHttpPlugin | undefined
  if (existing && typeof existing.request === 'function') {
    nativeHttpPlugin = existing
    return nativeHttpPlugin
  }
  if (typeof cap.registerPlugin === 'function') {
    nativeHttpPlugin = cap.registerPlugin<NativeHttpPlugin>('NativeHttp')
    return nativeHttpPlugin
  }
  return null
}

/** True when `NativeHttp` can carry this `/api/*` request without CORS
 *  preflights (iOS native, plugin registered, text/JSON body, non-binary path). */
export function isNativeHttpEligible(
  rawUrl: string,
  init: RequestInit | undefined,
  headers: Headers,
  input?: RequestInfo | URL,
): boolean {
  if (!IS_NATIVE || nativeHttpUnsupported) return false
  if (typeof Request !== 'undefined' && input instanceof Request) return false
  if (!rawUrl.startsWith('/api')) return false
  if (BINARY_OR_STREAM_PATH_RE.test(rawUrl) || BINARY_EXT_RE.test(rawUrl)) return false
  const accept = headers.get('accept')
  if (accept && NON_TEXT_ACCEPT_RE.test(accept)) return false
  const body = init?.body
  if (body != null && typeof body !== 'string') return false
  try {
    return getNativeHttpPlugin() !== null
  } catch {
    return false
  }
}

function makeAbortError(): Error {
  if (typeof DOMException !== 'undefined') {
    return new DOMException('The operation was aborted.', 'AbortError')
  }
  const err = new Error('The operation was aborted.')
  err.name = 'AbortError'
  return err
}

function errorCodeOf(err: unknown): string {
  if (err && typeof err === 'object' && 'code' in err && typeof (err as { code?: unknown }).code === 'string') {
    return (err as { code: string }).code
  }
  return ''
}

function headersToRecord(headers: Headers): Record<string, string> {
  const out: Record<string, string> = {}
  headers.forEach((value, key) => {
    out[key] = value
  })
  return out
}

async function fetchViaNativeHttp(
  url: string,
  method: string,
  headers: Headers,
  body: string | undefined,
  signal: AbortSignal | null | undefined,
): Promise<Response> {
  const plugin = getNativeHttpPlugin()
  if (!plugin) {
    const err = new Error('NativeHttp unavailable') as Error & { code?: string }
    err.code = 'UNIMPLEMENTED'
    throw err
  }
  if (signal?.aborted) throw makeAbortError()

  const requestId = `nh_${++nextRequestSeq}_${Date.now()}`
  let onAbort: (() => void) | null = null

  const abortPromise = signal
    ? new Promise<never>((_, reject) => {
        onAbort = () => {
          void plugin.abort({ requestId }).catch(() => {})
          reject(makeAbortError())
        }
        signal.addEventListener('abort', onAbort, { once: true })
      })
    : null

  const requestPromise = plugin.request({
    requestId,
    url,
    method,
    headers: headersToRecord(headers),
    body,
  })
  // Prevent an unhandled rejection if abortPromise wins Promise.race and the
  // native plugin subsequently rejects requestPromise with ABORTED.
  void requestPromise.catch(() => {})

  try {
    const res = abortPromise
      ? await Promise.race([requestPromise, abortPromise])
      : await requestPromise
    const status = res.status || 200
    // Response constructor forbids a non-null body for null-body statuses.
    const nullBody = status === 204 || status === 205 || status === 304
    return new Response(nullBody ? null : (res.body ?? ''), {
      status,
      statusText: res.statusText ?? '',
      headers: res.headers ?? {},
    })
  } finally {
    if (signal && onAbort) {
      signal.removeEventListener('abort', onAbort)
    }
  }
}

/** On native builds, patch window.fetch once so the whole app works
 * unchanged against the remote API:
 *   - rewrite relative `/api/...` (and `/wiki-images/...`) URLs to the
 *     deployed backend origin,
 *   - attach the stored bearer token as Authorization, and
 *   - route eligible JSON `/api/...` requests through the native `NativeHttp`
 *     URLSession plugin when registered, eliminating per-URL CORS OPTIONS
 *     preflights while transparently falling back to WKWebView fetch for
 *     binary/FormData/streaming requests or older TestFlight shells.
 * On the web this is a no-op (relative URLs are same-origin + cookies). */
export function installNativeFetch(): void {
  if (!IS_NATIVE) return

  const original = window.fetch.bind(window)

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const rawUrl = typeof input === 'string' ? input
      : input instanceof URL ? input.toString()
      : input instanceof Request ? input.url
      : String(input)

    const isApi = rawUrl.startsWith('/api') || rawUrl.startsWith('/wiki-images')
    if (!isApi) {
      return original(input as any, init)
    }

    const url = API_ORIGIN + rawUrl
    const headers = new Headers(
      init?.headers || (input instanceof Request ? input.headers : undefined),
    )
    const token = await getToken()
    if (token && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${token}`)
    }

    let res: Response
    if (isNativeHttpEligible(rawUrl, init, headers, input)) {
      const method = (init?.method || 'GET').toUpperCase()
      const body = typeof init?.body === 'string' ? init.body : undefined
      const signal = init?.signal
      try {
        res = await fetchViaNativeHttp(url, method, headers, body, signal)
      } catch (err) {
        const code = errorCodeOf(err)
        if (err instanceof Error && err.name === 'AbortError') throw err
        if (code === 'ABORTED') throw makeAbortError()
        if (code === 'UNIMPLEMENTED') {
          nativeHttpUnsupported = true
          res = await original(url, { ...init, headers })
        } else if (code === 'DISALLOWED_URL') {
          res = await original(url, { ...init, headers })
        } else if (
          (code === 'RESPONSE_TOO_LARGE' || code === 'NON_TEXT_RESPONSE')
          && (method === 'GET' || method === 'HEAD')
        ) {
          res = await original(url, { ...init, headers })
        } else {
          throw new TypeError(err instanceof Error ? err.message : 'Network request failed')
        }
      }
    } else {
      res = await original(url, { ...init, headers })
    }

    if (res.status === 401 && token) void confirmSignedOut(original, token)
    return res
  }

  installNativeXhr(original)
}

let confirming: Promise<void> | null = null

/** A 401 used to drop the stored token on the spot, from whichever request
 * got it. One endpoint's 401 isn't the server saying the token is dead: a
 * busy connection pool once made the sign-in check itself answer 401, and the
 * app signed itself out about once a day (HUD-433). So ask once, with the
 * same token, whether it's still good. Only a second 401 drops it, and then
 * the app is told (SIGNED_OUT_EVENT) so it shows sign-in instead of carrying
 * on with no token. Concurrent 401s share one check. A network failure or
 * any other answer keeps the token. */
export function confirmSignedOut(original: typeof window.fetch, token: string): Promise<void> {
  if (confirming) return confirming
  confirming = (async () => {
    try {
      const res = await original(`${API_ORIGIN}/api/me/features`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      // A sign-in since the request left has already replaced this token.
      if (res.status === 401 && (await getToken()) === token) {
        await clearToken()
        window.dispatchEvent(new Event(SIGNED_OUT_EVENT))
      }
    } catch {
      /* offline: say nothing about the token */
    } finally {
      confirming = null
    }
  })()
  return confirming
}

/** The upload paths that need progress events (DNA files, imaging studies)
 * use XMLHttpRequest, which never goes near `window.fetch` — so on native
 * they were posting to `capacitor://localhost/api/...` with no
 * Authorization header, and failed every time. Patch `open`/`send` the
 * same way as fetch.
 *
 * `open` stays synchronous (callers do `open()` → `setRequestHeader()` →
 * `send()`, and setRequestHeader throws unless the request is already
 * OPENED). Only the token read is deferred into `send`, which is legal:
 * headers may be set any time between open and send. */
function installNativeXhr(original: typeof window.fetch): void {
  const XHR = window.XMLHttpRequest
  // Loosely typed so the (method, url, ...rest) passthrough doesn't have to
  // satisfy `open`'s two fixed-arity overloads.
  const originalOpen = XHR.prototype.open as (this: XMLHttpRequest, ...args: any[]) => void
  const originalSend = XHR.prototype.send
  const NEEDS_AUTH = new WeakSet<XMLHttpRequest>()

  XHR.prototype.open = function (
    this: XMLHttpRequest,
    method: string,
    url: string | URL,
    ...rest: any[]
  ) {
    const rawUrl = typeof url === 'string' ? url : url.toString()
    if (rawUrl.startsWith('/api') || rawUrl.startsWith('/wiki-images')) {
      NEEDS_AUTH.add(this)
      return originalOpen.call(this, method, API_ORIGIN + rawUrl, ...rest)
    }
    return originalOpen.call(this, method, url, ...rest)
  } as typeof XHR.prototype.open

  XHR.prototype.send = function (this: XMLHttpRequest, body?: any) {
    if (!NEEDS_AUTH.has(this)) return originalSend.call(this, body)
    NEEDS_AUTH.delete(this)

    void getToken().then((token) => {
      this.addEventListener('load', () => {
        if (this.status === 401 && token) void confirmSignedOut(original, token)
      })
      if (token) this.setRequestHeader('Authorization', `Bearer ${token}`)
      originalSend.call(this, body)
    })
  } as typeof XHR.prototype.send
}
