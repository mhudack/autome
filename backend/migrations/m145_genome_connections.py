"""
Migration 145: genome_connections — genomes ordered or connected through
Genome Computer (docs/plans/genome-computer-ordering.md).

A user with no VCF or .genome file orders sequencing in Genome Computer's
hosted flow (or connects a genome they already have there). We never see
their identity: GC knows them by `client_user_reference`, an opaque id we
mint. This row mirrors GC's state — status, permissions, the fulfillment
stage — and records what we've imported, so a ready genome is retrieved
once and a reprocessed one (new bundle_version) is noticed.

genome_connection_events holds every webhook delivery, keyed by GC's event
id: deliveries are at-least-once, so the primary key is the dedupe.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 145


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_connections (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            environment TEXT NOT NULL CHECK (environment IN ('staging', 'production')),
            client_user_reference TEXT NOT NULL UNIQUE,
            genome_connection_id TEXT UNIQUE,
            client_genome_id TEXT,
            status TEXT,
            access_status TEXT,
            journey TEXT,
            permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
            stage TEXT,
            stage_updated_at TIMESTAMPTZ,
            bundle_version TEXT,
            imported_bundle_version TEXT,
            import_job_id TEXT,
            imported_at TIMESTAMPTZ,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, environment)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_connection_events (
            event_id TEXT PRIMARY KEY,
            user_id INTEGER,
            genome_connection_id TEXT,
            type TEXT NOT NULL,
            payload JSONB NOT NULL,
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            processed_at TIMESTAMPTZ,
            error TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_genome_connection_events_user ON genome_connection_events (user_id)")
    conn.commit()
    print("  genome_connections, genome_connection_events ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
