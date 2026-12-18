"""
Migration 212: the shared `team::` namespace (HUD-259).

Team pages belong to neither a single user nor an agent. They are ordinary wiki rows
owned by one more principal, a `users` row with kind = 'team', so the same
`user_id` scoping and m203's owner keys isolate them. It has no identity
row, no credential (agent_clients only accepts kind 'agent') and no sign-in
path (auth/dependencies._admitted refuses any kind but 'person').

  users             kind may be 'team'. Exactly one such row, slug 'team',
                    address team@agents.invalid. The slug 'team' is also
                    refused to an agent here, so the database holds the
                    reservation, not only the code.
  agent_clients     `scopes`: what the client's agent may touch. m202's
                    clients get 'wiki team' (the issue: "with their existing
                    tokens"); the column defaults to 'wiki' only, so a row
                    inserted without naming 'team' can't touch it. The code
                    that issues credentials (agent_credentials.create_client)
                    names 'wiki team' on purpose: every agent gets the team
                    wiki, and the dispatcher denies any scope not listed.
  team_page_blocks  who last changed each block of a team page: the page body
                    is split into blank-line separated blocks, and a block that
                    still has the same text at the same place keeps its author.
                    author_kind is 'agent' or 'operator'; the writer comes
                    from the credential, never from a request field.
  team_page_revisions
                    the recent versions of each page and who wrote them, so a
                    bad write (or a paste that shouldn't be there) can be
                    read back and removed.
  team_write_log    one row per team page write by an agent, kept two days:
                    what the per-agent daily cap counts. Revisions are pruned
                    and deleted with their page, so they can't be the count.
  idx_team_pages_lower_title
                    one page per title, whatever its case, among the team's
                    pages (the lookup is case-insensitive; the key must be).

Both tables reference wiki_pages (id, user_id), so a row can't point at a page
with another owner, and (user_id, principal_kind) -> users (id, kind) so the
owner must be the team row.
"""

MIGRATION_VERSION = 212

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

TEAM_SLUG = "team"
TEAM_EMAIL = "team@agents.invalid"


def _has_constraint(conn, table: str, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
        (name, table)).fetchone() is not None


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    # users: kind 'team', its slug and address. Dropped and re-added by name so
    # a rerun lands on the same definitions.
    for name in ("users_kind_check", "users_agent_slug_check", "users_agent_email_check",
                 "users_person_email_check", "users_team_slug_check", "users_agent_slug_reserved_check"):
        conn.execute(f"ALTER TABLE users DROP CONSTRAINT IF EXISTS {name}")
    for name, check in (
        ("users_kind_check", "kind IN ('person', 'agent', 'team')"),
        ("users_agent_slug_check", "(kind IN ('agent', 'team')) = (slug IS NOT NULL)"),
        ("users_agent_email_check",
         "kind = 'person' OR (kind = 'agent' AND email = 'agent-' || slug || '@agents.invalid') "
         f"OR (kind = 'team' AND email = '{TEAM_EMAIL}')"),
        # (The connection wrapper doubles a bare %; see m201.)
        ("users_person_email_check", "kind <> 'person' OR lower(email) NOT LIKE '%.invalid'"),
        ("users_team_slug_check", f"kind <> 'team' OR slug = '{TEAM_SLUG}'"),
        ("users_agent_slug_reserved_check", f"kind <> 'agent' OR slug <> '{TEAM_SLUG}'"),
    ):
        conn.execute(f"ALTER TABLE users ADD CONSTRAINT {name} CHECK ({check})")
    # One team, ever.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_one_team ON users ((kind)) WHERE kind = 'team'")
    row = conn.execute(
        "INSERT INTO users (email, name, kind, slug, display_name) VALUES (%s, 'Team', 'team', %s, 'Team') "
        "ON CONFLICT (slug) WHERE slug IS NOT NULL DO UPDATE SET display_name = EXCLUDED.display_name "
        "RETURNING id", (TEAM_EMAIL, TEAM_SLUG)).fetchone()
    team_id = row["id"]

    # agent_clients.scopes
    conn.execute("ALTER TABLE agent_clients ADD COLUMN IF NOT EXISTS scopes TEXT NOT NULL DEFAULT 'wiki'")
    if not _has_constraint(conn, "agent_clients", "agent_clients_scopes_check"):
        conn.execute("ALTER TABLE agent_clients ADD CONSTRAINT agent_clients_scopes_check "
                     "CHECK (scopes ~ '^[a-z]+( [a-z]+)*$')")
        # The clients that exist now keep working with the team wiki (granted
        # once, when the column is first added).
        conn.execute("UPDATE agent_clients SET scopes = 'wiki team' WHERE scopes = 'wiki'")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS team_page_blocks (
            page_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            principal_kind TEXT NOT NULL DEFAULT 'team' CHECK (principal_kind = 'team'),
            position INTEGER NOT NULL,
            text_hash TEXT NOT NULL,
            author_kind TEXT NOT NULL CHECK (author_kind IN ('agent', 'operator')),
            author_slug TEXT NOT NULL CHECK (author_slug ~ '^[a-z][a-z0-9-]{0,62}$'),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (page_id, position),
            FOREIGN KEY (page_id, user_id) REFERENCES wiki_pages (id, user_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id, principal_kind) REFERENCES users (id, kind) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS team_page_revisions (
            id BIGSERIAL PRIMARY KEY,
            page_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            principal_kind TEXT NOT NULL DEFAULT 'team' CHECK (principal_kind = 'team'),
            content TEXT NOT NULL,
            author_kind TEXT NOT NULL CHECK (author_kind IN ('agent', 'operator')),
            author_slug TEXT NOT NULL CHECK (author_slug ~ '^[a-z][a-z0-9-]{0,62}$'),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            FOREIGN KEY (page_id, user_id) REFERENCES wiki_pages (id, user_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id, principal_kind) REFERENCES users (id, kind) ON DELETE CASCADE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_team_page_revisions_page ON team_page_revisions (page_id, id DESC)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS team_write_log (
            id BIGSERIAL PRIMARY KEY,
            author_slug TEXT NOT NULL CHECK (author_slug ~ '^[a-z][a-z0-9-]{0,62}$'),
            written_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_team_write_log_author ON team_write_log (author_slug, written_at)")
    # The id is a literal: a partial index can't take a parameter.
    conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS idx_team_pages_lower_title "
                 f"ON wiki_pages (lower(title)) WHERE user_id = {int(team_id)}")
    conn.commit()
    print(f"  team principal ready (users.id {team_id}); team_page_blocks, team_page_revisions, agent_clients.scopes")
    print(f"  Migration {MIGRATION_VERSION} complete")
