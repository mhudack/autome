"""
Migration 015: Add chat conversation persistence.

Adds:
- chat_conversations table for storing conversation metadata
- chat_messages table for storing individual messages
"""

MIGRATION_VERSION = 15


def migrate(conn) -> None:
    """Run the migration."""

    print("  Creating chat_conversations table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_conversations (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            title TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_conv_user ON chat_conversations(user_email, updated_at DESC)")
    conn.commit()

    print("  Creating chat_messages table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id SERIAL PRIMARY KEY,
            conversation_id INTEGER NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_msg_conv ON chat_messages(conversation_id)")
    conn.commit()

    print(f"  Migration {MIGRATION_VERSION} complete")
