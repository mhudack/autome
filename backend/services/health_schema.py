"""Schema guidance for generating health queries."""

SCHEMA_BRIEFING = """
# The database

Postgres. Every table with a `user_id` column is scoped to one person —
always filter on it. Read-only: SELECT, one statement per call.

## Sleep, readiness, activity (Oura)

- `oura_daily_sleep(day, score, contributors_*)` — one row per day. `score` is
  Oura's composite, not a duration.
- `oura_daily_readiness(day, score, contributors_*, temperature_deviation)`
- `oura_daily_activity(day, score, steps, active_calories, *_met_minutes, ...)`
- `oura_sleep_sessions(day, type, total_sleep_duration, time_in_bed,
  awake_time, deep/light/rem_sleep_duration, sleep_efficiency, average_hrv,
  lowest_heart_rate, latency, bedtime_start, bedtime_end)` — durations in
  SECONDS.
- `oura_workouts(day, start_datetime, activity, duration, calories, intensity)`
- `oura_daily_stress(day, stress_high, recovery_high, day_summary)`
- `oura_daily_spo2(day, spo2_average, breathing_disturbance_index)` — Oura
  Ring overnight mean peripheral oxygen saturation (`spo2_average`, %, consumer
  optical PPG) and Oura's proprietary Breathing Disturbance Index
  (`breathing_disturbance_index`, integer 0–100 derived from detected SpO2
  drops; unitless wellness index, NOT clinical AHI and not diagnostic for sleep
  apnea). Persistent low SpO2 or rising BDI trends warrant discussing formal
  sleep evaluation with a physician.
- `oura_vo2_max(day, vo2_max, timestamp)` — Oura's VO2 max estimates, in
  mL/kg/min. Not every day has one; a day can have more than one.
- `oura_heart_rate` — high-frequency samples; large, rarely what you want.

## Body composition (Withings and RENPHO)

- `renpho_measurements(measured_at, weight, fat_ratio, fat_free_mass, muscle_mass,
  bone_mass, hydration, from_cloud)` — RENPHO Health CSV or cloud, local time, kg and body fat percent.
  RENPHO Apple Health body_mass samples can duplicate CSV or cloud days. Prefer renpho_measurements on those days.
- `withings_measurements(date, weight, fat_mass, fat_free_mass, fat_ratio,
  muscle_mass, bone_mass, hydration, heart_rate, pulse_wave_velocity,
  extracellular_water, intracellular_water, visceral_fat, basal_metabolic_rate,
  metabolic_age, device_model, measure_positions, is_outlier, outlier_reason)` —
  filter `WHERE COALESCE(is_outlier, FALSE) = FALSE` so wrong-person or scale
  outlier weigh-ins are excluded.
- `withings_segmental_measurements(date, timestamp, grpid, position, segment,
  fat_free_mass, fat_mass, muscle_mass, fat_ratio, device_model)` — Body Scan
  segmental composition (`torso`=12, `left_arm`=3, `right_arm`=2, `left_leg`=10,
  `right_leg`=11)
- `withings_blood_pressure(date, timestamp, systolic, diastolic, heart_rate)`
- `body_comp_scans(scan_type, scan_date, scan_time, device_model, facility_name,
  weight_kg, body_fat_pct, fat_mass_kg, lean_mass_kg, skeletal_muscle_mass_kg,
  bone_mineral_content_kg, total_body_water_kg, visceral_fat_level,
  visceral_fat_area_cm2, visceral_fat_mass_g, bmr_kcal, ecw_tbw_ratio,
  phase_angle_deg, inbody_score, bmd_total_g_cm2, bmd_t_score, bmd_z_score,
  almi_kg_m2, ag_ratio, segmental_json, notes)` — uploaded clinical InBody &
  DEXA body composition scans (`scan_type` is `'inbody'` or `'dexa'`).

## Training

- `manual_workouts(start_time, name, duration_seconds, status, calories,
  source, external_id)` + `manual_sets(workout_id, exercise_name, set_order,
  set_type, weight_kg, reps, rpe, distance_meters, duration_seconds)` — the
  combined strength log. `source` is 'strong' for the imported
  archive and 'manual' for sessions logged in the app; `set_type` is
  'working', 'warmup', 'failure' or 'drop'.
  `status` is 'completed', 'in_progress' or 'planned' (HUD-355): a planned
  workout is a plan, not training done, so leave it out of every total
  (`status <> 'planned'`). Its `start_time` is the planned day's midnight and
  `plan_date` is the day; `manual_sets.target_*` hold the plan's numbers while
  `weight_kg`, `reps`, `rpe`, `duration_seconds` and `distance_meters` are what
  was done, and `completed_at` is when the set was checked off.
- `peloton_workouts(id, peloton_workout_id, day, start_time, end_time, timezone,
  duration_seconds, fitness_discipline, activity_type, title, instructor_name,
  ride_id, workout_type, status, total_work_kj, avg_output_watts,
  max_output_watts, avg_cadence, max_cadence, avg_resistance, max_resistance,
  avg_speed_kmh, max_speed_kmh, distance_meters, calories, average_heart_rate,
  max_heart_rate, is_total_work_personal_record, is_outdoor, leaderboard_rank,
  total_leaderboard_users, strive_score, performance_graph_json, synced_at)` —
  Peloton classes synced from the Peloton API (`performance_graph_json` holds
  downsampled output/cadence/resistance/speed/HR time series and `hr_zones`).
  Matched 1-to-1 against Apple Health (`manual_workouts.source = 'healthkit'`)
  and Oura (`oura_workouts`) in `get_workouts` and `/api/workouts/list` — avoid
  blindly summing Peloton + HealthKit + Oura rows in raw SQL without deduplicating.
- `peloton_sync_state(data_type, last_sync_at, peloton_user_id, peloton_username,
  last_workout_created_at, history_complete)` — Peloton sync cursor and backfill status.
- `workout_videos(id, workout_id, set_id, exercise_name, content_type,
  size_bytes, duration_seconds, status, created_at)` — user-uploaded exercise
  and set video clips stored in private Cloudflare R2 (`set_id` links a clip
  to a specific set in `manual_sets`, or NULL for an exercise-level clip).
- `strong_workouts` + `strong_sets` — the pre-merge archive tables. Retained
  for now, read by nothing. Do not query them: their contents are already in
  manual_*, so anything unioning the two counts the same sets twice.

## Food

- `food_log(log_date, meal, food_name, servings, calories, protein, carbs,
  fat, fiber, sugar, sodium, caffeine, alcohol_drinks)`
- `food_goals(calorie_goal, protein_goal, carbs_goal, fat_goal, fiber_goal,
  goal_mode, calorie_deficit)`. `protein_goal` is the stored value; the app
  caps it at 2.2 g/kg of the latest plausible (30-300 kg) Withings weight.

## Labs, imaging, history

- `blood_test_reports(test_date, lab_name, date_source)` + `blood_test_results(report_id,
  biomarker_name, canonical_id, value, unit, reference_low, reference_high,
  flag, unresolved)` — join on report_id; the date lives on the report.
- `imaging_studies(study_date, study_type, body_part, report_impression, ...)`
- `personal_medical_history`, `family_medical_history`, `health_questionnaire`
- `supplement_definitions` + `supplement_periods(definition_id, start_date,
  end_date, morning_dose, evening_dose, morning_amount, evening_amount,
  dose_unit, form, frequency, end_reason)` — end_date NULL means still taking;
  the amounts are NULL when the dose was typed as text.
- `phenoage_results(as_of_date, phenoage, chronological_age, delta, confidence)`
- `health_actions(title, status, priority, domain, snoozed_until, completed_at)`

## Habits, mood, writing

- `habits(name, frequency_type, target_count, archived_at)` +
  `habit_completions(habit_id, completion_date, completed_count)`
- `mood_phq9_responses`, `mood_gad7_responses`, `mood_asrm_responses`,
  `mood_shaps_responses` — each with `response_date` and `total_score`.
- `wiki_pages(title, is_daily, mode)` + `wiki_blocks(page_id, parent_block_id,
  position, content)` — the diary. See TRAPS.

## Genome

- `dna_insights(domain, title, verdict, confidence, body)` — already
  synthesised; cite these rather than re-deriving from raw annotations.
- `variants`, `clinvar_annotations`, `gwas_associations`, `snpedia_annotations`
  — millions of rows. Do not scan them for a life insight.
- `gencode_features(chrom, start_pos, end_pos, strand, feature_type, gene_symbol,
  transcript_id, exon_number, is_mane_select, donor_pos, acceptor_pos)` — GENCODE
  v46 MANE Select GRCh38 gene/exon/splice reference coordinates.
- `alphagenome_avi_scores(chrom, pos, ref, alt, found, avi_phred, avi_raw,
  top_percentile, top_modality, atlas_url)` — pre-filtered AlphaGenome Variant
  Impact cache; strictly predicted molecular/functional impact (research tool —
  never a clinical diagnosis).

# TRAPS

1. **Sleep duration.** Naps and fragments have their own rows. Filter to
   `type = 'long_sleep'` for overnight sleep or sum seconds per day for totals.

2. **Diary coverage.** Read `wiki_pages WHERE is_daily` joined to `wiki_blocks`.
   Daily notes keep text in the blocks. The legacy `daily_diary` table is frozen.

3. **Training volume.** Filter `set_type` to 'working' when reporting working
   sets. Warmups, failure sets and drop sets have separate labels.

4. **Activity filters.** For training questions exclude incidental Oura
   activities such as 'walking', 'houseWork' and 'yardwork'.

5. **Dumbbell weights.** Both Strong and the app record weight per dumbbell.
   Keep the same unit across imports.

6. **Strength changes.** A maximum reflects the sets attempted in that period.
   Check working-set counts and the last date performed before inferring a trend.

7. **Body composition.** Compare `fat_mass` and `muscle_mass` in kg directly.
   Hydration and time of day affect measurements. Avoid inferring changes
   in either mass from `fat_ratio` alone.

8. **Partial coverage.** A field such as `alcohol_drinks` may have a shorter
   history than its table. Check the first date and count of days with
   non-null values before calculating rates.

9. **Blood test dates live on the report, not the result.** Join
   `blood_test_results` to `blood_test_reports` for `test_date`, and remember
   only some markers have more than one measurement — the rest cannot trend.

9b. **Not everything in `blood_test_results` is blood.** The Neko Health panel
   files an ECG, blood pressure, grip strength and eye measurements in the same
   table, separated only by `biomarker_category`. The ECG rows use Neko's lay
   names and carry NO reference ranges, so nothing marks an abnormal value:

     'Conduction time'         = PR interval    (normal < 200 ms)
     'Contract and reset time' = QT interval    (normal < 440-450 ms, men)
     'Ventricular contraction' = QRS duration   (normal < 120 ms)

   Check these categories before describing ECG coverage.

9c. **One analyte, several spellings.** Labs rename things between panels:
   the same test appears as TSH and "Thyroid-Stimulating Hormone", GGT and
   "Y-Glutamyl Transferase", Magnesium and "Magnesium Serum", eGFR and
   "Estimated Glomerular Filtration Rate", "Cholesterol:HDL Ratio" and "TC:
   HDL ratio". Grouping by `biomarker_name` therefore splits one history into
   two and makes a marker look new, or missing. Group by `canonical_id`, which
   `backend/services/biomarker_registry.py` resolves at ingest.

   Units move too. Serum folate switched from ug/L to nmol/L (x2.266) and
   HbA1c is reported in both % and mmol/mol — sometimes twice on one report.
   A series that mixes them is not a trend. `to_canonical_units()` converts;
   raw SQL does not.

   A row with `unresolved` set (e.g. 'unit missing') was stored exactly as
   printed, with no `canonical_id`: its unit doesn't say what scale it is on
   (vitamin D 30 is ng/mL in the US, nmol/L in the UK). Never convert it,
   and never put it in a series by name: filter `unresolved IS NULL` when
   trending.

10. **Silence is not zero.** A stream that stopped reporting is a stream that
   stopped. Check MAX(date) per table before saying someone did nothing.

11. **`food_log` averages are over days with an entry**, not calendar days.
    Say which you mean; on days he didn't log, he still ate.
"""
