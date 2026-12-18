import { useState } from 'react'
import { Item, ItemHead, SMALL_BTN_CLS } from './SettingsKit'
import { Switch } from '../common/Switch'
import { togglePillCls } from '../common/controls'
import {
  useDeleteGlp1Data,
  useGlp1Catalog,
  useGlp1Enabled,
  useGlp1State,
  useSetGlp1Enabled,
  useSetGlp1Region,
} from '../../hooks/useGlp1'
import { GLP1_REGIONS } from '../../lib/glp1'

/**
 * Settings → Dashboard → GLP-1 tracking (HUD-140). Off by default. Off hides
 * the card, the nav item and the page, and keeps the data; on brings it back
 * unchanged. Turning it either way sends no analytics event.
 *
 * "Dose labels" (HUD-146): whose label the dose checks, the steps and the
 * missed-dose rule follow. Until the person picks one, the server takes it
 * from their primary address.
 *
 * "Delete GLP-1 data" appears only while it's on and there is something to
 * delete: every GLP-1 route 404s while it's off, the delete included.
 */
export function Glp1Section() {
  const enabled = useGlp1Enabled()
  const setEnabled = useSetGlp1Enabled()
  const state = useGlp1State(enabled)
  const del = useDeleteGlp1Data()
  const catalog = useGlp1Catalog(enabled)
  const setRegion = useSetGlp1Region()
  const region = catalog.data?.region ?? null
  const [confirming, setConfirming] = useState(false)

  const d = state.data
  const hasData = !!d && (d.regimens.length > 0 || d.doses.length > 0 || d.symptoms.length > 0
    || !!d.context?.insulin_or_sulfonylurea || !!d.context?.procedure_date)

  return (
    <Item>
      <ItemHead
        title="GLP-1 tracking"
        desc="Log GLP-1 doses, sites and side effects."
        action={
          <Switch
            checked={enabled === true}
            disabled={enabled === undefined || setEnabled.isPending}
            onChange={on => setEnabled.mutate(on)}
            label="GLP-1 tracking"
          />
        }
      />
      <p className="mt-2 text-xs leading-relaxed text-neutral-500 dark:text-neutral-400 max-w-prose">
        Doses, side effects and the medical context you add are stored with your health data.
      </p>
      {setEnabled.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p>}

      {enabled === true && region && (
        <div className="mt-3">
          <span className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 mb-1.5">Dose labels</span>
          <div className="flex flex-wrap items-center gap-1.5" role="radiogroup" aria-label="Dose labels">
            {GLP1_REGIONS.map(r => (
              <button key={r} type="button" role="radio" aria-checked={region === r}
                disabled={setRegion.isPending}
                className={togglePillCls(region === r)}
                onClick={() => { if (r !== region) setRegion.mutate(r) }}>
                {r}
              </button>
            ))}
            {catalog.data?.region_source === 'address' && (
              <span className="text-[11px] text-neutral-500 dark:text-neutral-400">From your primary address</span>
            )}
          </div>
          {setRegion.isError && <p className="mt-1 text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p>}
        </div>
      )}

      {enabled === true && hasData && (
        <div className="mt-3">
          {confirming ? (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-neutral-900 dark:text-white">Delete all GLP-1 doses, medicines and side effects?</span>
              <button type="button" disabled={del.isPending}
                className={`${SMALL_BTN_CLS} hover:border-red-600 hover:text-red-600 dark:hover:border-red-400 dark:hover:text-red-400`}
                onClick={async () => { try { await del.mutateAsync(); setConfirming(false) } catch { /* below */ } }}>
                {del.isPending ? 'Deleting' : 'Delete'}
              </button>
              <button type="button" className={SMALL_BTN_CLS} onClick={() => setConfirming(false)}>Keep</button>
              {del.isError && <span className="basis-full text-xs text-red-600 dark:text-red-400">Couldn't delete. Try again.</span>}
            </div>
          ) : (
            <button type="button" onClick={() => setConfirming(true)}
              className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-red-600 dark:hover:text-red-400 transition-colors">
              Delete GLP-1 data
            </button>
          )}
        </div>
      )}
    </Item>
  )
}
