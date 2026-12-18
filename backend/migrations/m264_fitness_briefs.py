"""
Migration 264: Persisted multi-domain Fitness Brief per user (`fitness_briefs`).

  fitness_briefs        Stores a refreshable plain-English Fitness Brief
                        synthesizing workouts & strength progression, muscle
                        balance/heatmap, cardio & recovery, body composition,
                        and nutrition into a breathable summary with clickable
                        inline explanations and coverage metadata.

Per person: carries `user_id` (`REFERENCES users(id) ON DELETE CASCADE`),
keyed on `UNIQUE (user_id)`, registered in `_SQL_OWNED_TABLES`, protected by
`app_rls` (`hh_app_own_rows` + `account.delete`) and `sql_reader` (`hh_readers`),
and exported / erased with the account (`account_data.BY_USER_ID` & `DICTIONARY`).
"""

MIGRATION_VERSION = 264


def _is_sqlite(conn) -> bool:
    mod = type(conn).__module__
    if "sqlite3" in mod:
        return True
    raw = getattr(conn, "_conn", None)
    return raw is not None and "sqlite3" in type(raw).__module__


def migrate(conn) -> None:
    sqlite = _is_sqlite(conn)
    if not sqlite:
        conn.execute("SET LOCAL lock_timeout = '10s'")
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS fitness_briefs (
            id                {pk},
            user_id           INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            engine            TEXT NOT NULL,
            model             TEXT,
            title             TEXT NOT NULL,
            summary_md        TEXT NOT NULL,
            highlights_json   TEXT,
            explanations_json TEXT,
            citations_json    TEXT,
            coverage_json     TEXT,
            inputs_hash       TEXT,
            status            TEXT NOT NULL DEFAULT 'ready',
            error             TEXT,
            generated_at      TEXT NOT NULL,
            UNIQUE (user_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_fitness_briefs_user
            ON fitness_briefs (user_id)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
