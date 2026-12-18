import { useState } from 'react'
import { ModalDialog } from '../common/ModalDialog'
import {
  ACTION_PILL_CLS,
  FIELD_CLS,
  SECONDARY_PILL_CLS,
  togglePillCls,
} from '../common/controls'
import {
  useStopSupplement,
  useChangeSupplementDose,
  useMergeSupplement,
  type Supplement,
} from '../../hooks/useSupplements'
import { localDay } from '../../hooks/useToday'
import { formatDay } from '../../lib/datetime'

export const SUPPLEMENT_FORMS = [
  'capsule', 'tablet', 'softgel', 'powder', 'liquid',
  'gummy', 'chewable', 'lozenge', 'spray', 'other',
] as const

export const SUPPLEMENT_FREQUENCIES: { value: string; label: string }[] = [
  { value: 'daily', label: 'Daily' },
  { value: 'every_other_day', label: 'Every other day' },
  { value: 'three_times_weekly', label: '3× weekly' },
  { value: 'twice_weekly', label: '2× weekly' },
  { value: 'weekly', label: 'Weekly' },
  { value: 'monthly', label: 'Monthly' },
  { value: 'as_needed', label: 'As needed' },
]

export function StopSupplementModal({
  supplement,
  onClose,
}: {
  supplement: Supplement | null
  onClose: () => void
}) {
  const stop = useStopSupplement()
  const today = localDay()
  const defaultEndDate =
    supplement?.start_date && supplement.start_date > today
      ? supplement.start_date
      : today
  const [reason, setReason] = useState<'stopped' | 'paused'>('stopped')
  const [endDate, setEndDate] = useState(defaultEndDate)
  const [notes, setNotes] = useState('')
  const [error, setError] = useState<string | null>(null)

  if (!supplement) return null

  const startLabel = supplement.start_date
    ? formatDay(supplement.start_date, { month: 'short', day: 'numeric', year: 'numeric' })
    : null

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (endDate && supplement.start_date && endDate < supplement.start_date) {
      setError(
        `Last day taken can't be before the current dose started (${startLabel}). Use ${startLabel} to stop it today, or edit the dosing period on the detail page.`,
      )
      return
    }
    try {
      await stop.mutateAsync({
        id: supplement.id,
        end_date: endDate || undefined,
        reason,
        notes: notes.trim() || undefined,
      })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not update supplement')
    }
  }

  return (
    <ModalDialog
      mobileSheet
      closedby={stop.isPending ? 'none' : 'any'}
      onClose={() => {
        if (!stop.isPending) onClose()
      }}
      ariaLabel={`Stop ${supplement.name}`}
      className="sm:max-w-md"
    >
      <form
        onSubmit={handleSubmit}
        className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-5 space-y-4 overflow-y-auto max-h-[90dvh]"
      >
        <div className="sm:hidden flex justify-center pb-0.5" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <div>
          <h2 className="font-body text-lg font-medium text-neutral-900 dark:text-white">
            End “{supplement.name}”
          </h2>
          <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
            Closes the current dosing period and keeps your history intact.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              setReason('stopped')
              setError(null)
            }}
            className={`${togglePillCls(reason === 'stopped')} flex-1 min-h-[42px] sm:flex-none sm:min-h-0`}
          >
            Stopped
          </button>
          <button
            type="button"
            onClick={() => {
              setReason('paused')
              setError(null)
            }}
            className={`${togglePillCls(reason === 'paused')} flex-1 min-h-[42px] sm:flex-none sm:min-h-0`}
          >
            Paused
          </button>
        </div>

        <label className="block">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Last day taken
          </span>
          <input
            type="date"
            value={endDate}
            min={supplement.start_date ?? undefined}
            onChange={(e) => {
              setEndDate(e.target.value)
              setError(null)
            }}
            className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`}
          />
          {startLabel && (
            <span className="block text-[11px] text-neutral-500 dark:text-neutral-400 mt-1">
              Current dose started {startLabel}.
            </span>
          )}
        </label>

        <label className="block">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Why? (optional)
          </span>
          <input
            type="text"
            value={notes}
            onChange={(e) => {
              setNotes(e.target.value)
              setError(null)
            }}
            placeholder="e.g., labs normalized, GI side effects, finished bottle"
            className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`}
            autoFocus
          />
        </label>

        {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={onClose}
            className={`${SECONDARY_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}
            disabled={stop.isPending}
          >
            Cancel
          </button>
          <button
            type="submit"
            className={`${ACTION_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}
            disabled={stop.isPending}
          >
            {stop.isPending ? 'Saving…' : reason === 'paused' ? 'Pause' : 'Stop'}
          </button>
        </div>
      </form>
    </ModalDialog>
  )
}

export function QuickChangeDoseModal({
  supplement,
  onClose,
}: {
  supplement: Supplement | null
  onClose: () => void
}) {
  const changeDose = useChangeSupplementDose()

  const today = localDay()
  const yesterday = (() => {
    const d = new Date()
    d.setDate(d.getDate() - 1)
    return localDay(d)
  })()
  const defaultEndCurrent =
    supplement?.start_date && supplement.start_date > yesterday
      ? supplement.start_date
      : yesterday

  const [endCurrent, setEndCurrent] = useState(defaultEndCurrent)
  const [startNext, setStartNext] = useState(today)
  const [morning, setMorning] = useState(supplement?.morning_dose ?? '')
  const [evening, setEvening] = useState(supplement?.evening_dose ?? '')
  const [brand, setBrand] = useState(supplement?.brand ?? '')
  const [form, setForm] = useState(supplement?.form ?? '')
  const [frequency, setFrequency] = useState(supplement?.frequency ?? 'daily')
  const [notes, setNotes] = useState('')
  const [error, setError] = useState<string | null>(null)

  if (!supplement) return null

  const busy = changeDose.isPending
  const canSubmit = !busy && (morning.trim() || evening.trim())

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!canSubmit) return
    setError(null)
    try {
      await changeDose.mutateAsync({
        id: supplement.id,
        end_current: endCurrent || undefined,
        start_next: startNext || today,
        brand: brand.trim() || null,
        morning_dose: morning.trim() || null,
        evening_dose: evening.trim() || null,
        form: form || null,
        frequency: frequency || null,
        notes: notes.trim() || null,
      })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change dose')
    }
  }

  return (
    <ModalDialog
      mobileSheet
      closedby={busy ? 'none' : 'any'}
      onClose={() => {
        if (!busy) onClose()
      }}
      ariaLabel={`Change dose for ${supplement.name}`}
      className="sm:max-w-lg"
    >
      <form
        onSubmit={handleSubmit}
        className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-5 space-y-4 overflow-y-auto max-h-[90dvh]"
      >
        <div className="sm:hidden flex justify-center pb-0.5" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <div>
          <h2 className="font-body text-lg font-medium text-neutral-900 dark:text-white">
            Change dose · {supplement.name}
          </h2>
          <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
            Closes your current dose period and starts a new one so lab overlays stay accurate.
          </p>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              End current period on
            </span>
            <input type="date" value={endCurrent} min={supplement.start_date ?? undefined} onChange={(e) => { setEndCurrent(e.target.value); setError(null) }} className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`} />
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Start new dose on
            </span>
            <input type="date" value={startNext} onChange={(e) => setStartNext(e.target.value)} className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`} />
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Morning dose
            </span>
            <input value={morning} onChange={(e) => setMorning(e.target.value)} placeholder="e.g., 5000 IU" className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`} autoFocus />
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Evening dose
            </span>
            <input value={evening} onChange={(e) => setEvening(e.target.value)} placeholder="e.g., 200 mg" className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`} />
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Form
            </span>
            <select value={form} onChange={(e) => setForm(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`}>
              <option value="">Any form</option>
              {SUPPLEMENT_FORMS.map((f) => (
                <option key={f} value={f}>{f}</option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Frequency
            </span>
            <select value={frequency} onChange={(e) => setFrequency(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`}>
              {SUPPLEMENT_FREQUENCIES.map((f) => (
                <option key={f.value} value={f.value}>{f.label}</option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Brand
            </span>
            <input value={brand} onChange={(e) => setBrand(e.target.value)} className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`} />
          </label>
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Note (optional)
            </span>
            <input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="why you changed it" className={`${FIELD_CLS} w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`} />
          </label>
        </div>

        {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={onClose}
            className={`${SECONDARY_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}
            disabled={busy}
          >
            Cancel
          </button>
          <button
            type="submit"
            className={`${ACTION_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}
            disabled={!canSubmit}
          >
            {busy ? 'Saving…' : 'Change dose'}
          </button>
        </div>
      </form>
    </ModalDialog>
  )
}

export function MergeSupplementModal({
  target,
  candidates,
  onClose,
}: {
  target: Supplement
  candidates: Supplement[]
  onClose: () => void
}) {
  const merge = useMergeSupplement()
  const [sourceId, setSourceId] = useState<string>('')
  const [error, setError] = useState<string | null>(null)

  const others = candidates.filter((c) => c.id !== target.id)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!sourceId) return
    setError(null)
    try {
      await merge.mutateAsync({ targetId: target.id, sourceId: Number(sourceId) })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Merge failed')
    }
  }

  return (
    <ModalDialog
      mobileSheet
      closedby={merge.isPending ? 'none' : 'any'}
      onClose={() => {
        if (!merge.isPending) onClose()
      }}
      ariaLabel={`Merge duplicate into ${target.name}`}
      className="sm:max-w-md"
    >
      <form
        onSubmit={handleSubmit}
        className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-5 space-y-4 overflow-y-auto max-h-[90dvh]"
      >
        <div className="sm:hidden flex justify-center pb-0.5" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <div>
          <h2 className="font-body text-lg font-medium text-neutral-900 dark:text-white">
            Merge duplicate into “{target.name}”
          </h2>
          <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
            Moves every dosing period from the selected entry onto “{target.name}” and archives the duplicate.
          </p>
        </div>

        {others.length === 0 ? (
          <p className="text-xs text-neutral-500">No other supplements available to merge.</p>
        ) : (
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Duplicate to merge in
            </span>
            <select
              value={sourceId}
              onChange={(e) => setSourceId(e.target.value)}
              className={`${FIELD_CLS} bg-white dark:bg-black w-full mt-1 min-h-[44px] sm:min-h-0 text-base sm:text-sm`}
            >
              <option value="">Choose an entry…</option>
              {others.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}{o.brand ? ` (${o.brand})` : ''}
                </option>
              ))}
            </select>
          </label>
        )}

        {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={onClose}
            className={`${SECONDARY_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}
            disabled={merge.isPending}
          >
            Cancel
          </button>
          <button
            type="submit"
            className={`${ACTION_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}
            disabled={!sourceId || merge.isPending}
          >
            {merge.isPending ? 'Merging…' : 'Merge'}
          </button>
        </div>
      </form>
    </ModalDialog>
  )
}

export interface ActionSheetItem {
  label: string
  onClick?: () => void
  href?: string
  destructive?: boolean
  disabled?: boolean
}

export function MobileActionSheet({
  title,
  subtitle,
  items,
  onClose,
}: {
  title: string
  subtitle?: string | null
  items: ActionSheetItem[]
  onClose: () => void
}) {
  return (
    <ModalDialog
      mobileSheet
      closedby="any"
      onClose={onClose}
      ariaLabel={`Actions for ${title}`}
      className="sm:max-w-sm"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-4 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-4 space-y-2">
        <div className="sm:hidden flex justify-center pb-1" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <div className="px-2 pb-2 border-b border-neutral-100 dark:border-neutral-800">
          <div className="font-body text-base font-medium text-neutral-900 dark:text-white truncate">
            {title}
          </div>
          {subtitle && (
            <div className="text-xs text-neutral-500 dark:text-neutral-400 truncate mt-0.5">
              {subtitle}
            </div>
          )}
        </div>
        <div className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
          {items.map((item) =>
            item.href ? (
              <a
                key={item.label}
                href={item.href}
                target="_blank"
                rel="noopener noreferrer"
                onClick={onClose}
                className="flex items-center justify-between min-h-[48px] px-2 text-sm text-neutral-800 dark:text-neutral-200 hover:bg-neutral-50 dark:hover:bg-neutral-900 rounded-lg transition-colors"
              >
                <span>{item.label}</span>
                <span aria-hidden="true" className="text-xs text-neutral-400">↗</span>
              </a>
            ) : (
              <button
                key={item.label}
                type="button"
                disabled={item.disabled}
                onClick={() => {
                  onClose()
                  item.onClick?.()
                }}
                className={`w-full text-left flex items-center min-h-[48px] px-2 text-sm rounded-lg transition-colors disabled:opacity-40 ${
                  item.destructive
                    ? 'text-red-600 dark:text-red-400 hover:bg-red-50/50 dark:hover:bg-red-950/30'
                    : 'text-neutral-800 dark:text-neutral-200 hover:bg-neutral-50 dark:hover:bg-neutral-900'
                }`}
              >
                {item.label}
              </button>
            ),
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          className={`${SECONDARY_PILL_CLS} w-full min-h-[44px] mt-1`}
        >
          Cancel
        </button>
      </div>
    </ModalDialog>
  )
}
