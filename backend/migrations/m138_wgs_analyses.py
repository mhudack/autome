"""
Migration 138: WGS-only analyses as stored stage output with explicit
"not assessable" states.

wgs_analyses holds one row per (user, analysis): rare-variant carrier
panel, ACMG SF gene coverage statements, structural variants, repeat
expansions, mitochondrial genome — each with a status (`assessed`,
`not_assessable`, `partial`) and the reason. The analyses that need the
aligned reads (SV, repeats, mtDNA heteroplasmy, genome-wide coverage)
record `not_assessable: no aligned reads registered` until a CRAM/BAM is
registered (genome_reads); an array-only genome records
`not_assessable from array data`. gene_assessments holds the per-gene
carrier / non-carrier / not-fully-assessed statements with the sites and
depths they rest on.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 138


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wgs_analyses (
            user_id INTEGER NOT NULL,
            analysis TEXT NOT NULL,
            status TEXT NOT NULL,
            reason TEXT,
            platform TEXT,
            detail JSONB,
            tool TEXT,
            tool_version TEXT,
            run_id TEXT,
            computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, analysis)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gene_assessments (
            user_id INTEGER NOT NULL,
            gene TEXT NOT NULL,
            panel TEXT NOT NULL,
            status TEXT NOT NULL,
            statement TEXT,
            n_sites INTEGER,
            n_sites_covered INTEGER,
            n_variant INTEGER,
            findings JSONB,
            evidence_tier TEXT,
            basis TEXT,
            run_id TEXT,
            computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, gene, panel)
        )
    """)
    conn.commit()
    print("  wgs_analyses, gene_assessments ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
