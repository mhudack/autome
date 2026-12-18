import { ItemHead } from './SettingsKit'
import { ACTION_PILL_CLS } from '../common/controls'
import { useEffect, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'

interface HRZone {
  zone: number
  name: string
  pct_min?: number | null
  pct_max?: number | null
  min_bpm: number
  max_bpm: number
}

interface HRZonesResponse {
  max_hr: number | null
  hr_zones: HRZone[]
  zone2_weekly_goal_minutes: number
}

/**
 * The heart-rate zone table, editable.
 *
 * Boundaries are stored, not derived. They start as the standard %HRmax split
 * against a max of 195, but a lactate test or a coach's numbers won't land on
 * round percentages — so changing max HR deliberately leaves the bpm bounds
 * alone rather than silently recomputing them over the top.
 */
export function HRZonesSection() {
  const qc = useQueryClient()
  const { data, isLoading } = useQuery({
    queryKey: ['hr-zones'],
    queryFn: () => api.get<HRZonesResponse>('/api/oura/hr-zones'),
  })

  const [maxHr, setMaxHr] = useState('')
  const [goal, setGoal] = useState('')
  const [zones, setZones] = useState<HRZone[]>([])

  useEffect(() => {
    if (!data) return
    setMaxHr(data.max_hr != null ? String(data.max_hr) : '')
    setGoal(String(data.zone2_weekly_goal_minutes ?? 180))
    setZones(data.hr_zones ?? [])
  }, [data])

  const save = useMutation({
    mutationFn: () =>
      api.put('/api/oura/hr-zones', {
        max_hr: maxHr ? Number(maxHr) : undefined,
        zone2_weekly_goal_minutes: goal ? Number(goal) : undefined,
        hr_zones: zones,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['hr-zones'] })
      // The zone-2 charts read these bounds, so they have to refetch too.
      qc.invalidateQueries({ queryKey: ['oura-zone2'] })
    },
  })

  const setBound = (idx: number, key: 'min_bpm' | 'max_bpm', value: string) => {
    setZones((z) => z.map((row, i) => (i === idx ? { ...row, [key]: Number(value) || 0 } : row)))
  }

  const cell =
    'w-14 bg-transparent border-b border-neutral-200 dark:border-neutral-800 text-[11px] tabular-nums text-neutral-900 dark:text-white focus:outline-none focus:border-neutral-900 dark:focus:border-white'

  return (
    <div className="space-y-4">
      <ItemHead
        title="Heart rate zones"
        desc="Bounds are kept exactly as entered; changing max HR doesn't rewrite them."
        action={
          <button onClick={() => save.mutate()} disabled={save.isPending} className={ACTION_PILL_CLS + ' disabled:opacity-50'}>
            {save.isPending ? 'Saving' : 'Save'}
          </button>
        }
      />

      {isLoading ? (
        <p className="text-sm text-neutral-400">Loading…</p>
      ) : (
        <>
          <div className="flex flex-wrap gap-6">
            <label className="block">
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                Max HR
              </span>
              <input
                value={maxHr}
                onChange={(e) => setMaxHr(e.target.value)}
                inputMode="numeric"
                className={`mt-1 block ${cell}`}
              />
            </label>
            <label className="block">
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                Zone 2+ goal (min/week)
              </span>
              <input
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                inputMode="numeric"
                className={`mt-1 block ${cell}`}
              />
            </label>
          </div>

          <div className="divide-y divide-neutral-100 dark:divide-neutral-800 border-t border-neutral-100 dark:border-neutral-800">
            {zones.map((z, i) => (
              <div key={z.zone} className="flex items-baseline gap-3 py-2">
                <span className="w-6 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  Z{z.zone}
                </span>
                <span className="flex-1 min-w-0 text-sm text-neutral-900 dark:text-white truncate">
                  {z.name}
                </span>
                {z.pct_min != null && (
                  <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-600 hidden sm:inline">
                    {z.pct_min}–{z.pct_max}%
                  </span>
                )}
                <input
                  value={z.min_bpm}
                  onChange={(e) => setBound(i, 'min_bpm', e.target.value)}
                  inputMode="numeric"
                  className={cell}
                  aria-label={`Zone ${z.zone} lower bound`}
                />
                <span className="text-[10px] text-neutral-400">–</span>
                <input
                  value={z.max_bpm}
                  onChange={(e) => setBound(i, 'max_bpm', e.target.value)}
                  inputMode="numeric"
                  className={cell}
                  aria-label={`Zone ${z.zone} upper bound`}
                />
                <span className="text-[10px] text-neutral-400 dark:text-neutral-600">bpm</span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
