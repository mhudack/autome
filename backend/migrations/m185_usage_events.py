"""
Migration 185: usage events, for cost per user (HUD-38).

One row per thing the server spends money on for someone: an AI run on the
server's own credentials (or on theirs, recorded for capacity), a genome job's
machine time, a call to a third-party API. Written by services/usage.py only,
in its own short transaction, so a failed insert never touches the request
that caused it.

What a row holds, and what it must never hold:

  user_id      the person the cost is for, or NULL when nobody is (a shared
               annotation refresh). Never an address or a name.
  category     'ai', 'genome_compute' or 'external_api' (usage.CATEGORIES).
  units        how many `unit`s: calls, or seconds of wall time.
  unit         'call' or 'second'.
  meta         a few numbers and lowercase identifiers from an allowlist
               (usage.META_KEYS): token counts, the feature, the model, the
               provider. No prompt or reply text, no health data, no file
               names, no addresses: usage.clean_meta drops anything else.

Rows are deleted after 13 months, and with the account; no row is ever
written for an account that no longer exists (services/usage.py,
services/usage_retention.py).

Operator-only telemetry keyed by user id. The SQL tool refuses the table
outright (_SQL_DENIED_TABLES): a person's AI has nothing to learn from it,
and its rows say which features a person used and when. Account deletion
erases a person's rows and the export includes them
(account_data.BY_USER_ID), like every other per-person table.
"""

MIGRATION_VERSION = 185


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usage_events (
            id           BIGSERIAL PRIMARY KEY,
            user_id      INTEGER,
            category     TEXT NOT NULL,
            units        DOUBLE PRECISION NOT NULL DEFAULT 1 CHECK (units >= 0),
            unit         TEXT NOT NULL CHECK (unit IN ('call', 'second')),
            occurred_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            meta         JSONB NOT NULL DEFAULT '{}'::jsonb
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_user "
                 "ON usage_events (user_id, occurred_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_when "
                 "ON usage_events (occurred_at)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
