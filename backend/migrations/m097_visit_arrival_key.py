"""
Migration 097: one visit row per arrival, not one per report.

CLVisit describes a dwell twice. The arrival comes first, with no departure;
the departure follows in a second callback carrying the same arrival date and
a coordinate iOS has since refined. LocationPlugin.swift says as much where
it queues them — "the departure arrives in a second callback later, and the
server upserts it onto this row... keyed on arrival server-side".

It was not keyed on arrival. The upsert in routers/location.py named the
conflict target (user_email, arrival_utc, lat, lon), and m091 built the
unique index to match. A refined coordinate is a different key, so the second
report missed the first row and inserted a new one. Every completed dwell has
been stored as a pair ever since: one row carrying the departure, and one
orphan that will never be closed, because the report that would have closed
it has already been written somewhere else.

A single visit may therefore have multiple rows.

The coordinate cannot be part of the key, because the whole point is that it
moves between the two reports. The arrival can: CLVisit timestamps an arrival
to the second, and two genuine dwells cannot begin at the same instant.
"""

# 96 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 97

# The row that survives each arrival: the completed report if there is one,
# then the most accurate, then the oldest. Deterministic, so the fold below
# and the delete after it pick the same winner.
_SURVIVOR = """
    SELECT DISTINCT ON (user_email, arrival_utc) id, user_email, arrival_utc
    FROM visits
    ORDER BY user_email, arrival_utc,
             (departure_utc IS NOT NULL) DESC,
             accuracy_m ASC NULLS LAST,
             id ASC
"""


def migrate(conn) -> None:
    before = conn.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"]

    # Each report knows something the other doesn't — the first may already
    # have been geocoded by a nightly pass, the second is the one holding the
    # departure. Fold both onto the survivor before anything is dropped.
    print("  Folding duplicate visit reports onto one row...")
    conn.execute(f"""
        WITH survivor AS ({_SURVIVOR}),
        merged AS (
            SELECT user_email, arrival_utc,
                   MAX(departure_utc) AS departure_utc,
                   MAX(resolved_place) AS resolved_place
            FROM visits
            GROUP BY user_email, arrival_utc
        )
        UPDATE visits v
        SET departure_utc = COALESCE(v.departure_utc, m.departure_utc),
            resolved_place = COALESCE(v.resolved_place, m.resolved_place)
        FROM survivor s, merged m
        WHERE v.id = s.id
          AND m.user_email = s.user_email
          AND m.arrival_utc = s.arrival_utc
    """)

    print("  Dropping the orphaned copies...")
    conn.execute(f"""
        WITH survivor AS ({_SURVIVOR})
        DELETE FROM visits v
        WHERE NOT EXISTS (SELECT 1 FROM survivor s WHERE s.id = v.id)
    """)

    # Same name m091 gave it: it is still the dedupe index, now on the key it
    # should always have used.
    print("  Rebuilding idx_visits_dedupe on (user_email, arrival_utc)...")
    conn.execute("DROP INDEX IF EXISTS idx_visits_dedupe")
    conn.execute("""
        CREATE UNIQUE INDEX idx_visits_dedupe
        ON visits (user_email, arrival_utc)
    """)
    conn.commit()

    after = conn.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"]
    still_open = conn.execute(
        "SELECT COUNT(*) AS n FROM visits WHERE departure_utc IS NULL"
    ).fetchone()["n"]
    print(f"  {before} visit row(s) -> {after}; {before - after} duplicate(s) removed")
    print(f"  {still_open} still open (a dwell in progress is one of these)")
    print(f"  Migration {MIGRATION_VERSION} complete")
