"""
Migration 170: APOE disclosure preference slot.

`genome.apoe_disclosure` in user_preferences defaults to "ask" (hidden until a
user explicitly chooses "show" or "hide"). Reserved historical migration slot.
"""

MIGRATION_VERSION = 170


def migrate(conn) -> None:
    print(f"  Migration {MIGRATION_VERSION} complete (no-op)")
