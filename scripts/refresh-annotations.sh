#!/bin/bash
# Refresh every annotation database, end to end.
#
# Run on the server, detached, as daniel:
#   nohup /data/FullDNA/scripts/prod-job.sh refresh-annotations /data/FullDNA/scripts/refresh-annotations.sh >> /data/refresh-annotations.log 2>&1 &
# After an interruption (e.g. an image deploy):
#   nohup /data/FullDNA/scripts/prod-job.sh refresh-annotations /data/FullDNA/scripts/refresh-annotations.sh --resume >> /data/refresh-annotations.log 2>&1 &
#
# Sequential on purpose: the imports fight over the same Postgres and the
# same /data/cache disk, and the point of this script is a verifiable order —
# sources first, then the materialized views that derive from them, then the
# insights that derive from those. Each stage prints a COUNTS line so the log
# reads as its own audit trail.
#
# Stage notes:
#   * ClinVar is the long one (~4M rows). It loads into a staging table and
#     swaps live in one transaction after the parsed and staged counts agree,
#     so an interrupted run leaves the live table as it was; rerun it whole.
#   * GWAS imports into a staging table and only swaps live after the parsed
#     and imported counts agree — the January import died at exactly 600,000
#     rows (12 x 50k batches) and served a truncated catalog for six months.
#   * SNPedia is incremental: it fetches catalog entries we don't have, it
#     does NOT re-fetch pages we already hold. A true page refresh means
#     clearing page_cache first, which is ~2.7h of polite crawling — done
#     deliberately, not as a side effect of this script.
#   * Insights regeneration runs the generator synchronously in this process
#     (the API path spawns a thread; a detached script wants to block).

set -uo pipefail
cd /data/FullDNA

USER_EMAIL="${AUTOME_USER_EMAIL:?Set AUTOME_USER_EMAIL}"
FAILED=0

# --resume: continue after an interruption (an image deploy replaces the container
# and kills this script). ClinVar starts over (an interrupted run never
# reached the live table); the other stages are naturally restart-safe — GWAS stages-and-swaps, PharmGKB
# and ClinGen are quick full reimports, SNPedia skips what it already has.
say() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

CLINVAR_FLAG="--force"
if [ "${1:-}" = "--resume" ]; then
  CLINVAR_FLAG="--resume"
  say "=== resuming after interruption ==="
fi

counts() {
  python3 - <<'PY'
from backend.database import get_db_connection
conn = get_db_connection()
for table in ("clinvar_annotations", "gwas_associations",
              "pharmgkb_annotations", "clingen_variants",
              "snpedia_annotations", "gencode_features",
              "alphagenome_avi_scores"):
    try:
        n = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
        print(f"COUNTS {table}={n}")
    except Exception as e:
        print(f"COUNTS {table}=ERROR {e}")
conn.close()
PY
}

stage() {
  local name="$1"; shift
  say "── stage: $name"
  if "$@"; then
    say "── stage OK: $name"
  else
    say "── stage FAILED: $name (continuing — later stages still valuable)"
    FAILED=1
  fi
}

say "=== annotation refresh starting ==="
counts

# ClinVar is rebuilt from the GRCh38 VCF, normalized, one row per allele —
# see pipeline/clinvar_vcf.py. No --report: the variant-match counts are three
# full joins of every person's variants that print numbers and write nothing.
stage "clinvar"  python3 -m pipeline.cli import-clinvar $( [ "$CLINVAR_FLAG" = "--force" ] && echo --force )
stage "gwas"     python3 -m pipeline.cli import-gwas --force
stage "pharmgkb" python3 -m pipeline.cli import-pharmgkb --force
stage "clingen"  python3 -m pipeline.cli import-clingen --force
stage "gencode"  python3 -m pipeline.cli import-gencode --force
stage "snpedia"  python3 -m pipeline.cli fetch-snpedia
# Orientation for any SNPedia row still without one (cache-first, cheap).
stage "snpedia-genotypes" python3 -m pipeline.cli snpedia-genotypes --cache-only
# Pre-filtered AlphaGenome AVI scoring (skips cleanly if ALPHAGENOME_API_KEY is unset).
stage "alphagenome" python3 -m pipeline.cli import-alphagenome --user-email "$USER_EMAIL"

# GWAS and PharmGKB were just rebuilt with fresh serial ids, and the match
# table is keyed on those ids. The importers rebuild it themselves at the
# end of a successful run; this stage covers a run where one of them
# failed after the swap, or where only SNPedia changed.
stage "allele-matches" python3 -m pipeline.cli refresh-allele-matches --all
stage "retier"   python3 -m pipeline.cli retier

say "── stage: materialized views"
python3 - <<'PY'
from backend.services.genome_views import refresh_genome_views
results = refresh_genome_views(log=print)
failed = [v for v, secs in results.items() if secs is None]
raise SystemExit(1 if failed else 0)
PY
[ $? -eq 0 ] && say "── stage OK: materialized views" || { say "── stage FAILED: materialized views"; FAILED=1; }

counts

say "── stage: regenerate insights (synchronous — goes through the Claude channel)"
python3 - <<PY
from backend.services.dna_insights import _generate, start_generation
from backend.database import get_db_connection
# The person, not the address: user_email was dropped in m103, so this stage
# failed on every refresh and insights never regenerated after one.
_c = get_db_connection()
_row = _c.execute("SELECT id FROM users WHERE lower(email) = lower(?)", ["${USER_EMAIL}"]).fetchone()
_c.close()
if not _row:
    raise SystemExit("insights: no account for USER_EMAIL")
UID = _row["id"]
# start_generation writes the run row; _generate in-process does the work.
# The thread start_generation spawns would die with this script otherwise.
if start_generation(UID):
    import time
    # _generate was already started by the thread; wait for it instead of
    # racing it with a second run.
    while True:
        conn = get_db_connection()
        row = conn.execute(
            "SELECT status, progress, progress_message FROM dna_insights_runs "
            "WHERE user_id = ?", [UID]).fetchone()
        conn.close()
        print(f"insights: {row['status']} {row['progress']}% {row['progress_message']}", flush=True)
        if row["status"] in ("complete", "failed"):
            raise SystemExit(0 if row["status"] == "complete" else 1)
        time.sleep(30)
else:
    print("insights: a run is already in progress; not starting another")
PY
[ $? -eq 0 ] && say "── stage OK: insights" || { say "── stage FAILED: insights"; FAILED=1; }

say "=== annotation refresh finished (failed=$FAILED) ==="
exit $FAILED
