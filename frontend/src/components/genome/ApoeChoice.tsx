import { useState } from 'react'
import { Link } from 'react-router-dom'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { togglePillCls } from '../common/controls'
import { ItemHead } from '../settings/SettingsKit'
import { APOE_SETTINGS_PATH, useApoePreference, useSetApoePreference } from '../../hooks/useApoePreference'

/*
 * HUD-66. APOE is behind a choice. These are the only places it is made:
 * after a genome import (ApoeChoice) and in Settings → Genome (ApoeSetting).
 * Copy is the geneticist's to approve: factual, short, no reassurance, no
 * alarm, and no probabilities here — those belong to the result, once
 * someone has chosen to see it.
 */

const WHAT = 'APOE is a gene with three common versions: ε2, ε3 and ε4. Which two you carry affects the risk of Alzheimer’s disease.'
// HUD-109 (privacy review #4): what hiding covers. PM and geneticist approve.
const HIDDEN_SCOPE = 'If you hide it, it stays out of the app and out of what your AI is told, and some heart and cholesterol scores are held back too, because they include it. Your data export and the file you uploaded still include it.'
const LATER = 'You can change this later in Settings → Genome.'

/** The choice after a genome import: what APOE is, then two equal buttons.
 *  Neither is filled and neither is focused first. Renders nothing once a
 *  choice is on record. */
export function ApoeChoice({ className = '' }: { className?: string }) {
  const { value } = useApoePreference()
  const set = useSetApoePreference()
  if (value !== 'ask') return null
  return (
    <div className={`rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-4 sm:p-5 ${className}`}>
      <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">APOE</h2>
      <p className="mt-2 text-[15px] prose-body text-neutral-700 dark:text-neutral-300">{WHAT}</p>
      <p className="mt-1 text-[15px] prose-body text-neutral-700 dark:text-neutral-300">{HIDDEN_SCOPE}</p>
      <p className="mt-1 text-[15px] prose-body text-neutral-700 dark:text-neutral-300">{LATER}</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className={SECONDARY_PILL_CLS} disabled={set.isPending}
          onClick={() => set.mutate('show')}>
          Show my APOE result
        </button>
        <button type="button" className={SECONDARY_PILL_CLS} disabled={set.isPending}
          onClick={() => set.mutate('hide')}>
          Don’t show it
        </button>
      </div>
      {set.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Not saved. Try again.</p>}
    </div>
  )
}

/** Where a hidden result would be: one line and the way to the setting. */
export function ApoeHidden({ className = '' }: { className?: string }) {
  return (
    <p className={`text-xs text-neutral-500 dark:text-neutral-400 ${className}`}>
      Hidden by your APOE preference.{' '}
      <Link to={APOE_SETTINGS_PATH} className="underline underline-offset-2 hover:text-neutral-900 dark:hover:text-white">
        Settings → Genome
      </Link>
    </p>
  )
}

/** Settings → Genome. Show / Hide as one-of-two pills. Showing asks once
 *  more, inline; hiding takes effect at once. */
export function ApoeSetting() {
  const { value } = useApoePreference()
  const set = useSetApoePreference()
  const [confirming, setConfirming] = useState(false)
  const shown = value === 'show'
  const state = value === 'show' ? 'Shown.' : value === 'hide' ? 'Hidden.' : 'Hidden until you choose.'
  return (
    <div>
      <ItemHead
        title="APOE result"
        stack
        desc={value ? `${WHAT} ${HIDDEN_SCOPE} ${state}` : `${WHAT} ${HIDDEN_SCOPE}`}
        action={
          <div className="flex gap-1.5" role="radiogroup" aria-label="APOE result">
            <button type="button" role="radio" aria-checked={shown} className={togglePillCls(shown)}
              disabled={!value || set.isPending || shown} onClick={() => setConfirming(true)}>
              Show
            </button>
            <button type="button" role="radio" aria-checked={value === 'hide'}
              className={togglePillCls(value === 'hide')} disabled={!value || set.isPending}
              onClick={() => { setConfirming(false); if (value !== 'hide') set.mutate('hide') }}>
              Hide
            </button>
          </div>
        }
      />
      {confirming && !shown && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <span className="text-xs text-neutral-700 dark:text-neutral-300">Show your APOE result?</span>
          <button type="button" className={SECONDARY_PILL_CLS} disabled={set.isPending}
            onClick={() => set.mutate('show', { onSuccess: () => setConfirming(false) })}>
            Show it
          </button>
          <button type="button" className={SECONDARY_PILL_CLS} onClick={() => setConfirming(false)}>
            Cancel
          </button>
        </div>
      )}
      {set.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Not saved. Try again.</p>}
    </div>
  )
}
