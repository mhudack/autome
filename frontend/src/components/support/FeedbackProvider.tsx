import { createContext, lazy, Suspense, useCallback, useContext, useMemo, useState, type ReactNode } from 'react'
import type { SupportEntry, SupportKind, SupportReference } from '../../lib/support'

/**
 * Opens the feedback composer from anywhere: the account menu, CMD+K, or a
 * record's "Report a problem with this". One composer, mounted once, so a
 * report from a record and one from the menu are the same form.
 */

export interface OpenFeedback {
  entry: Exclude<SupportEntry, 'mcp'>
  reference?: SupportReference | null
  kind?: SupportKind
}

const Ctx = createContext<((o: OpenFeedback) => void) | null>(null)

const FeedbackComposer = lazy(() => import('./FeedbackComposer'))

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState<OpenFeedback | null>(null)
  const show = useCallback((o: OpenFeedback) => setOpen(o), [])
  const value = useMemo(() => show, [show])
  return (
    <Ctx.Provider value={value}>
      {children}
      {open && (
        <Suspense fallback={null}>
          <FeedbackComposer {...open} onClose={() => setOpen(null)} />
        </Suspense>
      )}
    </Ctx.Provider>
  )
}

/** `openFeedback({ entry, reference? })`. Outside the provider (a public
 *  page) it does nothing rather than throwing. */
export function useOpenFeedback(): (o: OpenFeedback) => void {
  return useContext(Ctx) ?? (() => {})
}
