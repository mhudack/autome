"""
Migration 010: Add DNA summary cache table for async generation.

This enables asynchronous DNA summary generation with progress tracking.
"""

MIGRATION_VERSION = 10


def migrate(conn) -> None:
    """Create table to cache DNA summaries and track generation status."""
    print("  Creating dna_summary_cache table...")

    # Table to cache generated DNA summaries
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dna_summary_cache (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending',
            progress INTEGER DEFAULT 0,
            progress_message TEXT,
            summary_json TEXT,
            total_variants INTEGER,
            annotated_variants INTEGER,
            items_count INTEGER,
            error_message TEXT,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()

    # Index for quick lookup by user
    print("  Creating index on user_email...")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_dna_summary_cache_user
        ON dna_summary_cache(user_email)
    """)
    conn.commit()

    print(f"  Migration {MIGRATION_VERSION} complete")
