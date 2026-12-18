"""
Migration 006: Add pg_trgm indexes for universal search.

This migration:
1. Enables the pg_trgm extension for fuzzy text matching
2. Creates GIN indexes on searchable text columns across all data tables
"""

MIGRATION_VERSION = 6


def migrate(conn) -> None:
    """Run the migration."""

    # Enable pg_trgm extension for fuzzy matching
    print("  Enabling pg_trgm extension...")
    try:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        conn.commit()
    except Exception as e:
        print(f"  Note: pg_trgm extension may already exist or require superuser: {e}")
        conn.rollback()

    # Create GIN indexes for fuzzy text search on each table
    indexes = [
        # DNA/Variants - search gene, rsid via snpedia_annotations
        ("idx_snpedia_gene_trgm", "snpedia_annotations", "gene"),
        ("idx_snpedia_summary_trgm", "snpedia_annotations", "summary"),

        # ClinVar annotations
        ("idx_clinvar_gene_trgm", "clinvar_annotations", "gene_symbol"),
        ("idx_clinvar_significance_trgm", "clinvar_annotations", "clinical_significance"),
        ("idx_clinvar_phenotype_trgm", "clinvar_annotations", "phenotype_list"),

        # Blood tests
        ("idx_blood_results_biomarker_trgm", "blood_test_results", "biomarker_name"),

        # Lab tests (urine, stool, etc.)
        ("idx_lab_results_marker_trgm", "lab_test_results", "marker_name"),

        # Habits
        ("idx_habits_name_trgm", "habits", "name"),
        ("idx_habits_desc_trgm", "habits", "description"),

        # Daily diary
        ("idx_diary_content_trgm", "daily_diary", "content"),

        # Health notes
        ("idx_health_notes_title_trgm", "health_notes", "title"),
        ("idx_health_notes_content_trgm", "health_notes", "content"),

        # Supplements
        ("idx_supplements_name_trgm", "supplements", "name"),
        ("idx_supplements_brand_trgm", "supplements", "brand"),
        ("idx_supplements_notes_trgm", "supplements", "notes"),

        # Imaging studies
        ("idx_imaging_desc_trgm", "imaging_studies", "description"),
        ("idx_imaging_body_part_trgm", "imaging_studies", "body_part"),
        ("idx_imaging_findings_trgm", "imaging_studies", "report_findings"),

        # Strong workouts
        ("idx_strong_workouts_name_trgm", "strong_workouts", "name"),
        ("idx_strong_sets_exercise_trgm", "strong_sets", "exercise_name"),

        # Personal medical history
        ("idx_personal_medical_condition_trgm", "personal_medical_history", "condition"),
        ("idx_personal_medical_notes_trgm", "personal_medical_history", "notes"),

        # Family medical history
        ("idx_family_medical_condition_trgm", "family_medical_history", "condition"),
    ]

    for idx_name, table, column in indexes:
        print(f"  Creating index {idx_name} on {table}({column})...")
        try:
            conn.execute(f"""
                CREATE INDEX IF NOT EXISTS {idx_name}
                ON {table} USING gin ({column} gin_trgm_ops)
            """)
            conn.commit()
        except Exception as e:
            print(f"  Warning: Could not create index {idx_name}: {e}")
            conn.rollback()

    print(f"  Migration {MIGRATION_VERSION} complete")
