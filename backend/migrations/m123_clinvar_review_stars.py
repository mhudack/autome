"""
Migration 123: ClinVar rows carry their evidence as a number, and an index
on the allele.

The review status was prose ("criteria provided, single submitter") and
nothing gated on it, so a 2001 single-submitter entry with no assertion
criteria reached the insights with the same weight as an expert-panel
call. `review_stars` is ClinVar's own scale for the same text (0-4), so a
query can say `review_stars >= 1` instead of matching strings.

The column is added empty. The first version of this migration backfilled
it from the text with five UPDATEs over 4.4M rows; the first took nine and
a half minutes and the site was down for the duration, because migrations
run before uvicorn serves. The rebuild from the VCF
(pipeline/clinvar_vcf.py) truncates the table and writes the stars on the
way in, so the backfill was work the next step throws away. Until that
rebuild has run, stars are NULL and the evidence gate reports nothing
pathogenic — which is the safer of the two wrong answers.

`conflict_summary` holds CLNSIGCONF, the breakdown behind a "Conflicting"
classification, which the VCF has and the old summary file did not.

No index on (chrom, pos, ref, alt): ClinVar carries deletions whose ref
allele runs past a kilobase, and Postgres refuses a B-tree row that
long. The allele-exact join uses the existing (chrom, pos) index and
compares ref/alt on the handful of rows at each position, which is
what the planner did anyway.
"""

MIGRATION_VERSION = 123


def migrate(conn) -> None:
    conn.execute("ALTER TABLE clinvar_annotations ADD COLUMN IF NOT EXISTS review_stars SMALLINT")
    conn.execute("ALTER TABLE clinvar_annotations ADD COLUMN IF NOT EXISTS conflict_summary TEXT")
    conn.commit()
    print("  review_stars and conflict_summary columns ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
