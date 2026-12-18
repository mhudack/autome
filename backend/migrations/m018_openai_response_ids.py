"""
Migration 018: Add OpenAI response ID to chat conversations.

Stores the latest OpenAI response ID per conversation for
previous_response_id threading in the Responses API.
"""

MIGRATION_VERSION = 18


def migrate(conn) -> None:
    """Run the migration."""

    print("  Adding openai_response_id column to chat_conversations")
    conn.execute("""
        ALTER TABLE chat_conversations
        ADD COLUMN IF NOT EXISTS openai_response_id TEXT
    """)
    conn.commit()

    print(f"  Migration {MIGRATION_VERSION} complete")
