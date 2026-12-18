import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

const API_BASE = '/api/mood'

export interface StateOfMindDaily {
  day: string // YYYY-MM-DD
  avg_valence: number // −1..+1
  count: number
}

/** Per-day mean valence of imported Apple Health "State of Mind" samples. */
export function useStateOfMindDaily(startDate?: string, endDate?: string) {
  const params = new URLSearchParams()
  if (startDate) params.set('start_date', startDate)
  if (endDate) params.set('end_date', endDate)
  const qs = params.toString()
  return useQuery({
    queryKey: ['state-of-mind-daily', startDate, endDate],
    queryFn: () =>
      api.get<StateOfMindDaily[]>(`${API_BASE}/state-of-mind/daily${qs ? `?${qs}` : ''}`),
  })
}

// PHQ-9 Types
export interface PHQ9Response {
  response_date: string
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  q6: number
  q7: number
  q8: number
  q9: number
  total_score: number
  created_at: string | null
}

export interface PHQ9Create {
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  q6: number
  q7: number
  q8: number
  q9: number
}

// GAD-7 Types
export interface GAD7Response {
  response_date: string
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  q6: number
  q7: number
  total_score: number
  created_at: string | null
}

export interface GAD7Create {
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  q6: number
  q7: number
}

// ASRM Types (Altman Self-Rating Mania Scale)
export interface ASRMResponse {
  response_date: string
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  total_score: number
  created_at: string | null
}

export interface ASRMCreate {
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
}

// SHAPS Types (Snaith-Hamilton Pleasure Scale)
export interface SHAPSResponse {
  response_date: string
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  q6: number
  q7: number
  q8: number
  q9: number
  q10: number
  q11: number
  q12: number
  q13: number
  q14: number
  total_score: number
  snaith_score: number
  created_at: string | null
}

export interface SHAPSCreate {
  q1: number
  q2: number
  q3: number
  q4: number
  q5: number
  q6: number
  q7: number
  q8: number
  q9: number
  q10: number
  q11: number
  q12: number
  q13: number
  q14: number
}

// Questionnaire metadata
export interface SeverityLevel {
  min: number
  max: number
  label: string
  color: string
}

export interface QuestionnaireMeta {
  name: string
  questions: string[]
  severity_levels: SeverityLevel[]
}

export interface ASRMItem {
  prompt: string
  options: string[]
}

export interface ASRMMeta {
  name: string
  items: ASRMItem[]
  severity_levels: SeverityLevel[]
}

export interface SHAPSMeta {
  name: string
  questions: string[]
  answer_labels: string[]
  severity_levels: SeverityLevel[]
  snaith_cutoff: number
}

// Summary
export interface MoodSummary {
  latest_phq9: PHQ9Response | null
  latest_gad7: GAD7Response | null
  latest_asrm: ASRMResponse | null
  latest_shaps: SHAPSResponse | null
  phq9_due: boolean
  gad7_due: boolean
  asrm_due: boolean
  shaps_due: boolean
  days_since_phq9: number | null
  days_since_gad7: number | null
  days_since_asrm: number | null
  days_since_shaps: number | null
}

// Answer options for PHQ-9 / GAD-7
export const ANSWER_OPTIONS = [
  { value: 0, label: 'Not at all' },
  { value: 1, label: 'Several days' },
  { value: 2, label: 'More than half the days' },
  { value: 3, label: 'Nearly every day' },
]

// SHAPS shared answer options (0=Strongly Agree → 3=Strongly Disagree)
export const SHAPS_ANSWER_OPTIONS = [
  { value: 0, label: 'Strongly Agree' },
  { value: 1, label: 'Agree' },
  { value: 2, label: 'Disagree' },
  { value: 3, label: 'Strongly Disagree' },
]

// Severity helpers
export function getPHQ9Severity(score: number): SeverityLevel {
  if (score <= 4) return { min: 0, max: 4, label: 'Minimal', color: 'green' }
  if (score <= 9) return { min: 5, max: 9, label: 'Mild', color: 'yellow' }
  if (score <= 14) return { min: 10, max: 14, label: 'Moderate', color: 'orange' }
  if (score <= 19) return { min: 15, max: 19, label: 'Moderately Severe', color: 'red' }
  return { min: 20, max: 27, label: 'Severe', color: 'red' }
}

export function getGAD7Severity(score: number): SeverityLevel {
  if (score <= 4) return { min: 0, max: 4, label: 'Minimal', color: 'green' }
  if (score <= 9) return { min: 5, max: 9, label: 'Mild', color: 'yellow' }
  if (score <= 14) return { min: 10, max: 14, label: 'Moderate', color: 'orange' }
  return { min: 15, max: 21, label: 'Severe', color: 'red' }
}

export function getASRMSeverity(score: number): SeverityLevel {
  if (score <= 5) return { min: 0, max: 5, label: 'Minimal', color: 'green' }
  if (score <= 11) return { min: 6, max: 11, label: 'Elevated', color: 'orange' }
  return { min: 12, max: 20, label: 'Marked', color: 'red' }
}

export function getSHAPSSeverity(score: number): SeverityLevel {
  if (score <= 7) return { min: 0, max: 7, label: 'Minimal', color: 'green' }
  if (score <= 15) return { min: 8, max: 15, label: 'Mild', color: 'yellow' }
  if (score <= 25) return { min: 16, max: 25, label: 'Moderate', color: 'orange' }
  return { min: 26, max: 42, label: 'Marked', color: 'red' }
}

export function getSeverityColor(color: string): string {
  switch (color) {
    case 'green': return 'text-green-600 dark:text-green-400'
    case 'yellow': return 'text-yellow-600 dark:text-yellow-400'
    case 'orange': return 'text-orange-600 dark:text-orange-400'
    case 'red': return 'text-red-600 dark:text-red-400'
    default: return 'text-neutral-600 dark:text-neutral-400'
  }
}

export function getSeverityBgColor(color: string): string {
  switch (color) {
    case 'green': return 'bg-green-100 dark:bg-green-900/30'
    case 'yellow': return 'bg-yellow-100 dark:bg-yellow-900/30'
    case 'orange': return 'bg-orange-100 dark:bg-orange-900/30'
    case 'red': return 'bg-red-100 dark:bg-red-900/30'
    default: return 'bg-neutral-100 dark:bg-neutral-800'
  }
}

// PHQ-9 Questions (hardcoded for offline use)
export const PHQ9_QUESTIONS = [
  'Little interest or pleasure in doing things',
  'Feeling down, depressed, or hopeless',
  'Trouble falling or staying asleep, or sleeping too much',
  'Feeling tired or having little energy',
  'Poor appetite or overeating',
  'Feeling bad about yourself - or that you are a failure or have let yourself or your family down',
  'Trouble concentrating on things, such as reading the newspaper or watching television',
  'Moving or speaking so slowly that other people could have noticed. Or the opposite - being so fidgety or restless that you have been moving around a lot more than usual',
  'Thoughts that you would be better off dead, or of hurting yourself in some way',
]

// GAD-7 Questions (hardcoded for offline use)
export const GAD7_QUESTIONS = [
  'Feeling nervous, anxious, or on edge',
  'Not being able to stop or control worrying',
  'Worrying too much about different things',
  'Trouble relaxing',
  'Being so restless that it is hard to sit still',
  'Becoming easily annoyed or irritable',
  'Feeling afraid as if something awful might happen',
]

// ASRM items — each item carries its own per-statement option labels (0-4).
export const ASRM_ITEMS: ASRMItem[] = [
  {
    prompt: 'Mood (positive)',
    options: [
      'I do not feel happier or more cheerful than usual.',
      'I occasionally feel happier or more cheerful than usual.',
      'I often feel happier or more cheerful than usual.',
      'I feel happier or more cheerful than usual most of the time.',
      'I feel happier or more cheerful than usual all of the time.',
    ],
  },
  {
    prompt: 'Self-confidence',
    options: [
      'I do not feel more self-confident than usual.',
      'I occasionally feel more self-confident than usual.',
      'I often feel more self-confident than usual.',
      'I feel more self-confident than usual most of the time.',
      'I feel extremely self-confident all of the time.',
    ],
  },
  {
    prompt: 'Sleep',
    options: [
      'I do not need less sleep than usual.',
      'I occasionally need less sleep than usual.',
      'I often need less sleep than usual.',
      'I frequently need less sleep than usual.',
      'I can go all day and night without any sleep and still not feel tired.',
    ],
  },
  {
    prompt: 'Speech',
    options: [
      'I do not talk more than usual.',
      'I occasionally talk more than usual.',
      'I often talk more than usual.',
      'I frequently talk more than usual.',
      'I talk constantly and cannot be interrupted.',
    ],
  },
  {
    prompt: 'Activity / energy',
    options: [
      'I have not been more active (socially, sexually, at work, home, or school) than usual.',
      'I have occasionally been more active than usual.',
      'I have often been more active than usual.',
      'I have frequently been more active than usual.',
      'I am constantly active or on the go all the time.',
    ],
  },
]

// SHAPS Questions (hardcoded for offline use)
export const SHAPS_QUESTIONS = [
  'I would enjoy my favorite television or radio program.',
  'I would enjoy being with my family or close friends.',
  'I would find pleasure in my hobbies and pastimes.',
  'I would be able to enjoy my favorite meal.',
  'I would enjoy a warm bath or refreshing shower.',
  "I would find pleasure in the scent of flowers or the smell of a fresh sea breeze or freshly baked bread.",
  "I would enjoy seeing other people's smiling faces.",
  'I would enjoy looking smart when I have made an effort with my appearance.',
  'I would enjoy reading a book, magazine or newspaper.',
  'I would enjoy a cup of tea or coffee or my favorite drink.',
  'I would find pleasure in small things, e.g. a bright sunny day, a phone call from a friend.',
  'I would be able to enjoy a beautiful landscape or view.',
  'I would get pleasure from helping others.',
  'I would feel pleasure when I receive praise from other people.',
]

// Hooks

export function useMoodSummary() {
  return useQuery({
    queryKey: ['mood', 'summary'],
    queryFn: () => api.get<MoodSummary>(`${API_BASE}/summary`),
  })
}

export function usePHQ9Questions() {
  return useQuery({
    queryKey: ['mood', 'phq9', 'questions'],
    queryFn: () => api.get<QuestionnaireMeta>(`${API_BASE}/phq9/questions`),
    staleTime: Infinity, // Questions don't change
  })
}

export function useLatestPHQ9() {
  return useQuery({
    queryKey: ['mood', 'phq9', 'latest'],
    queryFn: () => api.get<PHQ9Response | null>(`${API_BASE}/phq9/latest`),
  })
}

export function usePHQ9History(months = 12) {
  return useQuery({
    queryKey: ['mood', 'phq9', 'history', months],
    queryFn: () => api.get<PHQ9Response[]>(`${API_BASE}/phq9/history?months=${months}`),
  })
}

export function useSubmitPHQ9() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { event: 'assessment_completed', props: () => ({ type: 'phq9' }) },
    mutationFn: (data: PHQ9Create) => api.post<PHQ9Response>(`${API_BASE}/phq9`, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['mood'] })
    },
  })
}

export function useGAD7Questions() {
  return useQuery({
    queryKey: ['mood', 'gad7', 'questions'],
    queryFn: () => api.get<QuestionnaireMeta>(`${API_BASE}/gad7/questions`),
    staleTime: Infinity,
  })
}

export function useLatestGAD7() {
  return useQuery({
    queryKey: ['mood', 'gad7', 'latest'],
    queryFn: () => api.get<GAD7Response | null>(`${API_BASE}/gad7/latest`),
  })
}

export function useGAD7History(months = 12) {
  return useQuery({
    queryKey: ['mood', 'gad7', 'history', months],
    queryFn: () => api.get<GAD7Response[]>(`${API_BASE}/gad7/history?months=${months}`),
  })
}

export function useSubmitGAD7() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { event: 'assessment_completed', props: () => ({ type: 'gad7' }) },
    mutationFn: (data: GAD7Create) => api.post<GAD7Response>(`${API_BASE}/gad7`, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['mood'] })
    },
  })
}

export function useASRMQuestions() {
  return useQuery({
    queryKey: ['mood', 'asrm', 'questions'],
    queryFn: () => api.get<ASRMMeta>(`${API_BASE}/asrm/questions`),
    staleTime: Infinity,
  })
}

export function useLatestASRM() {
  return useQuery({
    queryKey: ['mood', 'asrm', 'latest'],
    queryFn: () => api.get<ASRMResponse | null>(`${API_BASE}/asrm/latest`),
  })
}

export function useASRMHistory(months = 12) {
  return useQuery({
    queryKey: ['mood', 'asrm', 'history', months],
    queryFn: () => api.get<ASRMResponse[]>(`${API_BASE}/asrm/history?months=${months}`),
  })
}

export function useSubmitASRM() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { event: 'assessment_completed', props: () => ({ type: 'asrm' }) },
    mutationFn: (data: ASRMCreate) => api.post<ASRMResponse>(`${API_BASE}/asrm`, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['mood'] })
    },
  })
}

export function useSHAPSQuestions() {
  return useQuery({
    queryKey: ['mood', 'shaps', 'questions'],
    queryFn: () => api.get<SHAPSMeta>(`${API_BASE}/shaps/questions`),
    staleTime: Infinity,
  })
}

export function useLatestSHAPS() {
  return useQuery({
    queryKey: ['mood', 'shaps', 'latest'],
    queryFn: () => api.get<SHAPSResponse | null>(`${API_BASE}/shaps/latest`),
  })
}

export function useSHAPSHistory(months = 12) {
  return useQuery({
    queryKey: ['mood', 'shaps', 'history', months],
    queryFn: () => api.get<SHAPSResponse[]>(`${API_BASE}/shaps/history?months=${months}`),
  })
}

export function useSubmitSHAPS() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { event: 'assessment_completed', props: () => ({ type: 'shaps' }) },
    mutationFn: (data: SHAPSCreate) => api.post<SHAPSResponse>(`${API_BASE}/shaps`, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['mood'] })
    },
  })
}

// ─── Questionnaire drafts (HUD-303) ──────────────────────────────

export type QuestionnaireKind = 'phq9' | 'gad7' | 'asrm' | 'shaps'

interface DraftResponse {
  answers: number[] // -1 where unanswered
}

export function useQuestionnaireDraft(kind: QuestionnaireKind) {
  return useQuery({
    queryKey: ['mood', 'draft', kind],
    queryFn: () => api.get<DraftResponse>(`${API_BASE}/draft/${kind}`),
    staleTime: 0,
    gcTime: 0,
  })
}

export function useSaveDraftAnswer(kind: QuestionnaireKind) {
  return useMutation({
    mutationFn: (v: { index: number; value: number }) =>
      api.put<DraftResponse>(`${API_BASE}/draft/${kind}`, v),
  })
}
