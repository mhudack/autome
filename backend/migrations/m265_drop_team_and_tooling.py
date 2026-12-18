"""
Migration 265: drop Team, Team Goals, Tooling, Rituals, Linear Agent, Team Wiki,
and Agent Principal tables and synthetic rows.

Removes the 15 operator/agent-team tables created across m202, m205, m206, m207,
m209, m212, m219, m227, and m232, drops the obsolete team/agent RLS policies and
team wiki partial index, and deletes the synthetic kind IN ('agent', 'team')
principal rows (along with any wiki pages they owned).

Idempotent: every DROP uses IF EXISTS and every DELETE is safe to re-run.
"""

MIGRATION_VERSION = 265

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

DROP_TABLES = (
    "agent_tokens",
    "agent_clients",
    "agent_enrollments",
    "ritual_runs",
    "ritual_alerts",
    "ritual_budget_changes",
    "ritual_state",
    "rituals",
    "rules_edits",
    "team_page_blocks",
    "team_page_revisions",
    "team_write_log",
    "team_goals",
    "linear_agent_events",
    "linear_agent_apps",
)


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    # Drop obsolete RLS policies that referenced agent_clients, agent_tokens,
    # or agent/team principals before dropping the tables. app_rls.ensure()
    # recreates hh_auth_keyed on users immediately after migrations finish.
    conn.execute("DROP POLICY IF EXISTS hh_auth_keyed ON users")
    conn.execute("DROP POLICY IF EXISTS hh_app_principals ON users")
    for t in ("wiki_pages", "wiki_blocks", "wiki_links"):
        conn.execute(f"DROP POLICY IF EXISTS hh_app_team_wiki_read ON {t}")
        conn.execute(f"DROP POLICY IF EXISTS hh_app_team_wiki_write ON {t}")

    for table in DROP_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS public.{table} CASCADE")

    conn.execute("DROP INDEX IF EXISTS idx_team_pages_lower_title")

    # Remove wiki rows owned by synthetic agent/team principals, then delete
    # those synthetic principals themselves.
    conn.execute(
        "DELETE FROM wiki_pages WHERE user_id IN "
        "(SELECT id FROM users WHERE kind IN ('agent', 'team'))"
    )
    conn.execute("DELETE FROM users WHERE kind IN ('agent', 'team')")

    conn.commit()
    print(f"  dropped {len(DROP_TABLES)} team/tooling/agent tables and removed synthetic principals")
    print(f"  Migration {MIGRATION_VERSION} complete")
