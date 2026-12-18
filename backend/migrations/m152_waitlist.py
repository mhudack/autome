"""
Migration 152: waitlist — people sign-in turned away, and what they track
(HUD-17).

A visitor without access used to get "That Google account isn't on the
invitation list" and nothing else. They can now join a waitlist with a short
survey: which devices and apps they use (or "nothing yet"), which AI, whether
they have a blood test, a DNA file or a whole genome, and (optionally) their
country — anyone, anywhere, may join.

Attribution: channel_first is the first-touch channel the browser kept
(UTM, ref, referrer host), channel_last the most recent; an invite code takes
priority over both. Approving a row grants access through access_grants
(m151); declining is quiet (no email).

email is unique (re-submitting updates the answers, keeping created_at).
email_verified is true when the address came from a Google sign-in.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 152


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS waitlist (
            id              SERIAL PRIMARY KEY,
            email           TEXT NOT NULL,
            name            TEXT,
            email_verified  BOOLEAN NOT NULL DEFAULT FALSE,
            tracks          JSONB NOT NULL DEFAULT '[]'::jsonb,
            tracks_other    TEXT,
            ai              TEXT CHECK (ai IN ('claude', 'chatgpt', 'both', 'neither')),
            has_blood_test  BOOLEAN NOT NULL DEFAULT FALSE,
            has_dna_file    BOOLEAN NOT NULL DEFAULT FALSE,
            has_wgs         BOOLEAN NOT NULL DEFAULT FALSE,
            country         TEXT CHECK (country IS NULL OR country ~ '^[A-Z]{2}$'),
            channel_first   JSONB NOT NULL DEFAULT '{}'::jsonb,
            channel_last    JSONB,
            invite_code     TEXT,
            status          TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'declined')),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            approved_at     TIMESTAMPTZ,
            approved_by     TEXT,
            declined_at     TIMESTAMPTZ,
            declined_by     TEXT
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_waitlist_email ON waitlist (lower(email))")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_waitlist_status_created ON waitlist (status, created_at)")
    conn.commit()
