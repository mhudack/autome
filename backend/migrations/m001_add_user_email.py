"""
Migration 001: Add user_email columns to all data tables for multi-user support.

This migration:
1. Adds user_email column to all user-specific data tables
2. Recreates oauth_tokens table with user_email
3. Creates upload_jobs table for tracking async uploads
4. Adds necessary indexes

It was written for the SQLite database this one was migrated from, and only
SQLite can run it (sqlite_master, PRAGMA table_info). On Postgres it does
nothing: the migrated database recorded version 1 long ago, and on an empty
one backend/database.py's schema already creates everything above. Until
HUD-72 it failed on every fresh Postgres boot instead.
"""

import sqlite3
from typing import Callable


MIGRATION_VERSION = 1


def check_column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Check if a column exists in a table."""
    cursor = conn.execute(f"PRAGMA table_info({table})")
    columns = [row[1] for row in cursor.fetchall()]
    return column in columns


def check_table_exists(conn: sqlite3.Connection, table: str) -> bool:
    """Check if a table exists."""
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (table,)
    )
    return cursor.fetchone() is not None


def migrate(conn: sqlite3.Connection) -> None:
    """Run the migration."""
    if not isinstance(conn, sqlite3.Connection):
        print("  SQLite-only; nothing to do on Postgres")
        return

    # List of tables that need user_email column
    user_data_tables = [
        'variants',
        'blood_test_reports',
        'strong_workouts',
        'strong_sets',
        'oura_daily_sleep',
        'oura_daily_activity',
        'oura_daily_readiness',
        'oura_heart_rate',
        'oura_sleep_sessions',
        'oura_workouts',
        'oura_sync_state',
        'withings_measurements',
        'withings_blood_pressure',
        'withings_sleep',
        'withings_sync_state',
    ]

    # Add user_email to each table if it doesn't exist
    for table in user_data_tables:
        if check_table_exists(conn, table) and not check_column_exists(conn, table, 'user_email'):
            print(f"  Adding user_email to {table}")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN user_email TEXT NOT NULL DEFAULT ''")
            # Create index for user filtering
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_user ON {table}(user_email)")

    # Recreate oauth_tokens with user_email support
    if check_table_exists(conn, 'oauth_tokens'):
        # Check if it already has user_email
        if not check_column_exists(conn, 'oauth_tokens', 'user_email'):
            print("  Migrating oauth_tokens table")
            # Create new table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oauth_tokens_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_email TEXT NOT NULL DEFAULT '',
                    service TEXT NOT NULL,
                    access_token TEXT NOT NULL,
                    refresh_token TEXT,
                    token_type TEXT DEFAULT 'Bearer',
                    expires_at TEXT,
                    scope TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_email, service)
                )
            """)
            # Copy existing data (with empty user_email - will need to be reconfigured)
            conn.execute("""
                INSERT INTO oauth_tokens_new (user_email, service, access_token, refresh_token,
                                              token_type, expires_at, scope, created_at, updated_at)
                SELECT '', service, access_token, refresh_token, token_type, expires_at, scope,
                       created_at, updated_at
                FROM oauth_tokens
            """)
            # Drop old and rename new
            conn.execute("DROP TABLE oauth_tokens")
            conn.execute("ALTER TABLE oauth_tokens_new RENAME TO oauth_tokens")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_tokens_user ON oauth_tokens(user_email, service)")

    # Create upload_jobs table for async processing
    print("  Creating upload_jobs table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS upload_jobs (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            job_type TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            filename TEXT NOT NULL,
            file_path TEXT,
            progress_current INTEGER DEFAULT 0,
            progress_total INTEGER DEFAULT 0,
            error_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_user ON upload_jobs(user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON upload_jobs(status)")

    # Add user_email to oauth_states if table exists
    if check_table_exists(conn, 'oauth_states') and not check_column_exists(conn, 'oauth_states', 'user_email'):
        print("  Adding user_email to oauth_states")
        conn.execute("ALTER TABLE oauth_states ADD COLUMN user_email TEXT NOT NULL DEFAULT ''")

    # Add biomarker_category to blood_test_results if missing
    if check_table_exists(conn, 'blood_test_results') and not check_column_exists(conn, 'blood_test_results', 'biomarker_category'):
        print("  Adding biomarker_category to blood_test_results")
        conn.execute("ALTER TABLE blood_test_results ADD COLUMN biomarker_category TEXT")

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
