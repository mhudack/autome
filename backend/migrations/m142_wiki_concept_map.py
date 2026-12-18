"""
Migration 142: wiki_concept_map — how the wiki's concepts relate by meaning.

Links say which concepts were written down together. They can't say that
`church` belongs under `religion`: those two pages exist and link to nothing.
This table holds that layer, one row per concept the user has placed:

- `parent`  — the concept it's grouped under (church → religion). A concept
  with children and no parent is a top-level theme. A parent needn't have a
  page; "Selling Morse" can be a group with no page of its own.
- `same_as` — fold this concept into another (`runination` → `rumination`,
  `carl` → `carl rivera`) when there's no page to hang a wiki alias on.
- `hidden`  — not a concept at all (weekday names, scratch links).

Concepts are keyed lower-case, matching how wikilinks resolve. `label` keeps
the casing a group was given when it has no page to take a title from.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 142


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_concept_map (
            user_id INTEGER NOT NULL,
            concept TEXT NOT NULL,
            label TEXT,
            parent TEXT,
            same_as TEXT,
            hidden BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, concept)
        )
    """)
    conn.commit()
    print("  wiki_concept_map ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
