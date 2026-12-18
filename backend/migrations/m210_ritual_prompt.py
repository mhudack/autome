"""
Migration 210: a ritual's prompt, precheck, tools and budget, for the Rituals screen (HUD-263).

The runner's PUT /api/agent/rituals now carries, per ritual, the text of its
prompt file (at most 20,000 characters), its precheck argv, its command argv
(a ritual with no model step), and its allowed tools, so
the operator can read what a ritual does from the app. Read-only there;
editing is HUD-250's. Operator infrastructure like m206: no user_id, no
health data.
"""

MIGRATION_VERSION = 210

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("ALTER TABLE rituals ADD COLUMN IF NOT EXISTS prompt TEXT "
                 "CHECK (length(prompt) <= 20000)")
    conn.execute("ALTER TABLE rituals ADD COLUMN IF NOT EXISTS precheck TEXT[]")
    conn.execute("ALTER TABLE rituals ADD COLUMN IF NOT EXISTS command TEXT[]")
    conn.execute("ALTER TABLE rituals ADD COLUMN IF NOT EXISTS allowed_tools TEXT[]")
    conn.commit()
    print("  rituals prompt columns ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
