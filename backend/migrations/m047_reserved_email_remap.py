"""
Migration 047: Reserved historical data-migration slot (no-op on fresh installs).
"""

MIGRATION_VERSION = 47


def migrate(conn) -> None:
    print(f"  Migration {MIGRATION_VERSION} complete (no-op)")
