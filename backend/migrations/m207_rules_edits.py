"""
Migration 207: proposed edits to the team's rules files (HUD-250, slice HUD-264).

rules_edits   one row per edit the operator saves in the app. Production never
            writes to the repo: a save is only a row here, and a ritual on the
            dev box turns it into a commit and a PR. path is on the allowlist
            (services/rules_files.py checks before the insert); base_commit is
            the commit the editor loaded, so a file that moved on main since
            is a conflict, never an overwrite. status runs pending ->
            in_review -> live, or conflict / failed with `error`.

Operator infrastructure: author_user_id is the operator (set NULL if that
account goes), and the content is the team's rules, not anyone's health data.
Not readable through the SQL tool (dna_server._SQL_DENIED_TABLES) and listed
NOT_PERSONAL in services/account_data.py.
"""

MIGRATION_VERSION = 207

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rules_edits (
            id BIGSERIAL PRIMARY KEY,
            path TEXT NOT NULL CHECK (length(path) <= 200),
            base_commit TEXT NOT NULL CHECK (base_commit ~ '^[0-9a-f]{40}$'),
            new_content TEXT NOT NULL CHECK (length(new_content) <= 262144),
            summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 200),
            author_user_id INTEGER REFERENCES users (id) ON DELETE SET NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'in_review', 'live', 'conflict', 'failed')),
            pr_url TEXT CHECK (length(pr_url) <= 300),
            merge_commit TEXT CHECK (merge_commit ~ '^[0-9a-f]{40}$'),
            error TEXT CHECK (length(error) <= 2000),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rules_edits_status ON rules_edits (status, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rules_edits_created ON rules_edits (created_at DESC)")
    conn.commit()
    print("  rules_edits ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
