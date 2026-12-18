/**
 * First run (HUD-20/21/22/294, GTMStrategy.md Wedge #1): what files and AI a
 * person is bringing, and the steps that follow from it.
 *
 * One rule set, `buildSteps`, decides the steps of the dashboard's "Get set
 * up" module, which is the whole first run (the welcome screen is gone). It
 * leads with the intake question, then genome (when they have 30x WGS or a
 * 23andMe/Ancestry file), then a blood test PDF (required when they said they
 * have one, optional otherwise), then Connect your AI; optional genome and
 * wearables sit last and never block completion.
 *
 * The answers live on the server (/api/onboarding), prefilled there from the
 * person's waitlist answers when they joined that way.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from './api'

export type Ai = 'claude' | 'chatgpt' | 'both' | 'neither'

/** The waitlist's list, same keys, same order. */
export const TRACK_OPTIONS: { value: string; label: string }[] = [
  { value: 'apple_watch', label: 'Apple Watch' },
  { value: 'apple_health', label: 'Apple Health' },
  { value: 'oura', label: 'Oura Ring' },
  { value: 'withings', label: 'Withings Scale' },
  { value: 'garmin', label: 'Garmin Watch' },
  { value: 'whoop', label: 'Whoop' },
  { value: 'fitbit', label: 'Fitbit' },
  { value: 'google_health', label: 'Google Health' },
  { value: 'samsung_health', label: 'Samsung Health' },
  { value: 'strava', label: 'Strava' },
  { value: 'strong', label: 'Strong' },
  { value: 'myfitnesspal', label: 'MyFitnessPal' },
  { value: 'cronometer', label: 'Cronometer' },
  { value: 'macrofactor', label: 'MacroFactor' },
  { value: 'other', label: 'Other' },
  { value: 'nothing', label: 'None of these' },
]

export const AI_OPTIONS: { value: Ai; label: string }[] = [
  { value: 'claude', label: 'Claude' },
  { value: 'chatgpt', label: 'ChatGPT' },
  { value: 'both', label: 'Both' },
  { value: 'neither', label: 'Neither' },
]

/** Trackers whose data reaches us through Apple Health on an iPhone. */
export const VIA_APPLE_HEALTH: Record<string, string> = {
  apple_watch: 'Apple Watch', garmin: 'Garmin', whoop: 'Whoop', strava: 'Strava',
}

export interface OnboardingAnswers {
  tracks: string[]
  ai: Ai | null
  has_blood_test: boolean
  has_dna_file: boolean
  has_wgs: boolean
}

export interface Activation {
  activated: boolean
  activated_at: string | null
  sources: string[]
  client: string | null
}

export interface Onboarding extends Partial<OnboardingAnswers> {
  /** Answers came from the waitlist and haven't been confirmed here yet. */
  prefilled?: boolean
  /** The person has answered the first-run question here. */
  answered?: boolean
  answered_at?: string | null
  /** Steps already recorded as done (POST /api/onboarding/step). */
  steps_done?: string[]
  /** Source categories this person has data in. */
  sources?: string[]
  activation?: Activation
  current_step?: string | null
  completed_at?: string | null
  skipped_at?: string | null
}

export function useOnboarding() {
  return useQuery({
    queryKey: ['onboarding'],
    queryFn: () => api.get<Onboarding>('/api/onboarding'),
    staleTime: 60_000,
  })
}

export function useSaveOnboarding() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: Partial<OnboardingAnswers> & { current_step?: string }) =>
      api.put<Onboarding>('/api/onboarding', body),
    onSuccess: (data) => { if (data) qc.setQueryData(['onboarding'], data) },
  })
}

export function useFinishOnboarding() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (how: 'complete' | 'skip') => api.post<Onboarding>(`/api/onboarding/${how}`),
    // Mark it finished in the cache at once: the dashboard reads this on the
    // very next render, and a stale "needs onboarding" would send the person
    // straight back here.
    onSuccess: (data, how) => {
      const now = new Date().toISOString()
      qc.setQueryData<Onboarding>(['onboarding'], (old) => ({
        ...(old ?? {}), ...(data ?? {}),
        ...(how === 'complete' ? { completed_at: data?.completed_at ?? now } : { skipped_at: data?.skipped_at ?? now }),
      }))
    },
  })
}

/** Whether "What do you already track?" counts as done: answered here, or
 *  the person finished or left first run before it was a module step (every
 *  account from before first run has a skipped row), so nobody who was set
 *  up already is asked it now. */
export function trackAnswered(o: Onboarding | undefined): boolean {
  return !!(o && (o.answered || o.answered_at || o.completed_at || o.skipped_at))
}

export interface SuggestedQuestion { id: string; text: string; sources: string[]; source_labels?: string[] }

export interface QuestionSet {
  questions: SuggestedQuestion[]
  /** Fewer than two sources: these are single-source questions. */
  connect_more: boolean
}

export function useSuggestedQuestions(enabled = true) {
  return useQuery({
    queryKey: ['onboarding-questions'],
    queryFn: async (): Promise<QuestionSet> => {
      const r = await api.get<QuestionSet | SuggestedQuestion[]>('/api/onboarding/questions')
      return Array.isArray(r) ? { questions: r, connect_more: false } : r
    },
    enabled,
  })
}

/** Record a step as done (once; the server ignores repeats). Its event,
 *  onboarding_step_completed, is sent server-side. */
export function useMarkStep() {
  return useMutation({
    mutationFn: (step: string) => api.post<{ ok: boolean; new: boolean }>('/api/onboarding/step', { step }),
  })
}

export interface AiStatus {
  clients: { client: string; first_seen_at: string | null; last_seen_at: string | null }[]
  /** The person's own Claude, the shared fallback or the operator's session. */
  in_app_available?: boolean
  /** A completed MCP OAuth grant exists: Claude's or ChatGPT's. */
  mcp_granted?: boolean
  activation?: Activation
}

/** The AI apps that have connected over MCP (Claude, ChatGPT), by client id.
 *  The in-app Claude isn't one: Connect your AI is about the connector. */
export function connectedClients(status: Pick<AiStatus, 'clients'> | undefined): string[] {
  return (status?.clients ?? []).map(c => c.client).filter(c => c !== 'in_app')
}

export const CLIENT_NAMES: Record<string, string> = {
  claude: 'Claude',
  antigravity: 'Antigravity',
  chatgpt: 'ChatGPT',
}

/** "Claude", "Claude and ChatGPT"; "your AI" for a client we don't name. */
export function clientNames(clients: string[]): string {
  return clients.map(c => CLIENT_NAMES[c] ?? 'your AI').join(' and ')
}

/** Which AI clients have reached this person's data (from MCP initialize),
 *  polled while the connect step is open. */
export function useAiStatus(poll: boolean) {
  return useQuery({
    queryKey: ['onboarding-ai-status'],
    queryFn: () => api.get<AiStatus>('/api/onboarding/ai-status'),
    refetchInterval: poll ? 5000 : false,
  })
}

/** Plain names for the server's source categories, for "Used: …". */
export const SOURCE_LABELS: Record<string, string> = {
  oura: 'Oura', withings: 'Withings', blood_pressure: 'blood pressure', labs: 'blood tests',
  food: 'food log', workouts: 'workouts', genome: 'genome', mood: 'mood', journal: 'journal',
  supplements: 'supplements', habits: 'habits', medical: 'health history', location: 'location',
  apple_health: 'Apple Health',
}

export function sourceList(sources: string[]): string {
  return sources.map(s => SOURCE_LABELS[s] ?? s.replace(/_/g, ' ')).join(', ')
}

// ─── Steps ────────────────────────────────────────────────────────────

export type StepKey =
  | 'track' | 'oura' | 'withings' | 'apple_health' | 'blood_test' | 'ai' | 'food' | 'genome'
  | 'food_goals' | 'mood' | 'diary'

export type StepState = 'done' | 'in_progress' | 'todo'

/** What's true about this person right now; undefined when not yet known. */
export interface StepStatuses {
  track?: boolean
  oura?: boolean
  withings?: boolean
  apple_health?: boolean
  blood_test?: boolean
  ai?: boolean
  /** The two halves of the AI step on the dashboard (HUD-296). */
  claude_signed_in?: boolean
  mcp_granted?: boolean
  /** The account's first AI answer already happened (activation). */
  ai_answered?: boolean
  food?: boolean
  genome?: boolean
  food_goals?: boolean
  mood?: boolean
  diary?: boolean
}

export interface StepSpec {
  key: StepKey
  title: string
  body: string
  /** Optional steps sit last and don't block "done". */
  optional?: boolean
}

const COPY: Record<StepKey, { title: string; body: string }> = {
  track: { title: 'What are you bringing?', body: 'Tell us which files and AI app you use so we can tailor the next steps.' },
  oura: { title: 'Connect Oura (optional)', body: 'Pull in sleep, readiness, HRV, and activity history from your Oura Ring.' },
  withings: { title: 'Connect Withings (optional)', body: 'Sync weight, body composition, and blood pressure from your Withings devices.' },
  apple_health: { title: 'Connect Apple Health (optional)', body: 'Import workouts, steps, sleep, and heart rate from your iPhone and Apple Watch.' },
  blood_test: { title: 'Upload a blood test PDF', body: 'Drop a lab report PDF from Quest, Labcorp, Function, NHS, or any clinic to unlock Genes vs. Reality.' },
  ai: { title: 'Connect your AI', body: 'Add Autome to Claude, Claude Code, Antigravity, ChatGPT, or Codex over OAuth MCP so your AI can query your verified genome and labs.' },
  food: { title: 'Log a meal', body: 'Describe it or take a photo; calories and macros are estimated.' },
  genome: { title: 'Upload your genome', body: 'Drop a 30x whole-genome file (.vcf.gz or .genome) or a 23andMe / Ancestry raw download.' },
  food_goals: { title: 'Set your food goals', body: 'A calorie target from your measured burn, and the protein, carbs and fat to go with it.' },
  mood: { title: 'Establish mood baseline', body: 'Two short check-ins, low mood and anxiety, about how the last two weeks have been.' },
  diary: { title: 'Record your first diary entry', body: 'Each day has its own page in the wiki. Write what happened.' },
}

const GENOME_ARRAY_COPY = {
  title: 'Upload your 23andMe or Ancestry file',
  body: 'Drop the raw-data download (.txt or .zip) from 23andMe or AncestryDNA.',
}

const GENOME_OPTIONAL_COPY = {
  title: 'Upload your genome (optional)',
  body: 'Drop a native 30x .vcf.gz / .genome file, or a 23andMe / Ancestry raw download.',
}

const spec = (key: StepKey, optional = false): StepSpec => ({ key, ...COPY[key], ...(optional ? { optional } : {}) })

/**
 * The steps for this person, in order (GTMStrategy.md Wedge #1):
 *   1. What are you bringing? (genome, blood tests, AI, optional wearables)
 *   2. Upload your genome (first data step whenever they have WGS or 23andMe/Ancestry)
 *   3. Upload a blood test PDF (unlocks Genes vs. Reality)
 *   4. Connect your AI (Claude / ChatGPT / Codex over OAuth MCP)
 *   5. Optional wearables they selected (Oura / Withings / Apple Health) — never block done.
 *
 * Food logging, calorie goals, PHQ-9 mood, and diary stay available in the
 * Daily menu without blocking Day-1 genome + lab setup.
 */
export function buildSteps(
  answers: OnboardingAnswers | null,
  statuses: StepStatuses,
  opts: { native?: boolean; asking?: boolean; completed?: boolean } = {},
): StepSpec[] {
  const steps: StepSpec[] = [spec('track')]
  const t = new Set(answers?.tracks ?? [])
  const known = !!answers
  const ticked = (k: string) => !known || t.has(k)
  const waiting = !!opts.asking && !known
  const completedBefore = !!opts.completed
  const wantsWgs = !!(known && answers!.has_wgs)
  const wantsArray = !!(known && answers!.has_dna_file)
  const hasOrWantsGenome = wantsWgs || wantsArray || !!statuses.genome

  if (!waiting) {
    // 1. Genome leads when the person has WGS or a 23andMe/Ancestry file.
    //    Keep optional for accounts that already completed an earlier setup so
    //    the module never resurfaces uninvited.
    const genomeOptional = completedBefore && !statuses.genome
    if (wantsWgs || statuses.genome) {
      steps.push(spec('genome', genomeOptional))
    } else if (wantsArray) {
      steps.push({ key: 'genome', ...GENOME_ARRAY_COPY, ...(genomeOptional ? { optional: true } : {}) })
    }

    // 2. Blood test PDFs unlock Genes vs. Reality and longitudinal trends.
    //    Optional when the user didn't indicate they have a lab PDF handy (or
    //    already completed setup before) so it never blocks finishing setup.
    const bloodOptional = (known && !answers!.has_blood_test && !statuses.blood_test) || (completedBefore && !statuses.blood_test)
    steps.push(spec('blood_test', bloodOptional))
  }

  // 3. Connect Claude / ChatGPT / Codex over MCP.
  steps.push(spec('ai'))

  // 4. Offer genome as optional right after AI if they haven't indicated one yet.
  if (!waiting && !hasOrWantsGenome) {
    steps.push({ key: 'genome', ...GENOME_OPTIONAL_COPY, optional: true })
  }

  // 5. Optional wearables, only when selected (or already connected / legacy account).
  if (!waiting) {
    if (ticked('oura') || statuses.oura) steps.push(spec('oura', true))
    if (ticked('withings') || statuses.withings) steps.push(spec('withings', true))
    const wantsAppleHealth = t.has('apple_health') || Object.keys(VIA_APPLE_HEALTH).some(k => t.has(k))
    if ((wantsAppleHealth || statuses.apple_health) && (opts.native || known)) steps.push(spec('apple_health', true))
  }

  return steps
}

export function stepState(key: StepKey, statuses: StepStatuses): StepState {
  return statuses[key] ? 'done' : 'todo'
}

/** The first step not yet done, ignoring optional ones. */
export function nextStep(steps: StepSpec[], statuses: StepStatuses): StepSpec | null {
  return steps.find(s => !s.optional && !statuses[s.key]) ?? null
}

/** Answers from a saved onboarding row, or null when there are none. */
export function answersOf(o: Onboarding | undefined): OnboardingAnswers | null {
  // Nothing answered and nothing from the waitlist: we don't know what they
  // track, which isn't the same as tracking nothing.
  if (!o || !Array.isArray(o.tracks) || !(o.answered || o.answered_at || o.prefilled)) return null
  return {
    tracks: o.tracks,
    ai: (o.ai ?? null) as Ai | null,
    has_blood_test: !!o.has_blood_test,
    has_dna_file: !!o.has_dna_file,
    has_wgs: !!o.has_wgs,
  }
}

// ─── Example prompts (HUD-294) ────────────────────────────────────────

/** One starter question per source (GTMStrategy.md Wedge #1), in the order they're offered. */
const STARTER_QUESTIONS: [string, string][] = [
  ['genome', 'Check my medications against my CPIC pharmacogenomics.'],
  ['labs', "What's out of range in my last blood test, and how does it compare with my genetics?"],
  ['oura', 'How did I sleep last night?'],
  ['food', 'How is my protein intake this week?'],
  ['workouts', 'Summarize my last month of workouts.'],
]

/** Up to five prompts for the person's own AI: one starter per source they
 *  have, in the order above, then the server's suggestions (which already need
 *  the sources they name) as room allows. */
export function examplePrompts(sources: string[] | undefined, suggested: { text: string }[] | undefined): string[] {
  const out: string[] = []
  for (const [source, text] of STARTER_QUESTIONS) {
    if (sources?.includes(source)) out.push(text)
  }
  for (const q of suggested ?? []) {
    if (!out.includes(q.text)) out.push(q.text)
  }
  if (out.length === 0) out.push('What data of mine can you see?')
  return out.slice(0, 5)
}
