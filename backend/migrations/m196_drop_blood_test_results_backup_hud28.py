"""
Migration 196: drop the HUD-28 backup copy of blood_test_results (HUD-77).

scripts/post-deploy-hud-28.sh --apply snapshotted blood_test_results into
blood_test_results_backup_hud28 before it re-resolved, reconverted and
re-flagged rows. That copy has no user_id and no RLS, and it sits outside
account deletion and export, so it lives only until the results are checked.
HUD-28's post-deploy checked them on Oct 10, 2026.

IF EXISTS: a fresh database never had the table, since a script made it,
not a migration.
"""

MIGRATION_VERSION = 196


def migrate(conn) -> None:
    conn.execute("DROP TABLE IF EXISTS blood_test_results_backup_hud28")
