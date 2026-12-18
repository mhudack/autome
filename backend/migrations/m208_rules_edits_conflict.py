"""
Migration 208: rules_edits keeps the main side of a conflict (HUD-250, slice HUD-267).

When the file changed on main after an edit's base_commit, the ritual does not
apply the edit: it sets status 'conflict' and records the commit and the
content of main as it found them (main_commit, main_content), next to the
edit's own new_content. The operator resolves it by saving again from current
main. Same data class as m207: the team's rules, not health data.
"""

MIGRATION_VERSION = 208

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("ALTER TABLE rules_edits ADD COLUMN IF NOT EXISTS main_commit TEXT "
                 "CHECK (main_commit ~ '^[0-9a-f]{40}$')")
    conn.execute("ALTER TABLE rules_edits ADD COLUMN IF NOT EXISTS main_content TEXT "
                 "CHECK (length(main_content) <= 262144)")
    conn.commit()
    print("  rules_edits conflict columns ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
