"""
Migration 181: why a chip site is a no-call, and what a partly assayed
pharmacogene leaves out (HUD-71 §2, §3).

* variants.no_call_reason — set on every `./.` row a chip import writes:
  one of the importer's no-call reasons (no_call, nonref_het,
  strand_mismatch, non_acgt, heterozygous_haploid, discordant_probes,
  apoe_withheld) or liftover_other_chrom, a position-only row at the GRCh38
  position a probe the chip reports on another chromosome lifts to. NULL on
  every call and on rows written before this (no backfill: those read with
  the generic "no genotype reported"). Nullable with no default, so adding
  it rewrites nothing; the CHECK is added NOT VALID and validated after.
* pharmcat_diplotypes.coverage_note — "Rare variants not tested on this
  chip" on a chip phenotype that rests on the common alleles only.
* pharmcat_diplotypes.variants_detected — [{rsid, chrom, pos, genotype}]
  for the chip's called non-reference positions that identify a
  non-normal allele of the gene, on every array row.
* pharmcat_recommendations.coverage_note — the note, on a kept
  recommendation resting on such a gene.

Added columns only: iOS decodes these rows.
"""

# HUD-71 claims m180–m181 (Oct 10, 2026), after HUD-100's m178.
MIGRATION_VERSION = 181

REASONS = ("no_call", "nonref_het", "strand_mismatch", "non_acgt", "heterozygous_haploid",
           "discordant_probes", "apoe_withheld", "liftover_other_chrom")


def migrate(conn) -> None:
    conn.execute("ALTER TABLE variants ADD COLUMN IF NOT EXISTS no_call_reason TEXT")
    has = conn.execute("SELECT 1 FROM pg_constraint WHERE conname = 'variants_no_call_reason_check'").fetchone()
    if not has:
        allowed = ", ".join(f"'{r}'" for r in REASONS)
        conn.execute(f"""
            ALTER TABLE variants ADD CONSTRAINT variants_no_call_reason_check
            CHECK (no_call_reason IS NULL OR no_call_reason IN ({allowed})) NOT VALID
        """)
        conn.execute("ALTER TABLE variants VALIDATE CONSTRAINT variants_no_call_reason_check")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS coverage_note TEXT")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS variants_detected JSONB")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_recommendations ADD COLUMN IF NOT EXISTS coverage_note TEXT")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
