import { useEffect } from 'react'
import { usePreferences } from './useTides'
import { METRIC_UNITS, unitsFromPrefs, UNIT_CHOICES, UNITS_DEVICE_COPY, type Units, type UnitType } from '../lib/units'

/**
 * The person's display units (HUD-425), from GET /api/preferences, which
 * always returns each `units.*` key resolved (stored, or the regional
 * default), so nothing here works a default out.
 *
 * Until the preferences load: the units this device saw last, so someone on
 * pounds doesn't watch a page draw in kilograms and then redraw; on a first
 * visit, metric. The copy on the device is a convenience only, overwritten by
 * every answer and never sent anywhere.
 */

const DEVICE_COPY = UNITS_DEVICE_COPY

export function lastSeen(): Units | null {
  try {
    const raw = localStorage.getItem(DEVICE_COPY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<Record<UnitType, unknown>>
    const out = { ...METRIC_UNITS }
    for (const t of Object.keys(UNIT_CHOICES) as UnitType[]) {
      if ((UNIT_CHOICES[t] as readonly unknown[]).includes(parsed[t])) (out as Record<UnitType, unknown>)[t] = parsed[t]
    }
    return out
  } catch {
    return null
  }
}

export function remember(u: Units) {
  try { localStorage.setItem(DEVICE_COPY, JSON.stringify(u)) } catch { /* not kept */ }
}

export function useUnits(): Units & { ready: boolean } {
  const prefs = usePreferences()
  const units = prefs.data ? unitsFromPrefs(prefs.data) : (lastSeen() ?? METRIC_UNITS)
  const key = prefs.data ? JSON.stringify(units) : null
  useEffect(() => {
    if (key) remember(JSON.parse(key) as Units)
  }, [key])
  return { ...units, ready: !!prefs.data || prefs.isError }
}
