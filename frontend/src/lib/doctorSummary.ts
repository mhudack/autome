/**
 * The one-page summary to take to the doctor (HUD-40): the API's shape,
 * every word the page adds, and the formatters it uses.
 *
 * All of the page's own copy lives in COPY so one test can read it:
 * backend/services/test_doctor_summary.py checks each string for advice and
 * diagnosis words and for UK spellings. Facts only — no reassurance, no
 * explaining what a figure means (CLAUDE.md, "Don't editorialize in the UI").
 */
import { formatResultValue, type BloodFlag } from '../hooks/useBloodTests'
import { formatDay } from './datetime'
import { SYMPTOMS } from './glp1'

export interface SummaryLabValue {
  date: string | null
  value: number | null
  /** A result the lab printed as text ("Reactive"); value is then null. */
  text?: string | null
  comparator: string | null
  flag: BloodFlag
  critical: boolean
  range_low: number | null
  range_high: number | null
  /** The point's own unit; differs from the series unit only when a
   *  reading couldn't be converted. */
  unit?: string | null
}

export interface SummaryLabMarker {
  name: string
  unit: string | null
  category: string | null
  values: SummaryLabValue[]
  measurements: number
}

export interface SummaryLabs {
  latest_report: { date: string | null; lab_name: string | null; markers: number; flagged: number } | null
  flagged: SummaryLabMarker[]
  flagged_total: number
  baseline?: SummaryLabMarker[]
}

export interface SummaryBloodPressureSitting {
  date: string | null
  systolic: number
  diastolic: number
  heart_rate: number | null
  n_readings: number | null
}

export interface SummaryBloodPressure {
  start: string
  end: string
  days: number
  sessions: number
  readings: number
  avg_systolic: number | null
  avg_diastolic: number | null
  avg_heart_rate: number | null
  latest: SummaryBloodPressureSitting | null
  recent: SummaryBloodPressureSitting[]
  source: string | null
}

export interface SummaryImagingStudy {
  study_type: string | null
  study_date: string | null
  body_part: string | null
  facility_name: string | null
  description: string | null
  impression: string | null
}

export interface SummaryGeneticComparison {
  entry_key: string
  label: string
  prior: string
  note?: string | null
  observed: string
  status: 'concordant-high' | 'discordant-high' | 'discordant-low' | 'mixed' | string
}

export interface SummaryNote { title: string | null; detail: string | null; date: string | null }

export interface SummaryMedications {
  notes: SummaryNote[]
  questionnaire: { answer: string | null; details: string | null } | null
}

export interface SummarySupplement {
  name: string
  kind?: 'supplement' | 'prescription' | 'otc'
  brand: string | null
  morning_dose: string | null
  evening_dose: string | null
  since: string | null
}

export interface SummaryGuidance {
  drug: string
  source: string | null
  level: string
  genes?: string | null
  confirmation?: string | null
  confirmation_label?: string | null
}

export interface SummaryPgxGene {
  gene: string
  diplotype: string | null
  phenotype: string | null
  status: string
  evidence_tier: string | null
  genotype_label?: string | null
  confirmation?: string | null
  confirmation_label?: string | null
  strand_note?: string | null
  assay?: string | null
  positions_assayed?: number | null
  positions_total?: number | null
  coverage_note?: string | null
  coverage_label?: string | null
  normal_phenotype?: boolean
  guidance: SummaryGuidance[]
}

export interface SummaryPgx {
  genes: SummaryPgxGene[]
  not_callable?: string[]
  not_determined?: { gene: string; detected: string | null }[]
  not_called: string[]
  generated_at: string | null
  provenance?: string | null
  tier_key?: string | null
  guidance_unlisted: number
}

export interface SummaryAverage {
  value: number
  days: number
  sources: string[]
  measure?: string | null
  definition?: string | null
}

export interface SummaryActivity {
  start: string
  end: string
  days: number
  sleep_seconds: SummaryAverage | null
  resting_heart_rate: SummaryAverage | null
  hrv: SummaryAverage | null
  steps: SummaryAverage | null
}

export interface SummaryGlp1Regimen {
  label: string
  compounded: boolean
  route: string
  dose_mg: number | null
  schedule: string
  interval_days: number | null
  started_on: string
  ended_on: string | null
  doses_taken: number
  doses_missed: number
  last_dose: string | null
}

export interface SummaryGlp1Period {
  label: string
  started_on: string
  ended_on: string | null
  weight_from: string | null
  weight_to: string | null
  weight_days: number | null
  weight_start: string | null
  weight_end: string | null
  weight_change: string | null
  fat_mass_change: string | null
  fat_share_pct: number | null
  source: string | null
}

export interface SummaryGlp1HbA1c {
  first_dose: string
  before: { date: string; value: number; unit: string | null } | null
  after: { date: string; value: number; unit: string | null } | null
  source: string
}

export interface SummaryGlp1 {
  regimens: SummaryGlp1Regimen[]
  periods: SummaryGlp1Period[]
  symptoms: {
    start: string
    end: string
    days: number
    days_logged: number
    items: { symptom: string; days: number; worst: string; last: string | null }[]
  } | null
  hba1c: SummaryGlp1HbA1c | null
}

export interface DoctorSummary {
  generated_on: string
  person: { date_of_birth: string | null } | null
  labs: SummaryLabs | null
  blood_pressure?: SummaryBloodPressure | null
  imaging?: SummaryImagingStudy[] | null
  medications: SummaryMedications | null
  allergies?: SummaryNote[] | null
  supplements: SummarySupplement[] | null
  pgx: SummaryPgx | null
  genetics?: SummaryGeneticComparison[] | null
  activity: SummaryActivity | null
  /** Absent (null) when the person doesn't track GLP-1 medicines. */
  glp1?: SummaryGlp1 | null
  questions: string[] | null
  errors: Record<string, string> | null
}

export type SummarySectionId =
  | 'questions'
  | 'labs'
  | 'baseline_labs'
  | 'blood_pressure'
  | 'imaging'
  | 'medications'
  | 'pgx'
  | 'genetics'
  | 'activity'
  | 'glp1'

export const COPY = {
  pageTitle: 'Doctor summary',
  sheetTitle: 'Health summary',
  print: 'Print',
  copyMarkdown: 'Copy text',
  copied: 'Copied',
  includeLabel: 'Sections',
  openInBrowser: 'Open in browser',
  entry: 'Doctor summary',
  born: 'Born',
  prepared: 'Prepared',
  questions: 'To discuss',
  labs: 'Flagged lab results',
  labsLabel: 'Latest value flagged',
  labsNone: 'No markers flagged at their latest measurement.',
  labsNoReports: 'No lab reports recorded.',
  baselineLabs: 'Key baseline labs',
  baselineLabsMeta: 'Latest value in range',
  latestReport: 'Latest report',
  markers: 'markers',
  flagged: 'flagged',
  labsMore: 'more flagged markers not shown',
  colMarker: 'Marker',
  colLatest: 'Latest',
  colFlag: 'Flag',
  colRange: 'Lab range',
  colEarlier: 'Earlier',
  critical: 'Critical',
  bloodPressure: 'Blood pressure',
  bloodPressureProtocol: 'ESH/NICE sitting average',
  bloodPressureNone: 'No blood pressure readings in this period.',
  bpAverage: 'Sitting average',
  bpLatest: 'Latest sitting',
  bpPulse: 'Average pulse',
  bpSittings: 'sittings',
  bpSitting: 'sitting',
  bpReadings: 'readings',
  bpRecent: 'Recent sittings',
  imaging: 'Imaging',
  imagingNone: 'No imaging studies recorded.',
  colDate: 'Date',
  colStudy: 'Study',
  colFacility: 'Facility',
  colImpression: 'Impression',
  medications: 'Medication notes',
  medsAndSuppsToggle: 'Meds & supplements',
  allergies: 'Allergies',
  noneRecorded: 'None recorded in Autome.',
  questionnaire: 'Questionnaire',
  supplements: 'Supplements',
  since: 'since',
  morning: 'morning',
  evening: 'evening',
  pgx: 'Drug–gene results',
  pgxNone: 'No genome on record.',
  colGene: 'Gene',
  colDiplotype: 'Diplotype',
  colPhenotype: 'Phenotype',
  colEvidence: 'Evidence',
  colGuidance: 'Guideline level by drug',
  unconfirmed: 'Unconfirmed',
  notCallable: 'Not callable from this input',
  notDetermined: 'Not determined',
  detected: 'Detected',
  unlisted: 'drug entries without a guideline level not shown',
  guidelineText: 'Guideline text: cpicpgx.org/guidelines, dpwg.org',
  genetics: 'Genetic–lab comparison',
  geneticsMeta: 'Prior vs. recorded measurement',
  geneticsFootnote: 'Polygenic percentiles reflect population reference panels; genotyping-array variants are not clinically confirmed.',
  colArea: 'Area',
  colPrior: 'Genetic prior',
  colObserved: 'Recorded measurement',
  colStatus: 'Comparison',
  statusConcordantHigh: 'Elevated prior · out-of-range measurement',
  statusDiscordantHigh: 'In-range measurement',
  statusDiscordantLow: 'Out-of-range without elevated prior',
  statusMixed: 'Mixed recent measurements',
  activity: 'Sleep and activity',
  activityNone: 'No sleep or activity data in this period.',
  sleep: 'Sleep',
  restingHr: 'Resting heart rate',
  hrv: 'HRV',
  steps: 'Steps',
  perDay: 'per day',
  average: 'Daily average',
  of: 'of',
  daysWord: 'days',
  lowestOvernight: 'lowest overnight',
  daytimeEstimate: 'daytime estimate',
  glp1: 'GLP-1 medicine',
  glp1None: 'No regimen recorded.',
  glp1Current: 'Current',
  glp1Past: 'Dose history',
  glp1Period: 'Weight by regimen',
  glp1Symptoms: 'Side effects',
  glp1Hba1c: 'HbA1c',
  colRegimen: 'Regimen',
  colDose: 'Dose',
  colDates: 'Dates',
  colDoses: 'Doses',
  colWeight: '7-day mean weight',
  colChange: 'Change',
  colFat: 'Fat mass',
  fatShare: 'of the change',
  colSymptom: 'Symptom',
  colDaysLogged: 'Days',
  colWorst: 'Worst',
  colLast: 'Last',
  taken: 'taken',
  missed: 'missed',
  lastDose: 'last',
  present: 'present',
  compounded: 'compounded',
  everyNDays: 'every {n} days',
  daysLogged: 'days with an entry',
  beforeFirstDose: 'On or before the first dose',
  afterFirstDose: 'After the first dose',
  firstDose: 'First dose',
  noSideEffects: 'No side effects logged in this period.',
  unavailable: "Couldn't be read.",
  loadFailed: "The summary couldn't be loaded.",
  retry: 'Retry',
  emptyTitle: 'Nothing to summarize',
  emptyBody: 'Lab reports, blood pressure, imaging, medications, supplements, a genome and a sleep tracker fill this page.',
  addData: 'Add data',
  healthHistory: 'Health History',
  footerFrom: 'From records in Autome',
} as const

const DAY: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }

/** "Aug 14, 2026", or an empty string for a missing date. */
export function day(v: string | null | undefined): string {
  return v ? formatDay(v, DAY) : ''
}

/** "8/14/2026": the en-US numeric date, where a column of them has to stay narrow. */
export function shortDay(v: string | null | undefined): string {
  return v ? formatDay(v, { month: 'numeric', day: 'numeric', year: 'numeric' }) : ''
}

/** "Sep 11 – Oct 10, 2026". */
export function period(start: string, end: string): string {
  const a = formatDay(start, { month: 'short', day: 'numeric', ...(start.slice(0, 4) !== end.slice(0, 4) ? { year: 'numeric' } : {}) })
  return `${a} – ${day(end)}`
}

export function flagWord(flag: BloodFlag, critical: boolean): string {
  const base = flag === 'H' ? 'High' : flag === 'L' ? 'Low' : flag === 'A' ? 'Abnormal' : ''
  return critical ? (base ? `${base} · ${COPY.critical}` : COPY.critical) : base
}

/** A result with its unit, three significant figures (THEME, "Type"); a
 *  result printed as text, as printed. */
export function resultText(v: SummaryLabValue, unit: string | null): string {
  if (v.value == null && v.text) return unit ? `${v.text} ${unit}` : v.text
  const n = formatResultValue(v.value, v.comparator)
  return unit ? `${n} ${unit}` : n
}

/** The lab's range as printed on the Blood tests page. */
export function rangeText(v: SummaryLabValue): string {
  const { range_low: lo, range_high: hi } = v
  if (lo != null && hi != null) return `${formatResultValue(lo)}–${formatResultValue(hi)}`
  if (hi != null) return `< ${formatResultValue(hi)}`
  if (lo != null) return `> ${formatResultValue(lo)}`
  return '—'
}

/** "7h 24m". */
export function duration(seconds: number): string {
  const m = Math.round(seconds / 60)
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`
}

const SOURCE_NAME: Record<string, string> = { oura: 'Oura', apple_health: 'Apple Health', withings: 'Withings' }

export function sourceNames(sources: string[]): string {
  return sources.map((s) => SOURCE_NAME[s] ?? s).join(', ')
}

/** A gene's drugs grouped by guideline and level, strongest first, each
 *  group carrying the array-genotype label when any entry in it rests on a
 *  chip-unconfirmed call. */
export function guidanceGroups(guidance: SummaryGuidance[]): { key: string; drugs: string[]; confirmation: string | null }[] {
  const order = ['Strong', 'Moderate', 'Optional']
  const groups = new Map<string, { key: string; drugs: string[]; confirmation: string | null }>()
  const sorted = guidance.toSorted((a, b) => order.indexOf(a.level) - order.indexOf(b.level))
  for (const r of sorted) {
    const key = [r.source, r.level].filter(Boolean).join(' ')
    const g = groups.get(key) ?? { key, drugs: [], confirmation: null }
    if (!g.drugs.includes(r.drug)) g.drugs.push(r.drug)
    if (r.confirmation_label) g.confirmation = r.confirmation_label
    groups.set(key, g)
  }
  return [...groups.values()]
}

export function hasActivity(a: SummaryActivity | null | undefined): boolean {
  return !!a && !!(a.sleep_seconds || a.resting_heart_rate || a.hrv || a.steps)
}

export function hasPgx(p: SummaryPgx | null | undefined): boolean {
  return !!p && (p.genes.length > 0 || (p.not_callable?.length ?? 0) > 0 || (p.not_determined?.length ?? 0) > 0
    || (p.not_called?.length ?? 0) > 0)
}

export function hasBaselineLabs(labs: SummaryLabs | null | undefined): boolean {
  return !!labs && (labs.baseline?.length ?? 0) > 0
}

export function hasBloodPressure(bp: SummaryBloodPressure | null | undefined): boolean {
  return !!bp && bp.sessions > 0 && bp.avg_systolic != null && bp.avg_diastolic != null
}

export function hasImaging(list: SummaryImagingStudy[] | null | undefined): boolean {
  return !!list && list.length > 0
}

export function hasGenetics(list: SummaryGeneticComparison[] | null | undefined): boolean {
  return !!list && list.length > 0
}

export function geneticStatusLabel(status: string): string {
  if (status === 'concordant-high') return COPY.statusConcordantHigh
  if (status === 'discordant-high') return COPY.statusDiscordantHigh
  if (status === 'discordant-low') return COPY.statusDiscordantLow
  if (status === 'mixed') return COPY.statusMixed
  return status
}

export function hasGlp1(g: SummaryGlp1 | null | undefined): boolean {
  return !!g && g.regimens.length > 0
}

const SYMPTOM_LABEL = new Map(SYMPTOMS.map((x) => [x.id, x.label]))

export function symptomName(id: string): string {
  return SYMPTOM_LABEL.get(id) ?? id.replace(/_/g, ' ')
}

/** "1 mg weekly", "0.25 mg every 10 days". */
export function regimenDose(r: SummaryGlp1Regimen): string {
  const mg = r.dose_mg == null ? '' : `${Number(r.dose_mg.toFixed(3))} mg`
  const when = r.schedule === 'every_n_days' && r.interval_days
    ? COPY.everyNDays.replace('{n}', String(r.interval_days))
    : r.schedule === 'every_n_days' ? '' : r.schedule
  return [mg, when].filter(Boolean).join(' ')
}

/** Whether the page has anything at all to show. */
export function isEmpty(s: DoctorSummary): boolean {
  if (s.errors && Object.keys(s.errors).length > 0) return false
  return !s.labs?.latest_report
    && !hasBaselineLabs(s.labs)
    && !hasBloodPressure(s.blood_pressure)
    && !hasImaging(s.imaging)
    && !(s.medications?.notes?.length) && !s.medications?.questionnaire
    && !(s.allergies?.length)
    && !(s.supplements?.length)
    && !hasPgx(s.pgx)
    && !hasGenetics(s.genetics)
    && !hasActivity(s.activity)
    && !hasGlp1(s.glp1)
}

/** Plain Markdown summary of the selected sections, for pasting into a portal
 *  message or email. Restates the same facts printed on the sheet. */
export function formatDoctorSummaryMarkdown(
  s: DoctorSummary,
  name: string | null,
  hidden: ReadonlySet<SummarySectionId>,
): string {
  const lines: string[] = []
  const dob = s.person?.date_of_birth
  const headerMeta = [name, dob ? `${COPY.born} ${day(dob)}` : null, `${COPY.prepared} ${day(s.generated_on)}`]
    .filter(Boolean).join(' · ')
  lines.push(`# ${COPY.sheetTitle}`)
  if (headerMeta) lines.push(headerMeta)

  const errors = s.errors ?? {}
  const show = (id: SummarySectionId) => !hidden.has(id)

  if (show('questions') && (s.questions?.length ?? 0) > 0) {
    lines.push('', `## ${COPY.questions}`)
    for (const q of s.questions!) lines.push(`- ${q}`)
  }

  if (show('labs') && (errors.labs || s.labs?.latest_report)) {
    lines.push('', `## ${COPY.labs}`)
    if (errors.labs) {
      lines.push(COPY.unavailable)
    } else if (s.labs?.latest_report) {
      const r = s.labs.latest_report
      const meta = [`${COPY.latestReport} ${day(r.date)}`, r.lab_name, `${r.markers} ${COPY.markers}`, `${r.flagged} ${COPY.flagged}`]
        .filter(Boolean).join(' · ')
      lines.push(meta)
      if (s.labs.flagged.length === 0) {
        lines.push(COPY.labsNone)
      } else {
        for (const m of s.labs.flagged) {
          const [latest, ...earlier] = m.values
          if (!latest) continue
          const flag = flagWord(latest.flag, latest.critical)
          const prev = earlier.length
            ? ` (${COPY.colEarlier.toLowerCase()}: ${earlier.map((v) => `${resultText(v, v.unit && v.unit !== m.unit ? v.unit : null)}${v.flag ? ` ${v.flag}` : ''} ${shortDay(v.date)}`).join(', ')})`
            : ''
          lines.push(`- **${m.name}**: ${resultText(latest, latest.unit ?? m.unit)} [${flag}] (${COPY.colRange.toLowerCase()} ${rangeText(latest)}, ${shortDay(latest.date)})${prev}`)
        }
      }
    }
  }

  if (show('baseline_labs') && hasBaselineLabs(s.labs)) {
    lines.push('', `## ${COPY.baselineLabs}`)
    for (const m of s.labs!.baseline!) {
      const [latest, prior] = m.values
      if (!latest) continue
      const prev = prior
        ? ` (${COPY.colEarlier.toLowerCase()}: ${resultText(prior, prior.unit && prior.unit !== m.unit ? prior.unit : null)}${prior.flag ? ` ${prior.flag}` : ''} ${shortDay(prior.date)})`
        : ''
      lines.push(`- **${m.name}**: ${resultText(latest, latest.unit ?? m.unit)} (${COPY.colRange.toLowerCase()} ${rangeText(latest)}, ${shortDay(latest.date)})${prev}`)
    }
  }

  if (show('blood_pressure') && (errors.blood_pressure || hasBloodPressure(s.blood_pressure))) {
    if (errors.blood_pressure) {
      lines.push('', `## ${COPY.bloodPressure}`, COPY.unavailable)
    } else if (hasBloodPressure(s.blood_pressure)) {
      const bp = s.blood_pressure!
      const unitWord = bp.sessions === 1 ? COPY.bpSitting : COPY.bpSittings
      lines.push('', `## ${COPY.bloodPressure} (${period(bp.start, bp.end)} · ${bp.sessions} ${unitWord} · ${COPY.bloodPressureProtocol})`)
      lines.push(`- ${COPY.bpAverage}: **${bp.avg_systolic}/${bp.avg_diastolic} mmHg**${bp.avg_heart_rate != null ? ` · ${bp.avg_heart_rate} bpm` : ''}`)
      if (bp.latest) {
        lines.push(`- ${COPY.bpLatest}: ${bp.latest.systolic}/${bp.latest.diastolic} mmHg (${day(bp.latest.date)})`)
      }
    }
  }

  if (show('imaging') && (errors.imaging || hasImaging(s.imaging))) {
    lines.push('', `## ${COPY.imaging}`)
    if (errors.imaging) {
      lines.push(COPY.unavailable)
    } else {
      for (const st of s.imaging!) {
        const title = [st.study_type, st.body_part || st.description].filter(Boolean).join(' ')
        const meta = [day(st.study_date), st.facility_name].filter(Boolean).join(' · ')
        const metaPart = meta ? ` (${meta})` : ''
        lines.push(`- **${title || 'Study'}**${metaPart}${st.impression ? `: ${st.impression}` : ''}`)
      }
    }
  }

  if (show('medications')) {
    const hasMed = !!errors.medications || (s.medications?.notes?.length ?? 0) > 0 || !!s.medications?.questionnaire
    const hasAllergy = !!errors.allergies || (s.allergies?.length ?? 0) > 0
    const hasSupp = !!errors.supplements || (s.supplements?.length ?? 0) > 0
    if (hasMed) {
      lines.push('', `## ${COPY.medications}`)
      if (errors.medications) {
        lines.push(COPY.unavailable)
      } else {
        for (const n of s.medications?.notes ?? []) {
          lines.push(`- **${n.title || '—'}**${n.detail ? ` — ${n.detail}` : ''}${n.date ? ` (${day(n.date)})` : ''}`)
        }
        if (s.medications?.questionnaire) {
          lines.push(`- ${COPY.questionnaire}: ${[s.medications.questionnaire.answer, s.medications.questionnaire.details].filter(Boolean).join(' · ')}`)
        }
      }
    }
    if (hasAllergy) {
      lines.push('', `## ${COPY.allergies}`)
      if (errors.allergies) {
        lines.push(COPY.unavailable)
      } else {
        for (const a of s.allergies ?? []) {
          lines.push(`- **${a.title || '—'}**${a.detail ? ` — ${a.detail}` : ''}`)
        }
      }
    }
    if (hasSupp) {
      lines.push('', `## ${COPY.supplements}`)
      if (errors.supplements) {
        lines.push(COPY.unavailable)
      } else {
        for (const sup of s.supplements ?? []) {
          const doses = [sup.morning_dose && `${sup.morning_dose} ${COPY.morning}`, sup.evening_dose && `${sup.evening_dose} ${COPY.evening}`]
            .filter(Boolean).join(', ')
          const sub = [doses, sup.brand, sup.since ? `${COPY.since} ${day(sup.since)}` : null].filter(Boolean).join(' · ')
          lines.push(`- **${sup.name}**${sub ? ` — ${sub}` : ''}`)
        }
      }
    }
  }

  if (show('pgx') && (errors.pgx || hasPgx(s.pgx))) {
    lines.push('', `## ${COPY.pgx}${!errors.pgx && s.pgx?.provenance ? ` (${s.pgx.provenance})` : ''}`)
    if (errors.pgx) {
      lines.push(COPY.unavailable)
    } else if (s.pgx) {
      for (const g of s.pgx.genes) {
        // Never print raw single-variant diplotype when genotype_label was withheld
        // (phenotype is also absent when withheld).
        const withheldSingle = !g.genotype_label && !g.phenotype
        const callPart = withheldSingle ? '' : (g.diplotype ? ` ${g.diplotype}` : '')
        const pheno = g.genotype_label || g.phenotype || '—'
        const evidence = g.confirmation_label ? COPY.unconfirmed : g.evidence_tier
        const caveats = [
          evidence ? `${COPY.colEvidence}: ${evidence}` : null,
          g.confirmation_label || null,
          g.genotype_label && g.strand_note ? g.strand_note : null,
          g.coverage_label || null,
          g.coverage_note || null,
        ].filter(Boolean)
        const caveatPart = caveats.length ? ` [${caveats.join(' · ')}]` : ''
        const guid = !g.normal_phenotype && g.guidance.length > 0
          ? ` — ${guidanceGroups(g.guidance).map((grp) => `${grp.key}: ${grp.drugs.join(', ')}${grp.confirmation ? ` (${grp.confirmation})` : ''}`).join('; ')}`
          : ''
        lines.push(`- **${g.gene}**${callPart} · ${pheno}${caveatPart}${guid}`)
      }
      const notCallable = s.pgx.not_callable ?? []
      const notDetermined = s.pgx.not_determined ?? []
      if (notCallable.length > 0) lines.push(`${COPY.notCallable}: ${notCallable.join(', ')}`)
      if (notDetermined.length > 0) {
        lines.push(`${COPY.notDetermined}: ${notDetermined.map((d) => d.detected ? `${d.gene} (${COPY.detected}: ${d.detected})` : d.gene).join(', ')}`)
      }
      if (s.pgx.genes.length > 0 && s.pgx.tier_key) lines.push(s.pgx.tier_key)
      if (s.pgx.genes.length > 0) lines.push(COPY.guidelineText)
    }
  }

  if (show('genetics') && (errors.genetics || hasGenetics(s.genetics))) {
    lines.push('', `## ${COPY.genetics}`)
    if (errors.genetics) {
      lines.push(COPY.unavailable)
    } else {
      for (const row of s.genetics!) {
        const notePart = row.note ? ` [${row.note}]` : ''
        lines.push(`- **${row.label}**: ${row.prior}${notePart} · ${row.observed} (${geneticStatusLabel(row.status)})`)
      }
      lines.push(COPY.geneticsFootnote)
    }
  }

  if (show('activity') && (errors.activity || hasActivity(s.activity))) {
    if (errors.activity) {
      lines.push('', `## ${COPY.activity}`, COPY.unavailable)
    } else if (hasActivity(s.activity)) {
      const a = s.activity!
      lines.push('', `## ${COPY.activity} (${period(a.start, a.end)})`)
      if (a.sleep_seconds) lines.push(`- ${COPY.sleep}: ${duration(a.sleep_seconds.value)} (${a.sleep_seconds.days}/${a.days} ${COPY.daysWord})`)
      if (a.resting_heart_rate) lines.push(`- ${COPY.restingHr}: ${Math.round(a.resting_heart_rate.value)} bpm (${a.resting_heart_rate.days}/${a.days} ${COPY.daysWord})`)
      if (a.hrv) lines.push(`- ${COPY.hrv}: ${Math.round(a.hrv.value)} ms (${a.hrv.days}/${a.days} ${COPY.daysWord})`)
      if (a.steps) lines.push(`- ${COPY.steps}: ${Math.round(a.steps.value).toLocaleString('en-US')} ${COPY.perDay} (${a.steps.days}/${a.days} ${COPY.daysWord})`)
    }
  }

  if (show('glp1') && (errors.glp1 || hasGlp1(s.glp1))) {
    lines.push('', `## ${COPY.glp1}`)
    if (errors.glp1) {
      lines.push(COPY.unavailable)
    } else if (hasGlp1(s.glp1)) {
      for (const r of s.glp1!.regimens) {
        lines.push(`- **${r.label}** ${regimenDose(r)} (${shortDay(r.started_on)} – ${r.ended_on ? shortDay(r.ended_on) : COPY.present} · ${r.doses_taken} ${COPY.taken})`)
      }
    }
  }

  lines.push('', `_${COPY.footerFrom}_`)
  return lines.join('\n')
}
