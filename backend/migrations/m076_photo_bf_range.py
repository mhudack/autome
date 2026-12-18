"""
Migration 076: progress photos carry a body-fat RANGE, not a point.

The first progress-photos attempt stored one number per photo and died of
its own noise: visual estimation carries +/-2-3% irreducible error, so
per-photo points read as random jumps and the feature lost trust. v2 stores
the estimate as [low, high] plus qualitative markers ("lower-ab definition
emerging"), and estimated_bf_pct becomes the midpoint kept for trend math
and backward compatibility.
"""

# 75 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 76


def migrate(conn) -> None:
    print("  Adding range columns to progress_photos...")
    conn.execute("ALTER TABLE progress_photos ADD COLUMN IF NOT EXISTS bf_low REAL")
    conn.execute("ALTER TABLE progress_photos ADD COLUMN IF NOT EXISTS bf_high REAL")
    conn.execute("ALTER TABLE progress_photos ADD COLUMN IF NOT EXISTS markers TEXT DEFAULT '[]'")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
