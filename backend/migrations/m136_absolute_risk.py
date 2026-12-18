"""
Migration 136: absolute risk as stored pipeline output, and structured
family history.

absolute_risk holds one row per (user, condition, model, horizon): the
estimate as a range with the population baseline for the same age and
sex, with and without the PRS overlay, the family-history multiplier and
its source, the model name and version, the inputs used and the inputs
missing. An estimate whose required input is missing is stored with a
status that says so and no number.

family_medical_history gains the structured fields the calculators
read: degree (1 = first-degree), a coded condition, and whether the
report is confirmed.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 136


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS absolute_risk (
            user_id INTEGER NOT NULL,
            condition TEXT NOT NULL,
            model TEXT NOT NULL,
            model_version TEXT,
            horizon_years INTEGER NOT NULL,
            region TEXT,
            status TEXT NOT NULL,
            risk_low DOUBLE PRECISION,
            risk_mid DOUBLE PRECISION,
            risk_high DOUBLE PRECISION,
            baseline_low DOUBLE PRECISION,
            baseline_mid DOUBLE PRECISION,
            baseline_high DOUBLE PRECISION,
            risk_without_prs DOUBLE PRECISION,
            risk_with_prs DOUBLE PRECISION,
            prs_pgs_id TEXT,
            prs_percentile DOUBLE PRECISION,
            prs_hr_per_sd DOUBLE PRECISION,
            prs_source TEXT,
            family_multiplier DOUBLE PRECISION,
            family_source TEXT,
            family_leads BOOLEAN,
            inputs JSONB,
            missing_inputs JSONB,
            referral_flags JSONB,
            run_id TEXT,
            computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, condition, model, horizon_years)
        )
    """)
    for col, typ in (("degree", "INTEGER"), ("condition_code", "TEXT"), ("confirmed", "BOOLEAN")):
        conn.execute(f"ALTER TABLE IF EXISTS family_medical_history ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.execute("""
        UPDATE family_medical_history SET degree = CASE
            WHEN lower(relation) IN ('mother', 'father', 'sibling', 'brother', 'sister', 'son', 'daughter', 'child') THEN 1
            WHEN lower(relation) LIKE '%grand%' OR lower(relation) IN ('aunt', 'uncle', 'niece', 'nephew', 'half-sibling') THEN 2
            ELSE 3 END
        WHERE degree IS NULL
    """)
    conn.commit()
    print("  absolute_risk, structured family history ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
