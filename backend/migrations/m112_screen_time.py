"""
Migration 112: somewhere to put Screen Time.

Screen Time cannot be read. That is not an oversight to work around — it is
the designed behavior of the framework. `DeviceActivityReport` will render a
person's per-app usage on their own screen, but the extension that draws it
runs in a sandbox that blocks network access and blocks moving the content out
of the extension's address space. Nothing accurate ever leaves the phone.

What CAN leave is `DeviceActivityMonitor`, a different extension that is not
sandboxed that way. It gets a callback when usage crosses a threshold you
registered in advance. So the shape of the data is fixed by the API:

    not  "Instagram: 2h 14m"
    but  "Instagram passed 2h at 21:04"

Which makes every number here a LOWER BOUND, and the schema says so in the
column name rather than in a comment somebody has to find. `threshold_minutes`
is the bound that was crossed; the day's usage for a target is the largest
bound it crossed, and the real figure is somewhere between that and the next
rung of the ladder.

Two tables:

  screen_time_targets    what is being watched. Apps arrive as opaque
                         ApplicationTokens — the framework will not tell you
                         the bundle id or even the app's name, only render it
                         on-device — so the label is whatever the phone was
                         able to show when it was picked, and `token_ref` is
                         a stable local handle rather than anything meaningful.

  screen_time_crossings  one row per threshold crossed per day. Idempotent on
                         (user_id, day, target_key, threshold_minutes) because
                         the phone re-uploads anything it has not had
                         acknowledged, and a monitor extension that is killed
                         mid-write will simply send it again.

`day` is the calendar day in the zone the schedule started in — DeviceActivity
accumulates against the schedule's time zone, which is the same rule the rest
of this app now follows (see backend/utils/day.py).
"""

MIGRATION_VERSION = 112


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS screen_time_targets (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            target_key  TEXT NOT NULL,
            label       TEXT NOT NULL,
            kind        TEXT NOT NULL DEFAULT 'application',
            token_ref   TEXT,
            active      BOOLEAN NOT NULL DEFAULT TRUE,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_screen_time_targets_identity
        ON screen_time_targets (user_id, target_key)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS screen_time_crossings (
            id                SERIAL PRIMARY KEY,
            user_id           INTEGER NOT NULL,
            day               DATE NOT NULL,
            target_key        TEXT NOT NULL,
            threshold_minutes INTEGER NOT NULL,
            crossed_at        TIMESTAMP,
            device            TEXT,
            created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # The phone resends anything it hasn't had acknowledged, so identity has
    # to absorb a repeat rather than stack another row on the same rung.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_screen_time_crossings_identity
        ON screen_time_crossings (user_id, day, target_key, threshold_minutes)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_screen_time_crossings_day
        ON screen_time_crossings (user_id, day DESC)
    """)
    conn.commit()

    targets = conn.execute("SELECT COUNT(*) AS n FROM screen_time_targets").fetchone()["n"]
    crossings = conn.execute("SELECT COUNT(*) AS n FROM screen_time_crossings").fetchone()["n"]
    print(f"  screen_time_targets ready ({targets} rows)")
    print(f"  screen_time_crossings ready ({crossings} rows)")
    print(f"  Migration {MIGRATION_VERSION} complete")
