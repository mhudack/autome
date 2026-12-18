"""
Migration 153: first-run onboarding and the activation event (HUD-20/22/24).

* onboarding — one row per person (every existing account gets a `legacy`
  skipped row here, so first run only ever opens for new accounts): what they already track (same keys as the
  waitlist), which AI, whether they have a blood test / genotype file / WGS,
  where they are in the first-run flow, and when they finished or skipped it.
  Prefilled from their waitlist row on first read, never written from it.
* users.activated_at / activation_sources / activation_client — the first AI
  answer whose tool calls read two or more of the person's own sources. Set
  once (services/activation.py).
* ai_answer_sources — which source categories each AI answer touched, so an
  answer made of several tool calls can be judged as one. Kept 24 hours.
* ai_clients — the first time each AI client (in_app, claude, chatgpt, other)
  read this person's data, so ai_connected fires once per client.
* weekly_activity — one row per person per ISO week they were active, so
  weekly_active fires once a week.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 153


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS onboarding (
            user_id         INTEGER PRIMARY KEY,
            tracks          JSONB NOT NULL DEFAULT '[]'::jsonb,
            ai              TEXT,
            has_blood_test  BOOLEAN NOT NULL DEFAULT FALSE,
            has_dna_file    BOOLEAN NOT NULL DEFAULT FALSE,
            has_wgs         BOOLEAN NOT NULL DEFAULT FALSE,
            prefilled       BOOLEAN NOT NULL DEFAULT FALSE,
            changed_from_waitlist BOOLEAN NOT NULL DEFAULT FALSE,
            current_step    TEXT,
            steps_done      JSONB NOT NULL DEFAULT '[]'::jsonb,
            answered_at     TIMESTAMPTZ,
            completed_at    TIMESTAMPTZ,
            skipped_at      TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    # Everyone who already has an account skips first run: it's for new
    # arrivals, and redirecting existing users or a test account to /welcome
    # would be a regression. Marked `legacy` (current_step) so it's
    # distinguishable from a real skip; no onboarding_skipped event.
    conn.execute("""
        INSERT INTO onboarding (user_id, skipped_at, current_step)
        SELECT id, now(), 'legacy' FROM users
        ON CONFLICT (user_id) DO NOTHING
    """)
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS activated_at TIMESTAMPTZ")
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS activation_sources JSONB")
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS activation_client TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_answer_sources (
            id          BIGSERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            answer_key  TEXT NOT NULL,
            session_tag TEXT,
            category    TEXT NOT NULL,
            client      TEXT,
            at          TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_answer_sources_key ON ai_answer_sources (user_id, answer_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_answer_sources_tag ON ai_answer_sources (user_id, session_tag, at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_clients (
            user_id       INTEGER NOT NULL,
            client        TEXT NOT NULL,
            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, client)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS weekly_activity (
            user_id   INTEGER NOT NULL,
            iso_week  TEXT NOT NULL,
            kinds     JSONB NOT NULL DEFAULT '[]'::jsonb,
            first_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, iso_week)
        )
    """)
    conn.commit()
