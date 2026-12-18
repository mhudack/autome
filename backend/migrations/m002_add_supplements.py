"""
Migration 002: Add supplement recommendation tables.

This migration creates 4 new tables:
1. biomarker_supplement_mappings - Static knowledge base mapping biomarkers to supplements
2. supplement_products - Cached product data from DSLD and openFDA
3. supplement_ingredient_index - Normalized ingredient-to-product lookup
4. supplement_recommendations - Per-user generated recommendations
"""

MIGRATION_VERSION = 2


def migrate(conn) -> None:
    """Run the migration."""

    # 1. Biomarker-to-supplement mapping knowledge base
    print("  Creating biomarker_supplement_mappings table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS biomarker_supplement_mappings (
            id SERIAL PRIMARY KEY,
            biomarker_name TEXT NOT NULL,
            flag_direction TEXT NOT NULL,
            ingredient_key TEXT NOT NULL,
            ingredient_name TEXT NOT NULL,
            category TEXT,
            suggested_dose TEXT,
            suggested_form TEXT,
            reasoning TEXT,
            evidence_level TEXT DEFAULT 'moderate',
            UNIQUE(biomarker_name, flag_direction, ingredient_key)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_bsm_biomarker
        ON biomarker_supplement_mappings(biomarker_name, flag_direction)
    """)

    # 2. Cached supplement product data from DSLD and openFDA
    print("  Creating supplement_products table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS supplement_products (
            id SERIAL PRIMARY KEY,
            source TEXT NOT NULL,
            source_id TEXT,
            name TEXT NOT NULL,
            brand TEXT,
            ingredients_json TEXT,
            serving_size TEXT,
            claims TEXT,
            warnings TEXT,
            label_url TEXT,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source, source_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sp_source
        ON supplement_products(source)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sp_name
        ON supplement_products(name)
    """)

    # 3. Normalized ingredient-to-product lookup
    print("  Creating supplement_ingredient_index table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS supplement_ingredient_index (
            id SERIAL PRIMARY KEY,
            ingredient_key TEXT NOT NULL,
            product_id INTEGER NOT NULL REFERENCES supplement_products(id),
            amount TEXT,
            unit TEXT,
            UNIQUE(ingredient_key, product_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sii_ingredient
        ON supplement_ingredient_index(ingredient_key)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sii_product
        ON supplement_ingredient_index(product_id)
    """)

    # 4. Per-user generated supplement recommendations
    print("  Creating supplement_recommendations table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS supplement_recommendations (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            ingredient_key TEXT NOT NULL,
            ingredient_name TEXT NOT NULL,
            category TEXT,
            priority INTEGER DEFAULT 50,
            confidence REAL DEFAULT 0.5,
            reasoning TEXT,
            biomarker_triggers TEXT,
            genetic_triggers TEXT,
            suggested_dose TEXT,
            suggested_form TEXT,
            contraindications TEXT,
            matching_products TEXT,
            dismissed_at TIMESTAMP,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, ingredient_key)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sr_user
        ON supplement_recommendations(user_email)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sr_priority
        ON supplement_recommendations(priority DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_sr_expires
        ON supplement_recommendations(expires_at)
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
