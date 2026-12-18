"""
Migration 266: the Daily Brief records what it was about (HUD-548).

Adds `focus` to `life_narrative` and `life_narrative_history`: JSON text of
the life-domain slugs and opaque `life:<hex>` finding keys a brief was built
around. The next generation reads the last few to rotate the lead domain, so
the brief stops retelling the same storyline every morning.

Slugs and hashes only, never finding text, so the column carries nothing the
APOE disclosure gate would need to filter. Existing rows read as NULL, which
means "no recorded focus" and puts no domain on cooldown.
"""

MIGRATION_VERSION = 266


def _is_sqlite(conn) -> bool:
    mod = type(conn).__module__
    if "sqlite3" in mod:
        return True
    raw = getattr(conn, "_conn", None)
    return raw is not None and "sqlite3" in type(raw).__module__


def migrate(conn) -> None:
    sqlite = _is_sqlite(conn)
    if not sqlite:
        conn.execute("SET LOCAL lock_timeout = '10s'")
    for table in ("life_narrative", "life_narrative_history"):
        if sqlite:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if "focus" not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN focus TEXT")
        else:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS focus TEXT")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
