"""pgs_catalog_scores.trait_description: the ontology definition of each
score's primary trait, which the catalog import used to drop. The polygenic
risk page shows it under the trait name.

Backfilled from the vendored snapshot by pgs_id. Only the description is
written, so a newer catalog pull already stored on this database keeps the
rest of its rows. The next pull fills it through store_pull.
"""

MIGRATION_VERSION = 141


def migrate(conn) -> None:
    conn.execute("ALTER TABLE pgs_catalog_scores ADD COLUMN IF NOT EXISTS trait_description TEXT")
    conn.commit()

    from backend.services import pgs_catalog as C
    try:
        snap = C.load_snapshot()
    except FileNotFoundError:
        print("  no vendored catalog snapshot; descriptions fill on the next pull")
        return
    traits_by_id = {t["id"]: t for t in snap["traits"]}
    pairs = []
    for s in snap["scores"]:
        text = C.trait_description(s, traits_by_id)
        if text:
            pairs.append((s["id"], text))
    pg_cur = getattr(conn, "_cursor", None)
    if pairs and pg_cur is not None and any("psycopg2" in c.__module__ for c in type(pg_cur).__mro__):
        from psycopg2.extras import execute_values
        execute_values(
            pg_cur,
            "UPDATE pgs_catalog_scores AS s SET trait_description = v.d "
            "FROM (VALUES %s) AS v(id, d) "
            "WHERE s.pgs_id = v.id AND s.trait_description IS DISTINCT FROM v.d",
            pairs,
            page_size=1000,
        )
    else:
        for pgs_id, text in pairs:
            conn.execute("UPDATE pgs_catalog_scores SET trait_description = ? WHERE pgs_id = ?", [text, pgs_id])
    n = len(pairs)
    conn.commit()
    print(f"  trait descriptions for {n} scores")
    print(f"  Migration {MIGRATION_VERSION} complete")
