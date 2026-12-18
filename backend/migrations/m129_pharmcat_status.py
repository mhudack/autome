"""
Migration 129: PharmCAT rows say how they were called; haplogroup rows keep
the long form out of the quality column.

The September 2026 genetics audit (C1, C2) found every stored PharmCAT
diplotype was reference — the jar had been fed the preprocessor's
missing-positions report — and nothing on the row could have said so. The
row now carries:

  status               called | ambiguous | unknown | not_callable. A row
                       exists for every gene PharmCAT reports, including
                       the ones it cannot type from a VCF (CYP2D6, HLA-A,
                       HLA-B, MT-RNR1), so the page can name them instead
                       of omitting them.
  n_positions_missing  PharmCAT positions for this gene the genome did not
                       carry and --missing-to-ref filled as reference.
  input_source         'variants' for the new pipeline (the genome table),
                       so a row from the old VCF path is distinguishable.
  bundle_diplotype     the imported .genome bundle's own call for the gene,
                       stored beside PharmCAT's so a disagreement is
                       visible rather than silently overwritten.

user_haplogroups gains long_form (the YCC long name yhaplo emits, which
was being stored in `quality`), n_sites_lifted and n_informative (the
count of derived sites behind a Y call; a thin call is refused).

Schema only, cheap at startup. The pipeline fills the columns:
    python3 -m pipeline.genome_tools --email <owner> --all
"""

MIGRATION_VERSION = 129


def migrate(conn) -> None:
    for col, typ in (("status", "TEXT"), ("n_positions_missing", "INTEGER"),
                     ("input_source", "TEXT"), ("bundle_diplotype", "TEXT")):
        conn.execute(f"ALTER TABLE pharmcat_diplotypes ADD COLUMN IF NOT EXISTS {col} {typ}")
    for col, typ in (("long_form", "TEXT"), ("n_sites_lifted", "INTEGER"),
                     ("n_informative", "INTEGER")):
        conn.execute(f"ALTER TABLE user_haplogroups ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
