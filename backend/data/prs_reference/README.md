# PRS Reference Distributions

Precomputed ancestry-matched reference distributions for polygenic risk scores.
A user's raw score is only ever shown as a **percentile against the matching
reference distribution** — never as a bare sum.

## Building locally (downloader-only)

PGS Catalog scoring weights are **not** committed to this repository (see
`DATA_LICENSES.md`). To enable in-app PRS scoring on your instance, build the
reference distributions locally against the PGS Catalog and 1000 Genomes
high-coverage 3202-sample GRCh38 call set:

```bash
# Build full reference distributions for panel.json (writes PGS*.json + index.json)
python pipeline/prs_reference.py

# Build APOE-excluded versions for scores with weight in the APOE region
python pipeline/prs_xapoe.py
```

Or run the helper wrapper:

```bash
./scripts/download-reference-data.sh
```

`PGS*.json`, `PGS*.json.gz`, and `*.xapoe.json` are gitignored so downloaded
scoring weights stay local to your instance.

## Provenance

- **Scoring files:** PGS Catalog (https://www.pgscatalog.org/), harmonized
  **GRCh38** positions files (`*_hmPOS_GRCh38.txt.gz`).
- **Reference panel:** 1000 Genomes high-coverage **3202-sample** call set
  (GRCh38), `data_collections/1000G_2504_high_coverage` at EBI/IGSR, grouped by
  superpopulation (EUR/AFR/EAS/SAS/AMR).
- **Alignment:** Same engine as user scoring (`backend/services/prs.py`) —
  strand-aware effect-allele dosage, strand-ambiguous A/T and C/G sites dropped.
- **Checkpoints:** Dense scores persist after every chromosome to
  `.PGSxxxxxxx.ckpt.json.gz` (gitignored, written atomically) so interrupted
  builds resume cleanly. Artifacts above 100k used sites are written gzipped
  (`.json.gz`); `prs_scoring._artifact()` reads either form.
