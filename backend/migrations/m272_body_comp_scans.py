"""
Migration 272: Unified InBody & DEXA body composition scans (HUD-577).

Adds `body_comp_scans`, an RLS-protected per-user table storing structured
whole-body, visceral, cellular/metabolic, bone-density (DEXA), and 5-segment
body composition measurements extracted from uploaded InBody or DEXA PDFs and
result-sheet photos.

Idempotent: every DDL statement uses IF NOT EXISTS and is safe to re-run.
"""

MIGRATION_VERSION = 272

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS body_comp_scans (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            scan_type TEXT NOT NULL CHECK (scan_type IN ('inbody', 'dexa')),
            scan_date TEXT NOT NULL CHECK (length(scan_date) = 10),
            scan_time TEXT,
            device_model TEXT,
            facility_name TEXT,
            weight_kg REAL,
            body_fat_pct REAL,
            fat_mass_kg REAL,
            lean_mass_kg REAL,
            skeletal_muscle_mass_kg REAL,
            bone_mineral_content_kg REAL,
            total_body_water_kg REAL,
            visceral_fat_level REAL,
            visceral_fat_area_cm2 REAL,
            visceral_fat_mass_g REAL,
            bmr_kcal REAL,
            ecw_tbw_ratio REAL,
            phase_angle_deg REAL,
            inbody_score REAL,
            bmd_total_g_cm2 REAL,
            bmd_t_score REAL,
            bmd_z_score REAL,
            almi_kg_m2 REAL,
            ag_ratio REAL,
            segmental_json TEXT,
            file_path TEXT,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_body_comp_scans_user_date "
        "ON body_comp_scans (user_id, scan_date DESC, id DESC)"
    )

    conn.commit()
    print("  created body_comp_scans table")
    print(f"  Migration {MIGRATION_VERSION} complete")
