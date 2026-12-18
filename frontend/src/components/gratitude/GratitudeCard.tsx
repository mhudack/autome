import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ACTION_PILL_CLS, FIELD_CLS } from '../common/controls'
import { SMALL_BTN_CLS } from '../settings/SettingsKit'
import { LoadingSpinner } from '../common/LoadingSpinner'
import {
  GRATITUDE_PATH,
  useGratitudeEnabled,
  useGratitudeToday,
  useSaveGratitude,
  type GratitudeEntry,
} from '../../hooks/useGratitude'
import {
  GRATITUDE_MAX_LEN,
  canSaveGratitude,
  payloadItems,
  shownItems,
  toEntryText,
} from '../../lib/gratitude'

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'

/** Saved gratitude entry: plain prose for single-field entries, numbered list
 *  for legacy multi-item entries, blanks omitted. */
export function GratitudeItems({ items }: { items: unknown }) {
  const shown = shownItems(items)
  if (shown.length === 0) return null
  if (shown.length === 1) {
    return (
      <p className="prose-body !max-w-none m-0 text-[15px] text-neutral-900 dark:text-white whitespace-pre-wrap break-words">
        {shown[0]}
      </p>
    )
  }
  return (
    <ol className="prose-body !max-w-none space-y-1 text-[15px] text-neutral-900 dark:text-white list-decimal list-inside">
      {shown.map((s, i) => <li key={i} className="break-words">{s}</li>)}
    </ol>
  )
}

/** Single multi-line text field and Save. */
function GratitudeForm({ date, initial, onDone, onCancel }: {
  date: string
  initial: unknown
  onDone: () => void
  onCancel?: () => void
}) {
  const [text, setText] = useState<string>(() => toEntryText(initial))
  const save = useSaveGratitude()

  function submit() {
    if (!canSaveGratitude(text) || save.isPending) return
    save.mutate({ date, items: payloadItems(text) }, { onSuccess: onDone })
  }

  return (
    <form
      className="space-y-2.5"
      onSubmit={e => {
        e.preventDefault()
        submit()
      }}
    >
      <textarea
        value={text}
        rows={3}
        maxLength={GRATITUDE_MAX_LEN}
        aria-label="Gratitude entry"
        placeholder="Write what you're grateful for…"
        onChange={e => setText(e.target.value)}
        onKeyDown={e => {
          if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            e.preventDefault()
            submit()
          }
        }}
        className={`${FIELD_CLS} w-full text-base sm:text-sm leading-relaxed resize-y min-h-[84px]`}
      />
      <div className="flex items-center gap-3 pt-0.5">
        <button
          type="submit"
          className={`${ACTION_PILL_CLS} disabled:opacity-40`}
          disabled={!canSaveGratitude(text) || save.isPending}
        >
          Save
        </button>
        {onCancel && (
          <button type="button" className={SMALL_BTN_CLS} onClick={onCancel}>Cancel</button>
        )}
        {save.isError && <span className="text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</span>}
      </div>
    </form>
  )
}

/** Today's entry: the form, or the saved entry with Edit. Used by the
 *  dashboard card and the top of the page. */
export function GratitudeToday({ showTitle = false }: { showTitle?: boolean } = {}) {
  const enabled = useGratitudeEnabled()
  const today = useGratitudeToday(enabled)

  if (enabled !== true) return null

  const titleRow = showTitle ? (
    <h2 className={TITLE_CLS}>
      <Link to={GRATITUDE_PATH} className="hover:opacity-60 transition-opacity">
        Gratitude Journal
      </Link>
    </h2>
  ) : null

  if (today.isPending) {
    return (
      <div className={CARD}>
        {titleRow}
        <div className="h-12 flex items-center justify-center">
          <LoadingSpinner size="sm" />
        </div>
      </div>
    )
  }
  if (today.isError) {
    return (
      <div className={CARD}>
        {titleRow}
        <p className={`${showTitle ? 'mt-3 ' : ''}text-sm text-neutral-500 dark:text-neutral-400`}>
          Couldn't load your gratitude entry.{' '}
          <button
            type="button"
            onClick={() => void today.refetch()}
            className="underline decoration-dotted underline-offset-2 hover:decoration-solid text-neutral-900 dark:text-white"
          >
            Retry
          </button>
        </p>
      </div>
    )
  }
  // A confirmed 404 is off: nothing drawn.
  if (today.data === null || !today.data) return null

  const { date, entry } = today.data
  return (
    <div className={CARD}>
      <div className="mb-3">
        {titleRow}
        <p className={`${showTitle ? 'mt-1 ' : ''}text-sm text-neutral-500 dark:text-neutral-400`}>
          What are you grateful for today?
        </p>
      </div>
      <GratitudeEditable key={date} date={date} items={entry?.items} />
    </div>
  )
}

/** One day's entry: saved entry with Edit, or the form (with Cancel once
 *  there is something saved to go back to). Past days edit in place. */
export function GratitudeEditable({ date, items }: { date: string; items: unknown }) {
  const [editing, setEditing] = useState(false)
  const saved = shownItems(items).length > 0
  if (saved && !editing) {
    return (
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <GratitudeItems items={items} />
        </div>
        <button type="button" className={`${SMALL_BTN_CLS} shrink-0`} onClick={() => setEditing(true)}>Edit</button>
      </div>
    )
  }
  return (
    <GratitudeForm date={date} initial={items} onDone={() => setEditing(false)}
      onCancel={saved ? () => setEditing(false) : undefined} />
  )
}

export type { GratitudeEntry }
