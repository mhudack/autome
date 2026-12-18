"""Database utilities for the DNA pipeline."""

import sqlite3
from pathlib import Path
from typing import Optional
import os

# Default database path - use DATABASE_PATH env var if set (for production)
_default_db_path = Path(__file__).parent.parent / "data" / "dna.db"
DEFAULT_DB_PATH = Path(os.getenv("DATABASE_PATH", str(_default_db_path)))
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def get_connection(db_path: Optional[Path] = None, optimize: bool = False) -> sqlite3.Connection:
    """Get a database connection with optional performance optimizations.

    This delegates to backend.database to ensure tables are initialized.
    """
    # Use the backend's get_db_connection which handles table initialization
    from backend.database import get_db_connection
    return get_db_connection()


def init_database(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Initialize the database with schema."""
    conn = get_connection(db_path, optimize=True)

    # Read and execute schema
    with open(SCHEMA_PATH, 'r') as f:
        schema = f.read()

    conn.executescript(schema)
    conn.commit()

    return conn


def create_indexes(conn: sqlite3.Connection):
    """Create indexes after bulk data loading."""
    print("Creating indexes...")

    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_variants_rsid ON variants(rsid)",
        "CREATE INDEX IF NOT EXISTS idx_variants_chrom_pos ON variants(chrom, pos)",
        "CREATE INDEX IF NOT EXISTS idx_variants_zygosity ON variants(zygosity)",
        "CREATE INDEX IF NOT EXISTS idx_snpedia_magnitude ON snpedia_annotations(magnitude DESC)",
        "CREATE INDEX IF NOT EXISTS idx_snpedia_repute ON snpedia_annotations(repute)",
        "CREATE INDEX IF NOT EXISTS idx_genotype_rsid ON genotype_annotations(rsid)",
    ]

    for idx_sql in indexes:
        print(f"  {idx_sql.split('idx_')[1].split(' ')[0]}...")
        conn.execute(idx_sql)

    conn.commit()
    print("Indexes created.")

    # Analyze for query optimization
    print("Running ANALYZE...")
    conn.execute("ANALYZE")
    conn.commit()
    print("Database optimized.")


def get_variant_count(conn: sqlite3.Connection) -> int:
    """Get total variant count."""
    cursor = conn.execute("SELECT COUNT(*) FROM variants")
    return cursor.fetchone()[0]


def get_annotated_count(conn: sqlite3.Connection) -> int:
    """Get count of variants with SNPedia annotations."""
    cursor = conn.execute("""
        SELECT COUNT(DISTINCT v.id)
        FROM variants v
        INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
    """)
    return cursor.fetchone()[0]
