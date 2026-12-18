"""
Migration 065: Reserved historical HR-zone cleanup slot (no-op on fresh installs).
"""

MIGRATION_VERSION = 65


def migrate(conn) -> None:
    print(f"  Migration {MIGRATION_VERSION} complete (no-op)")
