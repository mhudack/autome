"""
Migration 227: Linear agent events (HUD-342).

* linear_agent_events — one row per verified Linear AgentSessionEvent webhook:
  an issue delegated to a role's Linear app, or the role @mentioned. The
  webhook endpoint inserts it (delivery_id is the primary key, so a replayed
  delivery is a no-op); the dev box's agent-tasks precheck reads the pending
  ones, and the run that takes one claims it.

Schema only. HUD-342 claimed m227.
"""

MIGRATION_VERSION = 227


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS linear_agent_events (
            delivery_id TEXT PRIMARY KEY,
            role TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('created', 'prompted')),
            session_id TEXT NOT NULL,
            issue_identifier TEXT NOT NULL,
            prompt TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'claimed', 'done', 'failed')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            claimed_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS linear_agent_events_status_idx
            ON linear_agent_events (status, created_at)
    """)
    conn.commit()
