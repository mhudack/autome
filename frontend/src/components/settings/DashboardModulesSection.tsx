import { Item, ItemHead, SMALL_BTN_CLS } from './SettingsKit'
import { Switch } from '../common/Switch'
import { useDashboardLayout } from '../../hooks/useDashboardLayout'
import { usePreferences } from '../../hooks/useTides'
import { useGlp1Enabled } from '../../hooks/useGlp1'
import { useGratitudeEnabled } from '../../hooks/useGratitude'
import { useHabitsEnabled } from '../../hooks/useHabits'
import { useGenomeConnect } from '../../hooks/useGenomeConnect'
import { useFeatures } from '../../hooks/useFeatures'
import { layoutSummary, moduleLabel, moveModule, setHidden, type ModuleId } from '../../lib/dashboardLayout'

/**
 * Settings → Dashboard → Cards (HUD-413): which modules the dashboard
 * shows, and in what order. Stored per person, on the server. A module that
 * can't appear yet (GLP-1 while it's off, Body DNA without a genome) isn't
 * listed; it keeps its place and its hidden state for when it can.
 */
export function DashboardModulesSection() {
  const { layout, editable, saveFailed, save } = useDashboardLayout()
  const prefs = usePreferences()
  const mikeOnly = !!useFeatures().data?.mike_only
  const glp1 = useGlp1Enabled() === true
  const gratitude = useGratitudeEnabled() === true
  const habits = useHabitsEnabled() !== false
  const genome = useGenomeConnect().data?.has_genome === true

  const applies: Partial<Record<ModuleId, boolean>> = {
    tides: mikeOnly && prefs.data?.['tides.enabled'] === true,
    glp1,
    gratitude,
    habits,
    body_dna: genome,
  }
  const listed = layout.order.filter(id => applies[id] !== false)
  const listedSet = new Set(listed)
  // What differs from the default, among the rows on screen; Reset shows
  // only when there's something here to undo.
  const summary = layoutSummary(layout, listed)

  return (
    <Item>
      <ItemHead
        title="Cards"
        desc={editable ? summary ?? undefined : undefined}
        action={editable && summary && (
          <button type="button" className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`} onClick={() => save(null)}>
            Reset
          </button>
        )}
      />
      {/* Live only once the stored layout is here: on a load error the
          default stands in, and a tap would save it over theirs. */}
      {!editable ? (
        <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">
          {prefs.isError ? (
            <>Couldn't load.{' '}
              <button type="button" onClick={() => prefs.refetch()}
                className="underline underline-offset-2 hover:text-neutral-900 dark:hover:text-white">Retry</button>
            </>
          ) : 'Loading…'}
        </p>
      ) : (
        <ul className="mt-3 divide-y divide-neutral-100 dark:divide-neutral-800">
          {listed.map((id, i) => {
            const label = moduleLabel(id)
            const shown = !layout.hidden.includes(id)
            return (
              <li key={id} className="flex items-center gap-1 py-1.5">
                <span className={`flex-1 min-w-0 text-sm ${shown
                  ? 'text-neutral-900 dark:text-white'
                  : 'text-neutral-400 dark:text-neutral-500'}`}>
                  {label}
                </span>
                <MoveButton dir={-1} label={`Move ${label} up`} disabled={i === 0}
                  onClick={() => save({ ...layout, order: moveModule(layout.order, id, -1, listedSet) })} />
                <MoveButton dir={1} label={`Move ${label} down`} disabled={i === listed.length - 1}
                  onClick={() => save({ ...layout, order: moveModule(layout.order, id, 1, listedSet) })} />
                <span className="ml-2">
                  <Switch checked={shown} label={`Show ${label}`}
                    onChange={on => save(setHidden(layout, id, !on))} />
                </span>
              </li>
            )
          })}
        </ul>
      )}
      {editable && saveFailed && (
        <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">Couldn't save. Try again.</p>
      )}
    </Item>
  )
}

/** A chevron with a 44px touch target, muted until hovered. */
function MoveButton({ dir, label, disabled, onClick }: {
  dir: -1 | 1; label: string; disabled: boolean; onClick: () => void
}) {
  return (
    <button type="button" aria-label={label} title={label} disabled={disabled} onClick={onClick}
      className="h-11 w-11 -my-1.5 flex items-center justify-center rounded-full text-neutral-500 dark:text-neutral-400
        hover:text-neutral-900 dark:hover:text-white disabled:opacity-25 disabled:hover:text-neutral-500 transition-colors">
      <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d={dir < 0 ? 'M5 15l7-7 7 7' : 'M19 9l-7 7-7-7'} />
      </svg>
    </button>
  )
}
