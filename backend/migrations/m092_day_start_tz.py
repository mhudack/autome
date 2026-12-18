"""
Migration 092: a day can begin in one timezone and end in another.

The app uses "destination wins after arrival": an event is filed under the zone
in effect at that moment, so on a London→New York day, breakfast at 08:30 BST
and dinner at 19:00 EDT both land on the same date — which is how the day is
lived and how he'd describe it.

The consequence is that a travel day's UTC window is bounded by a different
zone at each end: midnight where he woke, to midnight where he slept. A
westbound day really is 29 hours and an eastbound one really is 19. So the
day needs to record both ends, not one `primary_tz`.

`primary_tz` keeps its name and becomes the zone at the END of the day —
where he ended up — because that is what "today" should mean while the day is
still running, and what tomorrow starts from. `start_tz` is the new column.
"""

# 91 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 92


def migrate(conn) -> None:
    print("  Adding location_days.start_tz...")
    conn.execute("ALTER TABLE location_days ADD COLUMN IF NOT EXISTS start_tz TEXT")
    # Existing rows never crossed a zone (they are the 4 migrated legacy days
    # and anything rolled up under the old single-zone rule), so the day began
    # where it ended.
    conn.execute("UPDATE location_days SET start_tz = primary_tz WHERE start_tz IS NULL")
    conn.commit()
    n = conn.execute("SELECT COUNT(*) AS n FROM location_days").fetchone()
    print(f"  {n['n']} day(s) carry a start zone")
    print(f"  Migration {MIGRATION_VERSION} complete")
