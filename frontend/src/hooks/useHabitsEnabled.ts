import { usePreferences } from './useTides'

/** Lightweight Habits feature-flag hook kept free of lib/habits.ts (~15 kB)
 *  so Layout / AppRoutes don't pull habit streak math into every page. */
export const HABITS_PREF_KEY = 'habits.enabled'
export const HABITS_PATH = '/habits'

/** Undefined while preferences load, so a card or route can wait; true when
 *  they can't be read (Habits is on unless turned off). */
export function useHabitsEnabled(): boolean | undefined {
  const prefs = usePreferences()
  if (prefs.isError) return true
  if (!prefs.data) return undefined
  return prefs.data[HABITS_PREF_KEY] !== false
}
