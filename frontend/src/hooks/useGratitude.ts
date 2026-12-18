import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../lib/api'
import { usePreferences } from './useTides'
import {
  GRATITUDE_PREF_KEY,
  GRATITUDE_TIME_KEY,
  gratitudeTime,
  isGratitudeEnabled,
} from '../lib/gratitude'

/**
 * Gratitude journal (HUD-320). Every route 404s while `gratitude.enabled` is
 * off, so a confirmed 404 means "off" and nothing is drawn; any other failure
 * is a failure, and says so.
 *
 * No analytics anywhere in this file or the screens that use it: no event,
 * and /gratitude is never recorded as a page (lib/analytics drops it).
 */

export { GRATITUDE_PATH } from '../lib/gratitude'

export interface GratitudeEntry {
  date: string
  items: string[]
}

export interface GratitudeToday {
  date: string
  entry: GratitudeEntry | null
  time?: string | null
}

export interface GratitudeHistory {
  entries: GratitudeEntry[]
}

/** Undefined while loading, false if preferences can't be read. */
export function useGratitudeEnabled(): boolean | undefined {
  const prefs = usePreferences()
  if (prefs.isError) return false
  if (!prefs.data) return undefined
  return isGratitudeEnabled(prefs.data)
}

/** The prompt time from preferences. */
export function useGratitudeTime(): string {
  const prefs = usePreferences()
  return gratitudeTime(prefs.data)
}

/** Null on a confirmed 404 (journal is off); throws on anything else. */
async function getOrNull<T>(url: string): Promise<T | null> {
  try {
    return await api.get<T>(url)
  } catch (e) {
    if (e instanceof ApiRequestError && e.status === 404) return null
    throw e
  }
}

export function useGratitudeToday(enabled: boolean | undefined) {
  return useQuery({
    queryKey: ['gratitude', 'today'],
    queryFn: () => getOrNull<GratitudeToday>('/api/gratitude/today'),
    enabled: enabled === true,
  })
}

export const GRATITUDE_PAGE = 60

/** History, newest first, paged by `before` = the oldest date loaded. */
export function useGratitudeHistory(enabled: boolean | undefined) {
  return useInfiniteQuery({
    queryKey: ['gratitude', 'history'],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      getOrNull<GratitudeHistory>(
        `/api/gratitude/history?limit=${GRATITUDE_PAGE}${pageParam ? `&before=${pageParam}` : ''}`),
    getNextPageParam: last => {
      const e = last?.entries ?? []
      return e.length >= GRATITUDE_PAGE ? e[e.length - 1].date : undefined
    },
    enabled: enabled === true,
  })
}

export function useSaveGratitude() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ date, items }: { date: string; items: string[] }) =>
      api.put<GratitudeEntry>(`/api/gratitude/${date}`, { items }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['gratitude'] }),
  })
}

export function useSetGratitudeEnabled() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (on: boolean) => api.put('/api/preferences', { values: { [GRATITUDE_PREF_KEY]: on } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['preferences'] }),
  })
}

export function useSetGratitudeTime() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (time: string) => api.put('/api/preferences', { values: { [GRATITUDE_TIME_KEY]: time } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['preferences'] }),
  })
}
