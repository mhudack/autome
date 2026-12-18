"""
Migration 269: single-entry gratitude journal (HUD-571).

Relaxes `gratitude_entries.items` CHECK constraints from exactly 3 strings of
<=200 characters (m228) to 1–3 strings of <=2000 characters each (at least one
non-blank). Existing 3-item historical rows and older iOS TestFlight clients
stay valid while new entries save as a single free-text string `[text]`.

Idempotent: drops any existing `items` CHECK constraints before adding the
named constraints. Note: SQL strings avoid `%` so ConnectionWrapper's
`_RE_UNESCAPED_PCT` rewriting never mutates Postgres format/LIKE tokens.
"""

MIGRATION_VERSION = 269

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        DO $$
        DECLARE
            r RECORD;
        BEGIN
            FOR r IN
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'public.gratitude_entries'::regclass
                  AND contype = 'c'
                  AND strpos(pg_get_constraintdef(oid), 'items') > 0
            LOOP
                EXECUTE
                    'ALTER TABLE public.gratitude_entries DROP CONSTRAINT IF EXISTS '
                    || quote_ident(r.conname);
            END LOOP;
        END $$;
    """)
    conn.execute("""
        ALTER TABLE public.gratitude_entries
            ADD CONSTRAINT gratitude_entries_items_array
                CHECK (
                    CASE WHEN jsonb_typeof(items) = 'array'
                         THEN jsonb_array_length(items) BETWEEN 1 AND 3
                         ELSE false
                    END
                ),
            ADD CONSTRAINT gratitude_entries_items_strings
                CHECK (
                    CASE WHEN jsonb_typeof(items) = 'array'
                         THEN jsonb_typeof(items -> 0) = 'string'
                              AND (jsonb_array_length(items) < 2 OR jsonb_typeof(items -> 1) = 'string')
                              AND (jsonb_array_length(items) < 3 OR jsonb_typeof(items -> 2) = 'string')
                         ELSE false
                    END
                ),
            ADD CONSTRAINT gratitude_entries_items_len
                CHECK (
                    CASE WHEN jsonb_typeof(items) = 'array'
                         THEN char_length(items ->> 0) <= 2000
                              AND (jsonb_array_length(items) < 2 OR char_length(items ->> 1) <= 2000)
                              AND (jsonb_array_length(items) < 3 OR char_length(items ->> 2) <= 2000)
                         ELSE false
                    END
                ),
            ADD CONSTRAINT gratitude_entries_items_nonblank
                CHECK (
                    CASE WHEN jsonb_typeof(items) = 'array'
                         THEN btrim(items ->> 0, E' \\t\\n\\r') <> ''
                              OR (jsonb_array_length(items) >= 2 AND btrim(items ->> 1, E' \\t\\n\\r') <> '')
                              OR (jsonb_array_length(items) >= 3 AND btrim(items ->> 2, E' \\t\\n\\r') <> '')
                         ELSE false
                    END
                )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
