"""
Migration 166: nutrition file imports and the days they own (HUD-27, §1).

* nutrition_imports — one row per import job: vendor, container, the file's
  sha256 (per person: "Already imported." is answered from here), the window
  it covered, counts, the closed-set skip counts, and a status
  ('reading' | 'preview' | 'importing' | 'done' | 'failed' | 'cancelled' |
  'deleted'). `job_id` is the uuid the API hands out for the job; the
  integer id is what "Delete this import" names. No file name, no file
  content: nothing here is text from the upload (`error_message` is the
  fixed refusal copy from spec §4 plus counts).
* nutrition_import_days — which source owns each (person, day) it imported,
  with the granularity stored and Cronometer's `Completed` flag. This is what
  makes a re-import of the same app's day a replacement rather than a
  conflict.

Both carry user_id and sit behind the per-person SQL reader policy
(`_SQL_OWNED_TABLES`). food_log.import_id gets its foreign key here; deleting
an import row deletes its food rows (account deletion, HUD-34).
"""

MIGRATION_VERSION = 166


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nutrition_imports (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            job_id TEXT UNIQUE,
            vendor TEXT CHECK (vendor IN ('myfitnesspal', 'cronometer', 'macrofactor')),
            container TEXT CHECK (container IN ('csv', 'zip', 'xlsx')),
            file_sha256 TEXT,
            date_from DATE,
            date_to DATE,
            days_imported INTEGER NOT NULL DEFAULT 0,
            days_skipped_conflict INTEGER NOT NULL DEFAULT 0,
            rows_stored INTEGER NOT NULL DEFAULT 0,
            skipped JSONB NOT NULL DEFAULT '{}'::jsonb,
            status TEXT NOT NULL DEFAULT 'reading' CHECK (status IN
                ('reading', 'preview', 'importing', 'done', 'failed', 'cancelled', 'deleted')),
            error_code TEXT,
            error_message TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nutrition_imports_user ON nutrition_imports (user_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nutrition_imports_sha ON nutrition_imports (user_id, file_sha256)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nutrition_import_days (
            user_id INTEGER NOT NULL,
            source TEXT NOT NULL CHECK (source IN ('myfitnesspal', 'cronometer', 'macrofactor')),
            log_date DATE NOT NULL,
            import_id INTEGER NOT NULL REFERENCES nutrition_imports(id) ON DELETE CASCADE,
            granularity TEXT NOT NULL CHECK (granularity IN ('entry', 'meal', 'day')),
            completed BOOLEAN,
            -- Whether the file had a caffeine / alcohol column at all. A
            -- blank cell under one is NULL in food_log, but the day did
            -- record it; a file without the column (MyFitnessPal) didn't.
            caffeine_recorded BOOLEAN NOT NULL DEFAULT FALSE,
            alcohol_recorded BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY (user_id, source, log_date)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nutrition_import_days_import ON nutrition_import_days (import_id)")
    has = conn.execute("SELECT 1 FROM pg_constraint WHERE conname = 'food_log_import_id_fkey'").fetchone()
    if not has:
        conn.execute("""
            ALTER TABLE food_log ADD CONSTRAINT food_log_import_id_fkey
            FOREIGN KEY (import_id) REFERENCES nutrition_imports(id) ON DELETE CASCADE NOT VALID
        """)
        conn.execute("ALTER TABLE food_log VALIDATE CONSTRAINT food_log_import_id_fkey")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
