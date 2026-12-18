#!/usr/bin/env python3
"""23andMe / AncestryDNA importer through the import kit (HUD-63, spec §6.4).

    .venv/bin/python fixtures/imports/genome_array/test_import_genome_array.py
    IMPORTKIT_UPDATE=1 …   # rewrite the expected.json goldens, then review them
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from backend.testing.importkit import ImporterSpec, run_suite  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import genome_support as G  # noqa: E402

SPEC = ImporterSpec(
    domain="genome_array",
    importer="backend.services.imports.genome_array",
    reasons=G.REASONS,
    providers=G.providers,
    accepts=("txt", "gz", "zip"),
    counted=lambda r: r.table == "variants" and r.values.get("genotype") not in G.MISSING,
    units={"variants.pos": lambda v: None if isinstance(v, int) and 1 <= v <= 250_000_000 else "1..2.5e8",
           "variants.chrom": lambda v: None if v in G.CHROMS else "not a GRCh38 primary contig name"},
    oracle=G.oracle,
    scenario=G.scenario,
    responder=G.responder,
    patches=[("backend.services.genome_bundle", "after_variants_loaded", G.after_variants_loaded_stub)],
    volatile={"genome_sources": {"imported_at", "job_id", "superseded_at", "created_at", "file_sha256"},
              "variants": {"source_id"}},
    fuzz_seed="homref_call",
    suite_checks=G.SUITE_CHECKS,
)

if __name__ == "__main__":
    sys.exit(run_suite(SPEC))
