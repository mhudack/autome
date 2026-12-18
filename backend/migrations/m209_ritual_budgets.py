"""
Migration 209: the rituals' budgets are set on the Tooling screen (HUD-269).

ritual_state.daily_cap_usd              the shared daily model-spend cap the operator
                                        set; NULL means none set (the env var, then the
                                        code default, apply).
rituals.default_max_budget_per_run_usd  the per-run budget the ritual's toml file says,
                                        kept in step by the runner's sync, so the screen
                                        can show it.
rituals.max_budget_per_run_usd          the operator's override of it; NULL means none.
ritual_budget_changes                   one row per change: which budget, the old and new
                                        value, who (changed_by_user_id) and when. Nothing deletes
                                        or edits a row.

Operator infrastructure, no personal data: not readable through the SQL tool
and NOT_PERSONAL, as m206's tables are.
"""

MIGRATION_VERSION = 209

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("ALTER TABLE ritual_state ADD COLUMN IF NOT EXISTS daily_cap_usd NUMERIC(12, 2) "
                 "CHECK (daily_cap_usd >= 0 AND daily_cap_usd <= 1000)")
    conn.execute("ALTER TABLE rituals ADD COLUMN IF NOT EXISTS default_max_budget_per_run_usd NUMERIC(12, 2) "
                 "CHECK (default_max_budget_per_run_usd > 0)")
    conn.execute("ALTER TABLE rituals ADD COLUMN IF NOT EXISTS max_budget_per_run_usd NUMERIC(12, 2) "
                 "CHECK (max_budget_per_run_usd >= 0.10 AND max_budget_per_run_usd <= 500)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ritual_budget_changes (
            id BIGSERIAL PRIMARY KEY,
            scope TEXT NOT NULL CHECK (scope = 'daily' OR scope ~ '^[a-z][a-z0-9-]{0,62}$'),
            old_usd NUMERIC(12, 2),
            new_usd NUMERIC(12, 2),
            changed_by_user_id INTEGER,
            changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS ritual_budget_changes_scope ON ritual_budget_changes "
                 "(scope, changed_at DESC)")
    conn.commit()
    print("  ritual budgets ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
