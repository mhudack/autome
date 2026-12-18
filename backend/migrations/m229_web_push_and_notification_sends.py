"""
Migration 229: web push subscriptions, the notification ledger and the
person's reported time zone (HUD-320).

  web_push_subscriptions  one row per browser push subscription (RFC 8030):
                          the push service's endpoint URL and the browser's
                          encryption keys (p256dh, auth). The endpoint is
                          unique, and a row is never re-pointed to another
                          person (routers/push.py, the rule
                          push_device_tokens follows since tenancy audit
                          finding 12). Pruned when the push service answers
                          404 or 410 (services/webpush.py).

  notification_sends      the ledger of scheduled notifications: one row per
                          person, kind and local date. The run that INSERTs
                          the row is the only one that sends, so overlapping
                          cron runs and retries send once
                          (services/gratitude_prompts.py). `channels` records
                          where it went ("apns,web", "email", "none").

  user_time_zones         the IANA zone the person's browser or app last
                          reported (the X-Time-Zone header, utils/request_tz.py),
                          one row per person. Cron has no browser, so the
                          gratitude prompt reads the zone from here first, the
                          same priority today_for gives the header
                          (utils/day.py), and the page and the push agree on
                          "today" (services/time_zones.py).

All three carry the owner's user_id and go with the account
(account_data.BY_USER_ID). user_time_zones is the person's own data: exported,
and readable through the SQL tool under the per-person reader policy. Subscriptions are credentials (a way to put text on
someone's screen), so they are not exported and the SQL tool refuses them,
like push_device_tokens. The ledger is exported; the SQL tool refuses it too,
because a row says the gratitude journal was on even while it is off, which
would undo the hh_pref_on gate on gratitude_entries.
"""

MIGRATION_VERSION = 229


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS web_push_subscriptions (
            id               SERIAL PRIMARY KEY,
            user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            endpoint         TEXT NOT NULL UNIQUE CHECK (char_length(endpoint) <= 2048),
            p256dh           TEXT NOT NULL CHECK (char_length(p256dh) <= 128),
            auth             TEXT NOT NULL CHECK (char_length(auth) <= 64),
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_success_at  TIMESTAMPTZ,
            -- Consecutive failed sends; the row is pruned at
            -- webpush.MAX_FAILURES (a dead host fails forever, never 410s).
            failure_count    INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_web_push_subscriptions_user "
                 "ON web_push_subscriptions (user_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS notification_sends (
            user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind        TEXT NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,62}$'),
            local_date  DATE NOT NULL,
            channels    TEXT NOT NULL DEFAULT '',
            sent_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, kind, local_date)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_time_zones (
            user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            tz          TEXT NOT NULL CHECK (tz ~ '^[A-Za-z][A-Za-z0-9_+/-]{0,63}$'),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
