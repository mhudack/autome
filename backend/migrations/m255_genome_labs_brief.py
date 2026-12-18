"""
Migration 255: Persisted Genome & Labs Brief per user and APOE disclosure state.

  genome_labs_briefs    Stores a refreshable ~1-page plain-English summary
                        synthesizing the person's genomic findings (ClinVar,
                        AlphaGenome AVI research predictions, PGx, PRS,
                        Genes vs. Reality) with their latest lab results.

Keyed on UNIQUE(user_id, apoe_included) so APOE-hidden (apoe_included = FALSE)
and APOE-aware (apoe_included = TRUE) briefs live in separate rows. Twin
genomes that differ only at APOE produce identical APOE-hidden contexts and
never share text with an APOE-aware brief.

Per person: carries `user_id`, registered in `_SQL_OWNED_TABLES`, APOE-gated
in `disclosure.SQL_GATED` (hiding `apoe_included = TRUE` while APOE is hidden),
protected by `app_rls` (`hh_app_own_rows` + `account.delete`), and exported /
erased with the account (`account_data.BY_USER_ID`).
"""

MIGRATION_VERSION = 255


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
        CREATE TABLE IF NOT EXISTS genome_labs_briefs (
            id              {pk},
            user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            apoe_included   BOOLEAN NOT NULL DEFAULT FALSE,
            engine          TEXT NOT NULL,
            model           TEXT,
            title           TEXT NOT NULL,
            summary_md      TEXT NOT NULL,
            highlights_json TEXT,
            citations_json  TEXT,
            inputs_hash     TEXT,
            status          TEXT NOT NULL DEFAULT 'ready',
            error           TEXT,
            generated_at    TEXT NOT NULL,
            UNIQUE (user_id, apoe_included)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_genome_labs_briefs_user
            ON genome_labs_briefs (user_id)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
