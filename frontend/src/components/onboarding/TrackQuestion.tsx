import { useState } from 'react'
import {
  TRACK_OPTIONS, AI_OPTIONS, useSaveOnboarding,
  type Ai, type OnboardingAnswers,
} from '../../lib/onboarding'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'

/**
 * First-run intake (GTMStrategy.md Wedge #1), inline in the setup module.
 * Leads with genome files, lab PDFs, and AI client; wearables are optional
 * below so nobody is forced to click through fitness trackers to start.
 */
export function TrackQuestion({ initial, prefilled, onDone }: {
  initial: OnboardingAnswers | null; prefilled: boolean; onDone?: () => void
}) {
  const save = useSaveOnboarding()
  const [tracks, setTracks] = useState<string[]>(initial?.tracks ?? [])
  const [ai, setAi] = useState<Ai | null>(initial?.ai ?? null)
  const [blood, setBlood] = useState(!!initial?.has_blood_test)
  const [dna, setDna] = useState(!!initial?.has_dna_file)
  const [wgs, setWgs] = useState(!!initial?.has_wgs)

  const toggle = (v: string) => setTracks(cur => {
    if (v === 'nothing') return cur.includes('nothing') ? [] : ['nothing']
    const without = cur.filter(x => x !== 'nothing')
    return without.includes(v) ? without.filter(x => x !== v) : [...without, v]
  })

  const submit = () => {
    const effectiveTracks = tracks.length > 0 ? tracks : ['nothing']
    save.mutate(
      { tracks: effectiveTracks, ai, has_blood_test: blood, has_dna_file: dna, has_wgs: wgs, current_step: 'steps' },
      { onSuccess: () => onDone?.() },
    )
  }

  const box = (checked: boolean, set: (v: boolean) => void, label: string) => (
    <label className="flex items-start gap-3 py-2 text-sm text-neutral-900 dark:text-white cursor-pointer">
      <input type="checkbox" checked={checked} onChange={e => set(e.target.checked)}
        className="mt-0.5 h-4 w-4 accent-neutral-900 dark:accent-white" />
      <span>{label}</span>
    </label>
  )

  return (
    <div>
      {prefilled && <p className="text-xs text-neutral-500">From your waitlist answers. Change anything that&apos;s different.</p>}

      <h3 className="mt-2 text-sm font-semibold text-neutral-900 dark:text-white">Your files</h3>
      <div className="mt-1">
        {box(wgs, setWgs, '30x whole-genome data (.vcf.gz or .genome — Nebula, Nucleus, Sequencing…)')}
        {box(dna, setDna, '23andMe or Ancestry raw download (.txt or .zip)')}
        {box(blood, setBlood, 'Blood test PDFs from any clinic or lab')}
      </div>

      <h3 className="mt-5 text-sm font-semibold text-neutral-900 dark:text-white">Which AI do you use?</h3>
      <div className="mt-2 flex flex-wrap gap-2" role="radiogroup" aria-label="Which AI do you use?">
        {AI_OPTIONS.map(o => (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={ai === o.value}
            onClick={() => setAi(o.value)}
            className={togglePillCls(ai === o.value)}
          >
            {o.label}
          </button>
        ))}
      </div>

      <h3 className="mt-5 text-sm font-semibold text-neutral-900 dark:text-white">
        Optional: wearables &amp; trackers
      </h3>
      <div className="mt-2 flex flex-wrap gap-2" role="group" aria-label="Optional wearables and trackers">
        {TRACK_OPTIONS.map(o => (
          <button
            key={o.value}
            type="button"
            aria-pressed={tracks.includes(o.value)}
            onClick={() => toggle(o.value)}
            className={togglePillCls(tracks.includes(o.value))}
          >
            {o.label}
          </button>
        ))}
      </div>

      <div className="mt-5 flex items-center gap-3">
        <button type="button" onClick={submit} disabled={save.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
          {save.isPending ? 'Saving…' : 'Save & continue'}
        </button>
        {save.isError && <span className="text-xs text-neutral-600 dark:text-neutral-300">That didn&apos;t go through. Try again.</span>}
      </div>
    </div>
  )
}
