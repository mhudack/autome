#!/usr/bin/env bash
# Download / build external genomic reference data that is intentionally not
# committed to git (see DATA_LICENSES.md).
#
# Usage:
#   ./scripts/download-reference-data.sh [--prs] [--xapoe]
#
# Without flags, builds both the PRS reference distributions (panel.json) and
# their APOE-excluded (.xapoe.json) variants into backend/data/prs_reference/.
#
# Note: External annotation databases (ClinVar, ClinGen, gnomAD, GWAS Catalog,
# PharmGKB, and optional non-commercial sources such as SNPedia, AlphaMissense,
# and AlphaGenome) are fetched directly into PostgreSQL by the pipeline CLI
# (`python -m pipeline.cli`). Review DATA_LICENSES.md before enabling
# non-commercial sources in a shared or commercial deployment.
set -euo pipefail

cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
[ -x "$PY" ] || PY="python3"

run_prs=0
run_xapoe=0
if [ $# -eq 0 ]; then
    run_prs=1
    run_xapoe=1
else
    for arg in "$@"; do
        case "$arg" in
            --prs) run_prs=1 ;;
            --xapoe) run_xapoe=1 ;;
            -h|--help)
                sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
                exit 0
                ;;
            *)
                echo "Unknown option: $arg" >&2
                exit 2
                ;;
        esac
    done
fi

if [ "$run_prs" -eq 1 ]; then
    echo "Building PRS reference distributions into backend/data/prs_reference/..."
    "$PY" pipeline/prs_reference.py
fi

if [ "$run_xapoe" -eq 1 ]; then
    echo "Building APOE-excluded PRS artifacts into backend/data/prs_reference/..."
    "$PY" pipeline/prs_xapoe.py
fi

echo "Done."
