import { useEffect, useRef, useState, type ReactNode } from 'react'
import { IS_NATIVE } from '../../lib/config'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { ACTION_PILL_CLS } from '../common/controls'

/**
 * The one drop target (HUD-78 §2.6): a 2px dashed hairline, `rounded-2xl`,
 * ink on hover and while a file is dragged over it. It works from the
 * keyboard (Enter or Space opens the picker), and on a coarse pointer it is
 * a pill and a line of formats instead, since there is nothing to drop with.
 *
 * On iOS the picker greys out files that don't match `accept`, and .vcf.gz,
 * .genome and .xlsx map unreliably to its type identifiers, so on native no
 * `accept` is set and detection decides.
 *
 * A drop here doesn't reach the page's own drop handler.
 */

export function useCoarsePointer(): boolean {
  const [coarse, setCoarse] = useState(() => {
    try { return window.matchMedia('(pointer: coarse)').matches } catch { return false }
  })
  useEffect(() => {
    let mq: MediaQueryList
    try { mq = window.matchMedia('(pointer: coarse)') } catch { return }
    const on = () => setCoarse(mq.matches)
    mq.addEventListener?.('change', on)
    return () => mq.removeEventListener?.('change', on)
  }, [])
  return coarse
}

export function DropTarget({
  onFiles, accept, title = 'Drop a file here, or choose a file', hint, pill, busy = false,
  forceOver = false, multiple = false, children, layout = 'center', className = '',
}: {
  onFiles: (files: File[], method: 'drop' | 'picker') => void
  accept?: string
  title?: string
  hint?: ReactNode
  /** The pill's label for the hub's row layout ("Choose file"). */
  pill?: string
  busy?: boolean
  /** The page is being dragged over somewhere: show the drop state here. */
  forceOver?: boolean
  /** Allow picking or dropping multiple files at once. */
  multiple?: boolean
  /** Replaces the idle copy (a running state renders inside the box). */
  children?: ReactNode
  layout?: 'center' | 'row'
  className?: string
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const coarse = useCoarsePointer()
  const open = () => { if (!busy) inputRef.current?.click() }
  const input = (
    <input ref={inputRef} type="file" className="hidden" tabIndex={-1}
      multiple={multiple}
      accept={IS_NATIVE ? undefined : accept}
      onChange={(e) => {
        const files = Array.from(e.target.files ?? [])
        e.target.value = ''
        if (files.length) onFiles(files, 'picker')
      }} />
  )

  if (coarse && !children) {
    return (
      <div className={className}>
        {input}
        <button type="button" onClick={open} disabled={busy} className={`${layout === 'row' ? ACTION_PILL_CLS : SECONDARY_PILL_CLS} min-h-[36px]`}>
          {pill ?? 'Choose file'}
        </button>
        {hint && <div className="mt-2 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">{hint}</div>}
      </div>
    )
  }

  const showOver = over || forceOver
  return (
    <div
      onDragOver={(e) => { e.preventDefault(); e.stopPropagation(); if (!busy) setOver(true) }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault(); e.stopPropagation(); setOver(false)
        const files = Array.from(e.dataTransfer.files ?? [])
        if (!busy && files.length) onFiles(files, 'drop')
      }}
      onClick={open}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open() } }}
      role="button"
      tabIndex={busy ? -1 : 0}
      aria-busy={busy || undefined}
      className={`rounded-2xl border-2 border-dashed transition-colors p-5 sm:p-6 ${
        showOver ? 'border-neutral-900 dark:border-white' : 'border-neutral-300 dark:border-neutral-700 hover:border-neutral-900 dark:hover:border-white'
      } ${busy ? 'cursor-wait' : 'cursor-pointer'} ${
        layout === 'row' ? 'flex flex-wrap items-center justify-between gap-4' : 'text-center'
      } ${className}`}
    >
      {input}
      {children ?? (
        <>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-neutral-900 dark:text-white">{showOver ? 'Drop to add' : title}</p>
            {hint && (
              <div className={`mt-1.5 ${layout === 'row' ? 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500' : 'text-xs text-neutral-500'}`}>
                {hint}
              </div>
            )}
          </div>
          {layout === 'row' && pill && <span className={ACTION_PILL_CLS}>{pill}</span>}
        </>
      )}
    </div>
  )
}

/** "Choose another file": the picker behind a pill, for a result or an
 *  error state where the drop box has gone. */
export function ChooseFile({ onFiles, accept, label = 'Choose another file', primary = false }: {
  onFiles: (files: File[], method: 'drop' | 'picker') => void
  accept?: string
  label?: string
  primary?: boolean
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  return (
    <>
      <input ref={inputRef} type="file" className="hidden" tabIndex={-1}
        accept={IS_NATIVE ? undefined : accept}
        onChange={(e) => {
          const files = Array.from(e.target.files ?? [])
          e.target.value = ''
          if (files.length) onFiles(files, 'picker')
        }} />
      <button type="button" onClick={() => inputRef.current?.click()}
        className={primary ? ACTION_PILL_CLS : SECONDARY_PILL_CLS}>{label}</button>
    </>
  )
}
