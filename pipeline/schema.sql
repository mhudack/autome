-- FullDNA Database Schema

-- Core variants table from VCF
CREATE TABLE IF NOT EXISTS variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chrom TEXT NOT NULL,
    pos INTEGER NOT NULL,
    rsid TEXT,
    ref TEXT NOT NULL,
    alt TEXT NOT NULL,
    qual REAL,
    filter TEXT,
    genotype TEXT NOT NULL,
    zygosity TEXT,
    allele_freq REAL,
    depth INTEGER,
    genotype_quality INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- SNPedia annotations per rsID
CREATE TABLE IF NOT EXISTS snpedia_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rsid TEXT UNIQUE NOT NULL,
    magnitude REAL,
    repute TEXT,
    summary TEXT,
    chromosome TEXT,
    position INTEGER,
    gene TEXT,
    categories TEXT,  -- JSON array
    last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Genotype-specific annotations (e.g., rs1234(A;G))
CREATE TABLE IF NOT EXISTS genotype_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rsid TEXT NOT NULL,
    genotype TEXT NOT NULL,
    magnitude REAL,
    repute TEXT,
    summary TEXT,
    UNIQUE(rsid, genotype)
);

-- Processing progress tracking for resumability
CREATE TABLE IF NOT EXISTS processing_status (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_name TEXT UNIQUE NOT NULL,
    status TEXT DEFAULT 'pending',
    progress_current INTEGER DEFAULT 0,
    progress_total INTEGER DEFAULT 0,
    last_processed_id TEXT,
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    error_message TEXT
);

-- User bookmarks and notes
CREATE TABLE IF NOT EXISTS user_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER,
    rsid TEXT,
    note TEXT,
    is_bookmarked INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ClinVar annotations
CREATE TABLE IF NOT EXISTS clinvar_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rsid TEXT,
    chrom TEXT,
    pos INTEGER,
    ref TEXT,
    alt TEXT,
    allele_id INTEGER,
    clinical_significance TEXT,  -- e.g., "Pathogenic", "Benign", "Uncertain significance"
    review_status TEXT,          -- e.g., "criteria provided, multiple submitters"
    gene_symbol TEXT,
    phenotype_list TEXT,         -- Associated conditions/diseases
    origin TEXT,                 -- e.g., "germline", "somatic"
    last_evaluated TEXT,
    variation_id INTEGER,
    UNIQUE(chrom, pos, ref, alt)
);

-- Index for ClinVar lookups
-- CREATE INDEX idx_clinvar_rsid ON clinvar_annotations(rsid);
-- CREATE INDEX idx_clinvar_pos ON clinvar_annotations(chrom, pos);

-- Indexes for performance (created after bulk insert)
-- CREATE INDEX idx_variants_rsid ON variants(rsid);
-- CREATE INDEX idx_variants_chrom_pos ON variants(chrom, pos);
-- CREATE INDEX idx_variants_zygosity ON variants(zygosity);
-- CREATE INDEX idx_snpedia_magnitude ON snpedia_annotations(magnitude DESC);
-- CREATE INDEX idx_snpedia_repute ON snpedia_annotations(repute);
-- CREATE INDEX idx_genotype_rsid ON genotype_annotations(rsid);

-- Blood test reports metadata
CREATE TABLE IF NOT EXISTS blood_test_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_date DATE NOT NULL,
    lab_name TEXT,
    lab_no TEXT,
    source_file TEXT,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(test_date, lab_no)
);

-- Individual blood test results
CREATE TABLE IF NOT EXISTS blood_test_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    biomarker_name TEXT NOT NULL,           -- Standardized name
    biomarker_category TEXT,                -- e.g., "Lipids", "Liver", "Kidney", "Thyroid"
    value REAL,                             -- Numeric value (NULL if text like "INS")
    value_text TEXT,                        -- Original text value
    unit TEXT,
    range_low REAL,
    range_high REAL,
    range_text TEXT,                        -- Original range text (e.g., "> 1.20", "< 5.0")
    flag TEXT,                              -- "H" for high, "L" for low, NULL for normal
    FOREIGN KEY (report_id) REFERENCES blood_test_reports(id),
    UNIQUE(report_id, biomarker_name)
);

-- Biomarker reference definitions for normalization
CREATE TABLE IF NOT EXISTS biomarker_definitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    standard_name TEXT UNIQUE NOT NULL,     -- Canonical name
    display_name TEXT,                      -- Human-friendly name
    category TEXT,                          -- e.g., "Lipids", "Liver Function"
    description TEXT,
    optimal_low REAL,                       -- Optimal range (may differ from lab "normal")
    optimal_high REAL,
    unit TEXT,                              -- Standard unit
    aliases TEXT                            -- JSON array of alternate names
);

-- Indexes for blood test queries
-- CREATE INDEX idx_blood_results_biomarker ON blood_test_results(biomarker_name);
-- CREATE INDEX idx_blood_results_category ON blood_test_results(biomarker_category);
-- CREATE INDEX idx_blood_reports_date ON blood_test_reports(test_date);

-- ============================================================================
-- OURA RING DATA TABLES
-- ============================================================================

-- OAuth2 token storage for Oura (and future wearables)
CREATE TABLE IF NOT EXISTS oauth_tokens (
    service TEXT PRIMARY KEY,            -- 'oura', 'withings', etc.
    access_token TEXT NOT NULL,
    refresh_token TEXT,
    token_type TEXT DEFAULT 'Bearer',
    expires_at TEXT,                     -- ISO 8601 datetime
    scope TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- OAuth state for CSRF protection (survives server restarts)
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL
);

-- Sync state for incremental updates
CREATE TABLE IF NOT EXISTS oura_sync_state (
    data_type TEXT PRIMARY KEY,          -- 'daily_sleep', 'heartrate', etc.
    last_sync_date TEXT,                 -- Last date synced (YYYY-MM-DD)
    last_sync_time TEXT,                 -- Timestamp of last sync
    total_records INTEGER DEFAULT 0
);

-- Daily sleep summaries
CREATE TABLE IF NOT EXISTS oura_daily_sleep (
    id TEXT PRIMARY KEY,                 -- Oura's unique ID
    day TEXT NOT NULL UNIQUE,            -- YYYY-MM-DD
    score INTEGER,                       -- 0-100 sleep score
    contributors_deep_sleep INTEGER,
    contributors_efficiency INTEGER,
    contributors_latency INTEGER,
    contributors_rem_sleep INTEGER,
    contributors_restfulness INTEGER,
    contributors_timing INTEGER,
    contributors_total_sleep INTEGER,
    timestamp TEXT,
    raw_json TEXT                        -- Full API response for audit
);
CREATE INDEX IF NOT EXISTS idx_oura_sleep_day ON oura_daily_sleep(day);

-- Daily activity summaries
CREATE TABLE IF NOT EXISTS oura_daily_activity (
    id TEXT PRIMARY KEY,
    day TEXT NOT NULL UNIQUE,
    score INTEGER,                       -- 0-100 activity score
    active_calories INTEGER,
    average_met_minutes REAL,
    steps INTEGER,
    equivalent_walking_distance INTEGER,
    high_activity_met_minutes INTEGER,
    high_activity_time INTEGER,
    low_activity_met_minutes INTEGER,
    low_activity_time INTEGER,
    medium_activity_met_minutes INTEGER,
    medium_activity_time INTEGER,
    sedentary_met_minutes INTEGER,
    sedentary_time INTEGER,
    target_calories INTEGER,
    total_calories INTEGER,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_oura_activity_day ON oura_daily_activity(day);

-- Daily readiness summaries
CREATE TABLE IF NOT EXISTS oura_daily_readiness (
    id TEXT PRIMARY KEY,
    day TEXT NOT NULL UNIQUE,
    score INTEGER,                       -- 0-100 readiness score
    temperature_deviation REAL,
    temperature_trend_deviation REAL,
    contributors_activity_balance INTEGER,
    contributors_body_temperature INTEGER,
    contributors_hrv_balance INTEGER,
    contributors_previous_day_activity INTEGER,
    contributors_previous_night INTEGER,
    contributors_recovery_index INTEGER,
    contributors_resting_heart_rate INTEGER,
    contributors_sleep_balance INTEGER,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_oura_readiness_day ON oura_daily_readiness(day);

-- Heart rate data (5-minute intervals)
CREATE TABLE IF NOT EXISTS oura_heart_rate (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL UNIQUE,      -- ISO 8601 datetime
    day TEXT NOT NULL,                   -- YYYY-MM-DD for easy filtering
    bpm INTEGER NOT NULL,
    source TEXT                          -- 'awake', 'rest', 'sleep', 'workout', etc.
);
CREATE INDEX IF NOT EXISTS idx_oura_hr_day ON oura_heart_rate(day);
CREATE INDEX IF NOT EXISTS idx_oura_hr_timestamp ON oura_heart_rate(timestamp);

-- Detailed sleep sessions (individual sleep periods)
CREATE TABLE IF NOT EXISTS oura_sleep_sessions (
    id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    bedtime_start TEXT,
    bedtime_end TEXT,
    type TEXT,                           -- 'long_sleep', 'late_nap', etc.
    total_sleep_duration INTEGER,        -- seconds
    awake_time INTEGER,                  -- seconds
    deep_sleep_duration INTEGER,         -- seconds
    light_sleep_duration INTEGER,        -- seconds
    rem_sleep_duration INTEGER,          -- seconds
    restless_periods INTEGER,
    sleep_efficiency INTEGER,            -- percentage
    average_heart_rate REAL,
    lowest_heart_rate INTEGER,
    average_hrv REAL,
    latency INTEGER,                     -- seconds to fall asleep
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_oura_sleep_sessions_day ON oura_sleep_sessions(day);

-- Workouts
CREATE TABLE IF NOT EXISTS oura_workouts (
    id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    activity TEXT,                       -- 'running', 'cycling', 'walking', etc.
    start_datetime TEXT,
    end_datetime TEXT,
    duration INTEGER,                    -- seconds
    distance REAL,                       -- meters
    calories REAL,
    average_heart_rate REAL,
    max_heart_rate INTEGER,
    source TEXT,                         -- 'manual', 'autodetected', etc.
    intensity TEXT,                      -- 'easy', 'moderate', 'hard'
    label TEXT,                          -- user-provided label
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_oura_workouts_day ON oura_workouts(day);
CREATE INDEX IF NOT EXISTS idx_oura_workouts_activity ON oura_workouts(activity);

-- ============================================================================
-- WITHINGS DATA TABLES
-- ============================================================================

-- Sync state for incremental updates (uses shared oauth_tokens table)
CREATE TABLE IF NOT EXISTS withings_sync_state (
    data_type TEXT PRIMARY KEY,          -- 'measurements', 'sleep', etc.
    last_sync_date TEXT,                 -- Last date synced (YYYY-MM-DD)
    last_sync_time TEXT,                 -- Timestamp of last sync
    total_records INTEGER DEFAULT 0
);

-- Body measurements (weight, body composition)
CREATE TABLE IF NOT EXISTS withings_measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grpid INTEGER NOT NULL,              -- Withings group ID
    date TEXT NOT NULL,                  -- YYYY-MM-DD
    timestamp TEXT NOT NULL,             -- ISO 8601 datetime
    weight REAL,                         -- kg
    fat_mass REAL,                       -- kg
    fat_free_mass REAL,                  -- kg
    fat_ratio REAL,                      -- percentage
    muscle_mass REAL,                    -- kg
    bone_mass REAL,                      -- kg
    hydration REAL,                      -- kg of water
    heart_rate INTEGER,                  -- bpm (if measured during weigh-in)
    pulse_wave_velocity REAL,            -- m/s (vascular age indicator)
    raw_json TEXT,
    UNIQUE(grpid)
);
CREATE INDEX IF NOT EXISTS idx_withings_meas_date ON withings_measurements(date);
CREATE INDEX IF NOT EXISTS idx_withings_meas_timestamp ON withings_measurements(timestamp);

-- Blood pressure measurements (for Withings BPM devices)
CREATE TABLE IF NOT EXISTS withings_blood_pressure (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grpid INTEGER NOT NULL,              -- Withings group ID
    date TEXT NOT NULL,                  -- YYYY-MM-DD
    timestamp TEXT NOT NULL,             -- ISO 8601 datetime
    systolic INTEGER,                    -- mmHg
    diastolic INTEGER,                   -- mmHg
    heart_rate INTEGER,                  -- bpm
    raw_json TEXT,
    UNIQUE(grpid)
);
CREATE INDEX IF NOT EXISTS idx_withings_bp_date ON withings_blood_pressure(date);

-- Sleep data (for Withings Sleep Analyzer)
CREATE TABLE IF NOT EXISTS withings_sleep (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,                  -- YYYY-MM-DD (night of)
    startdate TEXT NOT NULL,             -- ISO 8601 start time
    enddate TEXT NOT NULL,               -- ISO 8601 end time
    lightsleepduration INTEGER,          -- seconds
    deepsleepduration INTEGER,           -- seconds
    remsleepduration INTEGER,            -- seconds
    wakeupduration INTEGER,              -- seconds
    wakeupcount INTEGER,
    durationtosleep INTEGER,             -- seconds to fall asleep
    durationtowakeup INTEGER,            -- seconds
    hr_average INTEGER,
    hr_min INTEGER,
    hr_max INTEGER,
    rr_average INTEGER,                  -- respiratory rate
    rr_min INTEGER,
    rr_max INTEGER,
    sleep_score INTEGER,                 -- 0-100
    snoring INTEGER,                     -- seconds
    snoringepisodecount INTEGER,
    raw_json TEXT,
    UNIQUE(date, startdate)
);
CREATE INDEX IF NOT EXISTS idx_withings_sleep_date ON withings_sleep(date);

-- ============================================================================
-- STRONG APP WORKOUT DATA
-- ============================================================================

-- Workout sessions (one row per workout)
CREATE TABLE IF NOT EXISTS strong_workouts (
    id INTEGER PRIMARY KEY,              -- Workout # from Strong
    date TEXT NOT NULL,                  -- YYYY-MM-DD
    start_time TEXT NOT NULL,            -- ISO 8601 datetime
    name TEXT,                           -- Workout name (e.g., "Morning Workout")
    duration_seconds INTEGER,            -- Total duration
    notes TEXT,                          -- Workout-level notes
    exercise_count INTEGER,              -- Number of distinct exercises
    set_count INTEGER,                   -- Total sets (excluding rest timers)
    total_volume REAL,                   -- Total weight * reps
    UNIQUE(id)
);
CREATE INDEX IF NOT EXISTS idx_strong_workouts_date ON strong_workouts(date);

-- Individual sets within workouts
CREATE TABLE IF NOT EXISTS strong_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workout_id INTEGER NOT NULL,
    exercise_name TEXT NOT NULL,
    set_order TEXT,                      -- Can be '1', '2', 'W' (warmup), 'Rest Timer'
    weight_kg REAL,
    reps INTEGER,
    rpe REAL,                            -- Rate of Perceived Exertion
    distance_meters REAL,
    duration_seconds REAL,
    notes TEXT,
    FOREIGN KEY (workout_id) REFERENCES strong_workouts(id)
);
CREATE INDEX IF NOT EXISTS idx_strong_sets_workout ON strong_sets(workout_id);
CREATE INDEX IF NOT EXISTS idx_strong_sets_exercise ON strong_sets(exercise_name);

-- ============================================================================
-- AUTHENTICATION TABLES
-- ============================================================================

-- User sessions for web app (JWT tokens stored in HTTP-only cookies)
CREATE TABLE IF NOT EXISTS user_sessions (
    id TEXT PRIMARY KEY,
    user_email TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_active TEXT NOT NULL,
    user_agent TEXT,
    ip_address TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_email ON user_sessions(user_email);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON user_sessions(expires_at);

-- MCP bearer tokens for Claude Desktop/Mobile
CREATE TABLE IF NOT EXISTS mcp_tokens (
    id TEXT PRIMARY KEY,
    user_email TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    client_id TEXT,
    client_name TEXT,
    scope TEXT DEFAULT 'mcp:read mcp:tools',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_mcp_tokens_email ON mcp_tokens(user_email);
CREATE INDEX IF NOT EXISTS idx_mcp_tokens_hash ON mcp_tokens(token_hash);

-- MCP refresh tokens for token renewal
CREATE TABLE IF NOT EXISTS mcp_refresh_tokens (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL,
    mcp_token_id TEXT NOT NULL REFERENCES mcp_tokens(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_mcp_refresh_token_id ON mcp_refresh_tokens(mcp_token_id);

-- ============================================================================
-- SUPPLEMENT RECOMMENDATION TABLES
-- ============================================================================

-- Static knowledge base mapping biomarkers + flag direction to supplement recommendations
CREATE TABLE IF NOT EXISTS biomarker_supplement_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    biomarker_name TEXT NOT NULL,
    flag_direction TEXT NOT NULL,           -- 'H' for high, 'L' for low
    ingredient_key TEXT NOT NULL,           -- normalized key (e.g., 'vitamin_d3')
    ingredient_name TEXT NOT NULL,          -- display name
    category TEXT,                          -- e.g., 'Vitamins & Minerals', 'Lipids'
    suggested_dose TEXT,
    suggested_form TEXT,
    reasoning TEXT,
    evidence_level TEXT DEFAULT 'moderate', -- 'strong', 'moderate', 'low', 'preliminary'
    UNIQUE(biomarker_name, flag_direction, ingredient_key)
);
CREATE INDEX IF NOT EXISTS idx_bsm_biomarker ON biomarker_supplement_mappings(biomarker_name, flag_direction);

-- Cached product data from DSLD (NIH) and openFDA
CREATE TABLE IF NOT EXISTS supplement_products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                   -- 'dsld' or 'openfda'
    source_id TEXT,                         -- ID from the source API
    name TEXT NOT NULL,
    brand TEXT,
    ingredients_json TEXT,                  -- JSON array of ingredients
    serving_size TEXT,
    claims TEXT,
    warnings TEXT,
    label_url TEXT,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_sp_source ON supplement_products(source);
CREATE INDEX IF NOT EXISTS idx_sp_name ON supplement_products(name);

-- Normalized ingredient-to-product lookup table
CREATE TABLE IF NOT EXISTS supplement_ingredient_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingredient_key TEXT NOT NULL,           -- normalized key
    product_id INTEGER NOT NULL REFERENCES supplement_products(id),
    amount TEXT,
    unit TEXT,
    UNIQUE(ingredient_key, product_id)
);
CREATE INDEX IF NOT EXISTS idx_sii_ingredient ON supplement_ingredient_index(ingredient_key);
CREATE INDEX IF NOT EXISTS idx_sii_product ON supplement_ingredient_index(product_id);

-- Per-user generated supplement recommendations
CREATE TABLE IF NOT EXISTS supplement_recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_email TEXT NOT NULL,
    ingredient_key TEXT NOT NULL,
    ingredient_name TEXT NOT NULL,
    category TEXT,
    priority INTEGER DEFAULT 50,           -- 0-100, higher = more important
    confidence REAL DEFAULT 0.5,           -- 0.0-1.0
    reasoning TEXT,
    biomarker_triggers TEXT,               -- JSON array
    genetic_triggers TEXT,                 -- JSON array
    suggested_dose TEXT,
    suggested_form TEXT,
    contraindications TEXT,                -- JSON array
    matching_products TEXT,                -- JSON array
    "references" TEXT,                     -- JSON array of reference objects
    dismissed_at TIMESTAMP,
    expires_at TIMESTAMP NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_email, ingredient_key)
);
CREATE INDEX IF NOT EXISTS idx_sr_user ON supplement_recommendations(user_email);
CREATE INDEX IF NOT EXISTS idx_sr_priority ON supplement_recommendations(priority DESC);

-- ============================================================================
-- LAB TEST TABLES (urine, stool, sperm)
-- ============================================================================

CREATE TABLE IF NOT EXISTS lab_test_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_email TEXT NOT NULL DEFAULT '',
    test_type TEXT NOT NULL,              -- 'urine', 'stool', 'sperm'
    test_date TEXT NOT NULL,
    lab_name TEXT,
    filename TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_lab_test_reports_user ON lab_test_reports(user_email);
CREATE INDEX IF NOT EXISTS idx_lab_test_reports_type ON lab_test_reports(test_type);
CREATE INDEX IF NOT EXISTS idx_lab_test_reports_date ON lab_test_reports(test_date);

CREATE TABLE IF NOT EXISTS lab_test_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    marker_name TEXT NOT NULL,
    marker_category TEXT,
    value REAL,
    value_text TEXT,                       -- for qualitative results: "Negative", "Positive", "Trace"
    unit TEXT,
    reference_low REAL,
    reference_high REAL,
    flag TEXT,                             -- 'H', 'L', 'A' (abnormal for qualitative)
    FOREIGN KEY (report_id) REFERENCES lab_test_reports(id)
);
CREATE INDEX IF NOT EXISTS idx_lab_test_results_report ON lab_test_results(report_id);
CREATE INDEX IF NOT EXISTS idx_lab_test_results_marker ON lab_test_results(marker_name);
