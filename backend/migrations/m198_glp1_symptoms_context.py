"""
Migration 198: GLP-1 side effects and medical context (HUD-140).

  glp1_symptoms  one row per person, day and symptom, severity 0-3 (none,
                 mild, moderate, severe); saving again overwrites it. The
                 symptoms are the physician's seven plus abdominal_pain and
                 cannot_keep_fluids_down, which drive the static prompts A
                 and B (services/glp1/rules.py; test_glp1_rules pins that
                 the two lists agree).
  glp1_context   what changes a prompt: `insulin_or_sulfonylurea` and a
                 `procedure` with sedation on event_date. Turning a switch
                 off DELETES its row, and a procedure's row is deleted once
                 its date has passed (privacy counsel). There is no
                 pregnancy kind and no "off" row: nothing is kept about a
                 switch that is off.

Both carry the owner's user_id and sit behind the same reader policy as
m197's tables (owned, and glp1.enabled true).
"""

MIGRATION_VERSION = 198

SYMPTOMS = ("nausea", "vomiting", "diarrhea", "constipation", "heartburn", "fatigue", "headache",
            "abdominal_pain", "cannot_keep_fluids_down")


def migrate(conn) -> None:
    listed = ", ".join(f"'{s}'" for s in SYMPTOMS)
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS glp1_symptoms (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            local_date  DATE NOT NULL CHECK (local_date >= DATE '2000-01-01'),
            symptom     TEXT NOT NULL CHECK (symptom IN ({listed})),
            severity    SMALLINT NOT NULL CHECK (severity BETWEEN 0 AND 3),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, local_date, symptom)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS glp1_context (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            kind        TEXT NOT NULL CHECK (kind IN ('insulin_or_sulfonylurea', 'procedure')),
            event_date  DATE,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK ((kind = 'procedure') = (event_date IS NOT NULL)),
            UNIQUE (user_id, kind)
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
