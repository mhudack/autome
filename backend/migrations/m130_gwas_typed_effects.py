"""
Migration 130: GWAS associations carry a typed effect size and the study's
first author.

`or_beta` is the catalog's untyped `OR or BETA` number. m128 parsed its
type and direction from the CI text; this splits the value itself so a
consumer can read an odds ratio or a signed beta without a CASE:

  odds_ratio    or_beta when the row is an odds ratio
  beta          or_beta, signed, when the row is a beta whose direction is
                known (negative when the effect allele lowers the trait)
  beta_unit     the catalog's unit, one spelling each ('z-score', 'SD',
                'unit', 'mg/dL', ...). A beta of 6.8 is a z-score, not an
                odds ratio of 6.8 on a cognitive trait.
  first_author  from FIRST AUTHOR, so a hit can be cited "Savage 2018"

Schema only, cheap at startup. The values arrive with the next
    python3 -m pipeline.cli import-gwas --force
which rebuilds the table from the catalog with the new parser (and
refreshes user_allele_matches, whose ids follow the table's).
"""

MIGRATION_VERSION = 130


def migrate(conn):
    for col, typ in (("beta_unit", "TEXT"), ("odds_ratio", "DOUBLE PRECISION"),
                     ("beta", "DOUBLE PRECISION"), ("first_author", "TEXT")):
        conn.execute(f"ALTER TABLE IF EXISTS gwas_associations ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.commit()
    print("  gwas_associations: beta_unit, odds_ratio, beta, first_author ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
