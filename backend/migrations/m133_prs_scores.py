"""
Migration 133: polygenic scores as stored pipeline output, and the
person's ancestry estimate as a first-class record.

Scores were computed on request and cached in memory, so nothing said
which reference, config or method a percentile came from, and a config
change changed nothing already shown. Now the `prs` stage
(backend/services/prs_stage.py) writes one row per (user, pgs_id) with
the raw score, z, percentile, the ancestry method that calibrated it,
reference and score versions, the run id and config hash, coverage and
its flag, the portability flag, and the previous percentile when a row
is replaced — so a re-score records its own discrepancy.

user_ancestry holds the PCA projection and nearest reference
populations once, for every stage that needs them.

Schema only, cheap at startup. Rows come from
    python3 -m pipeline.cli prs-stage --all
and from every genome load.
"""

MIGRATION_VERSION = 133


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS prs_scores (
            user_id INTEGER NOT NULL,
            pgs_id TEXT NOT NULL,
            trait TEXT,
            category TEXT,
            raw_score DOUBLE PRECISION,
            z DOUBLE PRECISION,
            percentile DOUBLE PRECISION,
            percentiles_by_population JSONB,
            calibrated BOOLEAN NOT NULL DEFAULT FALSE,
            reason TEXT,
            ancestry_method TEXT,
            reference_population TEXT,
            reference_version TEXT,
            score_version TEXT,
            coverage DOUBLE PRECISION,
            coverage_depth_backed DOUBLE PRECISION,
            coverage_flag BOOLEAN,
            n_used INTEGER,
            n_resolved INTEGER,
            training_ancestry TEXT,
            portability_flag BOOLEAN,
            portability_note TEXT,
            evidence_tier TEXT,
            tier_rule TEXT,
            n_gwas INTEGER,
            external_validation BOOLEAN,
            publication JSONB,
            histogram JSONB,
            run_id TEXT NOT NULL,
            config_hash TEXT NOT NULL,
            genome_version TEXT,
            previous_percentile DOUBLE PRECISION,
            previous_method TEXT,
            previous_run_id TEXT,
            scored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, pgs_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_ancestry (
            user_id INTEGER PRIMARY KEY,
            superpopulation TEXT,
            confident BOOLEAN,
            margin DOUBLE PRECISION,
            pcs JSONB,
            distances JSONB,
            probabilities JSONB,
            method TEXT,
            reference_version TEXT,
            markers_resolved INTEGER,
            markers_imputed INTEGER,
            run_id TEXT,
            genome_version TEXT,
            estimated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS prs_runs (
            run_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            reason TEXT,
            config_hash TEXT,
            reference_version TEXT,
            n_scores INTEGER,
            n_calibrated INTEGER,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ
        )
    """)
    conn.commit()
    print("  prs_scores, user_ancestry, prs_runs ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
