"""
Migration 026: Split `supplements` into definitions + periods.

A user who takes NAC, stops, and starts again currently has two rows in
`supplements`. The wiki resolver collapses these by name, but the data
model itself still treats them as separate things. This migration adds:

  * supplement_definitions — one canonical entity per (user, name)
  * supplement_periods     — one row per dosing window, FK back to def

Existing `supplements` rows are grouped by lower(name) per user, one
definition created per group, one period created per existing row. The
old `supplements` table is left in place as a safety net (column
`migrated_to_definition_id` records the new mapping).
"""

MIGRATION_VERSION = 26


def migrate(conn) -> None:
    print("  Creating supplement_definitions table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS supplement_definitions (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            name TEXT NOT NULL,
            category TEXT,
            info_url TEXT,
            image_url TEXT,
            notes TEXT,
            position INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
            archived_at TIMESTAMP,
            UNIQUE (user_email, name)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_supdef_user ON supplement_definitions (user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_supdef_user_name ON supplement_definitions (user_email, lower(name))")

    print("  Creating supplement_periods table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS supplement_periods (
            id SERIAL PRIMARY KEY,
            definition_id INTEGER NOT NULL REFERENCES supplement_definitions(id) ON DELETE CASCADE,
            brand TEXT,
            morning_dose TEXT,
            evening_dose TEXT,
            notes TEXT,
            start_date DATE,
            end_date DATE,                  -- NULL = currently active
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_supperiod_def ON supplement_periods (definition_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_supperiod_active ON supplement_periods (definition_id) WHERE end_date IS NULL")

    print("  Adding migration sentinel to supplements")
    conn.execute("""
        ALTER TABLE supplements
        ADD COLUMN IF NOT EXISTS migrated_to_definition_id INTEGER REFERENCES supplement_definitions(id) ON DELETE SET NULL
    """)

    print("  Loading un-migrated supplements rows")
    cursor = conn.execute("""
        SELECT id, user_email, name, brand, morning_dose, evening_dose, category,
               info_url, image_url, notes, start_date, end_date, position,
               created_at, archived_at
        FROM supplements
        WHERE migrated_to_definition_id IS NULL
        ORDER BY user_email, lower(name), id
    """)
    rows = cursor.fetchall()
    print(f"  Found {len(rows)} supplements rows to migrate")

    # Walk groups by (user_email, lower(name)).
    seen_def: dict[tuple[str, str], int] = {}
    moved = 0
    for r in rows:
        key = (r["user_email"], (r["name"] or "").strip().lower())
        if not key[1]:
            continue  # skip blank-name rows
        def_id = seen_def.get(key)

        if def_id is None:
            # Pick the canonical name as the most recent capitalisation of
            # this name across the user's rows.
            cursor = conn.execute(
                """
                SELECT name FROM supplements
                WHERE user_email = %s AND lower(name) = %s
                ORDER BY id DESC LIMIT 1
                """,
                (r["user_email"], key[1]),
            )
            canonical_name = cursor.fetchone()["name"]

            # Pick the latest non-null value for each canonical field.
            cursor = conn.execute(
                """
                SELECT
                    (ARRAY_AGG(category ORDER BY id DESC) FILTER (WHERE category IS NOT NULL))[1] AS category,
                    (ARRAY_AGG(info_url ORDER BY id DESC) FILTER (WHERE info_url IS NOT NULL))[1] AS info_url,
                    (ARRAY_AGG(image_url ORDER BY id DESC) FILTER (WHERE image_url IS NOT NULL))[1] AS image_url,
                    MIN(position) AS position,
                    MIN(created_at) AS created_at,
                    BOOL_AND(archived_at IS NOT NULL) AS all_archived
                FROM supplements
                WHERE user_email = %s AND lower(name) = %s
                """,
                (r["user_email"], key[1]),
            )
            agg = cursor.fetchone()

            cursor = conn.execute(
                """
                INSERT INTO supplement_definitions
                    (user_email, name, category, info_url, image_url, position,
                     created_at, archived_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_email, name) DO UPDATE SET name = EXCLUDED.name
                RETURNING id
                """,
                (
                    r["user_email"], canonical_name,
                    agg["category"], agg["info_url"], agg["image_url"],
                    agg["position"] or 0,
                    agg["created_at"],
                    # Mark the definition archived only if every period row was archived.
                    None if not agg["all_archived"] else agg["created_at"],
                ),
            )
            def_id = cursor.fetchone()["id"]
            seen_def[key] = def_id

        # Create one period for this row.
        conn.execute(
            """
            INSERT INTO supplement_periods
                (definition_id, brand, morning_dose, evening_dose, notes,
                 start_date, end_date, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                def_id, r["brand"],
                r["morning_dose"], r["evening_dose"],
                r["notes"], r["start_date"], r["end_date"],
                r["created_at"],
            ),
        )
        conn.execute(
            "UPDATE supplements SET migrated_to_definition_id = %s WHERE id = %s",
            (def_id, r["id"]),
        )
        moved += 1

    conn.commit()
    print(f"  Migrated {moved} period(s) into {len(seen_def)} definition(s)")
    print(f"  Migration {MIGRATION_VERSION} complete")
