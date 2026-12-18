/**
 * Minimal first-party PostHog `/ingest/capture/` transport (~2 kB vs 321 kB
 * full `posthog-js` SDK). Aliased in `vite.config.ts` as `posthog-js` so
 * `lib/analytics.ts` keeps its exact API, privacy `before_send: scrub`, and
 * test harnesses (`test_analytics_id.py`, `test_demo_ui.py`).
 *
 * Implements only the subset Autome uses:
 *   init, get_distinct_id, reset, identify, capture (fetch + sendBeacon),
 *   memory vs localStorage persistence, and optional `$pageleave` on pagehide.
 */

interface CaptureResult {
  event: string
  properties?: Record<string, unknown>
  $set?: Record<string, unknown>
  $set_once?: Record<string, unknown>
}

interface LiteConfig {
  api_host?: string
  persistence?: 'memory' | 'localStorage+cookie' | string
  capture_pageleave?: boolean
  before_send?: (event: CaptureResult | null) => CaptureResult | null
}

interface StoredState {
  distinct_id: string
  $device_id: string
  $user_id?: string
}

let apiKey = ''
let apiHost = '/ingest'
let memoryOnly = false
let beforeSend: ((event: CaptureResult | null) => CaptureResult | null) | undefined
let distinctId = ''
let deviceId = ''
let userId: string | null = null
let pageleaveBound = false
let initialized = false

function randomUuid(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
    if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
      const b = new Uint8Array(16)
      crypto.getRandomValues(b)
      b[6] = (b[6] & 0x0f) | 0x40
      b[8] = (b[8] & 0x3f) | 0x80
      const hex = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
      return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
    }
  } catch {
    /* fallback below */
  }
  return `anon-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function storageKey(key: string): string {
  return `ph_${key}_posthog`
}

function readStored(key: string): StoredState | null {
  if (memoryOnly || typeof localStorage === 'undefined') return null
  try {
    const raw = localStorage.getItem(storageKey(key))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<StoredState>
    if (typeof parsed.distinct_id === 'string' && parsed.distinct_id) {
      return {
        distinct_id: parsed.distinct_id,
        $device_id: typeof parsed.$device_id === 'string' && parsed.$device_id ? parsed.$device_id : parsed.distinct_id,
        $user_id: typeof parsed.$user_id === 'string' ? parsed.$user_id : undefined,
      }
    }
  } catch {
    /* corrupt or unavailable storage */
  }
  return null
}

function writeStored(): void {
  if (memoryOnly || !apiKey || typeof localStorage === 'undefined') return
  try {
    const payload: StoredState = {
      distinct_id: distinctId,
      $device_id: deviceId,
      ...(userId ? { $user_id: userId } : {}),
    }
    localStorage.setItem(storageKey(apiKey), JSON.stringify(payload))
  } catch {
    /* private mode or quota */
  }
}

function baseProps(): Record<string, unknown> {
  const props: Record<string, unknown> = {
    $lib: 'web',
    $lib_version: 'lite',
    $process_person_profile: Boolean(userId),
    distinct_id: distinctId,
    $device_id: deviceId,
  }
  if (userId) props.$user_id = userId
  if (typeof window !== 'undefined' && window.location) {
    props.$current_url = window.location.href
    props.$pathname = window.location.pathname
  }
  if (typeof document !== 'undefined' && document.referrer) {
    props.$referrer = document.referrer
  }
  return props
}

function send(
  event: string,
  properties?: Record<string, unknown>,
  opts?: { transport?: string },
): void {
  if (!initialized || !apiKey) return
  const candidate: CaptureResult = {
    event,
    properties: {
      ...baseProps(),
      ...(properties ?? {}),
    },
  }
  const scrubbed = beforeSend ? beforeSend(candidate) : candidate
  if (!scrubbed) return

  const finalProps = scrubbed.properties ?? {}
  const finalDistinct =
    typeof finalProps.distinct_id === 'string' && finalProps.distinct_id
      ? finalProps.distinct_id
      : distinctId
  const body = JSON.stringify({
    api_key: apiKey,
    event: scrubbed.event,
    distinct_id: finalDistinct,
    properties: finalProps,
    timestamp: new Date().toISOString(),
  })
  const url = `${apiHost.replace(/\/+$/, '')}/capture/`

  if (
    opts?.transport === 'sendBeacon' &&
    typeof navigator !== 'undefined' &&
    typeof navigator.sendBeacon === 'function'
  ) {
    try {
      const sent = navigator.sendBeacon(url, new Blob([body], { type: 'text/plain' }))
      if (sent) return
    } catch {
      /* fall through to fetch */
    }
  }

  if (typeof fetch === 'function') {
    void fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      keepalive: true,
      credentials: 'omit',
    }).catch(() => {})
  }
}

const posthogLite = {
  init(key: string, config: LiteConfig = {}): void {
    apiKey = key
    apiHost = config.api_host || '/ingest'
    memoryOnly = config.persistence === 'memory'
    beforeSend = config.before_send

    const stored = readStored(key)
    if (stored) {
      distinctId = stored.distinct_id
      deviceId = stored.$device_id
      userId = stored.$user_id ?? null
    } else {
      const fresh = randomUuid()
      distinctId = fresh
      deviceId = fresh
      userId = null
      writeStored()
    }
    initialized = true

    if (
      config.capture_pageleave &&
      !pageleaveBound &&
      typeof window !== 'undefined' &&
      typeof window.addEventListener === 'function'
    ) {
      pageleaveBound = true
      window.addEventListener('pagehide', () => {
        send('$pageleave', undefined, { transport: 'sendBeacon' })
      })
    }
  },

  get_distinct_id(): string {
    return distinctId
  },

  reset(): void {
    const fresh = randomUuid()
    distinctId = fresh
    deviceId = fresh
    userId = null
    writeStored()
  },

  identify(newId: string): void {
    if (!initialized || !newId || newId === distinctId) return
    const prevAnon = !userId ? distinctId : undefined
    distinctId = newId
    userId = newId
    writeStored()
    send('$identify', {
      distinct_id: newId,
      $user_id: newId,
      ...(prevAnon ? { $anon_distinct_id: prevAnon } : {}),
    })
  },

  capture(
    event: string,
    properties?: Record<string, unknown>,
    opts?: { transport?: string },
  ): void {
    send(event, properties, opts)
  },
}

export default posthogLite
