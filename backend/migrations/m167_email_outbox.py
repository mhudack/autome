"""
Migration 167: transactional email through an outbox (HUD-55).

* email_outbox — one row per message. Written in the same transaction as the
  change that caused it (a waitlist join, an approval), never sent from the
  request handler. `dedupe_key` is UNIQUE: `waitlist:<id>`, `approval:<id>`,
  later `digest:<user>:<ISO week>`, so a retried request can't mail twice.
  `user_id` is NULLABLE: waitlist mail goes to people with no account yet.
  Status: pending → sending → sent, or failed / suppressed / unknown
  ("unknown" = the provider may or may not have accepted it: a timeout after
  the request was written. The REST API has no idempotency key, so only
  kinds marked retry-safe go round again from there).
* email_suppressions — addresses we never mail again (hard bounce,
  complaint), lowercased, unique. `expires_at` NULL means permanent.
* email_events — provider events (delivered, deferred, bounced, failed,
  rejected, complained) pulled from the Cloudflare queue. `provider_event_id`
  is UNIQUE so a redelivered queue message is a no-op.
* email_preferences — one row per (address, category) someone opted out of.
  No sender uses it yet: the digest and reminders (HUD-43) will write it
  from their one-click unsubscribe, whose token design lives on that issue.
  enqueue already skips a kind whose category the address opted out of.

Retention (services/mail/retention.py, daily): message bodies cleared 30
days after a final status, outbox rows deleted after 13 months, event
payloads reduced after 90 days, hard-bounce suppressions expire after 24
months, complaint suppressions never.

None of these hold health data, and all four are on the SQL tool's deny
list (mcp_server/dna_server.py): they carry other people's addresses (the
waitlist's especially), so no one reads them through run_sql_query.
"""

MIGRATION_VERSION = 167


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_outbox (
            id                  BIGSERIAL PRIMARY KEY,
            user_id             INTEGER,
            kind                TEXT NOT NULL,
            to_address          TEXT NOT NULL,
            from_address        TEXT NOT NULL,
            reply_to            TEXT,
            subject             TEXT NOT NULL,
            html                TEXT NOT NULL,
            text                TEXT NOT NULL,
            headers             JSONB NOT NULL DEFAULT '{}'::jsonb,
            dedupe_key          TEXT NOT NULL,
            status              TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
                                ('pending', 'sending', 'sent', 'unknown', 'failed', 'suppressed')),
            attempts            INTEGER NOT NULL DEFAULT 0,
            next_attempt_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            provider            TEXT,
            provider_message_id TEXT,
            last_error          TEXT,
            -- Set, and committed, just before the provider is called. A row
            -- found stuck in 'sending' without it was claimed but never
            -- handed over (a reload mid-batch), so it is safe to send again.
            send_started_at     TIMESTAMPTZ,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            sent_at             TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_email_outbox_dedupe ON email_outbox (dedupe_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_email_outbox_due ON email_outbox (next_attempt_at) "
                 "WHERE status = 'pending'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_email_outbox_sending ON email_outbox (updated_at) "
                 "WHERE status = 'sending'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_email_outbox_provider_msg ON email_outbox (provider_message_id) "
                 "WHERE provider_message_id IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_email_outbox_user ON email_outbox (user_id) "
                 "WHERE user_id IS NOT NULL")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_suppressions (
            id          SERIAL PRIMARY KEY,
            address     TEXT NOT NULL CHECK (address = lower(address)),
            reason      TEXT NOT NULL,
            source      TEXT NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at  TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_email_suppressions_address ON email_suppressions (address)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_events (
            id                  BIGSERIAL PRIMARY KEY,
            outbox_id           BIGINT REFERENCES email_outbox(id) ON DELETE SET NULL,
            provider_event_id   TEXT NOT NULL,
            type                TEXT NOT NULL,
            recipient           TEXT,
            payload             JSONB NOT NULL DEFAULT '{}'::jsonb,
            received_at         TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_email_events_provider_id ON email_events (provider_event_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_email_events_outbox ON email_events (outbox_id)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_preferences (
            id              SERIAL PRIMARY KEY,
            user_id         INTEGER,
            address         TEXT NOT NULL CHECK (address = lower(address)),
            category        TEXT NOT NULL,
            unsubscribed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            source          TEXT NOT NULL DEFAULT 'one_click'
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_email_preferences_addr_cat "
                 "ON email_preferences (address, category)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
