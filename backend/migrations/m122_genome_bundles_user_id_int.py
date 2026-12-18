"""
Migration 122: genome_bundles.user_id becomes an integer like every other
owner column.

m121 declared it TEXT, copying the column type `variants` had in the
schema-init code — which is stale: m099/m103 made every `user_id` an
INTEGER on the live database. The MCP SQL tool scopes owned tables with an
integer literal, so the first read of genome_bundles through it failed with
"operator does not exist: text = integer". The loader's parameters coerce
either way, so no data is wrong; only the type was.
"""

MIGRATION_VERSION = 122


def migrate(conn) -> None:
    conn.execute("""
        ALTER TABLE genome_bundles
        ALTER COLUMN user_id TYPE INTEGER USING user_id::integer
    """)
    conn.commit()

    row = conn.execute("""
        SELECT data_type FROM information_schema.columns
        WHERE table_name = 'genome_bundles' AND column_name = 'user_id'
    """).fetchone()
    if not row or row["data_type"] != "integer":
        raise RuntimeError("genome_bundles.user_id is not integer")

    print("  genome_bundles.user_id is integer")
    print(f"  Migration {MIGRATION_VERSION} complete")
