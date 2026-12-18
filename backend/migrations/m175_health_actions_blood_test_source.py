"""
Migration 175: health actions from flagged blood results (HUD-81).

health_actions.source gains 'blood_test': an action raised by a blood result
the lab flagged critical or abnormal without a direction (flag 'A'), written
by services/blood_flag_actions.py at upload. Until now the CHECK allowed only
'insight' and 'manual'.

This revision changes only the schema.
"""

# Numbered after the claimed ranges: HUD-55 holds m167–m169 and HUD-34/66/78
# hold m170–m174 (Oct 10). HUD-81 claims m175.
MIGRATION_VERSION = 175


def migrate(conn) -> None:
    conn.execute("ALTER TABLE health_actions DROP CONSTRAINT IF EXISTS health_actions_source_check")
    conn.execute("""
        ALTER TABLE health_actions ADD CONSTRAINT health_actions_source_check
        CHECK (source IN ('insight', 'manual', 'blood_test'))
    """)
    # The DROP relies on Postgres's name for m077's inline CHECK. If an older
    # CHECK on source survived under another name, every 'blood_test' insert
    # would fail quietly at upload (only the exception type is logged), so
    # fail here, loudly, instead.
    others = conn.execute("""
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'health_actions'::regclass AND contype = 'c'
          AND conname <> 'health_actions_source_check'
          AND position('source' in pg_get_constraintdef(oid)) > 0
    """).fetchall()
    if others:
        raise RuntimeError(f"health_actions has another CHECK on source: {[r['conname'] for r in others]}")
    conn.commit()
