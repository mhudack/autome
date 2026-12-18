"""
Migration 156: ClinVar matches only calls that carry the allele, and the
array frequency gate (HUD-29, spec §2.1 and §4.6).

* `user_clinvar_variants` and `genome_clinvar_hits` (m124) joined every row
  at a ClinVar allele, whatever the genotype. A `0/0` row whose ALT is a
  pathogenic allele was reportable as a finding, and arrays write a `0/0` row
  at every assayed reference site. Both are rebuilt to match only
  `zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')`. Prod had
  0 findings resting on its 10,060 `0/0` rows on Oct 10, 2026, so nothing
  shown today changes.
* clinvar_annotations gains ClinVar's own population frequencies
  (AF_EXAC, AF_TGP, AF_ESP from the VCF's INFO). They are filled by the next
  `rebuild_clinvar`; until then they are NULL and every array P/LP call is
  gated as unconfirmed, which is the safe direction.
* Both views carry `assay`, the three frequencies, `max_af`, and
  `confirmation`: 'sequenced' for a WGS call, 'array' for a chip call whose
  highest ClinVar frequency is >= 0.1%, 'array_unconfirmed' otherwise. A
  P/LP finding from a chip is shown only when it passes the star gate and is
  not 'array_unconfirmed' (Weedon et al., BMJ 2021).

`evidence_tier` and `tier_rule` (m132) are carried through, since
`get_notable_findings` reads them from the view.

Nothing in the database depends on either view (m124 drops them the same
way). `variants.assay` comes from m155.
"""

MIGRATION_VERSION = 156

# The same threshold as backend/services/clinvar_rules.ARRAY_MIN_AF.
ARRAY_MIN_AF = 0.001

CARRIES_ALT = "v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')"

CONFIRMATION = f"""
    CASE WHEN v.assay IS DISTINCT FROM 'array' THEN 'sequenced'
         WHEN GREATEST(c.af_exac, c.af_tgp, c.af_esp) >= {ARRAY_MIN_AF} THEN 'array'
         ELSE 'array_unconfirmed' END
"""

COLUMNS = f"""
    v.user_id,
    v.id   AS variant_id,
    v.rsid,
    v.chrom,
    v.pos,
    v.ref,
    v.alt,
    v.genotype,
    v.zygosity,
    v.assay,
    c.clinical_significance,
    c.review_status,
    c.review_stars,
    c.conflict_summary,
    c.last_evaluated,
    c.variation_id,
    c.gene_symbol,
    c.phenotype_list,
    (v.rsid IS NOT NULL AND v.rsid = c.rsid) AS rsid_match,
    TRUE AS allele_match,
    c.evidence_tier,
    c.tier_rule,
    c.af_exac,
    c.af_tgp,
    c.af_esp,
    GREATEST(c.af_exac, c.af_tgp, c.af_esp) AS max_af,
    {CONFIRMATION} AS confirmation
"""


def migrate(conn) -> None:
    for col in ("af_exac", "af_tgp", "af_esp"):
        conn.execute(f"ALTER TABLE clinvar_annotations ADD COLUMN IF NOT EXISTS {col} DOUBLE PRECISION")
    for col in ("evidence_tier", "tier_rule"):
        conn.execute(f"ALTER TABLE clinvar_annotations ADD COLUMN IF NOT EXISTS {col} TEXT")
    conn.commit()

    print("  Rebuilding user_clinvar_variants on carried alleles")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS user_clinvar_variants")
    conn.execute(f"""
        CREATE MATERIALIZED VIEW user_clinvar_variants AS
        SELECT {COLUMNS}
        FROM variants v
        JOIN clinvar_annotations c
          ON v.chrom = c.chrom AND v.pos = c.pos
         AND v.ref = c.ref AND v.alt = c.alt
        WHERE {CARRIES_ALT}
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ucv_user ON user_clinvar_variants (user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ucv_sig ON user_clinvar_variants (user_id, clinical_significance)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ucv_variant ON user_clinvar_variants (variant_id)")

    print("  Rebuilding genome_clinvar_hits on carried alleles")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS genome_clinvar_hits")
    conn.execute(f"""
        CREATE MATERIALIZED VIEW genome_clinvar_hits AS
        SELECT v.user_id, v.rsid, v.chrom, v.pos, v.ref, v.alt, v.zygosity, v.assay,
               c.clinical_significance, c.review_status, c.review_stars,
               c.gene_symbol, c.phenotype_list,
               GREATEST(c.af_exac, c.af_tgp, c.af_esp) AS max_af,
               {CONFIRMATION} AS confirmation
        FROM variants v
        JOIN clinvar_annotations c
          ON v.chrom = c.chrom AND v.pos = c.pos
         AND v.ref = c.ref AND v.alt = c.alt
        WHERE (c.clinical_significance LIKE 'Pathogenic%' OR c.clinical_significance LIKE 'Likely pathogenic%')
          AND c.clinical_significance NOT LIKE '%Conflicting%'
          AND {CARRIES_ALT}
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_genome_clinvar_hits_user ON genome_clinvar_hits (user_id, chrom)")
    conn.commit()

    n = conn.execute("SELECT COUNT(*) AS n FROM user_clinvar_variants").fetchone()["n"]
    print(f"  user_clinvar_variants: {n:,} rows on carried alleles")
    print(f"  Migration {MIGRATION_VERSION} complete")
