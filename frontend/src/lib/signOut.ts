import { Preferences } from '@capacitor/preferences'
import { ACCOUNT_KEYS as WORKOUT_KEYS } from './healthSync'
import { ACCOUNT_KEYS as MOOD_KEYS } from './healthMood'
import { ACCOUNT_KEYS as NUTRITION_KEYS } from './healthNutrition'
import { ACCOUNT_KEYS as VITALS_KEYS } from './healthVitals'
import { UNITS_DEVICE_COPY } from './units'
import { clearPersistedQueryCache } from './queryCachePersist'
import { resetHabitToggleState } from './habits'

/** Browser storage that belongs to whoever was signed in. */
const LOCAL_KEYS = [
  'wiki_drafts_v1', // unsaved wiki text; Outliner re-sends leftovers under the next session
  'hh.setup-steps',
  'hh.dashboard-layout', // the last dashboard layout seen (HUD-413)
  UNITS_DEVICE_COPY, // the last display units seen (HUD-425)
]

/**
 * Forget the signed-in account's state on this device.
 *
 * On a shared phone the next person inherited all of it: the Apple Health
 * switches and cursors (so their Health data went into the previous
 * account and the previous account's food log into their Health), unsaved
 * wiki drafts, the setup checklist (tenancy audit, Oct 2026). Every step is
 * independent — one failing must not leave the rest behind.
 */
export async function forgetAccountState(): Promise<void> {
  for (const key of LOCAL_KEYS) {
    try { localStorage.removeItem(key) } catch { /* storage unavailable */ }
  }
  for (const key of [...WORKOUT_KEYS, ...MOOD_KEYS, ...NUTRITION_KEYS, ...VITALS_KEYS]) {
    try { await Preferences.remove({ key }) } catch { /* not native, or already gone */ }
  }
  resetHabitToggleState()
  await clearPersistedQueryCache()
}
