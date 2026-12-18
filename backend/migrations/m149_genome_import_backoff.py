"""
Migration 149: genome_connections.import_failures / import_failed_at.

A ready genome whose import failed was retried on every status read — the
page polls, webhooks arrive — so on Oct 9 2026 one bad staging bundle was
downloaded and rejected seven times in three minutes. With a real genome
that's gigabytes each time. These record the failures so automatic retries
back off (1h, 6h, 24h); the Import button still retries at once.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 149


def migrate(conn) -> None:
    conn.execute("ALTER TABLE genome_connections ADD COLUMN IF NOT EXISTS import_failures INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE genome_connections ADD COLUMN IF NOT EXISTS import_failed_at TIMESTAMPTZ")
