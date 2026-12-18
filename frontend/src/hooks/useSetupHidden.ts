import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { usePreferences, useUpdatePreferences } from './useTides'

export const SETUP_HIDDEN_KEY = 'setup.hidden'
const LEGACY_KEY = 'hh.setup-hidden'

/**
 * Whether the "Get set up" module is hidden (HUD-294). Stored per person on
 * the server (the `setup.hidden` preference), so hiding it on the phone hides
 * it on the web; Settings → Dashboard brings it back. The third value is
 * false until the preferences have loaded, so nothing flashes.
 */
export function useSetupHidden(): [boolean, (v: boolean) => void, boolean] {
  const prefs = usePreferences()
  const update = useUpdatePreferences()
  const qc = useQueryClient()
  const hidden = prefs.data?.[SETUP_HIDDEN_KEY] === true
  // Hiding used to be kept in this browser (hh.setup-hidden): carry it to the
  // server once, so nobody who hid it before gets it back.
  const loaded = !!prefs.data || prefs.isError
  useEffect(() => {
    if (!prefs.data || prefs.data[SETUP_HIDDEN_KEY] === true) return
    try {
      if (localStorage.getItem(LEGACY_KEY) !== '1') return
      localStorage.removeItem(LEGACY_KEY)
    } catch { return }
    qc.setQueryData<Record<string, unknown>>(['preferences'], old => ({ ...(old ?? {}), [SETUP_HIDDEN_KEY]: true }))
    update.mutate({ [SETUP_HIDDEN_KEY]: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefs.data])

  const set = (v: boolean) => {
    // At once: the module shouldn't sit there until the save comes back.
    qc.setQueryData<Record<string, unknown>>(['preferences'], old => ({ ...(old ?? {}), [SETUP_HIDDEN_KEY]: v }))
    update.mutate({ [SETUP_HIDDEN_KEY]: v })
  }
  return [hidden, set, loaded]
}

/** Synchronous local-storage check for returning browsers where onboarding is
 *  already known complete so Dashboard avoids waiting on SetupChecklist. */
export function isSetupKnownCompleteLocally(): boolean {
  try {
    if (localStorage.getItem('hh.setup-completed') === '1') return true
    const raw = localStorage.getItem('hh.setup-steps')
    if (!raw) return false
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed) || parsed.length === 0) return false
    const req = parsed.filter((s: { optional?: boolean }) => !s.optional)
    return req.length > 0 && req.every((s: { state?: string }) => s.state === 'done')
  } catch {
    return false
  }
}
