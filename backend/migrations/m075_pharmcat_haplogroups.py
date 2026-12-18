"""
Migration 075: PharmCAT results and haplogroups.

PharmCAT (PharmGKB/CPIC's tool) calls star-allele diplotypes from the VCF and
maps them to CPIC dosing guidance — the difference between "rsid associated
with warfarin response" and "CYP2C9 *1/*2: consider 25% dose reduction".
Diplotypes and per-drug recommendations land in their own tables; the full
reporter JSON stays on the volume for reparsing.

Haplogroups are the deep-ancestry read of chrM (maternal line, Haplogrep3)
and chrY (paternal line, yhaplo) — story rather than health, but the genome
carries it and the app should say it.
"""

# 74 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 75


def migrate(conn) -> None:
    print("  Creating pharmcat_diplotypes...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pharmcat_diplotypes (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            gene TEXT NOT NULL,
            diplotype TEXT,
            phenotype TEXT,
            activity_score TEXT,
            tool_version TEXT,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_email, gene)
        )
    """)

    print("  Creating pharmcat_recommendations...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pharmcat_recommendations (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            drug TEXT NOT NULL,
            source TEXT,               -- CPIC / DPWG
            genes TEXT,                -- comma-joined genes behind the call
            classification TEXT,       -- guideline strength
            recommendation TEXT,
            implications TEXT,
            tool_version TEXT,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_pharmcat_rec_user
        ON pharmcat_recommendations (user_email, drug)
    """)

    print("  Creating user_haplogroups...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_haplogroups (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            lineage TEXT NOT NULL CHECK (lineage IN ('maternal', 'paternal')),
            haplogroup TEXT NOT NULL,
            quality TEXT,
            method TEXT,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_email, lineage)
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
