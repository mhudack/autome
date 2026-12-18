import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Item, ItemHead } from './SettingsKit'
import { togglePillCls } from '../common/controls'
import { api } from '../../lib/api'
import { usePreferences } from '../../hooks/useTides'
import { UNIT_CHOICES, UNIT_KEYS, unitsFromPrefs, type UnitType } from '../../lib/units'

/**
 * Settings → Units (HUD-425): one row per type, each a one-of-N of pills,
 * saved on tap. The server resolves each key (stored, or the regional
 * default), so the selected pill is always the unit the app is drawing in.
 * The pills stay disabled until the stored values load, so a tap can't save
 * over a value nobody has seen.
 */

const ROWS: { type: UnitType; title: string; desc: string }[] = [
  { type: 'body_weight', title: 'Body weight', desc: 'Scale weight, body composition and goals.' },
  { type: 'lifting', title: 'Lifting', desc: 'Loads, estimated 1RM and volume.' },
  { type: 'temperature', title: 'Temperature', desc: 'Weather and ring temperature.' },
  { type: 'distance', title: 'Distance', desc: 'Workouts, pace and elevation.' },
  { type: 'height', title: 'Height', desc: 'Your height in Health History.' },
  { type: 'labs', title: 'Labs', desc: 'Trend charts: SI as stored, or US conventional (mg/dL, %).' },
]

const LABEL: Record<string, string> = {
  kg: 'kg', lb: 'lb', st: 'st', c: '°C', f: '°F', km: 'km', mi: 'mi', cm: 'cm', ftin: 'ft in', si: 'SI', us: 'US',
}

type Prefs = Record<string, unknown> | undefined

export function UnitsSection() {
  const prefs = usePreferences()
  const qc = useQueryClient()
  const save = useMutation({
    mutationFn: (values: Record<string, string>) => api.put('/api/preferences', { values }),
    // The pill moves at once; a failed save puts it back.
    onMutate: async (values: Record<string, string>) => {
      await qc.cancelQueries({ queryKey: ['preferences'] })
      const prev = qc.getQueryData<Prefs>(['preferences'])
      qc.setQueryData<Prefs>(['preferences'], old => (old ? { ...old, ...values } : old))
      return { prev }
    },
    onError: (_e, _v, ctx) => { if (ctx) qc.setQueryData(['preferences'], ctx.prev) },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['preferences'] })
      // Blood-test series come back in the chosen unit (HUD-123).
      qc.invalidateQueries({ queryKey: ['blood-test-trends'] })
    },
  })
  const loaded = !!prefs.data
  const units = unitsFromPrefs(prefs.data)

  if (prefs.isError) {
    return (
      <Item>
        <ItemHead title="Units" desc={
          <>Couldn't load.{' '}
            <button type="button" onClick={() => prefs.refetch()} className="underline decoration-dotted underline-offset-2">Retry</button>
          </>
        } />
      </Item>
    )
  }

  return (
    <>
      {ROWS.map(row => (
        <Item key={row.type}>
          <ItemHead
            title={row.title}
            desc={row.desc}
            action={
              <div className="flex gap-1.5" role="radiogroup" aria-label={row.title}>
                {(UNIT_CHOICES[row.type] as readonly string[]).map(choice => {
                  const on = loaded && units[row.type] === choice
                  return (
                    <button key={choice} type="button" role="radio" aria-checked={on}
                      className={`${togglePillCls(on)} min-h-[44px] sm:min-h-0 normal-case`}
                      disabled={!loaded}
                      onClick={() => { if (!on) save.mutate({ [UNIT_KEYS[row.type]]: choice }) }}>
                      {LABEL[choice] ?? choice}
                    </button>
                  )
                })}
              </div>
            }
          />
        </Item>
      ))}
      {save.isError && (
        <Item><p className="text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p></Item>
      )}
    </>
  )
}
