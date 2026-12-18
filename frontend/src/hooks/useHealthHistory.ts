import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

const API_BASE = '/api/health-history'

// Types
export interface FamilyCondition {
  id: number
  relation: string
  condition: string
  age_of_onset: number | null
  notes: string | null
  created_at: string
}

export interface FamilyConditionCreate {
  relation: string
  condition: string
  age_of_onset?: number
  notes?: string
}

export interface PersonalCondition {
  id: number
  condition: string
  diagnosed_year: number | null
  status: string
  treatment: string | null
  notes: string | null
  created_at: string
}

export interface PersonalConditionCreate {
  condition: string
  diagnosed_year?: number
  status?: string
  treatment?: string
  notes?: string
}

export interface QuestionnaireAnswer {
  question_key: string
  answer: string
  details?: string
}

export interface HealthNote {
  id: number
  note_type: string
  title: string | null
  content: string
  date: string | null
  created_at: string
}

export interface HealthNoteCreate {
  note_type?: string
  title?: string
  content: string
  date?: string
}

export interface HealthSummary {
  family_history: FamilyCondition[]
  personal_conditions: PersonalCondition[]
  questionnaire: Record<string, { answer: string; details: string | null }>
  notes: HealthNote[]
}

// Family History Hooks
export function useFamilyHistory() {
  return useQuery({
    queryKey: ['health-history', 'family'],
    queryFn: () => api.get<FamilyCondition[]>(`${API_BASE}/family`),
  })
}

export function useCreateFamilyCondition() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (condition: FamilyConditionCreate) =>
      api.post<FamilyCondition>(`${API_BASE}/family`, condition),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

export function useUpdateFamilyCondition() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...condition }: Partial<FamilyConditionCreate> & { id: number }) =>
      api.put<FamilyCondition>(`${API_BASE}/family/${id}`, condition),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

export function useDeleteFamilyCondition() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.delete(`${API_BASE}/family/${id}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

// Personal Conditions Hooks
export function usePersonalConditions() {
  return useQuery({
    queryKey: ['health-history', 'personal'],
    queryFn: () => api.get<PersonalCondition[]>(`${API_BASE}/personal`),
  })
}

export function useCreatePersonalCondition() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (condition: PersonalConditionCreate) =>
      api.post<PersonalCondition>(`${API_BASE}/personal`, condition),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

export function useUpdatePersonalCondition() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...condition }: Partial<PersonalConditionCreate> & { id: number }) =>
      api.put<PersonalCondition>(`${API_BASE}/personal/${id}`, condition),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

export function useDeletePersonalCondition() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.delete(`${API_BASE}/personal/${id}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

// Questionnaire Hooks
export function useQuestionnaire() {
  return useQuery({
    queryKey: ['health-history', 'questionnaire'],
    queryFn: () => api.get<QuestionnaireAnswer[]>(`${API_BASE}/questionnaire`),
  })
}

export function useSaveQuestionnaire() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { event: 'health_history_saved' },
    mutationFn: (answers: QuestionnaireAnswer[]) =>
      api.post<QuestionnaireAnswer[]>(`${API_BASE}/questionnaire`, answers),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

// Health Notes Hooks
export function useHealthNotes(noteType?: string) {
  return useQuery({
    queryKey: ['health-history', 'notes', noteType],
    queryFn: () => api.get<HealthNote[]>(`${API_BASE}/notes${noteType ? `?note_type=${noteType}` : ''}`),
  })
}

export function useCreateHealthNote() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (note: HealthNoteCreate) =>
      api.post<HealthNote>(`${API_BASE}/notes`, note),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

export function useUpdateHealthNote() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...note }: Partial<HealthNoteCreate> & { id: number }) =>
      api.put<HealthNote>(`${API_BASE}/notes/${id}`, note),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

export function useDeleteHealthNote() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.delete(`${API_BASE}/notes/${id}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

// Summary Hook
export function useHealthSummary() {
  return useQuery({
    queryKey: ['health-history', 'summary'],
    queryFn: () => api.get<HealthSummary>(`${API_BASE}/summary`),
  })
}

// Profile Types
export interface Profile {
  date_of_birth: string | null
  height_cm: number | null
  education: string | null
  website: string | null
}

export interface ProfileUpdate {
  date_of_birth?: string
  height_cm?: number
  education?: string
  website?: string
}

// Profile Hooks
export function useProfile() {
  return useQuery({
    queryKey: ['health-history', 'profile'],
    queryFn: () => api.get<Profile>(`${API_BASE}/profile`),
  })
}

export function useUpdateProfile() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (profile: ProfileUpdate) =>
      api.put<Profile>(`${API_BASE}/profile`, profile),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['health-history'] })
    },
  })
}

// Constants
export const FAMILY_RELATIONS = [
  { value: 'mother', label: 'Mother' },
  { value: 'father', label: 'Father' },
  { value: 'maternal_grandmother', label: 'Maternal Grandmother' },
  { value: 'maternal_grandfather', label: 'Maternal Grandfather' },
  { value: 'paternal_grandmother', label: 'Paternal Grandmother' },
  { value: 'paternal_grandfather', label: 'Paternal Grandfather' },
  { value: 'sibling', label: 'Sibling' },
  { value: 'other', label: 'Other Relative' },
]

export const COMMON_CONDITIONS = [
  'Heart Disease',
  'High Blood Pressure',
  'Stroke',
  'Diabetes (Type 1)',
  'Diabetes (Type 2)',
  'Cancer - Breast',
  'Cancer - Colon',
  'Cancer - Lung',
  'Cancer - Prostate',
  'Cancer - Other',
  'Alzheimer\'s Disease',
  'Dementia',
  'Parkinson\'s Disease',
  'Depression',
  'Anxiety',
  'Bipolar Disorder',
  'Bipolar II',
  'Schizophrenia',
  'Asthma',
  'COPD',
  'Arthritis',
  'Osteoporosis',
  'Kidney Disease',
  'Liver Disease',
  'Thyroid Disease',
  'Autoimmune Disease',
  'Blood Clotting Disorder',
  'High Cholesterol',
  'Obesity',
  'Alcoholism',
  'Other',
]

export const CONDITION_STATUS = [
  { value: 'active', label: 'Active' },
  { value: 'managed', label: 'Managed' },
  { value: 'resolved', label: 'Resolved' },
]

export const NOTE_TYPES = [
  { value: 'general', label: 'General' },
  { value: 'allergy', label: 'Allergy' },
  { value: 'surgery', label: 'Surgery' },
  { value: 'medication', label: 'Medication' },
  { value: 'lifestyle', label: 'Lifestyle' },
  { value: 'other', label: 'Other' },
]

export const QUESTIONNAIRE_QUESTIONS = [
  { key: 'smoking_status', question: 'Do you smoke or have you ever smoked?', type: 'select', options: ['Never', 'Former smoker', 'Occasional smoker', 'Current smoker'] },
  { key: 'alcohol_consumption', question: 'How often do you consume alcohol?', type: 'select', options: ['Never', 'Rarely', 'Occasionally', 'Regularly', 'Daily'] },
  { key: 'exercise_frequency', question: 'How often do you exercise?', type: 'select', options: ['Never', 'Rarely', '1-2 times/week', '3-4 times/week', 'Daily'] },
  { key: 'sleep_quality', question: 'How would you rate your sleep quality?', type: 'select', options: ['Poor', 'Fair', 'Good', 'Excellent'] },
  { key: 'stress_level', question: 'How would you rate your stress level?', type: 'select', options: ['Low', 'Moderate', 'High', 'Very High'] },
  { key: 'diet_type', question: 'What best describes your diet?', type: 'select', options: ['Standard', 'Vegetarian', 'Vegan', 'Keto', 'Paleo', 'Mediterranean', 'Other'] },
  { key: 'allergies', question: 'Do you have any known allergies?', type: 'yesno_details' },
  { key: 'medications', question: 'Are you currently taking any medications?', type: 'yesno_details' },
  { key: 'surgeries', question: 'Have you had any surgeries?', type: 'yesno_details' },
  { key: 'hospitalized', question: 'Have you been hospitalized in the past 5 years?', type: 'yesno_details' },
  { key: 'chronic_pain', question: 'Do you experience chronic pain?', type: 'yesno_details' },
  { key: 'mental_health', question: 'Have you been diagnosed with any mental health conditions?', type: 'yesno_details' },
]

export function getRelationLabel(relation: string): string {
  const found = FAMILY_RELATIONS.find(r => r.value === relation)
  return found?.label || relation
}

export function getStatusLabel(status: string): string {
  const found = CONDITION_STATUS.find(s => s.value === status)
  return found?.label || status
}

export function getNoteTypeLabel(noteType: string): string {
  const found = NOTE_TYPES.find(t => t.value === noteType)
  return found?.label || noteType
}
