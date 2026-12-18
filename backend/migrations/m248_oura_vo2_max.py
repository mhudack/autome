"""
Migration 248 (HUD-489): Oura's VO2 max estimates.

  oura_vo2_max  one row per estimate Oura publishes in its `vO2_max`
                collection: the day it belongs to, the value in mL/kg/min and
                when Oura created it. Oura gives each a document id, so a
                re-sync replaces the row rather than adding one.

The sync (pipeline/oura_client.py) fills it, history included. The vitals
summary quotes it ahead of Apple Health's figure
(backend/services/apple_health.py, PRIMARY_ORDER).

Keyed on (user_id, id), not id alone as the older Oura tables are: there, a
document id two people shared would leave the second person's row unstored
(their upsert only updates a row that is its own person's). Here each
person's rows are their own whatever the id.

Per person: carries the owner's user_id, is in the SQL tool's
`_SQL_OWNED_TABLES` (own rows only), is deleted and exported with the account
(account_data.BY_USER_ID) and is emptied by an Oura disconnect.

HUD-489 claimed m248.
"""

MIGRATION_VERSION = 248


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_vo2_max (
            user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id         TEXT NOT NULL,
            day        TEXT NOT NULL,
            vo2_max    REAL NOT NULL,
            timestamp  TEXT,
            PRIMARY KEY (user_id, id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_oura_vo2_max_user_day
            ON oura_vo2_max (user_id, day)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
