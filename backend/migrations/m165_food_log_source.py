"""
Migration 165: where each food_log row came from (HUD-27, spec §1).

* source       'fulldna' (logged here: the app, MCP, a photo) or the app a
               file import came from: 'myfitnesspal', 'cronometer',
               'macrofactor'. NOT NULL DEFAULT 'fulldna', so every existing
               row is what it was, without a rewrite (Postgres 11+ stores the
               default in the catalog).
* import_id    the nutrition_imports row that wrote it (m166 adds the FK,
               because that table is created there).
* source_key   the row's identity within its source: sha256 of (granularity,
               date, group, time, name, amount) plus an occurrence ordinal.
* source_meal  the app's own meal label ("Meal 4", "Uncategorized"), cleaned;
               `meal` holds one of the four MealTypes.
* granularity  'entry' | 'meal' | 'day' for imported rows; NULL for fulldna.

Unique (user_id, source, source_key) for imported rows, and an index on
(user_id, source, log_date) for the window replacement. Every reader filters
on user_id, never the legacy user_email (N-R1).
"""

MIGRATION_VERSION = 165


def _constraint(conn, name: str, ddl: str) -> None:
    has = conn.execute("SELECT 1 FROM pg_constraint WHERE conname = %s", (name,)).fetchone()
    if not has:
        conn.execute(f"ALTER TABLE food_log ADD CONSTRAINT {name} {ddl} NOT VALID")
        conn.execute(f"ALTER TABLE food_log VALIDATE CONSTRAINT {name}")


def migrate(conn) -> None:
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'fulldna'")
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS import_id INTEGER")
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS source_key TEXT")
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS source_meal TEXT")
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS granularity TEXT")
    _constraint(conn, "food_log_source_check",
                "CHECK (source IN ('fulldna', 'myfitnesspal', 'cronometer', 'macrofactor'))")
    _constraint(conn, "food_log_granularity_check",
                "CHECK (granularity IS NULL OR granularity IN ('entry', 'meal', 'day'))")
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_food_log_source_key
        ON food_log (user_id, source, source_key) WHERE source <> 'fulldna'
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_food_log_user_source_date ON food_log (user_id, source, log_date)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
