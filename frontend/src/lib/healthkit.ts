import { registerPlugin } from '@capacitor/core'

export interface HealthWorkout {
  id: string
  name?: string
  /** Absolute instants, ISO-8601 UTC. */
  start_time: string
  end_time?: string | null
  /** IANA zone the session was performed in; written to Health's own
   *  HKMetadataKeyTimeZone so the sample knows where it happened. */
  timezone?: string | null
  duration_seconds?: number | null
  calories?: number | null
}

export interface SyncResult {
  synced: number
  /** Workouts already in Health whose timestamps had moved: deleted and re-saved. */
  rewritten?: number
  /** Extra copies of a workout found in Health and removed. Should be 0. */
  duplicatesRemoved?: number
  /** A sync was already running, so this one did nothing. Two overlapping
   *  syncs both read "not there yet" and both write. */
  busy?: boolean
  skipped: number
  total?: number
  authorized?: boolean
  error?: string
}

/** A food-log entry on its way OUT to Apple Health. Every figure is already
 *  multiplied by servings — the server does that, because the columns store
 *  per-serving values and writing those as totals is the easy mistake. */
/** One day of one app's nutrition. null: that app never wrote the nutrient. */
export interface ImportedNutritionRow {
  date: string
  source_bundle: string
  source_name: string
  calories: number | null
  protein_g: number | null
  carbs_g: number | null
  fat_g: number | null
  fiber_g: number | null
  sugar_g: number | null
  sodium_mg: number | null
  caffeine_mg: number | null
  alcohol_drinks: number | null
}

export interface ExportNutrition {
  export_id: string
  name: string | null
  meal: string | null
  eaten_at: string
  calories: number | null
  protein_g: number | null
  carbs_g: number | null
  fat_g: number | null
  fiber_g: number | null
  sugar_g: number | null
  sodium_mg: number | null
  caffeine_mg: number | null
  alcohol_drinks: number | null
}

/** A PHQ-9 or GAD-7 response on its way OUT to Apple Health. */
export interface ExportAssessment {
  export_id: string
  kind: 'phq9' | 'gad7'
  date: string
  answers: number[]
  total_score?: number | null
}

export interface StateOfMindSample {
  uuid: string
  recorded_at: string
  kind?: string
  valence?: number
  valence_classification?: string
  labels?: number[]
}

export interface HealthKitWorkout {
  uid: string
  activity: string
  start_time: string
  end_time: string
  duration_seconds: number
  calories?: number
  timezone?: string
  source_name?: string
  source_bundle_id?: string
  average_heart_rate?: number
  max_heart_rate?: number
}

/** One type's changes from Apple Health (HUD-25). Which fields are present
 *  depends on the type; see readVitals in HealthKitPlugin.swift. Instants are
 *  epoch seconds. */
export type VitalsType =
  | 'steps' | 'active_energy' | 'heart_rate'
  | 'resting_heart_rate' | 'hrv_sdnn' | 'vo2_max' | 'body_mass'
  | 'sleep'

export interface VitalsSource {
  source_bundle_id?: string
  source_name?: string
  device_name?: string
  device_model?: string
}

export interface VitalsRead {
  available: boolean
  type?: VitalsType
  timezone?: string
  error?: string
  /** Base64 HKQueryAnchor. Persist only after the server stored this read. */
  anchor?: string
  /** A page limit was hit; call again with the new anchor. */
  more?: boolean
  deleted?: string[]
  samples?: (VitalsSource & {
    uuid: string; metric: string; start: number; end: number; value: number
    vo2_test_type?: 'max_exercise' | 'predicted_submax' | 'predicted_non_exercise'
  })[]
  segments?: (VitalsSource & { uuid: string; stage: string; start: number; end: number })[]
  from_day?: string
  to_day?: string
  days?: { day: string; value: number; sources: { source_bundle_id?: string; source_name?: string; value: number }[] }[]
  from_ts?: number
  to_ts?: number
  hours?: { start: number; min: number; avg: number; max: number; sources: { source_bundle_id?: string; source_name?: string }[] }[]
}

export interface HealthKitPlugin {
  isAvailable(): Promise<{ available: boolean }>
  requestWorkoutAuthorization(): Promise<{ granted: boolean }>
  syncWorkouts(options: { workouts: HealthWorkout[] }): Promise<SyncResult>
  // The other direction: what other apps put in Health. Everything is
  // returned, including Oura's and our own — the server decides what to keep,
  // because a filter compiled into a binary needs Apple's review to correct.
  queryWorkouts(options?: { days?: number }): Promise<{
    available: boolean
    workouts: HealthKitWorkout[]
    /** Workouts this app wrote itself, left out of `workouts` (HUD-316). */
    own_skipped?: number
    error?: string
  }>
  // The per-sample series behind one workout. Zone 2 needs it: an average of
  // 111 bpm is equally consistent with a steady half hour in the band and with
  // intervals at 90 and 132 containing none of it.
  queryHeartRateSeries(options: { start: number; end: number }): Promise<{
    available: boolean
    samples: { t: number; bpm: number }[]
    error?: string
  }>
  requestMoodAuthorization(): Promise<{ available: boolean; granted: boolean }>
  queryStateOfMind(options: { since?: string }): Promise<{ available: boolean; samples: StateOfMindSample[]; legacyCount?: number }>
  requestAssessmentAuthorization(): Promise<{ available: boolean; granted: boolean; reason?: string }>
  saveAssessments(options: { assessments: ExportAssessment[] }): Promise<{
    available: boolean; saved: number; skipped: number; reason?: string; error?: string
  }>
  requestNutritionAuthorization(): Promise<{ available: boolean; granted: boolean }>
  saveNutrition(options: { entries: ExportNutrition[] }): Promise<{
    // `replaced` counts entries that were already in Health at an older
    // revision and have been rewritten, which is distinct from `saved`.
    available: boolean; saved: number; skipped: number; replaced?: number
    // Types dropped from the batch because this app may not write them.
    unauthorized?: string[]
    error?: string
  }>
  // `remove` is explicit tombstones. `keep` is the complete set of ids that
  // still exist, and is ONLY safe to pass when the server has confirmed its
  // payload was the whole food log — anything held and not in `keep` is
  // deleted. See deleteNutrition in HealthKitPlugin.swift.
  deleteNutrition(options: { remove?: string[]; keep?: string[] }): Promise<{
    available: boolean; deleted: number; error?: string
  }>
  // Per-type sharing status, by name. "Authorization is not determined" is a
  // true statement about ONE type and names none of them.
  // Read-only, eight types, asked at the moment of connecting (HUD-25).
  // `granted` means the sheet completed — HealthKit never says whether a
  // read was allowed, so an empty read cannot be told from a refusal.
  requestVitalsAuthorization(): Promise<{ available: boolean; granted: boolean }>
  readVitals(options: {
    type: VitalsType
    anchor?: string
    backfillDays?: number
    trailingDays?: number
    /** steps / active_energy / heart_rate: read only the days from
     *  `backfillDays` ago up to this many days ago, with no anchor. */
    chunkEndDaysAgo?: number
    /** Re-read the trailing days by date, ignoring the anchor. */
    window?: boolean
  }): Promise<VitalsRead>
  // Read-only, nine nutrition types, asked when the import switch is turned on.
  requestNutritionReadAuthorization(): Promise<{ available: boolean; granted: boolean }>
  // Day totals other apps wrote, per source app (HUD-26). Never this app's own.
  queryNutrition(options: { from: string; to: string }): Promise<{
    available: boolean
    rows: ImportedNutritionRow[]
    excluded_sources?: string[]
    error?: string
  }>
  nutritionAuthorization(): Promise<{
    available: boolean
    authorized?: string[]
    denied?: string[]
    notDetermined?: string[]
  }>
}

// Custom native plugin (ios/App/App/HealthKitPlugin.swift). Calls only
// resolve on iOS; on web they reject (guarded by IS_NATIVE callers).
export const HealthKit = registerPlugin<HealthKitPlugin>('HealthKit')
