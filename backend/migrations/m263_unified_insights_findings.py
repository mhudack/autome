"""
Migration 263: Unified insights findings — correlation folding and per-user
pin/dismiss state for life insights (HUD-539).

  life_insights.correlation_keys  JSON array of verified correlation keys
                                  (opaque 16-hex hashes from
                                  `record.verified_correlations`) folded into a
                                  life insight so the UI renders those charts
                                  inline instead of duplicating them.
  life_insight_state              Per-user pin and dismiss state keyed by
                                  `(user_id, insight_key)` where `insight_key`
                                  is an opaque `life:<16-hex>` hash of the
                                  normalized finding title (never raw health or
                                  APOE text).

Per person: `life_insight_state` carries `user_id` with composite primary key
`(user_id, insight_key)` (index led by `user_id`), is registered in
`_SQL_OWNED_TABLES`, protected by `app_rls` (`hh_app_own_rows`, `hh_ops_all`,
`account.delete`) and `sql_reader`, and exported / erased with the account
(`account_data.BY_USER_ID`).
"""

MIGRATION_VERSION = 263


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

    # 1. Add correlation_keys to life_insights (idempotent on PG and SQLite).
    if sqlite:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'life_insights'"
        ).fetchone()
        if tbl:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(life_insights)").fetchall()}
            if "correlation_keys" not in cols:
                conn.execute("ALTER TABLE life_insights ADD COLUMN correlation_keys TEXT DEFAULT '[]'")
    else:
        conn.execute(
            "ALTER TABLE IF EXISTS life_insights ADD COLUMN IF NOT EXISTS correlation_keys TEXT DEFAULT '[]'"
        )

    # 2. Per-user pin / dismiss state for life insights (opaque keys only).
    bool_false = "0" if sqlite else "FALSE"
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS life_insight_state (
            user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            insight_key TEXT NOT NULL,
            pinned      BOOLEAN NOT NULL DEFAULT {bool_false},
            dismissed   BOOLEAN NOT NULL DEFAULT {bool_false},
            updated_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, insight_key)
        )
    """)

    # Enable RLS immediately on Postgres; app_rls.ensure() and
    # sql_reader.ensure_schema() manage hh_app_own_rows / hh_ops_* / hh_readers
    # policies and grants centrally at boot.
    if not sqlite:
        conn.execute("ALTER TABLE life_insight_state ENABLE ROW LEVEL SECURITY")

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
