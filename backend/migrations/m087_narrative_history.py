"""
Migration 087: the narrative remembers what it said last time.

Every generation starts from nothing, so the story can only ever describe a
moment. It cannot say "you are still in the stretch you were in last week", or
"the lipid retest I flagged has happened", or "this is the third time the
evening routine has gone" — and those are the observations that make a thing
worth reading regularly rather than once.

Keeping the old ones costs almost nothing (a few KB a run) and turns a
snapshot into a record. The previous narrative is passed into the next
generation so it can write continuity, and the history is there for a "what
changed" view later.
"""

# 86 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 87


def migrate(conn) -> None:
    print("  Creating life_narrative_history...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS life_narrative_history (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            content TEXT NOT NULL,
            generated_at TIMESTAMP NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_life_narrative_history_user
        ON life_narrative_history (user_email, generated_at DESC)
    """)

    # Don't lose the one that's already there.
    conn.execute("""
        INSERT INTO life_narrative_history (user_email, content, generated_at)
        SELECT user_email, content, generated_at FROM life_narrative
        WHERE NOT EXISTS (
            SELECT 1 FROM life_narrative_history h
            WHERE h.user_email = life_narrative.user_email
              AND h.generated_at = life_narrative.generated_at
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
