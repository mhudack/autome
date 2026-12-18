"""
Migration 079: height on the user profile.

Height was nowhere — not in user_profile, not from Withings (the scale
reports weight only) — so every BMI-shaped question and the photo body-fat
estimator ran without it. One column on the profile, entered once in
Health History → Basic Information, read by everything.
"""

# 78 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 79


def migrate(conn) -> None:
    print("  Adding height_cm to user_profile...")
    conn.execute("""
        ALTER TABLE user_profile
        ADD COLUMN IF NOT EXISTS height_cm NUMERIC(5, 1)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
