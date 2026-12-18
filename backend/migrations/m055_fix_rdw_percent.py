"""
Migration 055: correct RDW unit '%%' -> '%' (#67 follow-up).

m054 wrote the RDW canonical unit as a literal '%', which ConnectionWrapper
escapes to '%%' and stored verbatim. m054's source now uses chr(37) so fresh
DBs are correct; this fixes any row already written as '%%' on existing DBs.
chr(37) is used throughout to avoid the same %-escaping pitfall.
"""

MIGRATION_VERSION = 55


def migrate(conn) -> None:
    conn.execute(
        "UPDATE blood_test_results SET unit = chr(37) "
        "WHERE unit = chr(37) || chr(37)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
