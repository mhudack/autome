"""
Migration 135: prior-versus-phenotype status.

The genome sets priors; the person's measurements are what they are. The
prior_phenotype stage (backend/services/prior_phenotype.py) evaluates
every entry of backend/data/prior_phenotype_map.json against the stored
PRS rows, variant sites and observed measures, and writes one row per
(user, entry): the prior, the latest observation and trend, and a
concordance status — concordant, discordant-high (high prior, normal
observed), discordant-low (low prior, abnormal observed) or
insufficient-data — with the rule that decided it. The insight generator
reads these rows as structured fields and cannot invent a cross-reference
the stage did not produce.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 135


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS prior_phenotype_status (
            user_id INTEGER NOT NULL,
            entry_key TEXT NOT NULL,
            prior_label TEXT,
            prior_type TEXT,
            prior_value JSONB,
            prior_percentile DOUBLE PRECISION,
            prior_tier TEXT,
            prior_available BOOLEAN NOT NULL DEFAULT FALSE,
            observed JSONB,
            latest_observed JSONB,
            trend TEXT,
            status TEXT NOT NULL,
            rule TEXT,
            framing TEXT,
            map_version TEXT,
            evaluated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, entry_key)
        )
    """)
    conn.commit()
    print("  prior_phenotype_status ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
