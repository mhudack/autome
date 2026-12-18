"""
Migration 197: GLP-1 regimens and doses (HUD-140).

  glp1_regimens  one medicine at one dose on one schedule. A dose change is a
                 new row; the old one gets ended_on and is otherwise never
                 edited once it has doses (spec, decision 2). drug_id is a
                 catalog id (backend/services/glp1/catalog.py), checked in the
                 app; here it is held to the catalog's shape. At most one
                 open regimen per drug (and custom name) per person.
  glp1_doses     taken, late or missed. taken_at is NULL only when missed;
                 local_date is the day in the dose's own zone (tz), so a
                 viewer elsewhere sees the same day. client_id makes a
                 double tap one dose (security G7). dose_mg is a snapshot of
                 the regimen's.

Every row carries the owner's user_id (G1): both tables are in the SQL tool's
owned list, behind a reader policy that also needs the person's own
glp1.enabled to be true (hh_pref_on, G3); deleted and exported with the
account (account_data.BY_USER_ID). The bounds below are security G6's, and
the app enforces the same ones first (services/glp1/rules.py).
"""

MIGRATION_VERSION = 197

SITES = ("abdomen_left", "abdomen_right", "thigh_left", "thigh_right",
         "upper_arm_left", "upper_arm_right")


def _in(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


def migrate(conn) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS glp1_regimens (
            id                       SERIAL PRIMARY KEY,
            user_id                  INTEGER NOT NULL,
            drug_id                  TEXT NOT NULL CHECK (drug_id ~ '^[a-z0-9_]{{1,40}}$'),
            custom_name              TEXT CHECK (custom_name IS NULL OR char_length(custom_name) BETWEEN 1 AND 80),
            compounded               BOOLEAN NOT NULL DEFAULT FALSE,
            route                    TEXT NOT NULL CHECK (route IN ('injection', 'oral')),
            dose_mg                  NUMERIC(10, 4) NOT NULL CHECK (dose_mg > 0 AND dose_mg <= 100),
            entered_units            NUMERIC(10, 3) CHECK (entered_units IS NULL OR (entered_units > 0 AND entered_units <= 100)),
            concentration_mg_per_ml  NUMERIC(10, 4) CHECK (concentration_mg_per_ml IS NULL
                                                           OR (concentration_mg_per_ml > 0 AND concentration_mg_per_ml <= 100)),
            schedule                 TEXT NOT NULL CHECK (schedule IN ('weekly', 'daily', 'every_n_days')),
            interval_days            SMALLINT CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 30),
            weekday                  SMALLINT CHECK (weekday IS NULL OR weekday BETWEEN 0 AND 6),
            started_on               DATE NOT NULL CHECK (started_on >= DATE '2000-01-01'),
            ended_on                 DATE,
            created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK ((entered_units IS NULL) = (concentration_mg_per_ml IS NULL)),
            CHECK (entered_units IS NULL OR route = 'injection'),
            CHECK (schedule <> 'weekly' OR weekday IS NOT NULL),
            CHECK (schedule <> 'every_n_days' OR interval_days IS NOT NULL),
            CHECK (ended_on IS NULL OR ended_on >= started_on)
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_glp1_regimens_one_open "
                 "ON glp1_regimens (user_id, drug_id, COALESCE(lower(custom_name), '')) "
                 "WHERE ended_on IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_glp1_regimens_user ON glp1_regimens (user_id, started_on)")
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS glp1_doses (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            client_id   UUID NOT NULL,
            regimen_id  INTEGER NOT NULL REFERENCES glp1_regimens(id) ON DELETE CASCADE,
            status      TEXT NOT NULL CHECK (status IN ('taken', 'late', 'missed')),
            taken_at    TIMESTAMPTZ,
            tz          TEXT NOT NULL CHECK (char_length(tz) BETWEEN 1 AND 64),
            local_date  DATE NOT NULL CHECK (local_date >= DATE '2000-01-01'),
            dose_mg     NUMERIC(10, 4) NOT NULL CHECK (dose_mg > 0 AND dose_mg <= 100),
            site        TEXT CHECK (site IS NULL OR site IN ({_in(SITES)})),
            note        TEXT CHECK (note IS NULL OR char_length(note) <= 500),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK ((status = 'missed') = (taken_at IS NULL)),
            CHECK (status <> 'missed' OR site IS NULL),
            UNIQUE (user_id, client_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_glp1_doses_user_day ON glp1_doses (user_id, local_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_glp1_doses_regimen ON glp1_doses (regimen_id)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
