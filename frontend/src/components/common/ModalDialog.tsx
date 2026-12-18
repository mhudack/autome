import { useEffect, useRef, type ReactNode } from 'react'

export interface ModalDialogProps {
  /** Called when the dialog is dismissed (Esc, backdrop light-dismiss, or close()). */
  onClose: () => void
  /** Accessible label when there is no visible heading referenced by aria-labelledby. */
  ariaLabel?: string
  ariaLabelledBy?: string
  /**
   * Native `closedby` behavior:
   * - `'any'` (default): light-dismiss on backdrop click + Esc/back gesture
   * - `'closerequest'`: Esc/back gesture only (no backdrop dismiss)
   * - `'none'`: developer-controlled close only
   */
  closedby?: 'any' | 'closerequest' | 'none'
  /**
   * Dock flush to the bottom edge as a native-feel bottom sheet on `< sm`
   * phones while staying centered on `sm:+` desktop. Use for forms, action
   * menus, and confirmations (THEME.md Mobile Contract).
   */
  mobileSheet?: boolean
  /** Classes applied to the `<dialog>` element itself (sizing, alignment, backdrop). */
  className?: string
  children: ReactNode
}

/**
 * Native modal `<dialog>` wrapper (opened with `showModal()`).
 *
 * Provides top-layer stacking, inert background, focus containment/restoration,
 * Esc/back-gesture handling, declarative `closedby` light-dismiss with a
 * pointerdown/pointerup `getBoundingClientRect()` fallback for browsers without
 * `HTMLDialogElement.prototype.closedBy` (Safari), and pure-CSS scroll
 * containment via `dialog:modal` / `dialog::backdrop` in `index.css`.
 */
export function ModalDialog({
  onClose,
  ariaLabel,
  ariaLabelledBy,
  closedby = 'any',
  mobileSheet = false,
  className = '',
  children,
}: ModalDialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  // Mount/unmount lifecycle only: never close/re-open the <dialog> when
  // `closedby` changes. Calling `dialog.close()` queues an asynchronous `close`
  // event that would fire into the newly attached listener on the next tick and
  // dismiss the modal right out from under the user (e.g. when a mutation fails
  // and `closedby` flips from 'none' back to 'any', swallowing the error).
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (!dialog.open) dialog.showModal()

    const handleClose = () => {
      // Ignore a stale queued `close` event if the dialog is already open again
      // (e.g. React StrictMode double-effect in dev).
      if (dialog.open) return
      dialog.returnValue = ''
      onCloseRef.current()
    }
    dialog.addEventListener('close', handleClose)

    return () => {
      dialog.removeEventListener('close', handleClose)
      if (dialog.open) dialog.close()
    }
  }, [])

  // Dismiss behavior when `closedby` changes, without cycling showModal/close.
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return

    const handleCancel = (e: Event) => {
      if (closedby === 'none') e.preventDefault()
    }
    dialog.addEventListener('cancel', handleCancel)

    let cleanupFallback: (() => void) | undefined
    if (closedby === 'any' && !('closedBy' in HTMLDialogElement.prototype)) {
      const outside = (e: PointerEvent) => {
        const r = dialog.getBoundingClientRect()
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
      }
      let pressedOutside = false
      const onPointerDown = (e: PointerEvent) => { pressedOutside = outside(e) }
      const onPointerUp = (e: PointerEvent) => {
        if (pressedOutside && outside(e)) dialog.close()
        pressedOutside = false
      }
      dialog.addEventListener('pointerdown', onPointerDown)
      dialog.addEventListener('pointerup', onPointerUp)
      cleanupFallback = () => {
        dialog.removeEventListener('pointerdown', onPointerDown)
        dialog.removeEventListener('pointerup', onPointerUp)
      }
    }

    return () => {
      cleanupFallback?.()
      dialog.removeEventListener('cancel', handleCancel)
    }
  }, [closedby])

  const positionCls = mobileSheet
    ? 'fixed inset-x-0 bottom-0 top-auto m-0 w-full max-w-none max-h-[92dvh] sm:inset-0 sm:m-auto sm:w-[calc(100%-2rem)] sm:max-w-[calc(100dvw-1.5rem-env(safe-area-inset-left,0px)-env(safe-area-inset-right,0px))] sm:max-h-[calc(100dvh-1.5rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))]'
    : 'm-auto max-w-[calc(100dvw-1.5rem-env(safe-area-inset-left,0px)-env(safe-area-inset-right,0px))] max-h-[calc(100dvh-1.5rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))]'

  return (
    <dialog
      ref={ref}
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy}
      {...({ closedby } as Record<string, string>)}
      className={`bg-transparent p-0 border-0 text-inherit backdrop:bg-black/50 ${positionCls} ${className}`}
    >
      {children}
    </dialog>
  )
}
