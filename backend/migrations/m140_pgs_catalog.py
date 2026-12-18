"""PGS Catalog as a table, the rule-selected panel, and the columns the
expanded panel needs on prs_scores.

pgs_catalog_scores  one row per catalog score from a dated pull
pgs_catalog_pulls   which pulls were stored (snapshot sha, rule version)
pgs_overrides       forced includes / excludes; seeded rows are rewritten
                    on each pull, hand-added rows (seeded = FALSE) kept
pgs_override_gaps   required traits the catalog could not cover, per rule
pgs_selected        the view: rule + overrides (services/pgs_catalog.py)
pgs_reference_distributions  a published reference distribution for a
                    score (a UKB quantile table) when a paper ships one;
                    preferred over the 1000G/HGDP reference when present

prs_scores gains: source (in_app | pgsc_calc), panel, superseded_by and
retired_at (a score replaced by a rule-selected one stays queryable),
tail_flag, catalog_eval_count, reference_source, absent_as_homref (the
scoring assumed sites absent from a hard-filtered WGS VCF are homozygous
reference).

Loads the vendored catalog snapshot so the selection exists on a fresh
database without the network.
"""

MIGRATION_VERSION = 140


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pgs_catalog_scores (
            pgs_id TEXT PRIMARY KEY,
            name TEXT,
            trait_efo TEXT,
            trait_efo_all JSONB NOT NULL DEFAULT '[]'::jsonb,
            trait_name TEXT,
            trait_reported TEXT,
            trait_categories JSONB NOT NULL DEFAULT '[]'::jsonb,
            n_variants INTEGER NOT NULL DEFAULT 0,
            gwas_n INTEGER NOT NULL DEFAULT 0,
            dev_n INTEGER NOT NULL DEFAULT 0,
            training_n INTEGER NOT NULL DEFAULT 0,
            ancestry_gwas JSONB,
            ancestry_dev JSONB,
            ancestry_eval JSONB,
            dev_ancestry_class TEXT NOT NULL DEFAULT 'NR',
            catalog_eval_count INTEGER NOT NULL DEFAULT 0,
            publication_id TEXT,
            first_author TEXT,
            pmid BIGINT,
            doi TEXT,
            journal TEXT,
            publication JSONB,
            method_name TEXT,
            method_params TEXT,
            scoring_file_url TEXT,
            scoring_file_url_raw TEXT,
            genome_build TEXT,
            weight_type TEXT,
            cohorts JSONB,
            date_release TEXT,
            panel TEXT NOT NULL DEFAULT 'screening',
            pulled_at TEXT NOT NULL
        )
    """)
    # store_pull below writes every column services/pgs_catalog.py knows
    # today, not the ones this migration was written with. trait_description
    # is m141's, so on an empty database (the only place this still runs)
    # the load failed without it (HUD-72). If store_pull gains another
    # column, add it here too; the bootstrap test fails until it is.
    conn.execute("ALTER TABLE pgs_catalog_scores ADD COLUMN IF NOT EXISTS trait_description TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pgs_catalog_trait ON pgs_catalog_scores (trait_efo)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pgs_catalog_pub ON pgs_catalog_scores (publication_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pgs_catalog_pulls (
            snapshot_sha TEXT PRIMARY KEY,
            pulled_at TEXT NOT NULL,
            source TEXT,
            n_scores INTEGER,
            n_traits INTEGER,
            rule_version TEXT,
            stored_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pgs_overrides (
            pgs_id TEXT PRIMARY KEY,
            action TEXT NOT NULL CHECK (action IN ('include', 'exclude')),
            family TEXT,
            reason TEXT,
            panel TEXT,
            allow_ancestry_mismatch BOOLEAN NOT NULL DEFAULT FALSE,
            seeded BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pgs_override_gaps (
            id SERIAL PRIMARY KEY,
            family TEXT,
            reason TEXT NOT NULL,
            rule_version TEXT,
            noted_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pgs_reference_distributions (
            pgs_id TEXT NOT NULL,
            source TEXT NOT NULL,
            cohort TEXT,
            ancestry TEXT,
            n INTEGER,
            mean DOUBLE PRECISION,
            sd DOUBLE PRECISION,
            quantiles JSONB,
            citation TEXT,
            added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (pgs_id, source)
        )
    """)
    for col, ddl in (("source", "TEXT NOT NULL DEFAULT 'in_app'"), ("panel", "TEXT"), ("superseded_by", "TEXT"),
                     ("retired_at", "TIMESTAMPTZ"), ("tail_flag", "TEXT"), ("catalog_eval_count", "INTEGER"),
                     ("reference_source", "TEXT"), ("absent_as_homref", "BOOLEAN"), ("selected_by", "TEXT"),
                     ("trait_efo", "TEXT"), ("method_name", "TEXT")):
        conn.execute(f"ALTER TABLE prs_scores ADD COLUMN IF NOT EXISTS {col} {ddl}")
    conn.execute("ALTER TABLE prs_runs ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'in_app'")
    conn.execute("ALTER TABLE prs_runs ADD COLUMN IF NOT EXISTS selection_hash TEXT")
    conn.execute("ALTER TABLE prs_runs ADD COLUMN IF NOT EXISTS notes JSONB")
    conn.commit()

    from backend.services import pgs_catalog as C
    conn.execute(C.SELECTED_VIEW_SQL)
    conn.commit()
    try:
        snap = C.load_snapshot()
    except FileNotFoundError:
        print("  no vendored catalog snapshot; run `pipeline.cli pgs-catalog-pull`")
    else:
        info = C.store_pull(conn, snap, source="vendored")
        print(f"  catalog stored: {info}")
        print(f"  selection: {C.selection_summary(conn)}")
    print(f"  Migration {MIGRATION_VERSION} complete")
