import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'

const API_BASE = '/api'

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`API error: ${response.status}`)
  }
  return response.json()
}

export interface BloodTestReport {
  id: number
  test_date: string
  lab_name: string | null
  filename: string | null
  biomarker_count: number
  /** 'rules' or 'ai'; null for reports from before it was recorded (HUD-28). */
  parser?: 'rules' | 'ai' | null
  /** Where `test_date` came from: the report itself, or the upload date
   *  standing in for one. Null for reports from before it was recorded. */
  date_source?: 'report' | 'upload' | null
  /** Results printed on the report that weren't stored (m163); null for older reports. */
  unread_count?: number | null
  /** When it was uploaded (HUD-78). Not in the list response yet: until it
   *  is, Add data's history sorts reports by test date and shows no
   *  import date for them. */
  created_at?: string | null
}

/** The provenance label an AI-read report carries wherever it's shown. */
export const AI_READ_LABEL = 'Read by AI'

/** When no usable test date was read and the upload date stands in for it. */
export const UPLOAD_DATE_LABEL = 'Upload date, not the test date'

/** What `POST /api/upload/blood-test` returns. Fields past `biomarkers_count`
 *  are newer than some servers, so every one of them may be missing. */
export interface BloodTestUploadResult {
  report_id: number
  test_date: string
  lab_name: string | null
  biomarkers_count: number
  flagged_count?: number | null
  /** Of flagged_count, the results the lab flagged abnormal or critical with
   *  no direction ('A'). Missing on older servers. */
  abnormal_count?: number | null
  /** The results the lab marked critical or panic, any direction. Also in
   *  flagged_count. Missing on older servers. */
  critical_count?: number | null
  parser?: 'rules' | 'ai' | null
  test_date_from_upload?: boolean | null
  date_source?: 'report' | 'upload' | null
  /** Rows read from the PDF that didn't make it into the record. On a
   *  partial report the names are empty and only the count is known. */
  dropped_count?: number | null
  dropped_names?: string[] | null
  /** The rule parser stored what it read and couldn't read the rest
   *  (`dropped_count` lines, no names). Missing on older servers. */
  partial?: boolean | null
  /** PhenoAge inputs this person still lacks after the upload, by canonical
   *  id, plus 'date_of_birth' when that is what's missing. Null when PhenoAge
   *  was computed or not attempted. */
  phenoage_missing?: string[] | null
  /** The same person, lab and collection date (or the same file) is
   *  already stored (HUD-78 Phase 0a); `report_id` is the earlier report
   *  and nothing new was saved. Missing on older servers. */
  duplicate?: boolean | null
}

/** The micro-label line for a report: AI_READ_LABEL and UPLOAD_DATE_LABEL,
 *  in that order, for whichever apply. Pass every source you have (the upload
 *  response and the stored report); either one saying so is enough. */
export function reportProvenanceLabels(
  ...sources: ({ parser?: string | null; date_source?: string | null; test_date_from_upload?: boolean | null; unread_count?: number | null } | null | undefined)[]
): string[] {
  const has = (f: (s: NonNullable<(typeof sources)[number]>) => boolean) => sources.some(s => s != null && f(s))
  const labels: string[] = []
  if (has(s => s.parser === 'ai')) labels.push(AI_READ_LABEL)
  if (has(s => s.date_source === 'upload' || s.test_date_from_upload === true)) labels.push(UPLOAD_DATE_LABEL)
  // Stored on the report (m163), so it outlives the upload screen: a result
  // missing from the report reads as not read, not as not tested.
  const unread = Math.max(0, ...sources.map(s => s?.unread_count ?? 0))
  if (unread > 0) labels.push(`${unread} not read`)
  return labels
}

/** H and L are the lab's direction; A is the lab's "Abnormal" or "Critical"
 * with no direction, which can't be called high or low. */
export type BloodFlag = 'H' | 'L' | 'A' | null

export function flagLabel(flag: Exclude<BloodFlag, null>): string {
  return flag === 'H' ? 'High' : flag === 'L' ? 'Low' : 'Abnormal'
}

/** "30 markers · 10 not read · 4 outside the lab's range · 2 abnormal · 1 of them critical".
 *  `flagged` counts every flag (the server's flagged_count); `abnormal` is
 *  how many of those are the lab's directionless 'A', which may be inside the
 *  range, so they're taken out of the out-of-range figure and shown on their
 *  own. `critical` is how many the lab marked critical or panic: a subset of
 *  `flagged` in any direction, so nothing is subtracted for it. Without
 *  `abnormal` or `critical` (an older server) the line is as it was. The
 *  not-read, abnormal and critical parts appear only when they're above zero. */
export function markerCountLine(
  total: number, dropped?: number | null, flagged?: number | null, abnormal?: number | null,
  critical?: number | null,
): string {
  const parts = [`${total} ${total === 1 ? 'marker' : 'markers'}`]
  if (dropped != null && dropped > 0) parts.push(`${dropped} not read`)
  const a = abnormal != null && abnormal > 0 ? abnormal : 0
  if (flagged != null) parts.push(`${Math.max(0, flagged - a)} outside the lab's range`)
  if (a > 0) parts.push(`${a} abnormal`)
  // "of them": critical results are inside the figures before it, and a
  // bare "1 critical" read as one more on top (product review, HUD-95).
  if (critical != null && critical > 0) parts.push(`${critical} of them critical`)
  return parts.join(' · ')
}

/** A result value for display: three significant figures, never fewer than
 *  its whole-number digits, trailing zeros dropped. A value converted to the
 *  canonical unit (4.1234 mmol/L) shows as 4.12; 145 stays
 *  145. The stored value is not changed. */
export function formatResultValue(v: number | null | undefined, comparator?: string | null): string {
  if (v == null || !Number.isFinite(v)) return '—'
  // A limit the lab printed ("<0.3") is shown as printed: as a bare number
  // it reads as a measured 0.3.
  const cmp = comparator === '<=' ? '≤' : comparator === '>=' ? '≥' : comparator === '<' || comparator === '>' ? comparator : ''
  if (v === 0) return `${cmp}0`
  const intDigits = Math.floor(Math.log10(Math.abs(v))) + 1
  return cmp + String(Number(v.toPrecision(Math.min(21, Math.max(3, intDigits)))))
}

/** Generic copy for a lab-report upload that failed in a way we can't name. */
export const UPLOAD_FAILED_TEXT = 'This PDF couldn\'t be read. Upload the original PDF from your lab\'s portal.'

/** Copy for each error code the upload endpoint sends, used only when the
 *  server's own `detail` (which is the real copy) is missing. Word for word
 *  the server's text (BLOOD_TEST_ERRORS in backend/routers/upload.py), so a
 *  missing detail reads the same as a present one;
 *  frontend/test_blood_upload_codes.py checks the two agree. */
const UPLOAD_CODE_FALLBACK: Record<string, string> = {
  results_unreadable: UPLOAD_FAILED_TEXT,
  too_many_results: 'This PDF has more results than one upload can take. Upload one report at a time.',
  busy: 'Another request is still running. Try this PDF again in a minute.',
  rate_limited: 'Too many uploads in the last hour. Try again later.',
  reader_unavailable: 'Reading reports isn\'t working right now. Try again in a few minutes.',
  ai_not_connected: 'This report needs Claude to read it. Connect Claude in Settings, then upload this PDF again.',
  too_large: 'This PDF is too large. Upload the lab report on its own.',
  too_complex: 'This PDF is too long or complex to read. Upload only the pages with your results.',
  not_a_pdf: 'This file isn\'t a PDF. Upload a PDF of your lab report.',
  nothing_found: 'This PDF couldn\'t be read. Upload the original PDF from your lab\'s portal.',
  upload_failed: 'This PDF couldn\'t be saved. Try again in a few minutes.',
}

/** The code a status implies when an older server sends no code. Only
 *  statuses with a single meaning on this endpoint; 400 and 422 cover
 *  several, so they fall through to the generic copy. */
const UPLOAD_STATUS_CODE: Record<number, string> = {
  409: 'ai_not_connected',
  429: 'busy',
  503: 'reader_unavailable',
}

/** What to tell the person when a lab-report upload fails. Keyed on the
 *  error's `code`, then its HTTP status, never on the wording. The server's
 *  `detail` is the copy whenever it sent a code with one, including a code
 *  this build doesn't know yet; a known code without a detail gets its
 *  fallback, and only a failure with no code at all (a network error, an
 *  older server) gets the generic copy. */
export function uploadFailureText(err: unknown): string {
  const e = err as { status?: unknown; code?: unknown; detail?: unknown } | null
  const sentCode = typeof e?.code === 'string' && e.code ? e.code : null
  const fromServer = sentCode && typeof e?.detail === 'string' ? e.detail.trim() : ''
  if (fromServer) return fromServer
  const status = typeof e?.status === 'number' ? e.status : null
  const code = sentCode ?? (status != null ? UPLOAD_STATUS_CODE[status] ?? null : null)
  return (code && UPLOAD_CODE_FALLBACK[code]) || UPLOAD_FAILED_TEXT
}

export interface BloodTestResult {
  id: number
  report_id: number
  test_date: string
  biomarker_name: string
  biomarker_category: string | null
  value: number | null
  value_text: string | null
  unit: string | null
  range_low: number | null
  range_high: number | null
  range_text: string | null
  /** '<', '<=', '>' or '>=' as the lab printed a one-sided range (HUD-134). */
  range_comparator?: string | null
  flag: BloodFlag
  /** '<', '<=', '>' or '>=' when the lab printed a limit, not a number. */
  value_comparator?: string | null
  /** The lab marked it critical or panic, whatever its flag. Missing on
   *  older servers. */
  critical?: boolean | null
}

export interface BiomarkerTrend {
  canonical_id?: string | null
  biomarker_name: string
  category: string | null
  unit: string | null
  /** Set when the series was stored as printed (its unit couldn't be
   *  trusted): the reason. Its name already carries the printed unit, or
   *  "(no unit)", so the unit isn't shown again beside it. */
  unresolved?: string | null
  data_points: {
    /** blood_test_results.id, for "Report a problem with this" (HUD-68).
     *  Missing on servers that don't send it; the link is then left out. */
    result_id?: number | null
    date: string
    value: number | null
    flag: BloodFlag
    range_low: number | null
    range_high: number | null
    /** '<', '<=', '>' or '>=' as the lab printed a one-sided range; absent
     *  or null when it didn't say (HUD-134). */
    range_comparator?: string | null
    /** The lab marked it critical or panic, whatever its flag. */
    critical?: boolean | null
  }[]
}

export interface BloodTestSummary {
  total_reports: number
  first_test: string
  last_test: string
  unique_biomarkers: number
  high_count: number
  low_count: number
  categories: { biomarker_category: string; count: number }[]
}

export function useBloodTestSummary() {
  return useQuery({
    queryKey: ['blood-test-summary'],
    queryFn: () => fetchJson<BloodTestSummary>(`${API_BASE}/blood/summary`),
  })
}

export function useBloodTestReports() {
  return useQuery({
    queryKey: ['blood-test-reports'],
    queryFn: () => fetchJson<{ reports: BloodTestReport[]; total: number }>(`${API_BASE}/blood/reports`),
  })
}

export function useBloodTestReport(reportId: number) {
  return useQuery({
    queryKey: ['blood-test-report', reportId],
    queryFn: () => fetchJson<{
      report: BloodTestReport
      results_by_category: Record<string, BloodTestResult[]>
      total_biomarkers: number
    }>(`${API_BASE}/blood/reports/${reportId}`),
    enabled: !!reportId,
  })
}

export function useBloodTestTrends(category?: string) {
  return useQuery({
    queryKey: ['blood-test-trends', category],
    queryFn: () => {
      const params = category ? `?category=${encodeURIComponent(category)}` : ''
      return fetchJson<BiomarkerTrend[]>(`${API_BASE}/blood/trends${params}`)
    },
  })
}

export function useBiomarkerTrend(biomarkerName: string) {
  return useQuery({
    queryKey: ['biomarker-trend', biomarkerName],
    queryFn: () => fetchJson<BiomarkerTrend>(`${API_BASE}/blood/trends/${encodeURIComponent(biomarkerName)}`),
    enabled: !!biomarkerName,
  })
}

export function useFlaggedResults() {
  return useQuery({
    queryKey: ['flagged-blood-results'],
    queryFn: () =>
      fetchJson<{
        flagged_results: BloodTestResult[]
        /** Each marker's most recent result, kept only if it is flagged. */
        current_flagged: (BloodTestResult & { lab_name: string | null })[]
        total: number
      }>(`${API_BASE}/blood/flagged`),
  })
}

export function useLatestBloodTest() {
  return useQuery({
    queryKey: ['latest-blood-test'],
    queryFn: () => fetchJson<{
      report: BloodTestReport | null
      results_by_category: Record<string, BloodTestResult[]>
      total: number
    }>(`${API_BASE}/blood/latest`),
  })
}

export function useBloodTestCategories() {
  return useQuery({
    queryKey: ['blood-test-categories'],
    queryFn: () => fetchJson<{ categories: { name: string; count: number }[] }>(`${API_BASE}/blood/categories`),
  })
}

export function useDeleteBloodTestReport() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (reportId: number) => {
      const response = await fetch(`${API_BASE}/blood/reports/${reportId}`, {
        method: 'DELETE',
      })
      if (!response.ok) {
        throw new Error(`API error: ${response.status}`)
      }
      return response.json()
    },
    onSuccess: () => {
      // Invalidate all blood test queries to refresh the data
      queryClient.invalidateQueries({ queryKey: ['blood-test-reports'] })
      queryClient.invalidateQueries({ queryKey: ['blood-test-summary'] })
      queryClient.invalidateQueries({ queryKey: ['blood-test-trends'] })
      queryClient.invalidateQueries({ queryKey: ['flagged-blood-results'] })
    },
  })
}
