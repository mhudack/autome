"""
Migration 066: Reserved historical HR-zone calibration slot (no-op on fresh installs).
"""

MIGRATION_VERSION = 66


def migrate(conn) -> None:
    print(f"  Migration {MIGRATION_VERSION} complete (no-op)")
