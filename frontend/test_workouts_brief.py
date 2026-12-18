#!/usr/bin/env python3
"""Tests for the Workouts Fitness Brief redesign (`lib/workoutsBrief.ts` + components):

  * Synthesizes Today's readiness (green push, strained recover, and graceful absent state);
  * Computes Strength, Cardiovascular, and Aging Trajectory pillars with honest empty states;
  * Generates age-to-90 VO2 max aging projection curve when VO2 + age are available;
  * Surfaces actionable muscle-balance, missing Zone 4-5, and plateaued-lift gaps;
  * Strictly filters DNA context to T1/T2 signals (never T3 or fun-category PRS);
  * Formats lifting/bodyweight/temperature values using user units (kg/lb, °C/°F);
  * Verifies Fitness Brief UI parity (no leftover Recharts cruft, flush <dialog>, zero-scrollbar tabs).

Run: .venv/bin/python frontend/test_workouts_brief.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:260]}"))
    if not cond:
        failures.append(name)


def run_node(entry: str) -> dict:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "bundle.cjs"
        subprocess.run(
            [
                str(ESBUILD), "--bundle", "--format=cjs", "--platform=node",
                "--jsx=automatic", "--loader=tsx", "--log-level=error",
                '--define:import.meta.env={"MODE":"test"}', f"--outfile={out}",
            ],
            input=entry, text=True, check=True, cwd=FRONTEND,
        )
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
        return json.loads(res.stdout)


def test_workouts_brief_logic() -> None:
    res = run_node(r"""
import { buildWorkoutsBrief, buildAgingProjection } from './src/lib/workoutsBrief'
import { isOutOfDate } from './src/lib/freshness'
import {
  formatVo2AxisDay,
  formatVo2MeasuredLabel,
  isVo2OutOfDate,
  nearestPointIndex,
  vo2DayEpoch,
  vo2SeriesNeedsYear,
} from './src/lib/vo2Max'
import type { FitnessBriefResponse } from './src/hooks/useFitnessBrief'
import type { PriorPhenotypeEntry, PrsScore } from './src/types'

const fitness: FitnessBriefResponse = {
  as_of: '2026-11-26',
  profile: { age_years: 46, sex: 'male' },
  strength_index: {
    delta_90d_pct: 7.4,
    improving_count: 2,
    declining_count: 0,
    tracked_count: 3,
    series: [
      { date: '2026-08-28', value: 100 },
      { date: '2026-10-12', value: 103.5 },
      { date: '2026-11-26', value: 107.4 },
    ],
  },
  lifts: [
    {
      exercise_name: 'Bench Press (Barbell)',
      display_name: 'Bench Press',
      pattern: 'push',
      role: 'Pressing strength',
      current_e1rm_kg: 102,
      prev_90d_e1rm_kg: 95,
      pr_e1rm_kg: 102,
      is_pr: true,
      delta_90d_pct: 7.4,
      sessions_90d: 10,
      total_sessions: 20,
      plateau: false,
      last_date: '2026-11-22',
      points: [
        { date: '2026-08-28', e1rm_kg: 95, max_weight_kg: 80, max_reps: 6, volume_kg: 1800, top_set_weight_kg: 80, top_set_reps: 6 },
        { date: '2026-11-22', e1rm_kg: 102, max_weight_kg: 87.5, max_reps: 6, volume_kg: 2100, top_set_weight_kg: 87.5, top_set_reps: 6 },
      ],
    },
    {
      exercise_name: 'Overhead Press (Barbell)',
      display_name: 'Overhead Press',
      pattern: 'push',
      role: 'Pressing strength',
      current_e1rm_kg: 62,
      prev_90d_e1rm_kg: 62,
      pr_e1rm_kg: 64,
      is_pr: false,
      delta_90d_pct: 0,
      sessions_90d: 8,
      total_sessions: 14,
      plateau: true,
      last_date: '2026-11-22',
      points: [
        { date: '2026-10-15', e1rm_kg: 62, max_weight_kg: 52.5, max_reps: 5, volume_kg: 1050, top_set_weight_kg: 52.5, top_set_reps: 5 },
        { date: '2026-11-22', e1rm_kg: 62, max_weight_kg: 52.5, max_reps: 5, volume_kg: 1050, top_set_weight_kg: 52.5, top_set_reps: 5 },
      ],
    },
  ],
  muscle_balance: [
    { key: 'push', label: 'Push (Chest & Delts)', weekly_sets: 12, total_sets_28d: 48, target_low: 8, target_high: 14, status: 'ok', top_exercises: ['Bench Press'] },
    { key: 'pull', label: 'Pull (Back & Biceps)', weekly_sets: 10, total_sets_28d: 40, target_low: 8, target_high: 14, status: 'ok', top_exercises: ['Pull Up'] },
    { key: 'quads', label: 'Quads (Squat & Lunge)', weekly_sets: 9, total_sets_28d: 36, target_low: 8, target_high: 14, status: 'ok', top_exercises: ['Squat'] },
    { key: 'posterior', label: 'Posterior Chain (Hinge)', weekly_sets: 4, total_sets_28d: 16, target_low: 8, target_high: 12, status: 'low', top_exercises: ['RDL'] },
    { key: 'core', label: 'Core & Loaded Carries', weekly_sets: 5, total_sets_28d: 20, target_low: 4, target_high: 8, status: 'ok', top_exercises: ['Plank'] },
  ],
  cardio_zones: {
    available: true,
    vigorous_threshold_bpm: 148,
    peak_threshold_bpm: 162,
    vigorous_minutes_28d: 0,
    peak_minutes_28d: 0,
    days_since_vigorous: 32,
    weeks: [{ week_start: '2026-11-23', vigorous_minutes: 0, peak_minutes: 0 }],
  },
}

const priors: PriorPhenotypeEntry[] = [
  {
    entry_key: 'slco1b1_lipids',
    prior_label: 'SLCO1B1',
    prior_type: 'pgx',
    prior_value: { pgx: { gene: 'SLCO1B1', diplotype: '*1/*15', phenotype: 'Decreased Function' }, level: 'high' },
    prior_percentile: null,
    prior_tier: 'T1',
    prior_available: true,
    observed: null,
    latest_observed: null,
    trend: null,
    status: 'concordant',
    rule: null,
    framing: null,
    evaluated_at: null,
  },
]

const prsScores: PrsScore[] = [
  // T1 bone density (should be included)
  { pgs_id: 'PGS002095', trait: 'Osteoporosis', category: 'clinical', panel: 'clinical', evidence_tier: 'T1', percentile: 86, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR', calibrated: true },
  // T3 / fun (must NEVER be included)
  { pgs_id: 'PGS001075', trait: 'Physical activity', category: 'fun', panel: 'fun', evidence_tier: 'T3', percentile: 95, n_score_variants: 100, n_used: 100, coverage: 1, ancestry_used: 'EUR', calibrated: true },
]

const full = buildWorkoutsBrief({
  fitness,
  home: {
    week: { sessions: 4, hard_sets: 52, avg_sessions_8w: 3.8, avg_hard_sets_8w: 50, week_start: '2026-11-23' },
    weeks: [{ week_start: '2026-11-23', zone2_minutes: 142, zone2_goal_met: false, strength_sessions: 3, hard_sets: 52, tonnage_kg: 18000 }],
    zone2_goal_minutes: 150,
    zone2_range: { min_bpm: 126, max_bpm: 142 },
    planned_today: [{ id: 77, name: 'Lower + Hinge', exercise_count: 5, set_count: 18 }],
  },
  ouraWidget: { day: '2026-11-26', readiness_score: 86, hrv: 59, resting_heart_rate: 48 },
  // Realistic backend DESC (newest-first) order for ouraReadiness, ouraScores, and vitals
  ouraReadiness: [
    { id: 'r1', day: '2026-11-26', score: 86, temperature_deviation: -0.1, contributors_activity_balance: 85, contributors_hrv_balance: 90, contributors_resting_heart_rate: 88, contributors_sleep_balance: 84 },
    { id: 'r0', day: '2026-11-01', score: 62, temperature_deviation: 0.7, contributors_activity_balance: 50, contributors_hrv_balance: 50, contributors_resting_heart_rate: 50, contributors_sleep_balance: 50 },
  ],
  ouraScores: [
    { day: '2026-11-26', sleep_score: 85, activity_score: 85, readiness_score: 86, steps: 9800, active_calories: 530, total_sleep_duration: 28320, average_hrv: 59, stress_high: 0, recovery_high: 0, stress_summary: null },
    { day: '2026-11-23', sleep_score: 84, activity_score: 83, readiness_score: 84, steps: 9600, active_calories: 520, total_sleep_duration: 28200, average_hrv: 55, stress_high: 0, recovery_high: 0, stress_summary: null },
    { day: '2026-11-22', sleep_score: 83, activity_score: 84, readiness_score: 83, steps: 9500, active_calories: 510, total_sleep_duration: 28000, average_hrv: 53, stress_high: 0, recovery_high: 0, stress_summary: null },
    { day: '2026-11-21', sleep_score: 81, activity_score: 80, readiness_score: 81, steps: 9200, active_calories: 480, total_sleep_duration: 27600, average_hrv: 54, stress_high: 0, recovery_high: 0, stress_summary: null },
    { day: '2026-11-20', sleep_score: 80, activity_score: 82, readiness_score: 80, steps: 9000, active_calories: 500, total_sleep_duration: 27000, average_hrv: 52, stress_high: 0, recovery_high: 0, stress_summary: null },
  ],
  vitals: [
    { day: '2026-11-25', sleep: null, hrv: null, resting_heart_rate: { value: 48, source: 'oura', by_source: {} }, steps: null, active_energy: null, body_mass: null, vo2_max: { value: 46.2, source: 'apple_health', by_source: {}, detail: { method: 'Apple Watch estimate' } } },
    { day: '2026-06-01', sleep: null, hrv: null, resting_heart_rate: { value: 51, source: 'oura', by_source: {} }, steps: null, active_energy: null, body_mass: null, vo2_max: { value: 44.0, source: 'apple_health', by_source: {}, detail: { method: 'Apple Watch estimate' } } },
  ],
  withingsSummary: { total_measurements: 10, first_date: '2026-01-01', last_date: '2026-11-25', latest_weight: 95.0, latest_fat_ratio: 15.2, latest_muscle_mass: 77.0, latest_fat_free_mass: 80.9, weight_change_30d: 0.2, fat_ratio_change_30d: -0.1, muscle_mass_change_30d: -0.1, fat_free_mass_change_30d: -0.1 },
  withingsAverages: { weight_7d_avg: 95.0, weight_4w_ago_7d_avg: 95.1, weight_change_4w: -0.1, fat_ratio_7d_avg: 15.8, fat_ratio_4w_ago_7d_avg: 15.5, fat_ratio_change_4w: 0.3, muscle_mass_7d_avg: 76.2, muscle_mass_4w_ago_7d_avg: 76.5, muscle_mass_change_4w: -0.3, fat_free_mass_7d_avg: 80.0, fat_free_mass_4w_ago_7d_avg: 80.4, fat_free_mass_change_4w: -0.4 },
  phenoAge: { available: true, phenoage: 40.6, chronological_age: 46.0, delta: -5.4, creatinine_artifact: true, cardiovascular_age: { value: 43, as_of_date: '2026-11-25', source: 'oura' } },
  bloodTrends: [
    { canonical_id: 'creatine_kinase', biomarker_name: 'Creatine Kinase', category: 'Muscle', unit: 'U/L', data_points: [{ date: '2026-11-01', value: 340, flag: 'H', range_low: 40, range_high: 200 }] },
    { canonical_id: 'ferritin', biomarker_name: 'Ferritin', category: 'Iron', unit: 'ug/L', data_points: [{ date: '2026-11-01', value: 96, flag: null, range_low: 30, range_high: 300 }] },
    { canonical_id: 'creatinine', biomarker_name: 'Creatinine', category: 'Kidney', unit: 'umol/L', data_points: [{ date: '2026-11-01', value: 98, flag: null, range_low: 60, range_high: 104 }] },
  ],
  priorEntries: priors,
  prsScores,
  units: { body_weight: 'lb', lifting: 'lb', temperature: 'f', distance: 'mi', height: 'ftin', labs: 'us' },
})

// Strained readiness + empty DNA/labs degradation check
const strained = buildWorkoutsBrief({
  fitness: null,
  home: null,
  ouraWidget: { day: '2026-11-26', readiness_score: 61, hrv: 38, resting_heart_rate: 56 },
  ouraReadiness: [{ id: 'r2', day: '2026-11-26', score: 61, temperature_deviation: 0.6, contributors_activity_balance: 50, contributors_hrv_balance: 50, contributors_resting_heart_rate: 55, contributors_sleep_balance: 60 }],
  ouraScores: null,
  vitals: null,
  withingsSummary: null,
  withingsAverages: null,
  phenoAge: null,
  bloodTrends: null,
  priorEntries: null,
  prsScores: null,
})

const absent = buildWorkoutsBrief({
  fitness: null, home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null,
  vitals: null, withingsSummary: null, withingsAverages: null, phenoAge: null,
  bloodTrends: null, priorEntries: null, prsScores: null,
})

// Apple Health-only sleep (already in seconds -> 7h 30m) + clinical safety flags + strength-only zero HR
const safety = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: null } },
  home: {
    week: { sessions: 3, hard_sets: 32, avg_sessions_8w: 3, avg_hard_sets_8w: 32, week_start: '2026-11-23' },
    weeks: [{ week_start: '2026-11-23', zone2_minutes: null, zone2_goal_met: false, strength_sessions: 3, hard_sets: 32, tonnage_kg: 12000 }],
    oura_connected: false,
    zone2_goal_minutes: 150,
    zone2_range: null,
    planned_today: [],
  },
  ouraWidget: null,
  ouraReadiness: null,
  ouraScores: null,
  vitals: [
    { day: '2026-11-26', sleep: { value: 27000, source: 'apple_health', by_source: {} }, hrv: { value: 55, source: 'apple_health', by_source: {} }, resting_heart_rate: { value: 52, source: 'apple_health', by_source: {} }, steps: null, active_energy: null, body_mass: null, vo2_max: null },
  ],
  withingsSummary: null,
  withingsAverages: null,
  phenoAge: null,
  bloodTrends: [
    { canonical_id: 'creatine_kinase', biomarker_name: 'Creatine Kinase', category: 'Muscle', unit: 'U/L', data_points: [{ date: '2026-11-20', value: 1250, flag: 'H' }] },
    { canonical_id: 'ferritin', biomarker_name: 'Ferritin', category: 'Iron', unit: 'ng/mL', data_points: [{ date: '2026-11-20', value: 480, flag: 'H' }] },
    { canonical_id: 'vitamin_d', biomarker_name: 'Vitamin D', category: 'Vitamins', unit: 'ng/mL', data_points: [{ date: '2026-11-20', value: 115, flag: 'H' }] },
    { canonical_id: 'creatinine', biomarker_name: 'Creatinine', category: 'Kidney', unit: 'mg/dL', data_points: [{ date: '2026-11-20', value: 1.85, flag: 'H', range_high: 1.2 }] },
    { canonical_id: 'egfr', biomarker_name: 'eGFR', category: 'Kidney', unit: 'mL/min', data_points: [{ date: '2026-11-20', value: 52, flag: 'L' }] },
  ],
  priorEntries: null,
  prsScores: null,
})

const noSexProj = buildAgingProjection(42, 46, null)
const age87Proj = buildAgingProjection(28, 87, 'female')

// Lab VO2 max in bloodTrends unlocks agingProjection even when Apple Health vitals has no VO2 max
const labVo2Brief = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: 'male' }, vo2_max: [] },
  home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null, vitals: [],
  withingsSummary: null, withingsAverages: null, phenoAge: null,
  bloodTrends: [
    { canonical_id: 'vo2_max', biomarker_name: 'VO2 Max (CPET)', category: 'Cardio', unit: 'mL/kg/min', data_points: [{ date: '2025-06-15', value: 47.5, flag: null }] },
    { canonical_id: null, biomarker_name: 'VO2 Max Absolute', category: 'Cardio', unit: 'L/min', data_points: [{ date: '2026-01-10', value: 3.9, flag: null }] },
  ],
  priorEntries: null, prsScores: null,
})

// Older Apple Health VO2 (>180d) returned by backend fitness.vo2_max unlocks agingProjection
const olderAhVo2Brief = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: 'male' }, vo2_max: [{ date: '2025-01-12', value: 43.8, method: 'Apple Watch estimate', source: 'apple_health' }] },
  home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null, vitals: [],
  withingsSummary: null, withingsAverages: null, phenoAge: null, bloodTrends: [], priorEntries: null, prsScores: null,
})

// HUD-503: stale (>90d) VO2 max must not take the Cardiovascular headline or sparkline when Zone 2 exists
const staleVo2WithZ2Brief = buildWorkoutsBrief({
  fitness: {
    ...fitness,
    as_of: '2026-11-26',
    profile: { age_years: 46, sex: 'male' },
    vo2_max: [
      { date: '2026-04-01', value: 45.0, method: 'Oura estimate', source: 'oura' },
      { date: '2026-05-20', value: 43.0, method: 'Oura estimate', source: 'oura' },
    ],
  },
  home: {
    oura_connected: true,
    week: { sessions: 3, hard_sets: 36, avg_sessions_8w: 3.0, avg_hard_sets_8w: 36, week_start: '2026-11-23' },
    weeks: [
      { week_start: '2026-11-16', zone2_minutes: 120, zone2_goal_met: false, strength_sessions: 3, hard_sets: 36, tonnage_kg: 12000 },
      { week_start: '2026-11-23', zone2_minutes: 155, zone2_goal_met: true, strength_sessions: 3, hard_sets: 36, tonnage_kg: 12000 },
    ],
    zone2_goal_minutes: 150,
  },
  ouraWidget: null, ouraReadiness: null, ouraScores: null, vitals: [],
  withingsSummary: null, withingsAverages: null, phenoAge: null, bloodTrends: [], priorEntries: null, prsScores: null,
})

// HUD-489: a change is only between readings made the same way. Older Apple Watch
// estimates and newer Oura ones must not be subtracted from each other.
const mixedVo2Brief = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: 'male' }, vo2_max: [
    { date: '2025-01-12', value: 41.0, method: 'Apple Watch estimate', source: 'apple_health' },
    { date: '2025-06-01', value: 42.0, method: 'Apple Watch estimate', source: 'apple_health' },
    { date: '2026-09-01', value: 46.0, method: 'Oura estimate', source: 'oura' },
    { date: '2026-11-20', value: 47.0, method: 'Oura estimate', source: 'oura' },
  ] },
  home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null, vitals: [],
  withingsSummary: null, withingsAverages: null, phenoAge: null, bloodTrends: [], priorEntries: null, prsScores: null,
})
const loneOuraVo2Brief = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: 'male' }, vo2_max: [
    { date: '2025-01-12', value: 41.0, method: 'Apple Watch estimate', source: 'apple_health' },
    { date: '2026-11-20', value: 47.0, method: 'Oura estimate', source: 'oura' },
  ] },
  home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null, vitals: [],
  withingsSummary: null, withingsAverages: null, phenoAge: null, bloodTrends: [], priorEntries: null, prsScores: null,
})
// Oura's last estimate is older than the vitals window; the window comes back as the Watch's.
const staleOuraVo2Brief = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: 'male' }, vo2_max: [
    { date: '2025-01-12', value: 46.0, method: 'Oura estimate', source: 'oura' },
    { date: '2025-03-01', value: 47.0, method: 'Oura estimate', source: 'oura' },
  ] },
  home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null,
  vitals: [
    { day: '2026-11-25', sleep: null, hrv: null, resting_heart_rate: null, steps: null, active_energy: null, body_mass: null, vo2_max: { value: 43.0, source: 'apple_health', by_source: {}, detail: { method: 'Apple Watch estimate' } } },
    { day: '2026-11-20', sleep: null, hrv: null, resting_heart_rate: null, steps: null, active_energy: null, body_mass: null, vo2_max: { value: 52.0, source: 'apple_health', by_source: {}, detail: { method: 'maximal exercise test' } } },
  ],
  withingsSummary: null, withingsAverages: null, phenoAge: null, bloodTrends: [], priorEntries: null, prsScores: null,
})
const cardioOf = (b: ReturnType<typeof buildWorkoutsBrief>) => b.verdict.find((x) => x.id === 'cardio')

// DOB present + no VO2 anywhere -> empty-state copy must NOT tell user to add DOB
const dobOnlyBrief = buildWorkoutsBrief({
  fitness: { ...fitness, profile: { age_years: 46, sex: 'male' }, vo2_max: [] },
  home: null, ouraWidget: null, ouraReadiness: null, ouraScores: null, vitals: [],
  withingsSummary: null, withingsAverages: null,
  phenoAge: { available: true, phenoage: 40.6, chronological_age: 46.0, delta: -5.4 },
  bloodTrends: [], priorEntries: null, prsScores: null,
})

// Today-aware readiness: heavy training day logged, active workout, late evening, and high-temp trained
const heavyTodayBrief = buildWorkoutsBrief({
  fitness: null,
  home: {
    today: {
      date: '2026-11-26',
      sessions: [
        { id: '1', source: 'manual', name: 'Upper Push / Pull', minutes: 55, hard_sets: 18 },
        { id: '2', source: 'oura', name: 'Running', minutes: 35, hard_sets: 0 },
      ],
      minutes: 90,
      hard_sets: 18,
    },
  },
  ouraWidget: { day: '2026-11-26', readiness_score: 86, hrv: 59, resting_heart_rate: 48 },
  ouraReadiness: null, ouraScores: null, vitals: null, withingsSummary: null,
  withingsAverages: null, phenoAge: null, bloodTrends: null, priorEntries: null, prsScores: null,
  localHour: 19,
})

const singleEveningBrief = buildWorkoutsBrief({
  fitness: null,
  home: {
    today: {
      date: '2026-11-26',
      sessions: [{ id: '1', source: 'manual', name: 'Zone 2 Ride', minutes: 40, hard_sets: 0 }],
      minutes: 40,
      hard_sets: 0,
    },
  },
  ouraWidget: { day: '2026-11-26', readiness_score: 82, hrv: 55, resting_heart_rate: 50 },
  ouraReadiness: null, ouraScores: null, vitals: null, withingsSummary: null,
  withingsAverages: null, phenoAge: null, bloodTrends: null, priorEntries: null, prsScores: null,
  localHour: 19,
})

const activeSessionBrief = buildWorkoutsBrief({
  fitness: null,
  home: { active: { id: 9, name: 'Lower Strength', start_time: '2026-11-26T17:00:00Z' } },
  ouraWidget: { day: '2026-11-26', readiness_score: 85, hrv: 58, resting_heart_rate: 49 },
  ouraReadiness: null, ouraScores: null, vitals: null, withingsSummary: null,
  withingsAverages: null, phenoAge: null, bloodTrends: null, priorEntries: null, prsScores: null,
  localHour: 17,
})

const lateEveningUntrainedBrief = buildWorkoutsBrief({
  fitness: null,
  home: null,
  ouraWidget: { day: '2026-11-26', readiness_score: 86, hrv: 59, resting_heart_rate: 48 },
  ouraReadiness: null, ouraScores: null, vitals: null, withingsSummary: null,
  withingsAverages: null, phenoAge: null, bloodTrends: null, priorEntries: null, prsScores: null,
  localHour: 21,
})

const highTempTrainedBrief = buildWorkoutsBrief({
  fitness: null,
  home: {
    today: {
      date: '2026-11-26',
      sessions: [{ id: '1', source: 'manual', name: 'Upper Push', minutes: 45, hard_sets: 12 }],
      minutes: 45,
      hard_sets: 12,
    },
  },
  ouraWidget: { day: '2026-11-26', readiness_score: 64, hrv: 40, resting_heart_rate: 55 },
  ouraReadiness: [{ id: 'r2', day: '2026-11-26', score: 64, temperature_deviation: 0.6, contributors_activity_balance: 50, contributors_hrv_balance: 50, contributors_resting_heart_rate: 55, contributors_sleep_balance: 60 }],
  ouraScores: null, vitals: null, withingsSummary: null, withingsAverages: null,
  phenoAge: null, bloodTrends: null, priorEntries: null, prsScores: null,
  localHour: 18,
})

console.log(JSON.stringify({
  readinessTone: full.readiness.tone,
  readinessScore: full.readiness.score,
  readinessTemp: full.readiness.tempText,
  readinessPlanned: full.readiness.plannedToday?.name,
  verdictIds: full.verdict.map((v) => ({ id: v.id, val: v.value, tone: v.tone, summary: v.summary })),
  gapIds: full.gaps.map((g) => g.id),
  dnaLabIds: full.dnaAndLabs.map((c) => c.id),
  dnaLabText: full.dnaAndLabs.map((c) => c.summary).join(' '),
  dnaLabBriefs: Object.fromEntries(full.dnaAndLabs.map((c) => [c.id, { briefSummary: c.briefSummary, flag: Boolean(c.flag) }])),
  agingEnd: full.agingProjection?.yourPath.at(-1),
  agingPeerEnd: full.agingProjection?.averagePeerPath?.at(-1) ?? null,
  projectedAt85: full.agingProjection?.projectedAt85 ?? null,
  leanMassLb: full.leanMassText,
  leanMassDelta: full.leanMassDeltaText,
  strainedTone: strained.readiness.tone,
  strainedHighTemp: strained.readiness.highTemp,
  strainedHeadline: strained.readiness.headline,
  absentReadiness: absent.readiness.available,
  absentDnaCount: absent.dnaAndLabs.length,
  absentProjection: buildAgingProjection(null, 46, 'male'),
  appleSleepText: safety.readiness.sleepText,
  strengthOnlyZone2Count: safety.zone2Weeks.length,
  safetyContext: Object.fromEntries(safety.dnaAndLabs.map((c) => [c.id, { note: c.note, summary: c.summary, briefSummary: c.briefSummary, flag: Boolean(c.flag) }])),
  noSexTier: noSexProj?.vo2TierLabel ?? null,
  noSexPeer: noSexProj?.averagePeerPath ?? null,
  age87Ages: age87Proj?.ages ?? [],
  labVo2Current: labVo2Brief.agingProjection?.currentVo2 ?? null,
  labVo2Source: labVo2Brief.latestVo2Source,
  olderAhVo2Current: olderAhVo2Brief.agingProjection?.currentVo2 ?? null,
  olderAhVo2OutOfDate: olderAhVo2Brief.agingProjection?.vo2OutOfDate ?? null,
  olderAhVo2AsOf: olderAhVo2Brief.agingProjection?.vo2AsOf ?? null,
  staleZ2CardioValue: cardioOf(staleVo2WithZ2Brief)?.value ?? null,
  staleZ2CardioUnit: cardioOf(staleVo2WithZ2Brief)?.unit ?? null,
  staleZ2CardioPoints: cardioOf(staleVo2WithZ2Brief)?.points ?? [],
  staleZ2CardioSummary: cardioOf(staleVo2WithZ2Brief)?.summary ?? '',
  staleZ2AgingSummary: staleVo2WithZ2Brief.verdict.find((v) => v.id === 'aging')?.summary ?? '',
  vo2HelperStale: isVo2OutOfDate({ latest: { day: '2025-05-01' } }, new Date(2026, 10, 30)),
  vo2HelperFresh: isVo2OutOfDate({ latest: { day: '2026-10-15' } }, new Date(2026, 10, 30)),
  vo2HelperServerOverride: isVo2OutOfDate({ latest: { day: '2025-05-01' }, freshness: { out_of_date: false } }, new Date(2026, 10, 30)),
  vo2NeedsYearPrior: vo2SeriesNeedsYear(['2025-02-01', '2025-05-01'], new Date(2026, 10, 30)),
  vo2NeedsYearCross: vo2SeriesNeedsYear(['2025-12-15', '2026-02-10'], new Date(2026, 10, 30)),
  vo2NeedsYearSame: vo2SeriesNeedsYear(['2026-09-01', '2026-11-20'], new Date(2026, 10, 30)),
  vo2FmtWithYear: formatVo2AxisDay('2025-05-01', true),
  vo2FmtNoYear: formatVo2AxisDay('2026-11-20', false),
  vo2FmtRollover: formatVo2AxisDay('2026-02-30', true),
  vo2EpochRollover: vo2DayEpoch('2026-13-45'),
  vo2EpochValid: vo2DayEpoch('2026-05-01'),
  vo2OutOfDateRollover: isOutOfDate('vo2_max', '2026-13-45', new Date(2026, 10, 30)),
  vo2MeasuredStale: formatVo2MeasuredLabel('2025-05-01', true),
  vo2MeasuredFresh: formatVo2MeasuredLabel('2026-11-20', false),
  vo2MeasuredBad: formatVo2MeasuredLabel('2026-02-30', false),
  vo2NearestHit: nearestPointIndex(160, { left: 100, width: 200 } as DOMRect, 400, [20, 125, 380]),
  vo2NearestNaN: nearestPointIndex(Number.NaN, { left: 100, width: 200 } as DOMRect, 400, [20, 125]),
  vo2NearestInfWidth: nearestPointIndex(150, { left: 100, width: Number.POSITIVE_INFINITY } as DOMRect, 400, [20, 125]),
  vo2NearestSkipNaN: nearestPointIndex(160, { left: 100, width: 200 } as DOMRect, 400, [Number.NaN, 125, 380]),
  mixedVo2Summary: cardioOf(mixedVo2Brief)?.summary ?? '',
  mixedVo2Points: cardioOf(mixedVo2Brief)?.points ?? [],
  mixedVo2Tone: cardioOf(mixedVo2Brief)?.tone ?? null,
  mixedVo2Value: cardioOf(mixedVo2Brief)?.value ?? null,
  loneOuraVo2Summary: cardioOf(loneOuraVo2Brief)?.summary ?? '',
  staleOuraVo2Value: cardioOf(staleOuraVo2Brief)?.value ?? null,
  staleOuraVo2Current: staleOuraVo2Brief.agingProjection?.currentVo2 ?? null,
  staleOuraVo2Source: staleOuraVo2Brief.latestVo2Source,
  loneOuraVo2Tone: cardioOf(loneOuraVo2Brief)?.tone ?? null,
  dobOnlyHasAge: dobOnlyBrief.hasAgeYears,
  dobOnlyHasVo2: dobOnlyBrief.hasVo2Max,
  dobOnlyAgingSummary: dobOnlyBrief.verdict.find((v) => v.id === 'aging')?.summary ?? '',
  heavyTodayLabel: heavyTodayBrief.readiness.sourceLabel,
  heavyTodayHeadline: heavyTodayBrief.readiness.headline,
  heavyTodayTone: heavyTodayBrief.readiness.tone,
  singleEveningHeadline: singleEveningBrief.readiness.headline,
  activeSessionLabel: activeSessionBrief.readiness.sourceLabel,
  activeSessionHeadline: activeSessionBrief.readiness.headline,
  lateEveningLabel: lateEveningUntrainedBrief.readiness.sourceLabel,
  lateEveningHeadline: lateEveningUntrainedBrief.readiness.headline,
  lateEveningTone: lateEveningUntrainedBrief.readiness.tone,
  highTempTrainedTone: highTempTrainedBrief.readiness.tone,
  highTempTrainedHeadline: highTempTrainedBrief.readiness.headline,
}))
""")

    check("green readiness detected with score 86, planned workout, and Fahrenheit temp delta (from DESC arrays)",
          res["readinessTone"] == "good" and res["readinessScore"] == 86
          and res["readinessPlanned"] == "Lower + Hinge" and "°F" in (res["readinessTemp"] or ""),
          res)
    check("all 3 verdict pillars (Strength, Cardio, Aging) report positive progression (DESC VO2 sorted ASC)",
          [v["id"] for v in res["verdictIds"]] == ["strength", "cardio", "aging"]
          and all(v["tone"] == "good" for v in res["verdictIds"])
          and "+2.2" in res["verdictIds"][1]["summary"],
          res["verdictIds"])
    check("surfaces posterior-chain gap, missing Zone 4-5 gap, and plateaued OHP gap",
          res["gapIds"] == ["gap-posterior", "gap-z5", "gap-lift-Overhead Press (Barbell)"],
          res["gapIds"])
    check("includes SLCO1B1+CK, Ferritin, Creatinine artifact, and T1 Osteoporosis PRS — excludes T3 fun activity PRS",
          set(res["dnaLabIds"]) == {"ctx-ck-slco", "ctx-oxygen", "ctx-creatinine", "ctx-dna-priors"}
          and "Osteoporosis" in res["dnaLabText"] and "Physical activity" not in res["dnaLabText"],
          res["dnaLabIds"])
    check("every DNA & Labs row carries a plain-English briefSummary explaining why it is shown and what it means",
          all(len(v["briefSummary"]) >= 40 for v in res["dnaLabBriefs"].values())
          and all(v["flag"] is False for v in res["dnaLabBriefs"].values())
          and "86th pct" in res["dnaLabBriefs"]["ctx-dna-priors"]["briefSummary"]
          and "oxygen" in res["dnaLabBriefs"]["ctx-oxygen"]["briefSummary"].lower()
          and "creatinine" in res["dnaLabBriefs"]["ctx-creatinine"]["briefSummary"].lower(),
          res["dnaLabBriefs"])
    check("aging projection puts trained pace cleanly above average peer at age 90 and computes exact age-85 reserve",
          res["agingEnd"] is not None and res["agingEnd"] > res["agingPeerEnd"] and res["agingEnd"] > 18
          and res["projectedAt85"] == 36.3,
          (res["agingEnd"], res["agingPeerEnd"], res["projectedAt85"]))
    check("bodyweight/lean mass uses 7-day average in user lb units and flags <1 kg change as unchanged",
          res["leanMassLb"] == "176.4 lb" and res["leanMassDelta"] == "unchanged / 30d",
          (res["leanMassLb"], res["leanMassDelta"]))
    check("elevated temperature readiness advises rest/hydration (not Zone 2)",
          res["strainedTone"] == "bad" and res["strainedHighTemp"] is True
          and "rest" in res["strainedHeadline"].lower() and "zone 2" not in res["strainedHeadline"].lower(),
          (res["strainedTone"], res["strainedHeadline"]))
    check("degrades cleanly with zero wearables, DNA, or labs",
          res["absentReadiness"] is False and res["absentDnaCount"] == 0 and res["absentProjection"] is None)
    check("Apple Health sleep seconds format as 7h 30m (never *3600) and zero-HR users omit Zone 2 chart",
          res["appleSleepText"] == "7h 30m" and res["strengthOnlyZone2Count"] == 0,
          (res["appleSleepText"], res["strengthOnlyZone2Count"]))
    check("clinical safety flags: severe CK >=1000 urgent, high Ferritin/VitD not 'In range', low-eGFR Creatinine flagged",
          res["safetyContext"]["ctx-ck-slco"]["note"] == "Urgent clinical review"
          and res["safetyContext"]["ctx-ck-slco"]["flag"] is True
          and "in range" not in res["safetyContext"]["ctx-oxygen"]["summary"].lower()
          and res["safetyContext"]["ctx-oxygen"]["flag"] is True
          and res["safetyContext"]["ctx-vitd"]["note"] == "Elevated · review dose"
          and res["safetyContext"]["ctx-vitd"]["flag"] is True
          and res["safetyContext"]["ctx-creatinine"]["note"] == "Kidney check needed"
          and res["safetyContext"]["ctx-creatinine"]["flag"] is True,
          res["safetyContext"])
    check("unknown sex omits male/female peer curve; age 87 deduplicates axis ticks cleanly",
          res["noSexTier"] is None and res["noSexPeer"] is None and res["age87Ages"] == [87, 88, 89, 90],
          (res["noSexTier"], res["noSexPeer"], res["age87Ages"]))
    check("Lab VO2 max (mL/kg/min) and older (>180d) Apple Health VO2 max unlock aging projection while ignoring L/min",
          res["labVo2Current"] == 47.5 and res["labVo2Source"] == "lab" and res["olderAhVo2Current"] == 43.8
          and res["olderAhVo2OutOfDate"] is True and res["olderAhVo2AsOf"] == "2025-01-12",
          (res["labVo2Current"], res["labVo2Source"], res["olderAhVo2Current"], res["olderAhVo2OutOfDate"], res["olderAhVo2AsOf"]))
    check("HUD-503: stale (>90d) VO2 max falls back to Zone 2 in Cardiovascular pillar and qualifies Aging summary",
          res["staleZ2CardioValue"] == "155m" and res["staleZ2CardioUnit"] == "Zone 2 wk"
          and res["staleZ2CardioPoints"] == [120, 155]
          and "out of date" in res["staleZ2CardioSummary"]
          and "out of date" in res["staleZ2AgingSummary"],
          (res["staleZ2CardioValue"], res["staleZ2CardioUnit"], res["staleZ2CardioPoints"],
           res["staleZ2CardioSummary"], res["staleZ2AgingSummary"]))
    check("HUD-503: VO2 max freshness, strict calendar parsing, year-aware labels, and nearestPointIndex behave safely",
          res["vo2HelperStale"] is True and res["vo2HelperFresh"] is False
          and res["vo2HelperServerOverride"] is False
          and res["vo2NeedsYearPrior"] is True and res["vo2NeedsYearCross"] is True and res["vo2NeedsYearSame"] is False
          and res["vo2FmtWithYear"] == "May 1, 2025" and res["vo2FmtNoYear"] == "Nov 20"
          and res["vo2FmtRollover"] == "" and res["vo2EpochRollover"] is None
          and isinstance(res["vo2EpochValid"], (int, float))
          and res["vo2OutOfDateRollover"] is True
          and res["vo2MeasuredStale"] == "May 1, 2025 · out of date"
          and res["vo2MeasuredFresh"] == "Nov 20, 2026"
          and res["vo2MeasuredBad"] == "Date unknown · out of date"
          and res["vo2NearestHit"] == 1 and res["vo2NearestNaN"] is None
          and res["vo2NearestInfWidth"] is None and res["vo2NearestSkipNaN"] == 1,
          {k: res[k] for k in res if k.startswith("vo2")})
    check("VO2 max change is measured between Oura's own estimates, never from an Apple Watch one to an Oura one",
          res["mixedVo2Value"] == "47" and "(+1 over recent readings)" in res["mixedVo2Summary"]
          and res["mixedVo2Points"] == [46, 47] and res["mixedVo2Tone"] == "good",
          (res["mixedVo2Value"], res["mixedVo2Summary"], res["mixedVo2Points"], res["mixedVo2Tone"]))
    check("with Oura estimates on file, a recent Apple Watch estimate never takes the headline; a measured test still does",
          res["staleOuraVo2Value"] == "52" and res["staleOuraVo2Current"] == 52 and res["staleOuraVo2Source"] == "lab",
          (res["staleOuraVo2Value"], res["staleOuraVo2Current"], res["staleOuraVo2Source"]))
    check("a lone Oura estimate after Apple Watch history shows no change at all, not the gap between two models",
          "over recent readings" not in res["loneOuraVo2Summary"] and "47" in res["loneOuraVo2Summary"]
          and res["loneOuraVo2Tone"] != "bad",
          (res["loneOuraVo2Summary"], res["loneOuraVo2Tone"]))
    check("when DOB is already saved and VO2 max is missing, aging copy does not ask for DOB",
          res["dobOnlyHasAge"] is True and res["dobOnlyHasVo2"] is False
          and "date of birth" not in res["dobOnlyAgingSummary"].lower(),
          res["dobOnlyAgingSummary"])
    check("heavy training day shifts readiness from green-light push to post-workout recovery",
          "Trained today" in res["heavyTodayLabel"]
          and "2 sessions (90 min, 18 sets)" in res["heavyTodayHeadline"]
          and "green light" not in res["heavyTodayHeadline"].lower()
          and res["heavyTodayTone"] == "good",
          (res["heavyTodayLabel"], res["heavyTodayHeadline"], res["heavyTodayTone"]))
    check("single evening workout acknowledges completed session and prioritizes recovery",
          "Zone 2 Ride (40 min)" in res["singleEveningHeadline"]
          and "sleep" in res["singleEveningHeadline"].lower(),
          res["singleEveningHeadline"])
    check("in-progress workout shifts readiness strip to training-now status",
          "Training now" in res["activeSessionLabel"]
          and "Lower Strength in progress" in res["activeSessionHeadline"],
          (res["activeSessionLabel"], res["activeSessionHeadline"]))
    check("late evening with no workout softens away from peak intervals to protect sleep",
          "Evening recovery" in res["lateEveningLabel"]
          and "sleep" in res["lateEveningHeadline"].lower()
          and "heavy lifting" not in res["lateEveningHeadline"].lower()
          and res["lateEveningTone"] == "good",
          (res["lateEveningLabel"], res["lateEveningHeadline"], res["lateEveningTone"]))
    check("elevated morning temperature keeps bad tone and rest warning even after training",
          res["highTempTrainedTone"] == "bad"
          and "elevated" in res["highTempTrainedHeadline"].lower()
          and "rest" in res["highTempTrainedHeadline"].lower(),
          (res["highTempTrainedTone"], res["highTempTrainedHeadline"]))


def test_ui_parity() -> None:
    page = (SRC / "pages/Workouts.tsx").read_text()
    vis = (SRC / "components/workouts/WorkoutsVisuals.tsx").read_text()
    drawer = (SRC / "components/workouts/WorkoutsDrawer.tsx").read_text()

    check("Workouts.tsx uses Fitness Brief sections, zero-scrollbar underline tabs, and no localStorage",
          'data-workouts-section="verdict"' in page and 'data-workouts-section="strength-lifts"' in page
          and 'data-workouts-section="muscle-balance"' in page and 'data-workouts-section="aging-curve"' in page
          and "overflow-y-hidden" in page and "[scrollbar-width:none]" in page and "-mb-px" not in page
          and "localStorage" not in page)
    check("Workouts.tsx removes legacy Recharts bar-chart stack cleanly",
          "recharts" not in page and "<BarChart" not in page)
    check("WorkoutsVisuals exports feather-light sparkline, calm lift chart, aging projection, and Zone 2 bars",
          "export function InlineFitnessSpark" in vis and "export function CalmLiftChart" in vis
          and "export function AgingProjectionChart" in vis and "export function Zone2WeeklyChart" in vis
          and "Number.isFinite" in vis)
    check("WorkoutsDrawer uses flush native <dialog> modal with showModal() and Safari closedBy fallback",
          "<dialog" in drawer and "showModal()" in drawer and "closedBy" in drawer
          and "inset-y-0 right-0" in drawer and "!m-0 !ml-auto" in drawer)


def main() -> int:
    test_workouts_brief_logic()
    test_ui_parity()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
