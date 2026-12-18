"""
Migration 182: support and feedback (HUD-68).

Six tables, every row carrying the OWNER's user_id — the person who asked —
whoever wrote it. Rows an operator wrote also carry `author_operator_id`.
All six are in the SQL tool's `_SQL_OWNED_TABLES` (the reader policy shows a
person their own threads, and nobody else's) and in account_data.BY_USER_ID
(deleted and exported with the account). What people write to support is
health data ("my ferritin shows 12 but the lab says 120") and is held to the
same standard as the rest of their records.

* support_requests — one per request: kind, status, how it was sent
  (`entry`), the auto-attached metadata (app version and commit, platform,
  route template) and an optional record reference (table + id, never a copy
  of the record). `resolved_at` starts the 2-year retention clock.
* support_messages — the thread. `author` is 'person' or 'operator'. Text
  only: HTML is stripped before it is stored (services/support.py).
* support_attachments — screenshots, re-encoded on upload; `file_path` is
  under the upload root (account_data.FILE_COLUMNS).
* support_grants — the person's permission for operators to read the
  referenced record, or the import it came from, for 7 days or until the
  request is resolved. At most one unrevoked grant per request (the partial
  unique index); expiry is checked in the read query, never cached.
* support_access_log — one row per operator read under a grant: who, which
  grant, which table and id, how many rows, when. No values.
* support_drafts — what the person's own AI drafted through `send_feedback`.
  Immutable, expires after 24 hours, invisible to operators; sent only by a
  POST from the person's cookie session.
"""

MIGRATION_VERSION = 182


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_requests (
            id                SERIAL PRIMARY KEY,
            user_id           INTEGER NOT NULL,
            kind              TEXT NOT NULL CHECK (kind IN ('problem', 'question', 'idea', 'other')),
            status            TEXT NOT NULL DEFAULT 'open'
                              CHECK (status IN ('open', 'waiting', 'resolved')),
            entry             TEXT NOT NULL CHECK (entry IN ('menu', 'cmdk', 'record', 'mcp')),
            app_version       TEXT,
            app_commit        TEXT,
            platform          TEXT CHECK (platform IN ('web', 'ios')),
            platform_version  TEXT,
            route_template    TEXT,
            ref_table         TEXT,
            ref_id            BIGINT,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            resolved_at       TIMESTAMPTZ,
            person_seen_at    TIMESTAMPTZ,
            CHECK ((ref_table IS NULL) = (ref_id IS NULL))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_requests_user "
                 "ON support_requests (user_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_requests_inbox "
                 "ON support_requests (status, updated_at DESC)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_messages (
            id                  SERIAL PRIMARY KEY,
            user_id             INTEGER NOT NULL,
            request_id          INTEGER NOT NULL REFERENCES support_requests(id) ON DELETE CASCADE,
            author              TEXT NOT NULL CHECK (author IN ('person', 'operator')),
            author_operator_id  INTEGER,
            body                TEXT NOT NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK ((author = 'operator') = (author_operator_id IS NOT NULL))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_messages_request "
                 "ON support_messages (request_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_messages_user "
                 "ON support_messages (user_id, created_at)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_attachments (
            id                  SERIAL PRIMARY KEY,
            user_id             INTEGER NOT NULL,
            request_id          INTEGER NOT NULL REFERENCES support_requests(id) ON DELETE CASCADE,
            author_operator_id  INTEGER,
            file_path           TEXT NOT NULL,
            content_type        TEXT NOT NULL CHECK (content_type IN ('image/png', 'image/jpeg')),
            size_bytes          INTEGER NOT NULL,
            width               INTEGER NOT NULL,
            height              INTEGER NOT NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_attachments_request "
                 "ON support_attachments (request_id)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_grants (
            id              SERIAL PRIMARY KEY,
            user_id         INTEGER NOT NULL,
            request_id      INTEGER NOT NULL REFERENCES support_requests(id) ON DELETE CASCADE,
            scope           TEXT NOT NULL CHECK (scope IN ('record', 'import')),
            ref_table       TEXT NOT NULL,
            ref_id          BIGINT NOT NULL,
            import_table    TEXT,
            import_id       TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at      TIMESTAMPTZ NOT NULL,
            revoked_at      TIMESTAMPTZ,
            revoked_reason  TEXT CHECK (revoked_reason IN ('person', 'resolved', 'replaced', 'account')),
            CHECK ((scope = 'import') = (import_table IS NOT NULL AND import_id IS NOT NULL))
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_support_grants_one_live "
                 "ON support_grants (request_id) WHERE revoked_at IS NULL")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_access_log (
            id                  SERIAL PRIMARY KEY,
            user_id             INTEGER NOT NULL,
            request_id          INTEGER NOT NULL REFERENCES support_requests(id) ON DELETE CASCADE,
            grant_id            INTEGER NOT NULL REFERENCES support_grants(id) ON DELETE CASCADE,
            author_operator_id  INTEGER NOT NULL,
            table_name          TEXT NOT NULL,
            record_id           TEXT NOT NULL,
            row_count           INTEGER NOT NULL,
            outcome             TEXT NOT NULL DEFAULT 'read'
                                CHECK (outcome IN ('read', 'hidden_by_preference', 'gone')),
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_access_log_request "
                 "ON support_access_log (request_id, id)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_drafts (
            id               TEXT PRIMARY KEY,
            user_id          INTEGER NOT NULL,
            kind             TEXT NOT NULL CHECK (kind IN ('problem', 'question', 'idea', 'other')),
            body             TEXT NOT NULL,
            ref_table        TEXT,
            ref_id           BIGINT,
            content_hash     TEXT NOT NULL,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at       TIMESTAMPTZ NOT NULL,
            sent_request_id  INTEGER REFERENCES support_requests(id) ON DELETE SET NULL,
            discarded_at     TIMESTAMPTZ,
            CHECK ((ref_table IS NULL) = (ref_id IS NULL))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_drafts_user "
                 "ON support_drafts (user_id, created_at)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
