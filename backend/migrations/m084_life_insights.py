"""
Migration 084: life insights — the whole-record layer.

DNA insights answer "what do your genes say". This answers "what does
everything say" — genome, labs, biometrics, training, food, sleep, mood,
habits, imaging, history — and is framed around living better rather than
around organ systems.

Separate tables rather than a `scope` column on dna_insights: the two have
different domains, different evidence rules (a genetic insight cites rsids, a
life insight cites measurements and dates), and different regeneration
cadences. One table with a discriminator would have every query and every
prompt carrying an "and which kind is this" clause forever.

`evidence` is the honesty mechanism, mirroring the citations in dna_insights:
each insight must cite the data domains and the actual figures it reasoned
from, and anything citing a domain that wasn't in its context is dropped
rather than shown.
"""

# 83 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 84


def migrate(conn) -> None:
    print("  Creating life_insights...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS life_insights (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            domain TEXT NOT NULL,
            title TEXT NOT NULL,
            -- The one-line finding: what is true right now.
            verdict TEXT NOT NULL,
            confidence TEXT NOT NULL
                CHECK (confidence IN ('established', 'likely', 'preliminary')),
            -- How much of a life this could plausibly change, 'high' first.
            leverage TEXT NOT NULL DEFAULT 'normal'
                CHECK (leverage IN ('high', 'normal', 'low')),
            body TEXT NOT NULL,
            action TEXT,
            -- JSON array of {domain, detail} — the figures it reasoned from.
            evidence TEXT NOT NULL DEFAULT '[]',
            -- JSON array of DATA_REFS keys — where to go and look.
            data_refs TEXT NOT NULL DEFAULT '[]',
            rank REAL DEFAULT 0,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_life_insights_user
        ON life_insights(user_email, domain)
    """)

    print("  Creating life_insights_runs...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS life_insights_runs (
            user_email TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'none',
            progress INTEGER DEFAULT 0,
            progress_message TEXT,
            error_message TEXT,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
