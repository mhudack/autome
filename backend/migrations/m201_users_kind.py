"""
Migration 201: a `users` row can be an agent (HUD-240).

The configured agents each
get a principal of their own so they can keep a diary and a wiki that is
theirs and nobody else's. They are `users` rows rather than a second table
because every wiki table is already keyed by `users.id`, and a second id
space beside it is the shape a cross-tenant join gets written in.

  kind          'person' (every existing row, and the default) or 'agent'
  slug          an agent's role name, e.g. 'backend-engineer'; NULL for a person
  display_name  how the operator's interleaved diary labels the agent

The constraints say what an agent row is, so nothing has to remember it:
an agent has a slug and a person doesn't; an agent's address is
agent-<slug>@agents.invalid (RFC 2606 reserves .invalid, so it can never be
signed in with or mailed); and (id, kind) is unique, so agent_clients (m202)
can carry a foreign key that only an agent row satisfies.

Every gate that admits a person refuses kind='agent' (auth/dependencies.py
_admitted), and the all-users sweeps skip them (docs/plans/hud-240-audit.md).

Schema only; the agents themselves are seeded in m202.
"""

MIGRATION_VERSION = 201

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'person'")
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS slug TEXT")
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name TEXT")
    for name, check in (
        ("users_kind_check", "kind IN ('person', 'agent')"),
        # An agent has a slug; a person never does.
        ("users_agent_slug_check", "(kind = 'agent') = (slug IS NOT NULL)"),
        # Lowercase role names, the shape of .claude/agents/<slug>.md.
        ("users_slug_shape_check", "slug IS NULL OR slug ~ '^[a-z][a-z0-9-]{0,62}$'"),
        # The address follows from the slug and can't be anyone's mailbox.
        ("users_agent_email_check",
         "kind <> 'agent' OR email = 'agent-' || slug || '@agents.invalid'"),
        # And no person may hold an address in that reserved domain. (The
        # connection wrapper doubles a bare %; with no parameters Postgres
        # stores '%%', which LIKE reads the same as '%'.)
        ("users_person_email_check",
         "kind = 'agent' OR lower(email) NOT LIKE '%.invalid'"),
    ):
        exists = conn.execute(
            "SELECT 1 FROM pg_constraint WHERE conname = %s AND conrelid = 'users'::regclass",
            (name,)).fetchone()
        if not exists:
            conn.execute(f"ALTER TABLE users ADD CONSTRAINT {name} CHECK ({check})")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_slug ON users (slug) WHERE slug IS NOT NULL")
    # The target of agent_clients' (user_id, principal_kind) foreign key.
    exists = conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = 'users_id_kind_key' "
        "AND conrelid = 'users'::regclass").fetchone()
    if not exists:
        conn.execute("ALTER TABLE users ADD CONSTRAINT users_id_kind_key UNIQUE (id, kind)")
    conn.commit()
    print("  users.kind, slug, display_name ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
