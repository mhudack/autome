"""
Migration 039: drop the orphan openai_response_id column.

Chat routed through OpenAI's Responses API used this column to thread
turns via previous_response_id. The chat router now talks to Claude
Code through the webui channel, so this column hasn't been read or
written since 6baffa9. Drop it.

No data loss concern — the column only held an OpenAI-side handle,
not user content.
"""

MIGRATION_VERSION = 39


def migrate(conn) -> None:
    print("  Dropping chat_conversations.openai_response_id")
    conn.execute("""
        ALTER TABLE chat_conversations
        DROP COLUMN IF EXISTS openai_response_id
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
