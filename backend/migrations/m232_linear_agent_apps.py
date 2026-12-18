"""
Migration 232: Linear agent apps (HUD-379).

* linear_agent_apps — one row per team role whose Linear OAuth app was created
  from the Team page, through the manager app's oauthApplicationCreate: the
  app's id and client id, its client secret and webhook signing secret (Linear
  shows each once), and, after the operator approves the install, the role's
  access token, its refresh token if Linear issued one, and when it expires.

  `generation` counts installs: Linear's idempotency key is
  autome-role-<role>-g<generation>, so retrying an install reuses its app and
  installing again after Remove makes a new one. Remove keeps the row as
  'removed' (secrets and tokens cleared) so the count survives.

Operator infrastructure, like linear_agent_events (m227): no user_id, nothing
about a person, never readable through the SQL tool (mcp_server's deny list).
Secrets are stored as the other third-party tokens are (oauth_tokens): plain
columns in a database only the app reaches. A role with no row here may still
be installed through the old LINEAR_APP_<ROLE>_* env vars.

Schema only. HUD-379 claimed m232.
"""

MIGRATION_VERSION = 232


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS linear_agent_apps (
            role TEXT PRIMARY KEY,
            application_id TEXT NOT NULL,
            client_id TEXT NOT NULL,
            client_secret TEXT,
            webhook_secret TEXT,
            access_token TEXT,
            refresh_token TEXT,
            token_expires_at TIMESTAMPTZ,
            status TEXT NOT NULL DEFAULT 'created'
                CHECK (status IN ('created', 'installed', 'removed')),
            generation INTEGER NOT NULL DEFAULT 1 CHECK (generation >= 1),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            installed_at TIMESTAMPTZ
        )
    """)
    conn.commit()
