import { useEffect, useRef, type ReactNode } from 'react'
import { MutationCache, QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'
import { App as CapApp } from '@capacitor/app'
import { track } from '../lib/analytics'
import { IS_NATIVE } from '../lib/config'
import { STALE_DEFAULT_MS } from '../lib/queryFreshness'
import { useAuth } from '../contexts/AuthContext'
import { attachQueryCachePersistence } from '../lib/queryCachePersist'
import { resetHabitToggleState } from '../lib/habits'

// Product events come from the mutations themselves: a hook names its event
// in `meta` ({ event, props? }) and this one place sends it on success. props
// is a function of the variables that picks out kinds and choices — never the
// content (no food names, no notes, no numbers off a lab report).
type EventMeta = { event?: string; props?: (vars: unknown) => Record<string, string | number | boolean | undefined> }

let client: QueryClient | null = null
let focusWired = false

function getAppQueryClient(): QueryClient {
  if (!client) {
    const mutationCache = new MutationCache({
      onSuccess: (_data, variables, _ctx, mutation) => {
        const meta = mutation.options.meta as EventMeta | undefined
        if (!meta?.event) return
        let props: Record<string, string | number | boolean | undefined> | undefined
        try { props = meta.props?.(variables) } catch { props = undefined }
        track(meta.event, props)
      },
    })

    client = new QueryClient({
      mutationCache,
      defaultOptions: {
        queries: {
          // Five minutes. Views people expect current on return (the day's food,
          // habits) set a shorter one of their own; see lib/queryFreshness.
          staleTime: STALE_DEFAULT_MS,
          // Keep inactive query data in memory for 60 minutes (up from the 5m
          // v5 default) so tab switches and mobile background returns stay warm.
          gcTime: 60 * 60_000,
          retry: 2, // Retry twice on failure
          retryDelay: (attemptIndex) => Math.min(1000 * 2 ** attemptIndex, 5000),
        },
      },
    })
  }

  // In the app, "focus" is the app coming to the foreground. The default
  // listens for visibilitychange, which a WKWebView doesn't reliably send.
  if (IS_NATIVE && !focusWired) {
    focusWired = true
    focusManager.setEventListener((handleFocus) => {
      const sub = CapApp.addListener('appStateChange', ({ isActive }) => handleFocus(isActive))
      return () => { void sub.then((h) => h.remove()) }
    })
  }

  return client
}

/**
 * Provides the shared React Query client lazily to routes that actually query
 * the API (AppRoutes and SharedBioAge), keeping @tanstack/react-query out of
 * the signed-out landing entry bundle.
 */
export function AppQueryProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth()
  const qc = getAppQueryClient()
  const prevEmailRef = useRef<string | null>(null)

  useEffect(() => {
    const email = user?.email ?? null
    if (prevEmailRef.current && prevEmailRef.current !== email) {
      resetHabitToggleState()
      qc.clear()
    }
    prevEmailRef.current = email
    return attachQueryCachePersistence(qc, email)
  }, [qc, user?.email])

  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}
