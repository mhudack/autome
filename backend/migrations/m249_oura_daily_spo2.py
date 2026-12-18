"""
Migration 249: Oura's daily blood oxygen (SpO2) and breathing disturbances.

  oura_daily_spo2  one row per night Oura publishes in its `daily_spo2`
                   collection: the day it belongs to, overnight mean peripheral
                   blood oxygen saturation (`spo2_average`, %), and Oura's
                   proprietary `breathing_disturbance_index` (unitless 0–100
                   index derived from detected SpO2 drops; not clinical AHI).
                   Either metric may be NULL when Oura only reports the other;
                   rows where both are missing or implausible are skipped at
                   sync time.

The sync (pipeline/oura_client.py) fills it, history included, and webhooks
keep it fresh (`daily_spo2` in backend/services/oura_webhooks.py).

Keyed on (user_id, id), matching m248 (`oura_vo2_max`): each person's rows are
isolated even if two people ever shared a document id, and no raw payload is
retained.

Per person: carries the owner's user_id, is in the SQL tool's
`_SQL_OWNED_TABLES` (own rows only), is deleted and exported with the account
(account_data.BY_USER_ID), and is emptied by an Oura disconnect.
"""

MIGRATION_VERSION = 249


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_daily_spo2 (
            user_id                      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id                           TEXT NOT NULL,
            day                          TEXT NOT NULL,
            spo2_average                 REAL,
            breathing_disturbance_index  REAL,
            PRIMARY KEY (user_id, id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_oura_daily_spo2_user_day
            ON oura_daily_spo2 (user_id, day)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
