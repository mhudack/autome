import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { useUploadsOptional } from '../../contexts/UploadContext'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { RunningDot } from './ImportProgress'

// Heavy tray body + FoodConfirmModal + importDetect live in their own lazy chunk
// so AppRoutes/Layout never pay for them until the user actually opens the tray
// or reviews an import.
const TrayBody = lazy(() =>
  import('./ImportActivityPanels').then(m => ({ default: m.TrayBody })),
)
const ImportOverlayPanels = lazy(() =>
  import('./ImportActivityPanels').then(m => ({ default: m.ImportOverlayPanels })),
)

/**
 * Top-level overlay host rendered directly inside `Layout.tsx` (never inside a
 * `md:hidden` or `hidden md:flex` wrapper) so `<dialog>` modals for mobile
 * bottom sheet and Food Review & Confirm work reliably at every breakpoint.
 */
export function ImportOverlayHost() {
  const ctx = useUploadsOptional()
  if (!ctx || (!ctx.trayOpen && !ctx.reviewJobId)) return null
  return (
    <Suspense fallback={null}>
      <ImportOverlayPanels />
    </Suspense>
  )
}

/**
 * Global Activity Tray trigger + desktop popover in `Layout.tsx`.
 * Desktop (`md+`): pill + anchored popover. Mobile (`< md`): 44x44 header trigger
 * opening `ImportOverlayHost`'s native `<ModalDialog mobileSheet>`.
 */
export function ImportActivityTray({ mode }: { mode: 'desktop' | 'mobile' }) {
  const ctx = useUploadsOptional()
  const popoverRef = useRef<HTMLDivElement>(null)
  const [isDesktopViewport, setIsDesktopViewport] = useState(true)

  useEffect(() => {
    const mq = window.matchMedia('(min-width: 768px)')
    const sync = () => setIsDesktopViewport(mq.matches)
    sync()
    mq.addEventListener('change', sync)
    return () => mq.removeEventListener('change', sync)
  }, [])

  // Close desktop popover on outside click or Escape.
  useEffect(() => {
    if (mode !== 'desktop' || !ctx?.trayOpen || !isDesktopViewport) return
    const onDown = (e: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        ctx.setTrayOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') ctx.setTrayOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [mode, ctx, isDesktopViewport])

  if (!ctx) return null
  const hasAnyActivity = ctx.activeCount > 0 || ctx.clientUploads.length > 0 || ctx.trayOpen
  const hasPendingReview = ctx.activeImports.some(j => j.status === 'awaiting_confirmation')

  if (mode === 'mobile') {
    if (!hasAnyActivity) return null
    return (
      <button
        type="button"
        onClick={() => ctx.setTrayOpen(!ctx.trayOpen)}
        aria-label={`Imports (${ctx.activeCount} active)`}
        aria-expanded={ctx.trayOpen}
        className="relative w-11 h-11 flex items-center justify-center rounded-full text-neutral-700 dark:text-neutral-200 hover:bg-neutral-100 dark:hover:bg-neutral-900"
      >
        {ctx.activeCount > 0 ? <RunningDot /> : (
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M12 4v12m0 0l-4-4m4 4l4-4M4 20h16" />
          </svg>
        )}
        {ctx.activeCount > 0 && (
          <span className="ml-1 text-[11px] font-semibold tabular-nums">{ctx.activeCount}</span>
        )}
      </button>
    )
  }

  // Desktop mode
  if (!hasAnyActivity) return null

  return (
    <div ref={popoverRef} className="relative">
      <button
        type="button"
        onClick={() => ctx.setTrayOpen(!ctx.trayOpen)}
        aria-expanded={ctx.trayOpen}
        aria-haspopup="dialog"
        aria-label={`Imports (${ctx.activeCount} active)`}
        className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full border text-[11px] font-medium tabular-nums transition-colors ${
          ctx.trayOpen
            ? 'bg-neutral-900 dark:bg-white text-white dark:text-black border-neutral-900 dark:border-white'
            : 'border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white'
        }`}
      >
        {ctx.activeCount > 0 && (
          ctx.trayOpen
            ? <span className="inline-block w-2 h-2 rounded-full bg-current animate-pulse shrink-0" aria-hidden="true" />
            : <RunningDot />
        )}
        <span>{hasPendingReview ? 'Review import' : ctx.activeCount > 0 ? `Importing · ${ctx.activeCount}` : 'Imports'}</span>
      </button>

      {ctx.trayOpen && isDesktopViewport && (
        <div
          role="dialog"
          aria-label="Imports activity"
          className="absolute top-full right-0 mt-2 w-96 bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 z-50 overflow-hidden"
        >
          <Suspense fallback={<div className="p-6 flex justify-center"><LoadingSpinner size="sm" /></div>}>
            <TrayBody onClose={() => ctx.setTrayOpen(false)} />
          </Suspense>
        </div>
      )}
    </div>
  )
}
