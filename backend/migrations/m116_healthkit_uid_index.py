"""
Migration 116: the index m115 thought it made.

m115 ran, printed "complete", and created nothing. It asked for:

    CREATE UNIQUE INDEX IF NOT EXISTS idx_manual_workouts_external_uid
    ON manual_workouts (user_id, source, external_uid) WHERE external_uid IS NOT NULL

and an index of that name already existed — on `external_id`, the integer
column, put there by an earlier rebuild. `CREATE INDEX IF NOT EXISTS` matches
on the NAME and nothing else. It saw the name was taken, declined to act, and
reported success.

So every HealthKit workout upload failed with

    InvalidColumnReference: there is no unique or exclusion constraint
    matching the ON CONFLICT specification

and the app, which treated a non-OK response as "nothing to say", swallowed it.
No workouts, no error, no clue.

Two things this migration is careful about, both learned from that:

  * The name is distinct and describes the column it is actually on, so it
    cannot collide with the one that misled m115.
  * It VERIFIES. `IF NOT EXISTS` promises a name, not a definition, so the
    only way to know an index is the one you asked for is to read it back and
    fail loudly if it is not.

The old index keeps its misleading name. It is the identity index for the Oura
and Strong imports and renaming it is a lock and a risk for a cosmetic gain.
"""

MIGRATION_VERSION = 116

INDEX = "idx_manual_workouts_hk_uid"


def migrate(conn) -> None:
    conn.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS {INDEX}
        ON manual_workouts (user_id, source, external_uid)
        WHERE external_uid IS NOT NULL
    """)
    conn.commit()

    # Read it back. A migration that cannot tell whether it worked is how the
    # last one shipped a broken endpoint.
    row = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'manual_workouts' "
        "AND indexname = %s", (INDEX,)).fetchone()
    if not row:
        raise RuntimeError(f"{INDEX} was not created")

    definition = row["indexdef"]
    for needed in ("UNIQUE", "external_uid", "user_id", "source"):
        if needed not in definition:
            raise RuntimeError(
                f"{INDEX} exists but is not what was asked for: {definition}")
    if "external_id" in definition.replace("external_uid", ""):
        raise RuntimeError(
            f"{INDEX} is on external_id, not external_uid: {definition}")

    print(f"  {INDEX} verified: {definition}")
    print(f"  Migration {MIGRATION_VERSION} complete")
