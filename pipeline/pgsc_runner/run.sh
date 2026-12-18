#!/bin/bash
# The whole run on the runner machine. Idempotent: every step skips work
# it already finds on /data. Log at /data/logs/run.log.
#
#   /data/run.sh download   fetch every selected scoring file (GRCh38 harmonized)
#   /data/run.sh fill       hom-ref fill of the VCF at every score SNP
#   /data/run.sh calc       pgsc_calc, one nextflow run per batch of scores
#   /data/run.sh all
set -euo pipefail
export PATH=/data/venv/bin:$PATH MAMBA_ROOT_PREFIX=/data/mamba NXF_HOME=/data/nxf NXF_WORK=/data/work NXF_CONDA_ENABLED=true
# The machine's own root filesystem is ~8GB and shared with everything
# else on it; pgscatalog-intersect (and anything else calling Python's
# tempfile) defaults to writing scratch there via TMPDIR, and a 2GB+
# intermediate filled it and killed the task with ENOSPC. Route it to
# the 200GB volume instead.
export TMPDIR=/data/tmp
mkdir -p /data/tmp
IDS=/data/selected_ids.txt
VCF=/data/in/${SAMPLE_ID:-sample}.hard-filtered.vcf.gz
SAMPLE_ID="${SAMPLE_ID:-sample}"
FILLED="/data/in/${SAMPLE_ID}.filled.vcf.gz"
FASTA=/data/ref/GRCh38_full_analysis_set_plus_decoy_hla.fa
REF=/data/ref/pgsc_HGDP+1kGP_v1.tar.zst
BATCH=${BATCH:-120}
step=${1:-all}

download() {
  mkdir -p /data/scores
  # pgscatalog-download takes a list of ids; skip what is already there.
  missing=$(for id in $(cat $IDS); do ls /data/scores/${id}_hmPOS_GRCh38.txt.gz >/dev/null 2>&1 || echo $id; done | tr '\n' ' ')
  if [ -n "$missing" ]; then
    echo "downloading $(echo $missing | wc -w) scoring files"
    pgscatalog-download -i $missing -b GRCh38 -o /data/scores -v || true
  fi
  echo "scoring files on disk: $(ls /data/scores/*_hmPOS_GRCh38.txt.gz | wc -l) of $(wc -l < $IDS)"
}

fill() {
  [ -s $FILLED.tbi ] && { echo "filled VCF present"; return; }
  # The lab's VCF is plain gzip (htslib needs BGZF to seek); re-block it once.
  BGZ=/data/in/source.bgz.vcf.gz
  if [ ! -s $BGZ.tbi ]; then
    echo "re-blocking the VCF with bgzip"
    zcat $VCF | bgzip -@ 8 -c > $BGZ && tabix -f -p vcf $BGZ
  fi
  python3 /data/fill_homref.py --vcf $BGZ --fasta $FASTA --scores /data/scores --out $FILLED
}

# plink2 refuses chrX without sex information, which pgsc_calc gives no way
# to pass; the scoring set is autosomal, so the target is too.
#
# The DRAGEN VCF itself carries 86 exact-duplicate records genome-wide (same
# chrom/pos/ref/alt twice, e.g. chr6:32038844 A>C in the MHC region) — not
# something the fill step introduced. plink2's --read-freq rejects a variant
# ID that appears twice in the main dataset, so APPLY_SCORE fails partway
# through the batch that first touches one. `bcftools norm -d exact` drops
# the duplicate, keeping one copy of each.
AUTO="/data/in/${SAMPLE_ID}.filled.auto.vcf.gz"
DEDUP="/data/in/${SAMPLE_ID}.filled.auto.dedup.vcf.gz"
autosomes() {
  if [ ! -s $AUTO.tbi ]; then
    regions=$(seq -s, -f "chr%g" 1 22)
    bcftools view -r $regions --threads 8 -Oz -o $AUTO $FILLED && tabix -f -p vcf $AUTO
  fi
  [ -s $DEDUP.tbi ] && { echo "deduplicated autosomal VCF present"; return; }
  bcftools norm -d exact --threads 8 -Oz -o $DEDUP $AUTO && tabix -f -p vcf $DEDUP
}

calc() {
  mkdir -p /data/batches /data/out
  split -l $BATCH -d -a 2 $IDS /data/batches/ids_
  cat > /data/nxf.config <<CFG
conda.useMicromamba = true
conda.cacheDir = '/data/mamba/envs-nxf'
process.executor = 'local'
executor.cpus = 8
executor.memory = '56 GB'
// The pipeline's own labels give the combine and match-combine steps two
// threads; on a machine that is otherwise idle they get the box.
process {
  // Batches 04/05 both stalled here with 8 parallel workers, on the
  // handful of dense whole-genome scores (millions of variant rows) that
  // sort last: no open file handles, no new output, for hours, despite
  // nonzero historical CPU average. A single dense file in isolation
  // finishes in ~6 minutes, so the trigger is running several of them
  // in parallel, not their size on its own — some internal contention
  // in pgscatalog-format's multiprocessing under that load. 3 threads
  // keeps meaningful parallelism for the small files without stacking
  // enough dense ones at once to reproduce it.
  withName: '.*FORMAT_SCOREFILES' { cpus = 3; memory = '40 GB' }
  withName: '.*MATCH_COMBINE'     { cpus = 8; memory = '48 GB' }
  withName: '.*MATCH_VARIANTS'    { cpus = 4; memory = '24 GB' }
}
CFG
  printf 'sampleset,path_prefix,chrom,format\nmike,%s,,vcf\n' "${DEDUP%.vcf.gz}" > /data/samplesheet.csv
  # One work dir and -resume for every batch: the reference extraction and
  # its PCA depend only on the bundle, so they run once and are reused.
  # A batch that fails stops the loop rather than being silently skipped —
  # skipping is how batch 04's kill during a stall went unnoticed and the
  # loop moved on to 05 while it sat unscored.
  for f in /data/batches/ids_*; do
    b=$(basename $f | sed 's/ids_//')
    out=/data/out/batch$b
    [ -s "$out/${SAMPLE_ID}/score/aggregated_scores.txt.gz" ] && { echo "batch $b done"; continue; }
    mkdir -p /data/batches/scores_$b
    for id in $(cat $f); do ln -sf /data/scores/${id}_hmPOS_GRCh38.txt.gz /data/batches/scores_$b/; done
    echo "== batch $b: $(wc -l < $f) scores $(date)"
    nextflow run pgscatalog/pgsc_calc -r v2.3.0 -profile conda -c /data/nxf.config \
      --input /data/samplesheet.csv --target_build GRCh38 \
      --scorefile "/data/batches/scores_$b/*.txt.gz" \
      --run_ancestry $REF --min_overlap 0.75 --max_cpus 8 --max_memory 56.GB \
      --outdir $out -resume -work-dir /data/work/all
    code=$?
    if [ $code -ne 0 ]; then
      echo "== batch $b FAILED (exit $code) at $(date) — stopping"
      exit 1
    fi
    echo "== batch $b finished $(date)"
  done
}

case $step in
  download) download ;;
  fill) fill; autosomes ;;
  calc) autosomes; calc ;;
  all) download; fill; autosomes; calc ;;
esac
