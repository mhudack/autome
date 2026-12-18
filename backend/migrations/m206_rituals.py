"""
Migration 206: the dev box's rituals, their runs, and the pause switches (HUD-241).

rituals       one row per ritual definition in the repo (rituals/<name>.toml), kept
            in step by the runner's PUT /api/agent/rituals. A ritual missing from
            a sync is retired (retired_at set), never deleted, so its runs
            keep their history. `paused` is the operator's (or the runner's,
            for the spend cap) and a sync never changes it, except that a
            ritual seen for the first time starts paused when its file says
            enabled_by_default = false. active_since is when the ritual last
            became due to run (created, resumed, un-retired); the missed-run
            check counts from it or from the last run, whichever is later.
            alert_missed_at / alert_failing_at hold the watchdog's open
            alerts: set when it alerts, cleared when the condition clears,
            so each condition alerts once per episode.
ritual_state  a single row (id = 1): pause_all, and when it was last lifted.
ritual_runs   one row per run: start, finish, duration, result, a one-line
            summary, where the log is, and the model cost. reserved_usd is
            the ritual's estimate, held against the day's spend cap while
            the run is unfinished, so two rituals starting together can't
            both pass the cap.
ritual_alerts one row per alert sent (not per deduplicated repeat): the
            hourly alert cap counts these.

Operator and agent infrastructure. No user_id and no personal data; not
readable through the SQL tool (dna_server._SQL_DENIED_TABLES) and listed
NOT_PERSONAL in services/account_data.py, as agent_enrollments is.
"""

MIGRATION_VERSION = 206

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rituals (
            name TEXT PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9-]{0,62}$'),
            owner TEXT NOT NULL,
            schedule TEXT NOT NULL,
            purpose TEXT NOT NULL DEFAULT '',
            issue TEXT,
            timeout_s INTEGER NOT NULL CHECK (timeout_s > 0),
            calls_model BOOLEAN NOT NULL DEFAULT false,
            model TEXT,
            est_cost_per_run_usd NUMERIC(12, 4) NOT NULL DEFAULT 0 CHECK (est_cost_per_run_usd >= 0),
            runs_per_day NUMERIC(12, 4) NOT NULL DEFAULT 0 CHECK (runs_per_day >= 0),
            enabled_by_default BOOLEAN NOT NULL DEFAULT true,
            paused BOOLEAN NOT NULL DEFAULT false,
            paused_reason TEXT,
            paused_by TEXT CHECK (paused_by IN ('operator', 'runner', 'default')),
            paused_at TIMESTAMPTZ,
            retired_at TIMESTAMPTZ,
            active_since TIMESTAMPTZ NOT NULL DEFAULT now(),
            alert_missed_at TIMESTAMPTZ,
            alert_failing_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ritual_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            pause_all BOOLEAN NOT NULL DEFAULT false,
            resumed_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("INSERT INTO ritual_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ritual_runs (
            id BIGSERIAL PRIMARY KEY,
            ritual_name TEXT NOT NULL REFERENCES rituals (name) ON DELETE CASCADE,
            started_at TIMESTAMPTZ NOT NULL,
            finished_at TIMESTAMPTZ,
            duration_s DOUBLE PRECISION CHECK (duration_s >= 0),
            result TEXT CHECK (result IN ('ok', 'found_work', 'skipped', 'failed', 'timed_out')),
            summary TEXT CHECK (length(summary) <= 500),
            log_ref TEXT CHECK (length(log_ref) <= 200),
            model_cost_usd NUMERIC(12, 4) CHECK (model_cost_usd >= 0),
            reserved_usd NUMERIC(12, 4) CHECK (reserved_usd >= 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ritual_runs_ritual_started "
                 "ON ritual_runs (ritual_name, started_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ritual_runs_started ON ritual_runs (started_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ritual_alerts (
            id BIGSERIAL PRIMARY KEY,
            ritual_name TEXT NOT NULL CHECK (length(ritual_name) <= 63),
            kind TEXT NOT NULL CHECK (length(kind) <= 20),
            hour_key TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (ritual_name, kind, hour_key)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ritual_alerts_created ON ritual_alerts (created_at)")
    conn.commit()
    print("  rituals, ritual_state, ritual_runs, ritual_alerts ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
