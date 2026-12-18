import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { usePreferences } from './useTides'
import { clearPersistedQueryCache } from '../lib/queryCachePersist'

/** HUD-66: whether the person has chosen to see their APOE result.
 *  `ask` until they choose. The server enforces it on every path; this only
 *  decides which screen to draw, and never works out a result itself. */
export type ApoeDisclosure = 'ask' | 'show' | 'hide'

export const APOE_PREF_KEY = 'genome.apoe_disclosure'
export const APOE_SETTINGS_PATH = '/settings#genome'

export function useApoePreference() {
  const prefs = usePreferences()
  const raw = prefs.data?.[APOE_PREF_KEY]
  const value: ApoeDisclosure | undefined = prefs.data
    ? (raw === 'show' || raw === 'hide' ? raw : 'ask')
    : undefined
  return { value, isLoading: prefs.isLoading }
}

export function useSetApoePreference() {
  return useMutation(apoeChoiceMutation(useQueryClient()))
}

async function saveApoeChoice(value: ApoeDisclosure) {
  const res = await fetch('/api/preferences', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ values: { [APOE_PREF_KEY]: value } }),
  })
  if (!res.ok) throw new Error('Failed to save preference')
  return res.json()
}

type Prefs = Record<string, unknown> | undefined

/** Every query but the preferences themselves. Any answer can carry APOE or
 *  something built on it (genome routes, insights, variant and gene pages,
 *  search, health actions, the wiki, support references…); a list of keys
 *  missed some twice, so there is no list. */
const notPreferences = { predicate: (q: { queryKey: readonly unknown[] }) => q.queryKey[0] !== 'preferences' }

function setChoice(qc: QueryClient, value: ApoeDisclosure) {
  qc.setQueryData<Prefs>(['preferences'], (old) => (old ? { ...old, [APOE_PREF_KEY]: value } : old))
}

/**
 * The save (HUD-367 review). Hiding is consent withdrawn, so it takes effect
 * before the request goes out: the preference cache says "hide" and every
 * cached answer is emptied in place (components on screen show their
 * loading state) without refetching yet, since the server would still answer
 * under "show". When the save settles, what's on screen refetches; if it
 * failed, the preference goes back to what it was. Showing, or the choice
 * being reset, waits for the save: nothing is revealed before the server
 * agrees.
 */
export function apoeChoiceMutation(qc: QueryClient) {
  return {
    mutationFn: saveApoeChoice,
    onMutate: async (value: ApoeDisclosure) => {
      if (value !== 'hide') return { prev: undefined as Prefs, early: false }
      const prev = qc.getQueryData<Prefs>(['preferences'])
      setChoice(qc, value)
      void clearPersistedQueryCache()
      await qc.cancelQueries(notPreferences)
      qc.getQueryCache().findAll(notPreferences).forEach((q) => q.reset())
      return { prev, early: true }
    },
    onError: (_e: Error, _value: ApoeDisclosure, ctx?: { prev: Prefs; early: boolean }) => {
      if (ctx?.early) qc.setQueryData(['preferences'], ctx.prev)
    },
    onSuccess: async (_data: unknown, value: ApoeDisclosure, ctx?: { prev: Prefs; early: boolean }) => {
      if (!ctx?.early) await forgetGenomeAnswers(qc, value)
    },
    onSettled: async (_d: unknown, _e: Error | null, _v: ApoeDisclosure, ctx?: { prev: Prefs; early: boolean }) => {
      if (ctx?.early) {
        await qc.refetchQueries({ type: 'active', ...notPreferences })
        await qc.invalidateQueries({ queryKey: ['preferences'] })
      }
    },
  }
}

/**
 * After a saved choice: nothing built under the old one may be drawn again.
 * The preference cache takes the new value at once, then every other query
 * is reset: its data emptied in place, the components on screen told (they
 * show their loading state) and the active ones refetched. An invalidated
 * query would keep drawing its old answer until the refetch landed, and for
 * good if it failed. Preference changes are rare, so a full refetch is cheap.
 */
export async function forgetGenomeAnswers(qc: QueryClient, value: ApoeDisclosure) {
  setChoice(qc, value)
  void clearPersistedQueryCache()
  await qc.resetQueries(notPreferences).catch(() => { /* a failed refetch stays empty */ })
}

/** Whether a search query names APOE — from the text alone, never from
 *  what came back. Mirrors backend disclosure.names_apoe. */
export function namesApoe(q: string): boolean {
  return /\bapo\s?e(?:[234]|\b)|apolipoprotein\s+e\b|alzheimer|dementia|rs429358|rs7412|rs769449|rs2075650|rs4420638|rs1065853|rs6857|ε[234]|\be[234]\s?\/?\s?e[234]\b|epsilon\s*[234]/i
    .test(q.trim())
}
