/**
 * Pure, React-free synthesis helpers for the Workouts Fitness Brief.
 *
 * 100% data-driven and generic across users — zero hardcoded personal figures.
 * Combines real workouts, Oura readiness, Oura or Apple Health VO2 max, Withings body
 * composition, Levine PhenoAge, training-relevant blood tests, and strictly
 * T1/T2 genetic signals, degrading cleanly whenever any source is absent.
 */
import type {
  BriefLift,
  FitnessBriefResponse,
  MuscleBalanceRow,
  OuraWidgetPayload,
  PhenoAgeBrief,
} from '../hooks/useFitnessBrief'
import type { WorkoutsHome } from '../hooks/useWorkoutsHome'
import type { DailyReadiness, DailyScores } from '../hooks/useOura'
import type { VitalsDay } from '../hooks/useAppleHealth'
import type { WithingsAverages, WithingsSummary } from '../hooks/useWithings'
import type { BiomarkerTrend } from '../hooks/useBloodTests'
import { formatResultValue } from '../hooks/useBloodTests'
import type { PriorPhenotypeEntry, PrsScore } from '../types'
import { daysSince, isOutOfDate, measuredLabel } from './freshness'
import {
  formatBodyWeight,
  formatBodyWeightDelta,
  formatLift,
  METRIC_UNITS,
  roundHalf,
  toLift,
  type Units,
} from './units'

export type BriefTone = 'good' | 'bad' | 'neutral'

export interface ReadinessSummary {
  available: boolean
  tone: BriefTone
  sourceLabel: string
  headline: string
  detail: string
  score: number | null
  hrv: number | null
  hrvDeltaPct: number | null
  rhr: number | null
  rhrDeltaBpm: number | null
  sleepText: string | null
  tempText: string | null
  highTemp: boolean
  plannedToday: { id: number; name: string; setCount: number | null } | null
}

export interface FitnessPillar {
  id: 'strength' | 'cardio' | 'aging'
  title: string
  role: string
  value: string
  unit: string
  tone: BriefTone
  points: number[]
  band?: [number, number]
  summary: string
  meta: string
  whyCare: string
  meaning: string
  dnaNote: string | null
  advice: string[]
  history: { date: string; val: string; note: string }[]
}

export interface FitnessGap {
  id: string
  title: string
  role: string
  value: string
  unit: string
  flag: boolean
  whyCare: string
  meaning: string
  advice: string[]
  liftName?: string
}

export interface DnaLabContextItem {
  id: string
  source: string
  title: string
  value: string
  note: string
  briefSummary: string
  flag?: boolean
  whyCare: string
  summary: string
  linkTo: string
  linkLabel: string
}

export interface AgingProjection {
  currentAge: number
  currentVo2: number
  vo2TierLabel: string | null
  vo2AsOf?: string | null
  vo2OutOfDate?: boolean
  projectedAt85: number
  projectedAgeTarget: number
  independenceThreshold: number
  ages: number[]
  yourPath: number[]
  untrainedPath: number[]
  averagePeerPath: number[] | null
}

export interface Zone2WeekBar {
  weekStart: string
  zone2Minutes: number
  goalMet: boolean
  vigorousMinutes: number
}

export interface WorkoutsBriefInput {
  fitness: FitnessBriefResponse | null | undefined
  home: WorkoutsHome | null | undefined
  ouraWidget: OuraWidgetPayload | null | undefined
  ouraReadiness: DailyReadiness[] | null | undefined
  ouraScores: DailyScores[] | null | undefined
  vitals: VitalsDay[] | null | undefined
  withingsSummary: WithingsSummary | null | undefined
  withingsAverages: WithingsAverages | null | undefined
  phenoAge: PhenoAgeBrief | null | undefined
  bloodTrends: BiomarkerTrend[] | null | undefined
  priorEntries: PriorPhenotypeEntry[] | null | undefined
  prsScores: PrsScore[] | null | undefined
  units?: Units
  /** Live in-progress workout (from useActiveWorkout or home.active). */
  activeWorkout?: { name?: string | null } | null
  /** Local 24-hour clock hour (0-23); defaults to current browser hour. */
  localHour?: number
}

export interface WorkoutsBriefModel {
  readiness: ReadinessSummary
  verdict: FitnessPillar[]
  gaps: FitnessGap[]
  dnaAndLabs: DnaLabContextItem[]
  lifts: BriefLift[]
  muscleBalance: MuscleBalanceRow[]
  agingProjection: AgingProjection | null
  hasAgeYears: boolean
  hasVo2Max: boolean
  latestVo2Source: 'lab' | 'wearable' | null
  zone2Weeks: Zone2WeekBar[]
  zone2GoalMinutes: number
  zone2RangeText: string | null
  vigorousThresholdBpm: number | null
  bodyWeightKg: number | null
  leanMassText: string | null
  leanMassIs7dAvg: boolean
  leanMassDeltaText: string | null
  phenoAgeText: string | null
  phenoAgeDeltaText: string | null
  vascularAgeText: string | null
  gripStrengthText: string | null
  hasDnaOrLabs: boolean
}

function norm(s: string | null | undefined): string {
  return (s || '').trim().toLowerCase()
}

function asArray<T>(val: T[] | null | undefined): T[] {
  return Array.isArray(val) ? val : []
}

function sortByDayAsc<T extends { day?: string | null }>(rows: T[] | null | undefined): T[] {
  return [...asArray(rows)].sort((a, b) => (a.day || '').localeCompare(b.day || ''))
}

function mean(nums: number[]): number | null {
  const valid = nums.filter((n) => Number.isFinite(n))
  if (!valid.length) return null
  return valid.reduce((a, b) => a + b, 0) / valid.length
}

function formatSleepSeconds(sec: number | null | undefined): string | null {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return null
  const totalMin = Math.round(sec / 60)
  const h = Math.floor(totalMin / 60)
  const m = totalMin % 60
  return h > 0 ? `${h}h ${m}m` : `${m}m`
}

function formatTempDev(deltaC: number | null | undefined, unit: Units['temperature']): string | null {
  if (deltaC == null || !Number.isFinite(deltaC)) return null
  const scaled = unit === 'f' ? deltaC * 1.8 : deltaC
  const rounded = roundHalf(scaled, 1)
  const sign = rounded > 0 ? '+' : rounded < 0 ? '−' : ''
  const suffix = unit === 'f' ? '\u00B0F' : '\u00B0C'
  return `${sign}${Math.abs(rounded).toFixed(1)}${suffix}`
}

function formatOrdinal(n: number): string {
  const v = Math.round(n)
  const mod100 = v % 100
  const suffix =
    mod100 >= 11 && mod100 <= 13
      ? 'th'
      : v % 10 === 1
        ? 'st'
        : v % 10 === 2
          ? 'nd'
          : v % 10 === 3
            ? 'rd'
            : 'th'
  return `${v}${suffix}`
}

function normalizeSex(sex: string | null | undefined): 'male' | 'female' | null {
  const s = (sex || '').trim().toLowerCase()
  if (s === 'male' || s === 'm' || s === 'xy') return 'male'
  if (s === 'female' || s === 'f' || s === 'xx') return 'female'
  return null
}

/** Age- and sex-adjusted FRIEND/ACSM reference VO2 max median (mL/kg/min). */
function referenceVo2Median(age: number, sex: 'male' | 'female'): number {
  const isFemale = sex === 'female'
  const base = isFemale ? 36.5 : 43.0
  const slope = isFemale ? 0.28 : 0.34
  return Math.max(18, base - Math.max(0, age - 25) * slope)
}

function classifyVo2Tier(vo2: number, age: number, sex: 'male' | 'female'): string {
  const med = referenceVo2Median(age, sex)
  const ratio = vo2 / med
  if (ratio >= 1.28) return 'Elite (Top 5% for age)'
  if (ratio >= 1.12) return 'High (Top 20% for age)'
  if (ratio >= 0.96) return 'Above average for age'
  if (ratio >= 0.84) return 'Below average for age'
  return 'Low for age'
}

export function buildAgingProjection(
  vo2: number | null,
  ageYears: number | null,
  sex: string | null,
): AgingProjection | null {
  if (vo2 == null || !Number.isFinite(vo2) || vo2 <= 0) return null
  if (ageYears == null || !Number.isFinite(ageYears) || ageYears < 18 || ageYears >= 88) return null

  const startAge = Math.round(ageYears)
  const endAge = 90
  const steps = Math.min(5, Math.max(1, endAge - startAge))
  const seen = new Set<number>()
  const ages: number[] = []
  for (let i = 0; i <= steps; i++) {
    const a = i === 0 ? startAge : i === steps ? endAge : Math.round(startAge + ((endAge - startAge) * i) / steps)
    if (!seen.has(a)) {
      seen.add(a)
      ages.push(a)
    }
  }

  // Maintained structured aerobic + resistance training slows age-related VO2 decline (~6%/decade)
  // compared with sedentary aging (~10%/decade). Educational projection model, not a clinical forecast.
  const yourPath = ages.map((a) => {
    const dec = (a - startAge) / 10
    return roundHalf(vo2 * Math.pow(0.94, dec), 1)
  })
  const untrainedPath = ages.map((a) => {
    const dec = (a - startAge) / 10
    return roundHalf(vo2 * Math.pow(0.90, dec), 1)
  })

  const knownSex = normalizeSex(sex)
  let averagePeerPath: number[] | null = null
  let vo2TierLabel: string | null = null
  if (knownSex) {
    const peerStart = referenceVo2Median(startAge, knownSex)
    averagePeerPath = ages.map((a) => {
      const dec = (a - startAge) / 10
      return roundHalf(peerStart * Math.pow(0.90, dec), 1)
    })
    vo2TierLabel = classifyVo2Tier(vo2, startAge, knownSex)
  }

  const projectedAgeTarget = startAge < 85 ? 85 : endAge
  const projectedAt85 = roundHalf(vo2 * Math.pow(0.94, Math.max(0, projectedAgeTarget - startAge) / 10), 1)

  return {
    currentAge: startAge,
    currentVo2: roundHalf(vo2, 1),
    vo2TierLabel,
    projectedAt85,
    projectedAgeTarget,
    independenceThreshold: 18,
    ages,
    yourPath,
    untrainedPath,
    averagePeerPath,
  }
}

function formatTodayTraining(
  sessions: Array<{ name?: string | null; minutes?: number | null; hard_sets?: number | null }>,
  totalMinutes: number,
  totalHardSets: number,
): string {
  const count = sessions.length
  const mins =
    totalMinutes > 0
      ? Math.round(totalMinutes)
      : Math.round(sessions.reduce((acc, s) => acc + (s.minutes ?? 0), 0))
  const sets =
    totalHardSets > 0
      ? Math.round(totalHardSets)
      : Math.round(sessions.reduce((acc, s) => acc + (s.hard_sets ?? 0), 0))

  if (count === 1) {
    const rawName = (sessions[0].name || '').trim()
    const name = rawName && rawName.toLowerCase() !== 'workout' ? rawName : 'a workout'
    const bits = [sets > 0 ? `${sets} sets` : null, mins > 0 ? `${mins} min` : null].filter(Boolean)
    return bits.length ? `${name} (${bits.join(', ')})` : name
  }
  const bits = [mins > 0 ? `${mins} min` : null, sets > 0 ? `${sets} sets` : null].filter(Boolean)
  return bits.length ? `${count} sessions (${bits.join(', ')})` : `${count} sessions`
}

function buildReadiness(input: WorkoutsBriefInput, units: Units): ReadinessSummary {
  const widget = input.ouraWidget
  // Backend Oura/Apple Health series return newest-first (DESC); normalize ASC so
  // index [length - 1] is always latest and slice(0, -1) forms the prior baseline.
  const rList = sortByDayAsc(input.ouraReadiness)
  const sList = sortByDayAsc(input.ouraScores)
  const vitals = sortByDayAsc(input.vitals)
  const planned = asArray(input.home?.planned_today)[0] ?? null
  const todaySessions = asArray(input.home?.today?.sessions)
  const todayMinutes =
    input.home?.today?.minutes ??
    todaySessions.reduce((acc, s) => acc + (s.minutes ?? 0), 0)
  const todayHardSets =
    input.home?.today?.hard_sets ??
    todaySessions.reduce((acc, s) => acc + (s.hard_sets ?? 0), 0)
  const liveSession = input.activeWorkout ?? input.home?.active ?? null
  const hour =
    typeof input.localHour === 'number' && Number.isFinite(input.localHour)
      ? input.localHour
      : new Date().getHours()

  const latestReadiness = rList.length ? rList[rList.length - 1] : null
  const latestScoreRow = sList.length ? sList[sList.length - 1] : null
  const latestVitals = [...vitals].reverse().find((v) => v.hrv || v.resting_heart_rate || v.sleep)

  const score = widget?.readiness_score ?? latestReadiness?.score ?? latestScoreRow?.readiness_score ?? null
  const hrv = widget?.hrv ?? latestScoreRow?.average_hrv ?? latestVitals?.hrv?.value ?? null
  const rhr = widget?.resting_heart_rate ?? latestVitals?.resting_heart_rate?.value ?? null
  // Both Oura total_sleep_duration and Apple Health vitals.sleep.value are already in seconds.
  const sleepSec = latestScoreRow?.total_sleep_duration ?? latestVitals?.sleep?.value ?? null
  const tempDev = latestReadiness?.temperature_deviation ?? null

  // Baselines from trailing 30d Oura scores / vitals
  const hrvSeries = sList.map((d) => d.average_hrv).filter((x): x is number => x != null && Number.isFinite(x))
  const hrvBase = mean(hrvSeries.length >= 5 ? hrvSeries.slice(0, -1) : vitals.map((v) => v.hrv?.value ?? NaN))
  const hrvDeltaPct = hrv != null && hrvBase && hrvBase > 0 ? Math.round(((hrv - hrvBase) / hrvBase) * 100) : null

  const rhrSeries = vitals.map((v) => v.resting_heart_rate?.value ?? NaN).filter(Number.isFinite)
  const rhrBase = mean(rhrSeries.length >= 5 ? rhrSeries.slice(0, -1) : rhrSeries)
  const rhrDeltaBpm = rhr != null && rhrBase != null ? Math.round(rhr - rhrBase) : null

  const available = score != null || hrv != null || rhr != null
  if (!available) {
    return {
      available: false,
      tone: 'neutral',
      sourceLabel: 'Readiness',
      headline: 'Connect Oura or Apple Health to see daily training readiness alongside your workouts.',
      detail: '',
      score: null,
      hrv: null,
      hrvDeltaPct: null,
      rhr: null,
      rhrDeltaBpm: null,
      sleepText: null,
      tempText: null,
      highTemp: false,
      plannedToday: planned
        ? { id: planned.id, name: planned.name || 'Planned workout', setCount: planned.set_count ?? null }
        : null,
    }
  }

  const highTemp = tempDev != null && tempDev >= 0.4
  const lowScore = score != null && score < 68
  const elevatedRhr = rhrDeltaBpm != null && rhrDeltaBpm >= 4
  const lowHrv = hrvDeltaPct != null && hrvDeltaPct <= -12
  const strained = lowScore || (elevatedRhr && lowHrv)
  const strongMorning =
    (score != null && score >= 80) || (score == null && (hrvDeltaPct ?? 0) >= 0 && (rhrDeltaBpm ?? 0) <= 1)

  const morningSource = score != null ? 'morning Oura' : 'morning recovery'
  let tone: BriefTone = highTemp || strained ? 'bad' : strongMorning ? 'good' : 'neutral'
  let sourceLabel = score != null ? 'Today’s training readiness · Oura' : 'Today’s recovery signal'
  let headline = 'Steady baseline — normal training load fits well today.'

  const hasTrainedToday = todaySessions.length > 0
  const todaySummary = hasTrainedToday
    ? formatTodayTraining(todaySessions, todayMinutes, todayHardSets)
    : ''
  const heavyDay = todaySessions.length >= 2 || todayMinutes >= 60 || todayHardSets >= 15

  if (liveSession) {
    const liveName = (liveSession.name || '').trim() || 'Workout'
    sourceLabel = `Training now · ${morningSource}`
    if (highTemp) {
      tone = 'bad'
      headline = `Body temperature was elevated this morning — keep ${liveName} easy or stop early if you feel unwell.`
    } else if (hasTrainedToday) {
      headline = `${liveName} in progress after ${todaySummary} earlier today — hydrate and prioritize recovery afterward.`
    } else if (strained) {
      headline = `${liveName} in progress — morning recovery was strained, so keep effort controlled and focus on technique.`
    } else if (strongMorning) {
      headline = `${liveName} in progress — strong morning readiness${score != null ? ` (${Math.round(score)})` : ''}; refuel and hydrate afterward.`
    } else {
      headline = `${liveName} in progress — steady morning baseline; hydrate and refuel afterward.`
    }
  } else if (hasTrainedToday) {
    sourceLabel = `Trained today · ${morningSource}`
    if (highTemp) {
      tone = 'bad'
      headline = `Body temperature was elevated this morning — you’ve already logged ${todaySummary} today; stop here and prioritize rest, fluids, and sleep.`
    } else if (heavyDay) {
      tone = strained ? 'neutral' : 'good'
      headline = strained
        ? `Big training day logged — ${todaySummary}. Morning recovery was strained, so prioritize protein, hydration, and sleep.`
        : `Big training day logged — ${todaySummary}. Shift focus to protein, hydration, and sleep recovery.`
    } else if (hour >= 18) {
      headline = `Logged ${todaySummary} today. Good work — shift focus to protein, hydration, and sleep tonight.`
    } else if (strained) {
      headline = `Logged ${todaySummary} today — morning recovery was strained, so keep the rest of the day light.`
    } else {
      headline = `Logged ${todaySummary} today — solid work done. Keep moving lightly if you want, or shift into recovery.`
    }
  } else if (highTemp) {
    tone = 'bad'
    headline =
      tempDev >= 0.5 || elevatedRhr || lowHrv
        ? 'Elevated body temperature — prioritize rest and hydration today, and check for fever or illness symptoms before training.'
        : 'Body temperature is above baseline — rest if you feel unwell or febrile; isolated mild shifts can also be normal cycle variation.'
  } else if (hour >= 20) {
    sourceLabel = `Evening recovery · ${morningSource}`
    if (strained) {
      tone = 'bad'
      headline = 'Recovery markers were strained today — keep tonight easy and protect sleep.'
    } else {
      headline = 'Late in the day — stick to light mobility or wind down tonight to protect sleep.'
    }
  } else if (strained) {
    tone = 'bad'
    headline = 'Favor easy Zone 2, mobility, or rest today — recovery markers are strained.'
  } else if (strongMorning) {
    tone = 'good'
    headline = 'Green light for heavy lifting or peak intervals today.'
  }

  const bits: string[] = []
  if (hrv != null) {
    bits.push(
      hrvDeltaPct != null
        ? `HRV ${Math.round(hrv)} ms (${hrvDeltaPct >= 0 ? '+' : ''}${hrvDeltaPct}% vs baseline)`
        : `HRV ${Math.round(hrv)} ms`,
    )
  }
  if (rhr != null) bits.push(`resting HR ${Math.round(rhr)} bpm`)
  const tempText = formatTempDev(tempDev, units.temperature)
  if (highTemp && tempText) bits.push(`body temperature ${tempText}`)

  return {
    available: true,
    tone,
    sourceLabel,
    headline,
    detail: bits.join(' · '),
    score: score != null ? Math.round(score) : null,
    hrv: hrv != null ? Math.round(hrv) : null,
    hrvDeltaPct,
    rhr: rhr != null ? Math.round(rhr) : null,
    rhrDeltaBpm,
    sleepText: formatSleepSeconds(sleepSec),
    tempText,
    highTemp,
    plannedToday: planned
      ? { id: planned.id, name: planned.name || 'Planned workout', setCount: planned.set_count ?? null }
      : null,
  }
}

function findTrend(trends: BiomarkerTrend[], canonicalIds: string[], exactNames: string[]): BiomarkerTrend | null {
  const cidSet = new Set(canonicalIds)
  const nameSet = new Set(exactNames.map((n) => n.toLowerCase()))
  for (const t of trends) {
    if (t.unresolved || !t.data_points.length) continue
    if (t.canonical_id && cidSet.has(t.canonical_id.toLowerCase())) return t
    if (nameSet.has(norm(t.biomarker_name))) return t
  }
  return null
}

function buildDnaAndLabs(
  input: WorkoutsBriefInput,
  hasStrengthTraining: boolean,
): DnaLabContextItem[] {
  const out: DnaLabContextItem[] = []
  const trends = asArray(input.bloodTrends)
  const priors = asArray(input.priorEntries).filter((p) => p?.prior_available)
  const prsScores = asArray(input.prsScores).filter(
    (s) =>
      s &&
      (s.evidence_tier === 'T1' || s.evidence_tier === 'T2') &&
      s.category !== 'fun' &&
      s.panel !== 'fun' &&
      typeof s.percentile === 'number',
  )

  const priorByKey = new Map<string, PriorPhenotypeEntry>()
  for (const p of priors) priorByKey.set(p.entry_key, p)

  // 1. SLCO1B1 (T1) + Creatine Kinase
  const slco = priorByKey.get('slco1b1_lipids')
  const hasReducedSlco = Boolean(slco && slco.prior_value?.level === 'high')
  const ck = findTrend(trends, ['creatine_kinase'], ['creatine kinase', 'ck'])
  const ckPts = ck?.data_points ?? []
  const ckLatest = ckPts.length ? ckPts[ckPts.length - 1] : null
  const ckElevated = ckLatest?.value != null && (ckLatest.flag === 'H' || ckLatest.flag === 'A')
  if (hasReducedSlco || ckElevated) {
    const dip = slco?.prior_value?.pgx?.diplotype
    const ckUnitNorm = norm(ck?.unit)
    const isUl = ckUnitNorm === 'u/l' || ckUnitNorm === 'iu/l' || ckUnitNorm === 'units/l'
    const ckVal = ckLatest?.value != null ? `${formatResultValue(ckLatest.value)}${ck?.unit ? ` ${ck.unit}` : ''}` : null
    const ckSevere = ckElevated && isUl && ckLatest!.value! >= 1000
    const ckModerate = ckElevated && isUl && ckLatest!.value! >= 500 && !ckSevere
    const ckRepeatedHigh =
      ckPts.length >= 2 &&
      (ckPts[ckPts.length - 1].flag === 'H' || ckPts[ckPts.length - 1].flag === 'A') &&
      (ckPts[ckPts.length - 2].flag === 'H' || ckPts[ckPts.length - 2].flag === 'A')

    const note = ckSevere
      ? 'Urgent clinical review'
      : ckModerate || ckRepeatedHigh
        ? 'Clinician review'
        : ckElevated
          ? 'Post-lifting context'
          : 'Baseline note'

    let summary: string
    let briefSummary: string
    if (ckSevere) {
      summary = `Your latest CK measured ${ckVal} — well above typical mild post-workout rises. Seek prompt clinical evaluation, especially if you have severe muscle pain, swelling, weakness, or dark urine.${hasReducedSlco ? ' Because you carry a reduced-function SLCO1B1 variant, contact your prescriber promptly if you are taking a statin.' : ''}`
      briefSummary = `CK reflects muscle breakdown and can rise mildly after lifting, but ${ckVal} is well above normal post-workout soreness — seek prompt clinical review${hasReducedSlco ? ' (especially if taking a statin given SLCO1B1)' : ''}.`
    } else if (ckModerate || ckRepeatedHigh) {
      summary = `Your latest CK measured ${ckVal}${ckRepeatedHigh ? ' across consecutive draws' : ''}. Discuss this with your clinician to rule out medication, thyroid, or muscle causes before attributing it to training.${hasReducedSlco ? ' Because of your SLCO1B1 call, review this promptly with your prescriber if you currently take a statin.' : ''}`
      briefSummary = `CK tracks muscle breakdown and often rises after heavy lifting, but ${ckRepeatedHigh ? 'repeated elevations warrant' : 'this level warrants'} clinician review to rule out non-training causes${hasReducedSlco ? ' — especially if on a statin' : ''}.`
    } else if (hasReducedSlco) {
      summary = `Your SLCO1B1 call increases muscle sensitivity to certain statins.${ckVal ? ` Your latest CK measured ${ckVal}.` : ''}${ckElevated ? ' If you are currently taking a statin, discuss this elevated CK with your prescriber.' : ''} Keeping one rested CK reading (after 4–7 days off heavy lifting) makes future monitoring much clearer.`
      briefSummary = ckElevated
        ? `Heavy lifting can raise CK for 4–7 days and SLCO1B1${dip ? ` (${dip})` : ''} heightens statin muscle sensitivity — confirm with a rested baseline (and review with your prescriber if on a statin).`
        : `SLCO1B1${dip ? ` (${dip})` : ''} heightens muscle sensitivity to certain statins; knowing your rested CK baseline separates normal post-lifting soreness from side effects.`
    } else {
      summary = `Your latest CK measured ${ckVal}. Mild single-draw elevations can follow strenuous resistance training; confirm with a rested recheck after 4–7 days off heavy workouts and review with your clinician if symptoms occur.`
      briefSummary = `Heavy strength training can raise CK for 4–7 days — this mild single-draw rise is often normal recovery, but confirm with a rested recheck after 4–7 days off lifting.`
    }

    out.push({
      id: 'ctx-ck-slco',
      source: hasReducedSlco && ckVal ? 'DNA · T1 + Lab' : hasReducedSlco ? 'DNA · T1 PGx' : 'Lab · Muscle',
      title: hasReducedSlco ? `SLCO1B1${dip ? ` (${dip})` : ''} & Creatine Kinase` : 'Creatine Kinase (CK)',
      value: ckVal ?? (dip || 'Reduced function'),
      note,
      briefSummary,
      flag: Boolean(ckSevere || ckModerate || ckRepeatedHigh),
      whyCare:
        'Heavy strength training can raise creatine kinase for 4–7 days, while marked or persistent elevations require medical review. Knowing your rested baseline separates normal recovery from statin side effects or muscle injury.',
      summary,
      linkTo: ck ? `/blood?biomarker=${encodeURIComponent(ck.biomarker_name)}` : '/dna?tab=medications',
      linkLabel: ck ? 'Open in Labs' : 'Open DNA Medications',
    })
  }

  // 2. Ferritin & Hemoglobin (oxygen transport & aerobic recovery)
  const ferritin = findTrend(trends, ['ferritin'], ['ferritin', 'serum ferritin'])
  const hb = findTrend(trends, ['haemoglobin', 'hemoglobin'], ['hemoglobin', 'haemoglobin'])
  const ferPt = ferritin?.data_points[ferritin.data_points.length - 1]
  const hbPt = hb?.data_points[hb.data_points.length - 1]
  if (ferPt?.value != null || hbPt?.value != null) {
    const parts: string[] = []
    if (ferPt?.value != null) parts.push(`${formatResultValue(ferPt.value)}${ferritin?.unit ? ` ${ferritin.unit}` : ''}`)
    if (hbPt?.value != null) parts.push(`${formatResultValue(hbPt.value)}${hb?.unit ? ` ${hb.unit}` : ''}`)
    const ferUnit = norm(ferritin?.unit)
    const ferIsStandardUnit =
      ferUnit === 'ng/ml' || ferUnit === 'ug/l' || ferUnit === 'µg/l' || ferUnit === 'mcg/l' || ferUnit === ''
    const anyLow =
      ferPt?.flag === 'L' ||
      hbPt?.flag === 'L' ||
      (ferPt?.value != null && ferIsStandardUnit && ferPt.value < 30)
    const anyHigh = ferPt?.flag === 'H' || hbPt?.flag === 'H'
    const anyAbnormal = ferPt?.flag === 'A' || hbPt?.flag === 'A'
    const note = anyLow
      ? 'Low iron / oxygen watch'
      : anyHigh
        ? ferPt?.flag === 'H' && hbPt?.flag === 'H'
          ? 'Elevated ferritin & Hb'
          : ferPt?.flag === 'H'
            ? 'Elevated ferritin'
            : 'Elevated hemoglobin'
        : anyAbnormal
          ? 'Out-of-range flag'
          : 'In range'
    const summary = anyLow
      ? `Your oxygen-delivery markers (${parts.join(', ')}) sit on the low side, which can bottleneck endurance performance and recovery. Review iron status with your clinician before supplementing.`
      : anyHigh || anyAbnormal
        ? `Your oxygen-delivery markers (${parts.join(', ')}) include an elevated or out-of-range reading. Review iron stores, inflammation, or red-cell counts with your clinician rather than adding iron supplements.`
        : `Your iron and oxygen-carrying markers (${parts.join(', ')}) sit cleanly in range — not bottlenecking your aerobic capacity.`
    const briefSummary = anyLow
      ? 'Iron stores and hemoglobin carry oxygen for aerobic work — low levels here can cap VO2 max and slow endurance recovery; review with your clinician.'
      : anyHigh || anyAbnormal
        ? 'Iron stores and hemoglobin govern aerobic oxygen delivery — an elevated reading warrants clinician review of iron status or inflammation rather than iron supplements.'
        : 'Iron stores and oxygen-carrying capacity directly govern VO2 max and endurance recovery — yours sit cleanly in range and are not bottlenecking cardio.'
    out.push({
      id: 'ctx-oxygen',
      source: 'Lab · Oxygen',
      title: ferPt && hbPt ? 'Ferritin & Hemoglobin' : ferPt ? 'Ferritin' : 'Hemoglobin',
      value: parts.join(' · '),
      note,
      briefSummary,
      flag: Boolean(anyLow || anyHigh || anyAbnormal),
      whyCare:
        'Iron stores (ferritin) and oxygen-carrying hemoglobin directly govern aerobic capacity, VO2 max, and post-session recovery.',
      summary,
      linkTo: `/blood?biomarker=${encodeURIComponent((ferritin ?? hb)!.biomarker_name)}`,
      linkLabel: 'Open in Labs',
    })
  }

  // 3. Creatinine & muscle mass artifact
  const cr = findTrend(trends, ['creatinine'], ['creatinine'])
  const crPt = cr?.data_points[cr.data_points.length - 1]
  const egfr = findTrend(trends, ['egfr'], ['egfr', 'estimated gfr'])
  const egfrPt = egfr?.data_points[egfr.data_points.length - 1]
  const egfrReduced = egfrPt?.flag === 'L' || (egfrPt?.value != null && egfrPt.value < 60)
  const crElevated = crPt?.value != null && (crPt.flag === 'H' || crPt.flag === 'A')
  if (input.phenoAge?.creatinine_artifact || (hasStrengthTraining && crElevated)) {
    const crVal = crPt?.value != null ? `${formatResultValue(crPt.value)}${cr?.unit ? ` ${cr.unit}` : ''}` : 'Elevated'
    const refHigh = crPt?.range_high ?? null
    const crUnit = norm(cr?.unit)
    const mildElevation =
      crPt?.value != null &&
      (refHigh != null && refHigh > 0
        ? crPt.value <= refHigh * 1.3
        : crUnit === 'mg/dl'
          ? crPt.value <= 1.5
          : crUnit === 'umol/l' || crUnit === 'µmol/l'
            ? crPt.value <= 133
            : false)
    const isLikelyMuscleArtifact = Boolean(input.phenoAge?.creatinine_artifact) || (mildElevation && !egfrReduced)
    out.push({
      id: 'ctx-creatinine',
      source: input.phenoAge?.creatinine_artifact ? 'Lab · PhenoAge' : 'Lab · Kidney',
      title: isLikelyMuscleArtifact ? 'Creatinine & Muscle Mass' : 'Elevated Creatinine',
      value: crVal,
      note: isLikelyMuscleArtifact ? 'Muscle-mass context' : 'Kidney check needed',
      briefSummary: input.phenoAge?.creatinine_artifact
        ? 'Higher muscle mass and heavy lifting can raise blood creatinine without kidney harm — flagged as a likely PhenoAge artifact; Cystatin C confirms.'
        : isLikelyMuscleArtifact
          ? 'Strength training, higher muscle mass, or creatine can mildly elevate creatinine when eGFR is normal — Cystatin C provides a muscle-independent kidney check.'
          : `Creatinine is elevated beyond typical lifting noise${egfrReduced ? ' alongside reduced eGFR' : ''} — follow up with your clinician for a kidney panel and Cystatin C.`,
      flag: !isLikelyMuscleArtifact,
      whyCare:
        'Higher skeletal muscle mass, hard training, or creatine supplements can mildly raise blood creatinine, while larger elevations or a reduced eGFR warrant direct kidney evaluation.',
      summary: input.phenoAge?.creatinine_artifact
        ? `Autome flagged a muscle-mass creatinine artifact on PhenoAge (${crVal} with healthy eGFR). Cystatin C is a muscle-independent kidney filtration check if you ever want confirmation.`
        : isLikelyMuscleArtifact
          ? `Creatinine is mildly elevated at ${crVal} alongside active strength training without a reduced eGFR on file. Discuss Cystatin C with your clinician if you want a muscle-independent kidney check.`
          : `Creatinine measured ${crVal}${egfrReduced ? ' alongside a reduced eGFR' : ''} — do not assume this is just from lifting. Follow up with your clinician for a kidney panel and Cystatin C.`,
      linkTo: cr ? `/blood?biomarker=${encodeURIComponent(cr.biomarker_name)}` : '/biological-age',
      linkLabel: cr ? 'Open in Labs' : 'Open Biological Age',
    })
  }

  // 4. Vitamin D (bone & muscle)
  const vitD = findTrend(trends, ['vitamin_d'], ['vitamin d', '25-hydroxyvitamin d'])
  const vitDPt = vitD?.data_points[vitD.data_points.length - 1]
  if (vitDPt?.value != null) {
    const vdStr = `${formatResultValue(vitDPt.value)}${vitD?.unit ? ` ${vitD.unit}` : ''}`
    const lowD = vitDPt.flag === 'L'
    const highD = vitDPt.flag === 'H'
    const abnD = vitDPt.flag === 'A'
    out.push({
      id: 'ctx-vitd',
      source: priorByKey.has('vitd_variants') ? 'DNA · T2 + Lab' : 'Lab · Bone & Muscle',
      title: 'Vitamin D',
      value: vdStr,
      note: lowD ? 'Low · bone & muscle' : highD ? 'Elevated · review dose' : abnD ? 'Out of range' : 'In range',
      briefSummary: lowD
        ? 'Vitamin D drives bone remodeling under load and neuromuscular function — low levels can blunt strength recovery; review supplementation with your clinician.'
        : highD || abnD
          ? 'Vitamin D supports bone density under heavy load, but above-range levels warrant reviewing your supplement dose and calcium with your clinician.'
          : 'Supports bone mineralization under heavy lifting and neuromuscular recovery — your level sits cleanly in range.',
      flag: Boolean(lowD || highD || abnD),
      whyCare:
        'Adequate vitamin D supports bone mineralization under load, neuromuscular function, and immune resilience through winter training — while excessive dosing can raise calcium risk.',
      summary: lowD
        ? `Vitamin D is below range at ${vdStr}, which can impair bone remodeling and recovery under resistance training. Review supplementation and retest with your clinician.`
        : highD || abnD
          ? `Vitamin D measured above range at ${vdStr}. Review your supplement dose and serum calcium with your clinician rather than continuing high-dose vitamin D.`
          : `Vitamin D sits in range at ${vdStr}, supporting bone density and muscle recovery.`,
      linkTo: `/blood?biomarker=${encodeURIComponent(vitD!.biomarker_name)}`,
      linkLabel: 'Open in Labs',
    })
  }

  // 5. Strictly T1/T2 Cardiometabolic, Bone, Frailty, or Lean Mass genetic priors
  const highCardioPriors = ['cad_prs', 'sbp_prs', 'dbp_prs', 't2d_prs', 'af_prs']
    .map((k) => priorByKey.get(k))
    .filter((p): p is PriorPhenotypeEntry => Boolean(p && (p.prior_percentile ?? 0) >= 75))
  const boneOrAgingPrs = prsScores.filter((s) => {
    const tr = norm(s.trait)
    return (
      s.evidence_tier === 'T1' &&
      (s.percentile ?? 0) >= 75 &&
      (tr.includes('osteopor') || tr.includes('osteoarth') || tr.includes('frailty') || tr.includes('bone'))
    )
  })

  if (highCardioPriors.length || boneOrAgingPrs.length) {
    const names = [
      ...highCardioPriors.map((p) => `${p.prior_label || p.entry_key} (${formatOrdinal(p.prior_percentile!)} pct)`),
      ...boneOrAgingPrs.slice(0, 2).map((s) => `${s.trait} (${formatOrdinal(s.percentile!)} pct)`),
    ].slice(0, 3)
    out.push({
      id: 'ctx-dna-priors',
      source: 'DNA · T1/T2',
      title: boneOrAgingPrs.length ? 'Cardiometabolic & Bone Priors' : 'Cardiometabolic Training Priors',
      value: 'High-leverage',
      note: boneOrAgingPrs.length ? 'Zone 2 + axial load' : 'Zone 2 + muscle mass',
      briefSummary: boneOrAgingPrs.length
        ? `Elevated T1/T2 polygenic priors (${names.join(', ')}) — makes Zone 2 cardio and progressive resistance and axial loading your highest-return protective levers.`
        : `Elevated T1/T2 polygenic priors (${names.join(', ')}) — makes Zone 2 aerobic volume and building lean skeletal muscle your highest-return protective levers.`,
      whyCare:
        'Evidence-tiered T1/T2 polygenic scores clarify which pillars of training deliver the largest clinical return — without relying on weak T3 “power vs. endurance” gene claims.',
      summary: `Elevated T1/T2 genetic priors on file: ${names.join(', ')}. Sustained Zone 2 aerobic volume, progressive resistance training (skeletal muscle as your primary glucose sink), and progressive axial loading are directly protective here.`,
      linkTo: '/dna?tab=scores',
      linkLabel: 'Open DNA Scores',
    })
  } else if (priors.length > 0 && out.length < 2) {
    out.push({
      id: 'ctx-dna-clean',
      source: 'DNA · T1/T2',
      title: 'Genetic Training Context',
      value: `${priors.length} priors`,
      note: 'T1/T2 screened',
      briefSummary: `Screened ${priors.length} T1/T2 cardiometabolic and musculoskeletal priors with no elevated alerts — standard strength progression and Zone 2 training apply.`,
      whyCare:
        'Autome screens T1/T2 pharmacogenomic, cardiometabolic, and musculoskeletal priors while intentionally filtering out weak T3 pop-genetics (like ACTN3/ACE).',
      summary:
        'Your T1/T2 genetic priors show no high-percentile cardiometabolic flags or exercise-limiting alerts. Consistent strength progression and Zone 2 + VO2 work remain the universal longevity blueprint.',
      linkTo: '/dna',
      linkLabel: 'Open DNA Brief',
    })
  }

  return out.slice(0, 5)
}

export function buildWorkoutsBrief(input: WorkoutsBriefInput): WorkoutsBriefModel {
  const units = input.units ?? METRIC_UNITS
  const lu = units.lifting
  const wu = units.body_weight

  const fitness = input.fitness
  const home = input.home
  const vitals = sortByDayAsc(input.vitals)
  const bloodTrends = asArray(input.bloodTrends)

  const lifts = asArray(fitness?.lifts)
  const muscleBalance = asArray(fitness?.muscle_balance)
  const strengthIdx = fitness?.strength_index

  const bodyWeightKg =
    input.withingsSummary?.latest_weight ??
    [...vitals].reverse().find((v) => v.body_mass?.value != null)?.body_mass?.value ??
    null

  const lean7dKg =
    input.withingsAverages?.fat_free_mass_7d_avg ??
    input.withingsAverages?.muscle_mass_7d_avg ??
    null
  const leanKg =
    lean7dKg ??
    input.withingsSummary?.latest_fat_free_mass ??
    input.withingsSummary?.latest_muscle_mass ??
    null
  const leanDeltaKg =
    input.withingsAverages?.fat_free_mass_change_4w ??
    input.withingsAverages?.muscle_mass_change_4w ??
    input.withingsSummary?.fat_free_mass_change_30d ??
    input.withingsSummary?.muscle_mass_change_30d ??
    null
  const leanMassText = leanKg != null ? formatBodyWeight(leanKg, wu) : null
  const leanMassIsFlat = leanDeltaKg != null && Math.abs(leanDeltaKg) < 1.0
  const leanMassDeltaText =
    leanDeltaKg != null
      ? leanMassIsFlat
        ? 'unchanged / 30d'
        : `${formatBodyWeightDelta(leanDeltaKg, wu)} / 30d`
      : null

  // VO2 max series merged across:
  //   1. Backend all-time wearable (Oura, else Apple Health) + Lab VO2 max (`fitness.vo2_max`)
  //   2. Recent vitals (`vitals[].vo2_max`), one wearable for the window
  //   3. Labs / CPET biomarkers in `bloodTrends` matching relative VO2 max (mL/kg/min)
  const vo2ByDay = new Map<string, { day: string; value: number; method: string; source: 'lab' | 'wearable' }>()
  for (const p of asArray(fitness?.vo2_max)) {
    if (p?.date && Number.isFinite(p.value) && p.value >= 10 && p.value <= 95) {
      vo2ByDay.set(p.date, {
        day: p.date,
        value: roundHalf(p.value, 1),
        method: p.method || (p.source === 'lab' ? 'Lab / CPET test' : 'Wearable estimate'),
        source: p.source === 'lab' ? 'lab' : 'wearable',
      })
    }
  }
  // Oura ranks above the Watch (HUD-489). The all-time series is Oura's when
  // Oura has any estimate; a recent window Oura has nothing in comes back as
  // the Watch's, and must not take the headline from it.
  const seriesIsOura = asArray(fitness?.vo2_max).some((p) => p?.source === 'oura')
  for (const v of vitals) {
    if (v.vo2_max?.value != null && Number.isFinite(v.vo2_max.value) && v.vo2_max.value >= 10 && v.vo2_max.value <= 95) {
      const existing = vo2ByDay.get(v.day)
      if (!existing || existing.source !== 'lab') {
        const method = typeof v.vo2_max?.detail?.method === 'string' ? v.vo2_max.detail.method : 'Wearable estimate'
        if (seriesIsOura && v.vo2_max.source !== 'oura' && !method.toLowerCase().includes('maximal')) continue
        vo2ByDay.set(v.day, {
          day: v.day,
          value: roundHalf(v.vo2_max.value, 1),
          method,
          source: method.toLowerCase().includes('maximal') ? 'lab' : 'wearable',
        })
      }
    }
  }
  for (const t of bloodTrends) {
    if (t.unresolved) continue
    const cname = norm(t.canonical_id)
    const bname = norm(t.biomarker_name)
    if (!cname.includes('vo2') && !bname.includes('vo2') && !bname.includes('vo₂')) continue
    if (
      bname.includes('percentile') ||
      bname.includes('rank') ||
      bname.includes('score') ||
      bname.includes('predicted') ||
      bname.includes('target') ||
      bname.includes('vt1') ||
      bname.includes('vt2') ||
      bname.includes('threshold') ||
      bname.includes('anaerobic') ||
      bname.includes('submax')
    ) {
      continue
    }
    const u = norm(t.unit).replace(/\s+/g, '')
    if (u && (!u.includes('kg') || u.includes('%'))) {
      continue
    }
    for (const pt of asArray(t.data_points)) {
      if (pt?.date && pt.value != null && Number.isFinite(pt.value) && pt.value >= 10 && pt.value <= 95) {
        vo2ByDay.set(pt.date.slice(0, 10), {
          day: pt.date.slice(0, 10),
          value: roundHalf(pt.value, 1),
          method: 'Lab / CPET test',
          source: 'lab',
        })
      }
    }
  }
  const vo2Series = Array.from(vo2ByDay.values()).sort((a, b) => a.day.localeCompare(b.day))
  const latestVo2 = vo2Series.length ? vo2Series[vo2Series.length - 1] : null
  const asOfMatch = /^(\d{4})-(\d{2})-(\d{2})/.exec(fitness?.as_of ?? '')
  const refNow = asOfMatch
    ? new Date(Number(asOfMatch[1]), Number(asOfMatch[2]) - 1, Number(asOfMatch[3]))
    : new Date()
  const vo2Stale = latestVo2 ? isOutOfDate('vo2_max', latestVo2.day, refNow) : false
  const freshVo2 = latestVo2 && !vo2Stale ? latestVo2 : null
  // A change is only a change between readings made the same way. Oura's and
  // the Watch's estimates differ by more than a season of training moves
  // either, so a delta or a sparkline across them would show the gap between
  // two models as a change in fitness (HUD-489). Only compute trend/delta for
  // current (<=90d) VO2 max over readings within the last 365 days (HUD-503).
  const vo2Trend = freshVo2
    ? vo2Series.filter((p) => p.method === freshVo2.method && (daysSince(p.day, refNow) ?? Infinity) <= 365)
    : []
  const firstVo2 = vo2Trend.length >= 2 ? vo2Trend[0] : null
  const vo2Delta = freshVo2 && firstVo2 ? roundHalf(freshVo2.value - firstVo2.value, 1) : null

  // Resting HR series
  const rhrPoints = vitals
    .filter((v) => v.resting_heart_rate?.value != null && Number.isFinite(v.resting_heart_rate.value))
    .map((v) => ({ day: v.day, value: Math.round(v.resting_heart_rate!.value) }))
  const latestRhr = rhrPoints.length ? rhrPoints[rhrPoints.length - 1].value : input.ouraWidget?.resting_heart_rate ?? null
  const earlyRhr = rhrPoints.length >= 14 ? mean(rhrPoints.slice(0, 7).map((p) => p.value)) : null
  const recentRhr = rhrPoints.length >= 14 ? mean(rhrPoints.slice(-7).map((p) => p.value)) : null
  const rhrTrendDelta = earlyRhr != null && recentRhr != null ? Math.round(recentRhr - earlyRhr) : null

  // Zone 2 + Vigorous 12-week bars (only populated when HR data actually exists)
  const zone2GoalMinutes = home?.zone2_goal_minutes ?? 150
  const zone2RangeText =
    home?.zone2_range?.min_bpm && home?.zone2_range?.max_bpm
      ? `${home.zone2_range.min_bpm}–${home.zone2_range.max_bpm} bpm`
      : null
  const vigByWeek = new Map<string, number>()
  for (const w of asArray(fitness?.cardio_zones?.weeks)) {
    vigByWeek.set(w.week_start, w.vigorous_minutes ?? 0)
  }
  const rawHomeWeeks = asArray(home?.weeks)
  const hasHrHistory =
    Boolean(home?.oura_connected) ||
    rawHomeWeeks.some((w) => (w.zone2_minutes ?? 0) > 0) ||
    Array.from(vigByWeek.values()).some((m) => m > 0)
  const zone2Weeks: Zone2WeekBar[] = hasHrHistory
    ? rawHomeWeeks.map((w) => ({
        weekStart: w.week_start,
        zone2Minutes: w.zone2_minutes ?? 0,
        goalMet: Boolean(w.zone2_goal_met),
        vigorousMinutes: vigByWeek.get(w.week_start) ?? 0,
      }))
    : []
  const currentWeekZ2 = zone2Weeks.length ? zone2Weeks[zone2Weeks.length - 1].zone2Minutes : null
  const z2GoalWeeksHit = zone2Weeks.filter((w) => w.goalMet).length

  // PhenoAge, Vascular Age, Grip Strength
  const pheno = input.phenoAge
  const ageYears = fitness?.profile?.age_years ?? pheno?.chronological_age ?? null
  const sex = fitness?.profile?.sex ?? null
  const rawAgingProjection = buildAgingProjection(latestVo2?.value ?? null, ageYears, sex)
  const agingProjection: AgingProjection | null = rawAgingProjection
    ? {
        ...rawAgingProjection,
        vo2AsOf: latestVo2?.day ?? null,
        vo2OutOfDate: vo2Stale,
      }
    : null

  const phenoAgeText = pheno?.available && pheno.phenoage != null ? `${roundHalf(pheno.phenoage, 1)} yrs` : null
  const phenoAgeDeltaText =
    pheno?.available && pheno.delta != null
      ? `${pheno.delta > 0 ? '+' : '−'}${Math.abs(roundHalf(pheno.delta, 1))} vs calendar`
      : null
  const vascularAgeText = pheno?.cardiovascular_age?.value != null ? `${Math.round(pheno.cardiovascular_age.value)} yrs` : null

  const gripTrend = findTrend(bloodTrends, ['grip_strength'], ['grip strength'])
  const gripLatest = gripTrend?.data_points[gripTrend.data_points.length - 1]
  const gripStrengthText = gripLatest?.value != null ? formatLift(gripLatest.value, lu) : null

  // Readiness
  const readiness = buildReadiness(input, units)

  // ── 3 Verdict Pillars: Strength, Cardiovascular, Aging Trajectory ─────
  const avgSessions = home?.week?.avg_sessions_8w ?? null
  const avgHardSets = home?.week?.avg_hard_sets_8w ?? null

  // Pillar 1: Strength (±3% deadband for "steady/flat" so 1-rep variance isn't noise)
  const sDelta = strengthIdx?.delta_90d_pct ?? null
  const sTone: BriefTone = sDelta == null ? 'neutral' : sDelta >= 3.0 ? 'good' : sDelta <= -3.0 ? 'bad' : 'neutral'
  const sVal =
    sDelta != null
      ? `${sDelta >= 0 ? '+' : '−'}${Math.abs(sDelta).toFixed(1)}%`
      : lifts.length > 0
        ? `${lifts.length} lifts`
        : 'Needs data'
  const sUnit = sDelta != null ? '90d e1RM' : lifts.length > 0 ? 'tracked' : ''
  const sPoints = (strengthIdx?.series ?? []).map((p) => p.value)
  const sMetaParts: string[] = []
  if (avgSessions != null) sMetaParts.push(`${avgSessions} sessions/wk avg`)
  if (avgHardSets != null) sMetaParts.push(`${Math.round(avgHardSets)} hard sets/wk`)
  if (leanMassText) {
    sMetaParts.push(
      lean7dKg != null
        ? `Lean mass ~${leanMassText} (7d avg)`
        : `Lean mass ${leanMassText}`,
    )
  }

  const strengthPillar: FitnessPillar = {
    id: 'strength',
    title: 'Strength',
    role: 'Compound lifting power',
    value: sVal,
    unit: sUnit,
    tone: sTone,
    points: sPoints.length >= 2 ? sPoints : [],
    summary:
      sDelta != null
        ? sDelta >= 3.0
          ? `Your compound estimated 1-rep max climbed ${sVal} (${strengthIdx?.improving_count ?? 0} of ${strengthIdx?.tracked_count ?? lifts.length} main lifts up ≥3%) over the past 90 days — measurable strength gain.`
          : sDelta <= -3.0
            ? `Your composite estimated 1-rep max dipped ${sVal} over the past 90 days across ${strengthIdx?.tracked_count ?? lifts.length} main lifts — check consistency, recovery, and protein intake.`
            : `Your composite estimated 1-rep max held steady (${sVal}, within ±3%) over the past 90 days across ${strengthIdx?.tracked_count ?? lifts.length} main lifts.`
        : lifts.length > 0
          ? `Tracking ${lifts.length} weighted lifts. Log at least two sessions per lift across a few weeks to unlock your 90-day progression trend.`
          : 'Log strength sessions with weights and reps to track whether you are getting stronger over time.',
    meta: sMetaParts.join(' · ') || 'Best working set per session (1–15 reps)',
    whyCare:
      'Muscle strength and lean mass decline 10–15% per decade after age 50 if untrained. Building a strength reserve in midlife is one of the strongest safeguards against falls, frailty, and metabolic decline later in life.',
    meaning:
      sDelta != null
        ? `Estimated 1RM uses your heaviest working set per session (Brzycki, 1–15 reps) and compares rolling 4–5 week peaks across main compound lifts so ramp-up sets and single light days never distort your trend (${strengthIdx?.improving_count ?? 0} up ≥3%, ${strengthIdx?.declining_count ?? 0} down ≥3%).${leanMassText ? ` Body composition shows ${lean7dKg != null ? `~${leanMassText} 7-day average` : leanMassText} lean mass${leanMassIsFlat ? ' (no meaningful 30d change)' : leanMassDeltaText ? ` (${leanMassDeltaText})` : ''}.` : ''}`
        : 'Once your main compound lifts have multiple logged sessions over 90 days, Autome compares rolling 4–5 week peaks normalized to a 100-point baseline so you can tell at a glance whether total strength is rising, holding steady, or slipping.',
    dnaNote: null,
    advice:
      sDelta != null && sDelta >= 3.0
        ? [
            'Keep progressive overload steady at 2–3 strength sessions per week — no need to chase extra junk volume while estimated 1RM is climbing.',
            'Review the Muscle Balance chart on the Strength tab so pulling and hip-hinge volume stay balanced with pressing.',
          ]
        : [
            'Focus on 2–3 consistent sessions per week hitting push, pull, squat, and hip-hinge patterns with progressive load or reps.',
            'Track working sets in the 5–12 rep range so estimated 1RM progression stays clean and comparable.',
          ],
    history: lifts.slice(0, 5).map((l) => ({
      date: l.last_date,
      val: formatLift(l.current_e1rm_kg, lu),
      note: `${l.display_name}${l.delta_90d_pct != null ? ` (${l.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(l.delta_90d_pct)}%)` : ''}`,
    })),
  }

  // Pillar 2: Cardiovascular
  const cTone: BriefTone =
    vo2Delta != null
      ? vo2Delta >= 0.5
        ? 'good'
        : vo2Delta <= -1.0
          ? 'bad'
          : 'neutral'
      : z2GoalWeeksHit >= 8
        ? 'good'
        : 'neutral'
  const cVal = freshVo2 ? String(freshVo2.value) : currentWeekZ2 != null ? `${currentWeekZ2}m` : latestRhr != null ? `${Math.round(latestRhr)}` : 'Needs data'
  const cUnit = freshVo2 ? 'VO2 max' : currentWeekZ2 != null ? 'Zone 2 wk' : latestRhr != null ? 'bpm RHR' : ''
  const cMetaParts: string[] = []
  if (currentWeekZ2 != null) cMetaParts.push(`Zone 2: ${currentWeekZ2} / ${zone2GoalMinutes} min this wk`)
  if (latestRhr != null) cMetaParts.push(`RHR ${Math.round(latestRhr)} bpm`)
  if (vascularAgeText) cMetaParts.push(`Vascular age ${vascularAgeText}`)
  if (!freshVo2 && latestVo2) {
    cMetaParts.push(`VO2 ${latestVo2.value} (${measuredLabel('vo2_max', latestVo2.day, refNow)})`)
  }

  const cardioPillar: FitnessPillar = {
    id: 'cardio',
    title: 'Cardiovascular',
    role: 'Aerobic engine & heart efficiency',
    value: cVal,
    unit: cUnit,
    tone: cTone,
    points: vo2Trend.length >= 2 ? vo2Trend.slice(-14).map((p) => p.value) : zone2Weeks.map((w) => w.zone2Minutes),
    summary: freshVo2
      ? `VO2 max sits at ${freshVo2.value} mL/kg/min${vo2Delta != null ? ` (${vo2Delta >= 0 ? '+' : '−'}${Math.abs(vo2Delta)} over recent readings)` : ''}${agingProjection?.vo2TierLabel ? ` — ${agingProjection.vo2TierLabel}` : ''}.${rhrTrendDelta != null && rhrTrendDelta <= -1 ? ` Resting HR also eased ${Math.abs(rhrTrendDelta)} bpm.` : ''}`
      : currentWeekZ2 != null
        ? `Logged ${currentWeekZ2} of ${zone2GoalMinutes} min in Zone 2+ this week (hit goal in ${z2GoalWeeksHit} of ${zone2Weeks.length} weeks).${latestVo2 ? ` Last VO2 max was ${latestVo2.value} mL/kg/min (${measuredLabel('vo2_max', latestVo2.day, refNow)}).` : ' Sync Apple Watch outdoor walks/runs to track VO2 max alongside Zone 2.'}`
        : latestVo2
          ? `Last VO2 max was ${latestVo2.value} mL/kg/min (${measuredLabel('vo2_max', latestVo2.day, refNow)}).`
          : 'Connect Oura or Apple Health heart-rate tracking to monitor Zone 2 aerobic base, Zone 4–5 peak intervals, and VO2 max.',
    meta: cMetaParts.join(' · ') || 'Connect Oura or Apple Health',
    whyCare:
      'Cardiorespiratory fitness (VO2 max) is one of the strongest measurable predictors of long-term survival and cardiovascular resilience. Building both aerobic efficiency (Zone 2) and peak stroke volume (Zone 4–5) keeps your heart young.',
    meaning: freshVo2
      ? `Latest VO2 max is ${freshVo2.value} mL/kg/min (${freshVo2.method}).${zone2Weeks.length ? ` You met your ${zone2GoalMinutes} min/wk Zone 2 target in ${z2GoalWeeksHit} of the last ${zone2Weeks.length} weeks.` : ''}${fitness?.cardio_zones?.vigorous_minutes_28d != null ? ` Vigorous Zone 4–5 time over the last 28 days: ${fitness.cardio_zones.vigorous_minutes_28d} min.` : ''}`
      : latestVo2
        ? `Last VO2 max on file is ${latestVo2.value} mL/kg/min (${latestVo2.method}, ${measuredLabel('vo2_max', latestVo2.day, refNow)}).${zone2Weeks.length ? ` You met your ${zone2GoalMinutes} min/wk Zone 2 target in ${z2GoalWeeksHit} of the last ${zone2Weeks.length} weeks.` : ''}`
        : 'Autome merges deduplicated Oura and Apple Health heart-rate series to measure weekly Zone 2 aerobic base and Zone 4–5 vigorous minutes.',
    dnaNote: null,
    advice: [
      `Aim for ${zone2GoalMinutes} min/week of steady Zone 2 aerobic work${zone2RangeText ? ` (${zone2RangeText})` : ''} to build mitochondrial efficiency and lower resting HR.`,
      'Once you have a steady aerobic base, add one short weekly Zone 4–5 interval block (such as 4×4 min at ~85–90% max HR) on a high-readiness morning — check with your clinician before near-maximal intervals if you have cardiovascular conditions or symptoms.',
    ],
    history: vo2Series.slice(-6).reverse().map((p) => ({
      date: p.day,
      val: `${p.value} mL/kg/min`,
      note: p.method,
    })),
  }

  // Pillar 3: Aging trajectory
  const projectedAt85 = agingProjection ? agingProjection.projectedAt85 : null
  const projectedAgeTarget = agingProjection ? agingProjection.projectedAgeTarget : 85
  const agingStrong =
    (projectedAt85 != null && projectedAt85 >= 22) ||
    (pheno?.available && pheno.delta != null && pheno.delta <= -1.5)
  const agingWatch =
    (projectedAt85 != null && projectedAt85 < 18) ||
    (pheno?.available && pheno.delta != null && pheno.delta >= 2.0)
  const aTone: BriefTone = agingStrong ? 'good' : agingWatch ? 'bad' : 'neutral'
  const aVal =
    agingProjection != null
      ? agingStrong
        ? 'On track'
        : agingWatch
          ? 'Build reserve'
          : 'Steady'
      : phenoAgeText
        ? phenoAgeText
        : 'Needs data'
  const aUnit =
    agingProjection != null
      ? `age ${projectedAgeTarget}+ reserve`
      : pheno?.available && pheno.delta != null
        ? 'PhenoAge'
        : ''
  const aMetaParts: string[] = []
  if (phenoAgeText) aMetaParts.push(`PhenoAge ${phenoAgeText}${phenoAgeDeltaText ? ` (${phenoAgeDeltaText})` : ''}`)
  if (vascularAgeText) aMetaParts.push(`Vascular age ${vascularAgeText}`)
  if (gripStrengthText) aMetaParts.push(`Grip ${gripStrengthText}`)
  if (leanMassText) aMetaParts.push(`Lean mass ${leanMassText}`)

  const agingVo2Quals = agingProjection
    ? [
        agingProjection.vo2TierLabel,
        agingProjection.vo2OutOfDate && agingProjection.vo2AsOf
          ? `last recorded ${measuredLabel('vo2_max', agingProjection.vo2AsOf, refNow)}`
          : null,
      ].filter(Boolean)
    : []

  const agingPillar: FitnessPillar = {
    id: 'aging',
    title: 'Aging trajectory',
    role: 'Functional reserve to age 85+',
    value: aVal,
    unit: aUnit,
    tone: aTone,
    points: agingProjection ? agingProjection.yourPath : asArray(pheno?.history).map((h) => h.phenoage),
    summary: agingProjection
      ? `At VO2 max ${agingProjection.currentVo2}${agingVo2Quals.length ? ` (${agingVo2Quals.join(' · ')})` : ''}, maintaining structured aerobic and strength training projects ~${projectedAt85} mL/kg/min at age ${projectedAgeTarget} — ${projectedAt85 != null && projectedAt85 >= 18 ? 'comfortably above' : 'near'} the ~18 mL/kg/min everyday independence floor.`
      : phenoAgeText
        ? ageYears != null
          ? `Levine PhenoAge sits at ${phenoAgeText}${phenoAgeDeltaText ? ` (${phenoAgeDeltaText})` : ''}. Sync Apple Watch VO2 max or upload a VO2 max / CPET lab result to unlock your age-to-90 functional capacity curve.`
          : `Levine PhenoAge sits at ${phenoAgeText}${phenoAgeDeltaText ? ` (${phenoAgeDeltaText})` : ''}. Add your date of birth in Health History${latestVo2 ? '' : ' and a VO2 max reading'} to unlock your age-to-90 functional capacity curve.`
        : ageYears != null
          ? 'Sync Apple Watch VO2 max, upload a VO2 max / CPET lab test, or complete a PhenoAge lab panel to see your healthy-aging reserve.'
          : latestVo2 != null
            ? 'Add your date of birth in Health History to plot your projected age-to-90 aerobic reserve curve.'
            : 'Add your date of birth in Health History, a VO2 max reading, or a lab panel for PhenoAge to see your healthy-aging reserve.',
    meta: aMetaParts.join(' · ') || 'Combines VO2 max, PhenoAge, vascular age & lean mass',
    whyCare:
      'Everyday independence in your 80s — climbing stairs, carrying groceries, getting up from the floor — requires ~18 mL/kg/min of VO2 max plus preserved leg and grip strength. Because capacity declines ~6–10% per decade, your reserve in midlife sets your ceiling later.',
    meaning:
      'This educational projection compares a maintained-training curve (~6% decline/decade) against sedentary aging (~10% decline/decade) and age-matched norms. It is a planning visual for training leverage, not a medical lifespan prediction.',
    dnaNote: null,
    advice: [
      'Protect the two physical capacities that decline fastest after 50: peak aerobic capacity (VO2 max) and lower-body / grip strength.',
      'Recheck lab markers for PhenoAge annually and consider measuring grip strength once a year as an objective functional aging checkpoint.',
    ],
    history: (pheno?.history ?? []).slice(-5).reverse().map((h) => ({
      date: h.as_of_date,
      val: `PhenoAge ${roundHalf(h.phenoage, 1)}`,
      note: `${h.delta > 0 ? '+' : '−'}${Math.abs(roundHalf(h.delta, 1))} yrs vs calendar`,
    })),
  }

  // ── Actionable Balance & Progression Gaps (max 3) ──────────────────────
  const gaps: FitnessGap[] = []
  const hasAnyBalance = muscleBalance.some((m) => m.total_sets_28d > 0)

  if (hasAnyBalance) {
    const lowGroups = muscleBalance
      .filter((m) => m.status === 'low')
      .sort((a, b) => (a.weekly_sets / a.target_low) - (b.weekly_sets / b.target_low))
    const highestGroup = [...muscleBalance].sort((a, b) => b.weekly_sets - a.weekly_sets)[0]
    for (const g of lowGroups.slice(0, 2)) {
      gaps.push({
        id: `gap-${g.key}`,
        title: `${g.label.split(' (')[0]} under-dosed`,
        role: `Muscle balance · ${g.weekly_sets} vs ${highestGroup.weekly_sets} ${highestGroup.key} sets/wk`,
        value: `${g.weekly_sets} sets`,
        unit: '/wk',
        flag: true,
        whyCare:
          g.key === 'posterior'
            ? 'Strong glutes and hamstrings protect your lower back, drive stair climbing and hip power as you age, and balance front-dominant sitting.'
            : g.key === 'pull'
              ? 'Matching pulling volume to pressing keeps shoulder joints healthy, supports posture, and builds grip strength.'
              : g.key === 'quads'
                ? 'Quad and single-leg strength is the primary driver of getting out of chairs, climbing stairs, and preventing falls later in life.'
                : g.key === 'core'
                  ? 'Trunk stability and loaded carries transfer force safely across every compound lift and protect the spine.'
                  : 'Balanced pressing volume maintains upper-body pushing strength and shoulder stability.',
        meaning: `Over the last 28 days, you averaged ${g.weekly_sets} hard sets/week for ${g.label} (target band ${g.target_low}–${g.target_high} sets/wk).${g.top_exercises.length ? ` Current exercises: ${g.top_exercises.join(', ')}.` : ''}`,
        advice: [
          `Add ${Math.max(2, Math.round(g.target_low - g.weekly_sets))}–${Math.max(4, Math.round(g.target_low - g.weekly_sets + 2))} weekly working sets targeting ${g.label}.`,
          'Spread added sets across 2 sessions rather than cramming them into one workout for cleaner recovery.',
        ],
      })
    }
  }

  // Gap: Missing Zone 4–5 vigorous/peak cardio
  const cz = fitness?.cardio_zones
  const hasCardioActivity = zone2Weeks.some((w) => w.zone2Minutes > 0) || Boolean(latestVo2)
  if (cz?.available && hasCardioActivity && (cz.vigorous_minutes_28d ?? 0) < 10) {
    gaps.push({
      id: 'gap-z5',
      title:
        cz.days_since_vigorous != null
          ? `No vigorous Zone 4–5 block in ${cz.days_since_vigorous} days`
          : 'Little to no Zone 4–5 peak cardio in 28 days',
      role: `Cardio mix · ${cz.vigorous_minutes_28d ?? 0} min ≥ ${cz.vigorous_threshold_bpm} bpm (28d)`,
      value: `${cz.vigorous_minutes_28d ?? 0} min`,
      unit: 'last 28d',
      flag: true,
      whyCare:
        'Zone 2 builds mitochondrial efficiency, while Zone 4–5 peak intervals expand maximal cardiac stroke volume — pairing both is the most reliable way to raise VO2 max.',
      meaning: `Across your deduplicated Oura and Apple Health heart-rate samples over the last 28 days, you logged ${cz.vigorous_minutes_28d ?? 0} minutes at or above ${cz.vigorous_threshold_bpm} bpm.`,
      advice: [
        'Once your aerobic base is steady, pick one high-readiness morning (Oura Readiness ≥ 80) for a 15–20 minute interval block (e.g., 4×4 min hard with 3 min easy recovery) — check with your clinician first if you have cardiovascular conditions or symptoms.',
        'Follow an interval day with easy walking or Zone 2 so overnight HRV rebounds cleanly.',
      ],
    })
  }

  // Gap: Plateaued or declining key lift
  const stalledLift = lifts.find((l) => l.plateau) ?? lifts.find((l) => (l.delta_90d_pct ?? 0) <= -4)
  if (stalledLift && gaps.length < 3) {
    const isDecline = (stalledLift.delta_90d_pct ?? 0) <= -4
    gaps.push({
      id: `gap-lift-${stalledLift.exercise_name}`,
      title: isDecline
        ? `${stalledLift.display_name} dipped over 90 days`
        : `${stalledLift.display_name} plateaued over recent sessions`,
      role: `Key lift · ${formatLift(stalledLift.current_e1rm_kg, lu)} est. 1RM`,
      value:
        stalledLift.delta_90d_pct != null
          ? `${stalledLift.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(stalledLift.delta_90d_pct)}%`
          : '0%',
      unit: '90d',
      flag: isDecline,
      whyCare:
        'Watching individual compound lifts alongside total volume catches stalled progressions early before fatigue or neglect sets in.',
      meaning: `${stalledLift.display_name} currently estimates at ${formatLift(stalledLift.current_e1rm_kg, lu)} (PR ${formatLift(stalledLift.pr_e1rm_kg, lu)}) across ${stalledLift.sessions_90d} sessions in the last 90 days.`,
      advice: [
        'Drop load ~10% for two weeks and build clean volume in a different rep range (e.g., 8–10 reps instead of 5s), then ramp back up.',
        'Check whether sleep, protein intake, or preceding-day fatigue is capping top-set output.',
      ],
      liftName: stalledLift.exercise_name,
    })
  }

  const dnaAndLabs = buildDnaAndLabs(input, hasAnyBalance || lifts.length > 0)

  return {
    readiness,
    verdict: [strengthPillar, cardioPillar, agingPillar],
    gaps: gaps.slice(0, 3),
    dnaAndLabs,
    lifts,
    muscleBalance,
    agingProjection,
    hasAgeYears: ageYears != null,
    hasVo2Max: latestVo2 != null,
    latestVo2Source: latestVo2?.source ?? null,
    zone2Weeks,
    zone2GoalMinutes,
    zone2RangeText,
    vigorousThresholdBpm: cz?.available ? cz.vigorous_threshold_bpm : null,
    bodyWeightKg,
    leanMassText,
    leanMassIs7dAvg: lean7dKg != null,
    leanMassDeltaText,
    phenoAgeText,
    phenoAgeDeltaText,
    vascularAgeText,
    gripStrengthText,
    hasDnaOrLabs: dnaAndLabs.length > 0,
  }
}

export function formatBwRatio(e1rmKg: number, bodyWeightKg: number | null): string | null {
  if (!bodyWeightKg || bodyWeightKg <= 0 || !Number.isFinite(e1rmKg)) return null
  return `${(e1rmKg / bodyWeightKg).toFixed(2)}× BW`
}

export function liftDisplayNum(kg: number, lu: Units['lifting']): number {
  return roundHalf(toLift(kg, lu), 1)
}
