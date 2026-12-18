import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../lib/api'
import { usePreferences } from './useTides'
import {
  glp1SetupAnswer,
  glp1SetupQuestionShown,
  GLP1_REGION_KEY,
  isGlp1Region,
  type DoseStatus,
  type DoseGrid,
  type Glp1Dose,
  type Glp1Levels,
  type LevelCurve,
  type LevelStrip,
  type Glp1Drug,
  type Glp1NextDose,
  type Glp1Region,
  type Glp1Regimen,
  type Glp1Route,
  type Glp1Schedule,
  type ProteinFloor,
  type SeriesMarker,
  type SeriesSymptom,
} from '../lib/glp1'

/**
 * GLP-1 tracking (HUD-140). Every route 404s while `glp1.enabled` is off, so
 * a confirmed 404 means "off" and nothing is drawn; any other failure is a
 * failure, and says so.
 *
 * No analytics anywhere in this file or the screens that use it: no event,
 * and /glp1 is never recorded as a page (lib/analytics drops it).
 */

import { GLP1_PREF_KEY, GLP1_PATH, useGlp1Enabled } from './useGlp1Enabled'
export { GLP1_PREF_KEY, GLP1_PATH, useGlp1Enabled }

// Shapes: docs/plans/hud-140-api.md. Every field is treated as possibly
// null; lists default to empty.

export interface Glp1Symptom {
  local_date: string
  symptom: string
  severity: number
}

export interface Glp1Context {
  insulin_or_sulfonylurea?: boolean | null
  /** The planned procedure's date; null when there is none. */
  procedure_date?: string | null
}

export interface Glp1Prompt {
  id: string
  text?: string | null
  until?: string | null
}

export interface Glp1PastSite {
  site: string
  local_date: string
}

export interface Glp1State {
  regimens: Glp1Regimen[]
  next_doses: Glp1NextDose[]
  doses: Glp1Dose[]
  symptoms: Glp1Symptom[]
  context: Glp1Context | null
  prompts: Glp1Prompt[]
  /** The last 8 injections with a site, newest first. */
  past_sites: Glp1PastSite[]
  /** The server's "today" for this person. */
  today: string | null
}

export interface Glp1Catalog {
  drugs: Glp1Drug[]
  /** HUD-146: the person's region, and where it came from: their own
   *  choice, their primary address, or the US default. */
  region?: Glp1Region | null
  region_source?: 'preference' | 'address' | 'default' | null
}

export interface Glp1SeriesDay {
  date: string
  calories?: number | null
  protein_g?: number | null
  alcohol_drinks?: number | null
  weight_kg?: number | null
  fat_mass_kg?: number | null
  fat_free_mass_kg?: number | null
  /** That day's own fat-free-mass readings, not the 7-day mean. */
  fat_free_mass_day_kg?: number | null
  resting_hr?: number | null
  /** That night's HRV in ms, from the range's one `hrv_source`. */
  hrv_ms?: number | null
  protein_g_per_kg?: number | null
  /** 1.2 g/kg of that day's 7-day mean weight; null without a weight. */
  floor_g?: number | null
  under_floor?: boolean | null
}

export interface Glp1Period {
  regimen_id: number
  label?: string | null
  dose_mg?: number | null
  started_on: string
  ended_on?: string | null
  days?: number | null
  /** Days with food logged, weight or not. */
  days_logged?: number | null
  /** Days with both food and a weight: the average and the under-floor
   *  count use only these. */
  days_averaged?: number | null
  avg_protein_g_per_kg?: number | null
  days_under_floor?: number | null
  days_no_food?: number | null
  days_no_weight?: number | null
  /** HUD-145: the 7-day mean weight on the period's first and last day with
   *  one, and the share of that change that is fat mass. All null without
   *  two different weigh-ins; the share is null without a body-fat reading
   *  at both ends. */
  weight_from?: string | null
  weight_to?: string | null
  weight_start_kg?: number | null
  weight_end_kg?: number | null
  weight_change_kg?: number | null
  weight_days?: number | null
  fat_mass_change_kg?: number | null
  fat_share_pct?: number | null
  body_source?: string | null
}

export interface Glp1Lab {
  date: string
  name: string
  /** The registry's id (hba1c, glucose, ldl_cholesterol, triglycerides, alt). */
  canonical_id?: string | null
  value: number | string | null
  unit?: string | null
  /** The lab's own printed range; a bound it didn't print is null. */
  reference_low?: number | null
  reference_high?: number | null
  range_comparator?: string | null
}

/** HbA1c across the first dose: the latest result on or before it, and the
 *  latest after. Never drawn against dose timing (it reflects ~3 months). */
export interface Glp1Hba1c {
  first_dose: string
  before: Glp1Lab | null
  after: Glp1Lab | null
}

export interface Glp1Series {
  from: string
  to: string
  days: Glp1SeriesDay[]
  floor: ProteinFloor | null
  markers: SeriesMarker[]
  injection_days: { date: string; regimen_id?: number | null }[]
  periods: Glp1Period[]
  labs: Glp1Lab[]
  hba1c: Glp1Hba1c | null
  /** `oura`, `apple_health` or null: the one source of every `hrv_ms`. */
  hrvSource: string | null
  /** Side-effect entries in range. A day with no entry isn't here. */
  symptoms: SeriesSymptom[]
}

/** Whether the person has GLP-1 tracking on. Undefined while loading, false
 *  if preferences can't be read: hidden is the safe side. */
function isNotFound(e: unknown): boolean {
  return e instanceof ApiRequestError && e.status === 404
}

/** Null on a confirmed 404 (tracking is off); throws on anything else. */
async function getOrNull<T>(url: string): Promise<T | null> {
  try {
    return await api.get<T>(url)
  } catch (e) {
    if (isNotFound(e)) return null
    throw e
  }
}

const list = <T,>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : [])

function normalizeState(raw: Partial<Glp1State> | null): Glp1State | null {
  if (!raw) return null
  return {
    regimens: list(raw.regimens),
    next_doses: list(raw.next_doses),
    doses: list(raw.doses),
    symptoms: list(raw.symptoms),
    context: raw.context ?? null,
    prompts: list(raw.prompts),
    past_sites: list(raw.past_sites),
    today: typeof raw.today === 'string' ? raw.today : null,
  }
}

export function useGlp1State(enabled: boolean | undefined) {
  return useQuery<Glp1State | null>({
    queryKey: ['glp1', 'state'],
    queryFn: async () => normalizeState(await getOrNull<Partial<Glp1State>>('/api/glp1')),
    enabled: enabled === true,
    retry: (n, e) => !isNotFound(e) && n < 2,
  })
}

export function useGlp1Catalog(enabled: boolean | undefined) {
  return useQuery<Glp1Catalog | null>({
    queryKey: ['glp1', 'catalog'],
    queryFn: async () => {
      const raw = await getOrNull<Partial<Glp1Catalog>>('/api/glp1/catalog')
      if (!raw) return null
      return {
        drugs: list(raw.drugs),
        region: isGlp1Region(raw.region) ? raw.region : null,
        region_source: raw.region_source ?? null,
      }
    },
    enabled: enabled === true,
    staleTime: 60 * 60_000,
  })
}

export function useGlp1Series(enabled: boolean | undefined, from: string, to: string) {
  return useQuery<Glp1Series | null>({
    queryKey: ['glp1', 'series', from, to],
    queryFn: async () => {
      const raw = await getOrNull<Partial<Glp1Series> & { from?: string; to?: string; hba1c?: Glp1Hba1c | null; protein_floor?: ProteinFloor | null; hrv_source?: string | null }>(
        `/api/glp1/series?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`)
      if (!raw) return null
      return {
        from: raw.from ?? from,
        to: raw.to ?? to,
        days: list(raw.days),
        floor: raw.protein_floor ?? null,
        markers: list(raw.markers),
        injection_days: list(raw.injection_days),
        periods: list(raw.periods),
        labs: list(raw.labs),
        hba1c: raw.hba1c ?? null,
        hrvSource: typeof raw.hrv_source === 'string' ? raw.hrv_source : null,
        symptoms: list(raw.symptoms),
      }
    },
    enabled: enabled === true,
  })
}

/** Symptoms and intake by day since the last dose (HUD-452). */
export function useGlp1DoseGrid(enabled: boolean | undefined, from: string, to: string) {
  return useQuery<DoseGrid | null>({
    queryKey: ['glp1', 'dose-grid', from, to],
    queryFn: async () => {
      const raw = await getOrNull<Partial<DoseGrid>>(
        `/api/glp1/dose-grid?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`)
      if (!raw) return null
      return {
        days: raw.days ?? 7,
        min_n: raw.min_n ?? 3,
        min_kcal: raw.min_kcal ?? 500,
        symptoms: list<DoseGrid['symptoms'][number]>(raw.symptoms).map(r => ({ ...r, cells: list(r.cells) })),
        calories: list(raw.calories),
        protein: list(raw.protein),
      }
    },
    enabled: !!enabled,
  })
}

/** The modeled level curves (HUD-147): one per drug, up to now. */
export function useGlp1Levels(enabled: boolean | undefined, from: string, to: string) {
  return useQuery<Glp1Levels | null>({
    queryKey: ['glp1', 'levels', from, to],
    queryFn: async () => {
      const raw = await getOrNull<Partial<Glp1Levels>>(
        `/api/glp1/levels?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`)
      if (!raw) return null
      return {
        from: String(raw.from ?? from),
        to: String(raw.to ?? to),
        now: String(raw.now ?? ''),
        curves: list<LevelCurve>(raw.curves).map(c => ({ ...c, points: list(c.points), missed_days: list(c.missed_days), dose_days: list(c.dose_days) })),
        strips: list<LevelStrip>(raw.strips).map(s => ({ ...s, missed_days: list(s.missed_days) })),
      }
    },
    enabled: enabled === true,
  })
}

/** Every GLP-1 query, after any write: the state, the series (doses and
 *  regimens are its markers) and the period counts all move together. */
function useInvalidateGlp1() {
  const qc = useQueryClient()
  return () => qc.invalidateQueries({ queryKey: ['glp1'] })
}

export interface NewRegimen {
  drug_id: string
  custom_name?: string | null
  route: Glp1Route
  dose_mg: number
  entered_units?: number | null
  concentration_mg_per_ml?: number | null
  schedule: Glp1Schedule
  interval_days?: number | null
  weekday?: number | null
  /** A dose change is just a new regimen of the same medicine: the server
   *  ends the open one the day before `started_on` and leaves its row
   *  otherwise unchanged. */
  started_on: string
}

export function useCreateRegimen() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: (body: NewRegimen) => api.post<Glp1Regimen>('/api/glp1/regimens', body),
    onSuccess: done,
  })
}

export function useEndRegimen() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: ({ id, ended_on }: { id: number; ended_on: string }) =>
      api.post(`/api/glp1/regimens/${id}/end`, { ended_on }),
    onSuccess: done,
  })
}

export function useDeleteRegimen() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: (id: number) => api.delete(`/api/glp1/regimens/${id}`),
    onSuccess: done,
  })
}

export interface NewDose {
  /** One per tap (G7): a retried or double-tapped save is the same dose. */
  client_id: string
  regimen_id: number
  status: DoseStatus
  /** Null for a missed dose. */
  taken_at: string | null
  tz: string
  /** Missed doses only; the server works it out from `taken_at` otherwise.
   *  The dose itself is copied from the regimen. */
  local_date: string | null
  site?: string | null
  note?: string | null
}

export function useLogDose() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: (body: NewDose) => api.post<Glp1Dose>('/api/glp1/doses', body),
    onSuccess: done,
  })
}

export function useDeleteDose() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: (id: number) => api.delete(`/api/glp1/doses/${id}`),
    onSuccess: done,
  })
}

export function useSaveSymptoms() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: ({ date, symptoms }: { date: string; symptoms: Record<string, number> }) =>
      api.put(`/api/glp1/symptoms/${date}`, { symptoms }),
    onSuccess: done,
  })
}

export function useSaveContext() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: (ctx: Glp1Context) => api.put('/api/glp1/context', ctx),
    onSuccess: done,
  })
}

export function useDeleteGlp1Data() {
  const done = useInvalidateGlp1()
  return useMutation({
    mutationFn: () => api.delete('/api/glp1'),
    onSuccess: done,
  })
}

/** The switch in Settings. Sends no analytics event (G4); turning it either
 *  way drops every cached GLP-1 response, so nothing drawn under the old
 *  setting survives it. */
export function useSetGlp1Enabled() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (on: boolean) => api.put('/api/preferences', { values: { [GLP1_PREF_KEY]: on } }),
    onSuccess: () => {
      qc.removeQueries({ queryKey: ['glp1'] })
      return qc.invalidateQueries({ queryKey: ['preferences'] })
    },
  })
}

/** The region whose labels the dose checks use (HUD-146). Every GLP-1
 *  query is refetched after: the catalog's steps, the regimens' warnings and
 *  missed-dose rules all follow it. */
export function useSetGlp1Region() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (region: Glp1Region) => api.put('/api/preferences', { values: { [GLP1_REGION_KEY]: region } }),
    onSuccess: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['glp1'] }),
      qc.invalidateQueries({ queryKey: ['preferences'] }),
    ]),
  })
}

/** The setup checklist's question (HUD-143): one PUT that records the
 *  answer, and on yes turns tracking on. Then the same refresh as the
 *  Settings switch, so the dashboard card and nav item appear without a
 *  reload and the question leaves the checklist. */
export function useAnswerGlp1Setup() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (yes: boolean) => api.put('/api/preferences', { values: glp1SetupAnswer(yes) }),
    onSuccess: () => {
      qc.removeQueries({ queryKey: ['glp1'] })
      return qc.invalidateQueries({ queryKey: ['preferences'] })
    },
  })
}

/** Whether the setup checklist asks the question; undefined while loading. */
export function useGlp1SetupQuestionShown(): boolean | undefined {
  const prefs = usePreferences()
  return glp1SetupQuestionShown(prefs.data, prefs.isError)
}

/** A fresh id for one save. */
export function newClientId(): string {
  try {
    if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  } catch { /* older WebKit */ }
  const hex = (n: number) => Array.from({ length: n }, () => Math.floor(Math.random() * 16).toString(16)).join('')
  return `${hex(8)}-${hex(4)}-4${hex(3)}-a${hex(3)}-${hex(12)}`
}
