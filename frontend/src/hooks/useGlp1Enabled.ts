import { usePreferences } from './useTides'

/** Lightweight GLP-1 feature-flag hook kept free of lib/glp1.ts (~40 kB)
 *  so Layout / AppRoutes don't pull the full GLP-1 PK model into every page. */
export const GLP1_PREF_KEY = 'glp1.enabled'
export const GLP1_PATH = '/glp1'

export function useGlp1Enabled(): boolean | undefined {
  const prefs = usePreferences()
  if (prefs.isError) return false
  if (!prefs.data) return undefined
  return prefs.data[GLP1_PREF_KEY] === true
}
