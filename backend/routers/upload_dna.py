"""DNA VCF, whole-genome bundle, SNP array, and chunked upload routes + workers.

Mounted on backend.routers.upload.router (prefix /api/upload).
"""

import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ..auth.dependencies import User, require_auth
from ..errors import CodedHTTPException
from ..middleware.rate_limit import hit_user
from ..services import dna_notify
from ..services import dna_queue as _dna_queue
from ..services import usage as _usage
from ..services.secret_scrub import scrub_text

logger = logging.getLogger(__name__)
router = APIRouter()

_enqueue_dna_worker = _dna_queue.enqueue
_drain_dna_executor = _dna_queue.drain


def get_db_context():
    from . import upload as _parent
    return _parent.get_db_context()


def _ensure_upload_dir(user_email: str) -> Path:
    from . import upload as _parent
    return _parent._ensure_upload_dir(user_email)


def _create_job(*args, **kwargs):
    from . import upload as _parent
    return _parent._create_job(*args, **kwargs)


def _update_job_status(*args, **kwargs):
    from . import upload as _parent
    return _parent._update_job_status(*args, **kwargs)


def _call_dispatch_dna_job(*args, **kwargs):
    from . import upload as _parent
    return _parent._dispatch_dna_job(*args, **kwargs)


def _call_process_genome_background(*args, **kwargs):
    from . import upload as _parent
    return _parent._process_genome_background(*args, **kwargs)


def _call_process_vcf_background(*args, **kwargs):
    from . import upload as _parent
    return _parent._process_vcf_background(*args, **kwargs)


def _max_genome_upload_size() -> int:
    from . import upload as _parent
    return _parent.MAX_GENOME_UPLOAD_SIZE


from .upload import GENOME_CHUNK_SIZE, UPLOAD_DIR  # noqa: E402

# =============================================================================
# DNA VCF Upload (Async Processing)
# =============================================================================

# HUD-78: the annotation phase's status lines when a step fails, which the
# Add data history shows. Fixed sentences keyed on a code; the exception's
# type and traceback go to the log, never to the job.
ANNOTATION_STATUS = {
    "annotation_snpedia": "SNPedia annotations couldn't be added. Continuing with ClinVar.",
    "annotation_clinvar": "ClinVar annotations couldn't be added.",
    "annotation_error": "Annotations couldn't be added. Retry the job to try again.",
}


def _run_annotations(user_email: str, job_id: str = None):
    """Run SNPedia and ClinVar annotations after VCF processing."""
    import sys
    import traceback
    sys.path.insert(0, str(Path(__file__).parent.parent.parent))
    from ..database import release_thread_connection, get_db_connection

    def log(msg):
        print(f"[Annotations] {scrub_text(str(msg))}", flush=True)

    def update_status(msg):
        log(msg)
        if job_id:
            try:
                conn = get_db_connection()
                try:
                    _update_job_status(conn, job_id, 'processing', error_message=msg)
                    conn.commit()
                finally:
                    conn.release()
            except Exception as e:
                log(f"WARNING: Could not update job status: {e}")

    log("=== STARTING ANNOTATION PHASE ===")
    log(f"Job ID: {job_id}")

    try:
        log("Importing annotation modules...")
        from pipeline.snpedia_client import annotate_variants_from_snpedia
        from pipeline.clinvar_client import annotate_variants_from_clinvar
        log("Modules imported successfully")

        update_status(f"Running SNPedia annotations...")
        log("Calling annotate_variants_from_snpedia()...")
        try:
            snpedia_count = annotate_variants_from_snpedia()
            log(f"SNPedia completed: {snpedia_count:,} annotations")
            update_status(f"SNPedia: {snpedia_count:,} annotations. Running ClinVar...")
        except Exception as e:
            log(f"ERROR in SNPedia annotation (annotation_snpedia): {type(e).__name__}")
            log(traceback.format_exc())
            update_status(ANNOTATION_STATUS["annotation_snpedia"])
            # Continue to ClinVar anyway

        release_thread_connection()

        log("Calling annotate_variants_from_clinvar()...")
        try:
            clinvar_stats = annotate_variants_from_clinvar()
            log(f"ClinVar completed: {clinvar_stats}")
            update_status(f"ClinVar complete. Finalizing...")
        except Exception as e:
            log(f"ERROR in ClinVar annotation (annotation_clinvar): {type(e).__name__}")
            log(traceback.format_exc())
            update_status(ANNOTATION_STATUS["annotation_clinvar"])

        log("=== ANNOTATION PHASE COMPLETE ===")

    except Exception as e:
        log(f"FATAL ERROR in annotation phase (annotation_error): {type(e).__name__}")
        log(traceback.format_exc())
        update_status(ANNOTATION_STATUS["annotation_error"])
    finally:
        release_thread_connection()


def _estimate_vcf_variant_count(file_path: str) -> int:
    """Quick estimate of variant count by sampling file."""
    import gzip
    import os

    file_size = os.path.getsize(file_path)
    is_gzipped = file_path.endswith('.gz')

    # Sample first 10000 lines to estimate bytes per variant
    opener = gzip.open if is_gzipped else open
    mode = 'rt' if is_gzipped else 'r'

    sample_bytes = 0
    variant_count = 0
    try:
        with opener(file_path, mode) as f:
            for line in f:
                if line.startswith('#'):
                    continue
                sample_bytes += len(line.encode('utf-8'))
                variant_count += 1
                if variant_count >= 10000:
                    break
    except:
        return 0

    if variant_count == 0:
        return 0

    bytes_per_variant = sample_bytes / variant_count

    # For gzipped files, estimate compression ratio ~10x
    if is_gzipped:
        estimated_uncompressed = file_size * 10
    else:
        estimated_uncompressed = file_size

    return int(estimated_uncompressed / bytes_per_variant)


class VCFRejected(ValueError):
    """The VCF cannot be loaded as written. Raised before anything is deleted.
    The message is for the log (it can carry file content); `code` is a
    GENOME_ERRORS key whose fixed sentence the person reads (HUD-78)."""

    def __init__(self, message: str, code: str = "malformed_input"):
        super().__init__(message)
        self.code = code


# What the `variants` COPY writes, in order. `filter` and `genotype_quality`
# were dropped on the floor before: non-PASS calls loaded as calls, and GQ
# was read by the legacy parser only.
VCF_COPY_COLUMNS = ('chrom', 'pos', 'rsid', 'ref', 'alt', 'qual', 'filter',
                    'genotype', 'zygosity', 'depth', 'genotype_quality', 'user_id')

_RS_TOKEN_RE = re.compile(r"rs\d+", re.IGNORECASE)


def _vcf_rsid(vcf_id) -> Optional[str]:
    """The first rs token of an ID column, lowercased: `rs5;rs9` → `rs5`,
    `RS4` → `rs4`, `COSM12` → None. Every annotation table keys on the
    lowercase form."""
    if not vcf_id or vcf_id == '.':
        return None
    m = _RS_TOKEN_RE.search(vcf_id)
    return m.group(0).lower() if m else None


def _vcf_chrom_style(chroms) -> str:
    """`ucsc` (chr1, chrM), `ensembl` (1, MT) or `unknown`.

    Every annotation table here is chr-prefixed. An Ensembl-style file
    loads without error and then joins nothing, so its names are mapped on
    the way in (bcftools does it when normalizing, the row loop otherwise).
    Anything else — RefSeq accessions, say — is refused before the DELETE.
    """
    from pipeline.clinvar_vcf import CHROM_RENAME

    chroms = list(chroms)
    if any(c.startswith('chr') for c in chroms):
        return 'ucsc'
    if chroms and chroms[0] in CHROM_RENAME:
        return 'ensembl'
    return 'unknown'


# HUD-127: the build is decided before a row is written. A GRCh37 file used
# to load and only then fail QC's build check, and its rows stayed: in
# GRCh37 the APOE region sits near chr19:45.41 Mb, outside every GRCh38
# position gate (disclosure.py), so its rows were hidden only where they
# carried a listed rsID.
#
# Lengths of contigs a header nearly always declares, per build. T2T is
# UCSC's hs1 (CHM13 v2.0).
_CONTIG_LENGTH_BUILD: dict[tuple[str, int], str] = {
    ("chr1", 248956422): "GRCh38", ("chr1", 249250621): "GRCh37", ("chr1", 247249719): "NCBI36",
    ("chr2", 242193529): "GRCh38", ("chr2", 243199373): "GRCh37", ("chr2", 242951149): "NCBI36",
    ("chr19", 58617616): "GRCh38", ("chr19", 59128983): "GRCh37", ("chr19", 63811651): "NCBI36",
    ("chr22", 50818468): "GRCh38", ("chr22", 51304566): "GRCh37", ("chr22", 49691432): "NCBI36",
    ("chrX", 156040895): "GRCh38", ("chrX", 155270560): "GRCh37", ("chrX", 154913754): "NCBI36",
    ("chr1", 248387328): "T2T-CHM13", ("chr2", 242696752): "T2T-CHM13", ("chr19", 61707364): "T2T-CHM13",
    ("chr22", 51324926): "T2T-CHM13", ("chrX", 154259566): "T2T-CHM13",
}
_CONTIG_RE = re.compile(r"^##contig=<(.*)>\s*$")
_REFERENCE_BUILD_RES = (
    ("GRCh38", re.compile(r"grch38|hg38|hs38|assembly38", re.I)),
    ("GRCh37", re.compile(r"grch37|hg19|hs37|g1k_v37|assembly19|\bb37\b|ncbi37", re.I)),
    ("NCBI36", re.compile(r"ncbi36|hg18|grch36|\bb36\b", re.I)),
    ("T2T-CHM13", re.compile(r"chm13|t2t|\bhs1\b", re.I)),
)
# The header's contigs name more than one build.
MIXED_BUILDS = "mixed"
# The longest VCF line the build read accepts; a longer one is refused.
_VCF_MAX_LINE = 1 << 20


def _ucsc_name(chrom: str) -> str:
    if chrom.startswith("chr"):
        return chrom
    return "chrM" if chrom == "MT" else "chr" + chrom


def _vcf_header_build(raw_header: str) -> Optional[str]:
    """The build a VCF header states: from contig lengths, else the
    `##reference` line. MIXED_BUILDS when the contigs name more than one;
    None when it states none, or the reference name is ambiguous. Pure."""
    by_contig: set[str] = set()
    reference = None
    for line in raw_header.splitlines():
        m = _CONTIG_RE.match(line)
        if m:
            fields = dict(kv.split("=", 1) for kv in m.group(1).split(",") if "=" in kv)
            try:
                key = (_ucsc_name(fields.get("ID", "")), int(fields.get("length", "")))
            except ValueError:
                continue
            if key in _CONTIG_LENGTH_BUILD:
                by_contig.add(_CONTIG_LENGTH_BUILD[key])
        elif line.startswith("##reference=") or line.startswith("##assembly="):
            reference = line.split("=", 1)[1]
    if by_contig:
        return by_contig.pop() if len(by_contig) == 1 else MIXED_BUILDS
    if reference:
        named = {b for b, rx in _REFERENCE_BUILD_RES if rx.search(reference)}
        return named.pop() if len(named) == 1 else None
    return None


def _vcf_marker_positions(lines) -> dict:
    """{marker rsid: pos} for the build markers QC votes with
    (prs_scoring.detect_build), read from VCF text lines. A record counts by
    its rsID on the marker's chromosome, as QC reads the loaded rows, or by
    sitting at the marker's GRCh37 or GRCh38 position, so a file whose IDs
    are all `.` is decided too. An rsID hit wins over a position hit, so
    reading stops early only once every marker has one. Pure."""
    from ..services.prs_scoring import _BUILD_MARKERS

    chrom_of = {m[0]: m[1] for m in _BUILD_MARKERS}
    at: dict[tuple[str, int], str] = {}
    for rsid, chrom, p37, p38 in _BUILD_MARKERS:
        at[(chrom, p37)] = rsid
        at[(chrom, p38)] = rsid
    by_id: dict[str, int] = {}
    by_pos: dict[str, int] = {}
    for line in lines:
        if not line or line[0] == "#":
            continue
        f = line.split("\t", 3)
        if len(f) < 3:
            continue
        try:
            pos = int(f[1])
        except ValueError:
            continue
        chrom = _ucsc_name(f[0])
        hit = at.get((chrom, pos))
        if hit:
            by_pos.setdefault(hit, pos)
        if f[2] != ".":
            rs = _vcf_rsid(f[2])
            if rs in chrom_of and chrom_of[rs] == chrom and rs not in by_id:
                by_id[rs] = pos
                if len(by_id) == len(chrom_of):
                    break
    return {**by_pos, **by_id}


def _decide_vcf_build(header_build: Optional[str], marker_vote: dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(build, refusal code, reason). A VCF loads only on positive GRCh38
    evidence: the markers reach quorum for GRCh38, or the header states
    GRCh38 and no marker votes GRCh37. A header or a quorum naming another
    build is `wrong_build`; anything else, including a file nothing
    decides, is `unknown_build`. Pure."""
    voted = marker_vote.get("build")
    votes = marker_vote.get("votes") or {}
    if header_build == MIXED_BUILDS:
        return None, "unknown_build", "the header's contigs name more than one build"
    if header_build not in (None, "GRCh38"):
        return header_build, "wrong_build", f"the header states {header_build}"
    if voted not in (None, "unknown", "GRCh38"):
        return voted, "wrong_build", f"build markers vote {voted} ({votes})"
    if voted == "GRCh38":
        return "GRCh38", None, None
    if header_build == "GRCh38" and not votes.get("GRCh37"):
        return "GRCh38", None, None
    return None, "unknown_build", (f"no positive GRCh38 evidence (header {header_build or 'silent'}, "
                                   f"markers {voted} {votes})")


def _vcf_text_lines(file_path: str):
    """The file's lines, decoded, read in binary with each line bounded:
    a line longer than _VCF_MAX_LINE refuses the file."""
    import gzip
    with open(file_path, "rb") as fh:
        gz = fh.read(2) == b"\x1f\x8b"
    with (gzip.open(file_path, "rb") if gz else open(file_path, "rb")) as f:
        while True:
            raw = f.readline(_VCF_MAX_LINE)
            if not raw:
                return
            if len(raw) == _VCF_MAX_LINE and not raw.endswith(b"\n"):
                raise VCFRejected(f"a line is longer than {_VCF_MAX_LINE} bytes")
            yield raw.decode("utf-8", "replace")


def _check_vcf_build(file_path: str, raw_header: str, log) -> str:
    """Refuse a VCF that is not shown to be GRCh38, before anything is
    deleted or written. A header that states another build is refused
    without reading further; otherwise the records are read once for the
    build markers."""
    from ..services.prs_scoring import _vote_build

    header_build = _vcf_header_build(raw_header)
    vote: dict = {}
    if header_build in (None, "GRCh38"):
        vote = _vote_build(_vcf_marker_positions(_vcf_text_lines(file_path)))
    build, code, why = _decide_vcf_build(header_build, vote)
    if code:
        raise VCFRejected(f"not shown to be GRCh38: {why}", code)
    log(f"Preflight: build {build} (header {header_build or 'silent'}, "
        f"markers {vote.get('build')} {vote.get('votes')})")
    return build


def _preflight_vcf(file_path: str, VCF, log, peek: int = 2000) -> dict:
    """Everything about the file that can refuse the job, checked before the
    user's genome is deleted: exactly one sample, chromosome names the
    annotation tables can join, and the GRCh38 build (HUD-127). Returns
    what the loader needs to know."""
    try:
        vcf = VCF(file_path)
    except Exception as e:  # noqa: BLE001 — htslib's own error types
        raise VCFRejected(f"not a readable VCF: {e}") from None
    try:
        raw_header = vcf.raw_header or ""
        samples = list(vcf.samples)
        if len(samples) != 1:
            raise VCFRejected(
                f"the file has {len(samples)} samples; the loader takes exactly one "
                "(bcftools view -s <sample> to extract yours)",
                "multi_sample" if samples else "no_sample")
        seen: list[str] = []
        for i, v in enumerate(vcf):
            if v.CHROM not in seen:
                seen.append(v.CHROM)
            if i >= peek:
                break
    finally:
        vcf.close()
    if not seen:
        raise VCFRejected("the file has no variant records", "no_variants")
    style = _vcf_chrom_style(seen)
    if style == 'unknown':
        raise VCFRejected(
            f"chromosomes are named like {seen[0]!r}; the loader needs chr1..chrM "
            "(UCSC) or 1..MT (Ensembl) names", "chrom_names")
    log(f"Preflight: sample {samples[0]!r}, {style} chromosome names ({', '.join(seen[:6])}"
        + (", ..." if len(seen) > 6 else "") + ")")
    build = _check_vcf_build(file_path, raw_header, log)
    return {"sample": samples[0], "chrom_style": style, "build": build}


def _trim_alleles(pos: int, ref: str, alt: str) -> tuple[int, str, str]:
    """Drop the bases REF and ALT share, as `bcftools norm` does: shared
    suffix first, then shared prefix (advancing POS). One base always stays.
    Symbolic alleles (`*`, `<DEL>`) are left alone."""
    if alt.startswith('<') or alt == '*':
        return pos, ref, alt
    while len(ref) > 1 and len(alt) > 1 and ref[-1] == alt[-1]:
        ref, alt = ref[:-1], alt[:-1]
    while len(ref) > 1 and len(alt) > 1 and ref[0] == alt[0]:
        ref, alt = ref[1:], alt[1:]
        pos += 1
    return pos, ref, alt


def _format_int(variant, key: str) -> Optional[int]:
    """One integer FORMAT value for the (only) sample, or None when the
    field is absent or missing (htslib spells missing as INT32_MIN)."""
    try:
        arr = variant.format(key)
    except Exception:  # noqa: BLE001
        return None
    if arr is None:
        return None
    try:
        v = int(arr[0][0])
    except (IndexError, TypeError, ValueError):
        return None
    return v if v >= 0 else None


def _vcf_record_lines(variant, user_escaped: str, *, split_multiallelic: bool,
                      has_dp: bool, has_gq: bool, genotype_fields, chrom_rename) -> list[str]:
    """COPY lines for one VCF record: none for a filtered call, one for a
    biallelic site, one per ALT when a multi-allelic record is split here.

    cyvcf2's `genotypes[0]` is `[allele, ..., phased]`, so the trailing phase
    flag is separated before the alleles are read and preserved as `|` on
    phased diploid calls; a haploid chrY call is `[1, False]` and used to load
    as the genotype "1/False". `genotype_fields` is the bundle loader's, so
    the two loaders agree by construction.
    """
    if variant.FILTER is not None:          # anything but PASS or '.'
        return []
    filt = 'PASS' if 'PASS' in variant.FILTERS else '.'

    chrom = variant.CHROM
    if not chrom.startswith('chr'):
        chrom = chrom_rename.get(chrom, chrom)
    rsid = _vcf_rsid(variant.ID) or '\\N'
    qual = str(variant.QUAL) if variant.QUAL is not None else '\\N'
    dp = _format_int(variant, 'DP') if has_dp else None
    gq = _format_int(variant, 'GQ') if has_gq else None
    depth = str(dp) if dp is not None else '\\N'
    gqs = str(gq) if gq is not None else '\\N'
    raw_gt = list(variant.genotypes[0])
    phased = bool(raw_gt[-1]) if len(raw_gt) >= 2 else False
    alleles = raw_gt[:-1]
    ref = variant.REF
    alts = variant.ALT or []

    if len(alts) > 1 and split_multiallelic:
        # bcftools norm -m -: one record per ALT, and in each the other ALTs
        # read as reference (1/2 becomes 1/0 and 0/1), no left-alignment.
        out = []
        for k, alt in enumerate(alts, 1):
            mapped = [a if a < 0 else (1 if a == k else 0) for a in alleles]
            genotype, zygosity = genotype_fields(mapped, phased=phased)
            pos, r, a = _trim_alleles(variant.POS, ref, alt)
            out.append(f"{chrom}\t{pos}\t{rsid}\t{r}\t{a}\t{qual}\t{filt}\t{genotype}\t{zygosity}"
                       f"\t{depth}\t{gqs}\t{user_escaped}")
        return out

    genotype, zygosity = genotype_fields(alleles, phased=phased)
    alt = ','.join(alts)
    return [f"{chrom}\t{variant.POS}\t{rsid}\t{ref}\t{alt}\t{qual}\t{filt}\t{genotype}\t{zygosity}"
            f"\t{depth}\t{gqs}\t{user_escaped}"]


@dna_notify.watched
@_usage.genome_job("vcf")
def _process_vcf_background(job_id: str, file_path: str, user_id: str):
    """Background task to process VCF file using fast COPY loading.

    Order matters: everything that can refuse the file (sample count,
    chromosome names) and the normalization run happen before the user's
    existing genome is deleted; the DELETE + COPY + index rebuild run under
    the per-user import lock the bundle loader also takes. On failure the
    uploaded file stays on disk so the job can be retried; only a success
    (or an explicit job delete) removes it.
    """
    import sys
    import time
    import traceback
    from io import StringIO

    def log(msg):
        """Debug logger that flushes immediately."""
        print(f"[VCF {job_id[:8]}] {scrub_text(str(msg))}", flush=True)

    log(f"=== STARTING VCF PROCESSING (COPY mode) ===")
    log(f"File: {file_path}, User: {user_id}")
    # Owner ids are integers since m099; this worker escapes it as a string
    # for COPY, which crashed after the DELETE and the index drops.
    user_id = str(user_id)
    original_path = Path(file_path)
    normalized = original_path.with_name(original_path.name + ".normalized.vcf.gz")

    sys.path.insert(0, str(Path(__file__).parent.parent.parent))

    try:
        from ..database import get_raw_connection, return_raw_connection
        from ..services.genome_bundle import genotype_fields
        from ..services.genome_store import GenomeSource, ImportInProgress, load_genome, report_progress
        from pipeline.clinvar_vcf import CHROM_RENAME
        from cyvcf2 import VCF
    except ImportError as e:
        log(f"FAILED to import: {e}")
        try:
            _set_job_failed(job_id, "error")
        except Exception as e2:  # noqa: BLE001
            log(f"Could not record the failure: {e2}")
        return

    # Get raw psycopg2 connection for COPY support
    raw_conn = get_raw_connection()
    cursor = raw_conn.cursor()
    start_time = time.time()
    processed = 0
    reported = 0
    succeeded = False

    def set_job(msg, current=None, total=None):
        # `error_message` doubles as the progress line while a job runs —
        # the page shows it under the bar, and every loader writes it this
        # way. A failure overwrites it with the reason, alongside
        # status = 'failed'. Deliberate, not a bug to fix.
        sets, params = ["error_message = %s"], [msg]
        if current is not None:
            sets.append("progress_current = %s"); params.append(current)
        if total is not None:
            sets.append("progress_total = %s"); params.append(total)
        params.append(job_id)
        cursor.execute(f"UPDATE upload_jobs SET {', '.join(sets)} WHERE id = %s", params)
        raw_conn.commit()

    def fail_job(code):
        # HUD-78: a code and its fixed sentence, never the exception's text
        # (which is logged above): htslib and bcftools messages carry paths.
        try:
            raw_conn.rollback()
            line = _genome_kept_line(user_id, job_id, _genome_text(code)) if code == "error" else None
            _set_job_failed(job_id, code, line, conn=cursor)
            raw_conn.commit()
        except Exception as e:  # noqa: BLE001
            log(f"Could not record the failure: {e}")
        try:
            from ..services import funnel
            funnel.genome_import_event(user_id, "genome_import_failed", kind="vcf", source="vcf",
                                       reason="busy" if code == "busy" else
                                       ("import_error" if code == "error" else "malformed_input"),
                                       code=code, duration_s=time.time() - start_time)
        except Exception:  # noqa: BLE001
            pass

    try:
        cursor.execute(
            "UPDATE upload_jobs SET status = %s, started_at = COALESCE(started_at, %s), "
            "error_message = %s WHERE id = %s",
            ('processing', datetime.now().isoformat(), 'Checking the VCF...', job_id))
        raw_conn.commit()

        # Refuse what cannot load — before the DELETE, not after it.
        info = _preflight_vcf(file_path, VCF, log)

        estimated_total = _estimate_vcf_variant_count(file_path)
        log(f"Estimated: {estimated_total:,} variants")
        set_job(f'Loading ~{estimated_total:,} variants...', total=estimated_total)

        # Left-normalize against the reference so the (chrom, pos, ref, alt)
        # tuples here are the ones ClinVar's normalized table has — the join
        # is allele-exact (m124), and an indel spelled two ways never meets
        # itself. Skipped, with a note, when the reference is not on the
        # volume yet; `pipeline.cli import-clinvar` puts it there. Runs
        # before the DELETE so a bcftools failure costs nothing.
        normalized_ok = False
        try:
            from pipeline.clinvar_vcf import CACHE_DIR, normalize_vcf
            ref_dir = CACHE_DIR / "reference"
            reference = ref_dir / "hg38.fa.bgz"
            if not reference.exists():
                from ..services import blob_store
                from ..services.imports.genome_array.reference import verify_reference
                if blob_store.hydrate_reference_file(reference, "reference/hg38.fa.bgz", log=log):
                    for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                        (ref_dir / sidecar).unlink(missing_ok=True)
                    try:
                        verify_reference(reference, log=log)
                    except Exception:
                        reference.unlink(missing_ok=True)
                        for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                            (ref_dir / sidecar).unlink(missing_ok=True)
                        raise
            if reference.exists():
                set_job('Normalizing variants against GRCh38...')
                norm_stats = normalize_vcf(original_path, reference, normalized,
                                           rename_chroms=(info["chrom_style"] == 'ensembl'),
                                           primary_only=False, log=log)
                log(f"Normalized: {norm_stats}")
                normalized_ok = True
            else:
                log("Reference not on the volume; loading the VCF as written (no left-normalization)")
        except Exception as e:  # noqa: BLE001
            log(f"Normalization skipped ({e}); loading the VCF as written")
        load_path = str(normalized) if normalized_ok else str(original_path)
        # Without the reference, multi-allelic records are split here the way
        # `bcftools norm -m -` would, minus the left-alignment; unsplit they
        # load as `C,A` rows that join no annotation at all.
        split_here = not normalized_ok

        # Open VCF file
        log(f"Opening VCF file ({Path(load_path).stat().st_size / 1e9:.1f} GB)...")
        vcf = VCF(load_path)
        has_dp = _header_has_format(vcf, 'DP')
        has_gq = _header_has_format(vcf, 'GQ')

        # Everything from here — the lock, the concordance sample, the
        # DELETE, the index drop, the COPY, the index rebuild and the
        # genome_sources row — is the canonical loader's (genome_store).
        set_job('Replacing existing variants...')
        user_escaped = user_id.replace('\\', '\\\\')
        counters = {"filtered": 0, "split": 0}
        from ..services.disclosure import position_hidden

        def batches(batch_size: int = 10000):
            lines: list[str] = []
            for variant in vcf:
                rows = _vcf_record_lines(variant, user_escaped, split_multiallelic=split_here,
                                         has_dp=has_dp, has_gq=has_gq,
                                         genotype_fields=genotype_fields, chrom_rename=CHROM_RENAME)
                # The stored tallies leave the positions hidden with APOE
                # out, like every other stored count (HUD-109).
                tallied = not position_hidden(variant.CHROM, variant.POS, variant.REF)
                if not rows:
                    if tallied:
                        counters["filtered"] += 1
                    continue
                if len(rows) > 1 and tallied:
                    counters["split"] += 1
                lines.extend(rows)
                if len(lines) >= batch_size:
                    yield lines
                    lines = []
            if lines:
                yield lines

        last_report = [0]

        def progress(n: int):
            # Every 100k variants, not every batch.
            if n // 100000 == last_report[0] // 100000:
                return
            last_report[0] = n
            elapsed = time.time() - start_time
            rate = n / elapsed if elapsed > 0 else 0
            remaining_sec = (estimated_total - n) / rate if rate > 0 else 0
            eta_msg = f'Loading: {n:,}/{estimated_total:,} ({rate:,.0f}/sec, ~{remaining_sec/60:.0f}min left)'
            # Its own connection: set_job commits `raw_conn`, which would
            # commit the half-loaded genome (HUD-133).
            report_progress(job_id, eta_msg, n, log)
            log(eta_msg)

        def snapshot(load_cur, platform):
            # On the load's cursor, inside its transaction (HUD-400).
            from ..services.genome_qc import snapshot_concordance_sample
            snapshot_concordance_sample(load_cur, int(user_id), platform=platform, log=log)

        cursor.execute("SELECT file_sha256 FROM upload_jobs WHERE id = %s", (job_id,))
        _sha_row = cursor.fetchone()
        # `counters` is the source's counts dict, so the non-PASS and split
        # tallies the row loop keeps land on the genome_sources row.
        source = GenomeSource(kind="wgs_vcf", build_in="GRCh38",
                              file_sha256=_sha_row[0] if _sha_row else None, job_id=job_id,
                              counts=counters)
        outcome = load_genome(raw_conn, user_id, source, batches(), VCF_COPY_COLUMNS,
                              log=log, progress=progress, snapshot=snapshot, clear_bundles=True)
        processed = outcome.rows
        # What the job reports: rows outside the hidden positions (HUD-109).
        reported = outcome.visible_rows if outcome.visible_rows is not None else processed
        skipped_filtered, split_records = counters["filtered"], counters["split"]

        load_time = time.time() - start_time
        log(f"Data load complete: {processed:,} variants in {load_time:.1f}s "
            f"({processed / load_time if load_time else 0:,.0f}/sec); "
            f"{skipped_filtered:,} non-PASS records skipped, {split_records:,} multi-allelic records split")

        # Update final status before annotations
        total_time = time.time() - start_time
        set_job(f'Loaded {reported:,} variants in {total_time/60:.1f}min. Running annotations...',
                current=reported, total=reported)
        succeeded = True

    except (VCFRejected, ImportInProgress) as e:
        log(f"REJECTED: {e}")
        fail_job("busy" if isinstance(e, ImportInProgress) else getattr(e, "code", "malformed_input"))

    except Exception as e:
        log(f"EXCEPTION: {e}")
        log(traceback.format_exc())
        fail_job("error")

    finally:
        # The loader restores the indexes and releases the lock itself.
        try:
            raw_conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return_raw_connection(raw_conn)

        # The normalized copy and its index are derived; the upload itself
        # stays after a failure so a retry has something to retry.
        leftovers = [normalized, normalized.with_name(normalized.name + ".tbi")]
        if succeeded:
            leftovers.append(original_path)
        for leftover in leftovers:
            try:
                leftover.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                log(f"Could not remove {leftover.name}: {e}")
        log("Uploaded file cleaned up" if succeeded else "Upload kept on disk for retry")

    if not succeeded:
        return

    # Annotations, supplements and the derived views — shared with the
    # .genome importer so the two loaders cannot drift.
    try:
        from ..services.genome_qc import run_qc
        from ..database import get_db_context as _gdc
        with _gdc() as _c:
            sha = _c.execute("SELECT file_sha256 FROM upload_jobs WHERE id = ?", [job_id]).fetchone()
            run_qc(_c, int(user_id), job_id=job_id, vcf_path=file_path,
                   file_sha256=sha["file_sha256"] if sha else None, log=log)
    except Exception as e:  # noqa: BLE001
        log(f"QC error (non-fatal): {e}")
    from ..services.genome_bundle import after_variants_loaded
    insights_started = after_variants_loaded(user_id, job_id, log=log)
    insights_note = ' DNA insights regenerating.' if insights_started else ''

    # Mark complete
    raw_conn = get_raw_connection()
    cursor = raw_conn.cursor()
    try:
        total_time = time.time() - start_time
        cursor.execute(
            "UPDATE upload_jobs SET status = %s, error_message = %s, completed_at = %s WHERE id = %s",
            ('completed', f'Complete: {reported:,} variants in {total_time/60:.1f}min.{insights_note}',
             datetime.now().isoformat(), job_id)
        )
        raw_conn.commit()
        log(f"=== COMPLETE: {processed:,} variants in {total_time/60:.1f}min ===")
    finally:
        return_raw_connection(raw_conn)
    from ..services import funnel
    funnel.genome_imported(user_id, "vcf", reported)
    funnel.genome_import_event(user_id, "genome_import_completed", kind="vcf", source="vcf", primary=True,
                               sites_bucket=funnel.sites_bucket(reported),
                               duration_s=time.time() - start_time)


def _header_has_format(vcf, key: str) -> bool:
    """Whether the header declares a FORMAT field, so the row loop does not
    ask cyvcf2 for one that is not there five million times."""
    try:
        vcf.get_header_type(key, order=[2])   # 2 = BCF_HL_FMT: FORMAT lines only
        return True
    except KeyError:
        return False
    except Exception:  # noqa: BLE001
        return True


@dna_notify.watched
@_usage.genome_job("genome")
def _process_genome_background(job_id: str, file_path: str, user_id: str, source: str = "bundle"):
    """Background task for a .genome bundle: unpack, validate, load, annotate.
    `source` is the analytics enum: "bundle" for an upload, "genome_computer"
    when genome_connect fetched it."""
    import hashlib
    import time
    import traceback
    from ..database import get_db_context as _ctx
    from ..services import funnel
    from ..services.genome_bundle import BundleError, after_variants_loaded, import_bundle

    def log(msg):
        print(f"[GENOME {job_id[:8]}] {scrub_text(str(msg))}", flush=True)

    started = time.time()
    path = Path(file_path)
    with _ctx() as conn:
        _update_job_status(conn, job_id, 'processing', error_message='Checking bundle...')
        filename = conn.execute("SELECT filename FROM upload_jobs WHERE id = ?",
                                (job_id,)).fetchone()['filename']

    try:
        h = hashlib.sha256()
        with path.open('rb') as f:
            while chunk := f.read(1024 * 1024):
                h.update(chunk)
        result = import_bundle(path, user_id, filename=filename, archive_sha256=h.hexdigest(),
                               job_id=job_id, log=log, scratch_parent=path.parent)
    except BundleError as e:
        # The archive stays on disk so the job can be retried; the job's
        # explicit delete removes it. The reason is logged; the person reads
        # a fixed sentence (HUD-78): BundleError text can carry paths and
        # member names.
        log(f"REJECTED: {e}")
        code = e.code if e.code in ("wrong_build", "unknown_build") else "malformed_input"
        _set_job_failed(job_id, code, GENOME_BUNDLE_REFUSED.get(code, GENOME_BUNDLE_UNREADABLE))
        funnel.genome_import_event(user_id, "genome_import_failed", kind="genome_bundle", source=source,
                                   reason=code, code=code,
                                   duration_s=time.time() - started)
        return
    except Exception as e:
        log(f"EXCEPTION: {e}")
        log(traceback.format_exc())
        from ..services.genome_store import ImportInProgress
        code = "busy" if isinstance(e, ImportInProgress) else "error"
        _set_job_failed(job_id, code,
                        _genome_kept_line(user_id, job_id, _genome_text(code)) if code == "error" else None)
        funnel.genome_import_event(user_id, "genome_import_failed", kind="genome_bundle", source=source,
                                   reason="busy" if code == "busy" else "import_error", code=code,
                                   duration_s=time.time() - started)
        return

    try:
        path.unlink()
    except OSError:
        pass

    try:
        from ..services.genome_qc import run_qc
        from ..database import get_db_context as _gdc
        with _gdc() as _c:
            run_qc(_c, int(user_id), job_id=job_id, file_sha256=h.hexdigest(), log=log)
    except Exception as e:  # noqa: BLE001
        log(f"QC error (non-fatal): {e}")
    insights_started = after_variants_loaded(user_id, job_id, log=log)
    insights_note = ' DNA insights regenerating.' if insights_started else ''

    minutes = (time.time() - started) / 60
    with _ctx() as conn:
        _update_job_status(
            conn, job_id, 'completed',
            error_message=(f'Complete: {result.variants:,} variants, {result.pgx_calls} PGx calls, '
                           f'{result.prs_scores} polygenic scores in {minutes:.1f}min.{insights_note}'),
            progress_current=result.variants, progress_total=result.variants)
    log(f"=== COMPLETE: {result.variants:,} variants in {minutes:.1f}min ===")
    funnel.genome_imported(user_id, "genome_bundle", result.variants)
    funnel.genome_import_event(user_id, "genome_import_completed", kind="genome_bundle", source=source,
                               primary=True,
                               sites_bucket=funnel.sites_bucket(result.variants),
                               duration_s=time.time() - started)


_FUNNEL_KIND = {'vcf': 'vcf', 'genome': 'genome_bundle', 'array': 'array'}
_FUNNEL_SOURCE = {'vcf': 'vcf', 'genome': 'bundle', 'array': 'array'}

# Fixed failure messages for the array worker (spec §7 D5): never str(e)
# from a parser or the database.
ARRAY_FAILED = "The file couldn't be imported."
from ..services.genome_store import IMPORT_BUSY as ARRAY_BUSY  # noqa: E402
ARRAY_NO_REFERENCE = "The genome reference files aren't available on the server yet."


@dna_notify.watched
@_usage.genome_job("array")
def _process_array_background(job_id: str, file_path: str, user_id: str):
    """Background task for a 23andMe / AncestryDNA raw-data file.

    parse (pure, the importer) → load (genome_store, one transaction, §1's
    primary rule) → when the array became the primary genome, QC and the
    same downstream chain as the other loaders. An array behind whole-genome
    data records concordance and stops there: no rows, no insights.

    The raw file is deleted at every terminal state (spec §7 D1): a failed
    array import is re-uploaded, not retried. Status messages are fixed
    strings plus counts (D5); nothing from the file is logged (D3)."""
    import time
    from ..services import funnel
    from ..services.genome_store import ImportInProgress
    from ..services.imports import genome_array as GA
    from ..services.imports.contract import ImportContext, ImportError as ContractError

    def log(msg):
        print(f"[ARRAY {job_id[:8]}] {scrub_text(str(msg))}", flush=True)

    started = time.time()
    path = Path(file_path)
    uid = int(user_id)
    succeeded = False
    try:
        with get_db_context() as conn:
            _update_job_status(conn, job_id, 'processing', error_message='Reading the file...')
            row = conn.execute("SELECT filename, file_sha256 FROM upload_jobs WHERE id = ?", (job_id,)).fetchone()
        filename = row['filename'] if row else path.name

        try:
            providers = GA.production_providers(log=log)
        except Exception as e:  # noqa: BLE001 — chain/reference missing or unverified
            log(f"providers unavailable: {type(e).__name__}")
            _array_failed(job_id, uid, ARRAY_NO_REFERENCE, "providers", started=started)
            return

        ctx = ImportContext(user_id=uid, filename=filename, now=datetime.now(),
                            providers=providers, options={"job_id": job_id, "log": log})
        try:
            result = GA.parse(path, ctx)
        except ContractError as e:
            # The importer's messages are fixed sentences plus counts.
            log(f"refused: {e.code}")
            _array_failed(job_id, uid, str(e), e.code, started=started)
            return
        except Exception as e:  # noqa: BLE001
            log(f"parse error: {type(e).__name__}")
            _array_failed(job_id, uid, ARRAY_FAILED, "error", started=started)
            return

        d = result.summary.detected
        label = _array_label(d)
        # The calls outside the positions hidden with APOE (HUD-109): the
        # count the source row stores.
        _src = next((r.values for r in result.records if r.table == "genome_sources"), {})
        visible_calls = (_src.get("counts") or {}).get("called", 0)
        with get_db_context() as conn:
            _update_job_status(conn, job_id, 'processing',
                               error_message=f"{label}: loading {visible_calls:,} calls...",
                               progress_current=0, progress_total=result.summary.parsed)
        try:
            summary = GA.load(None, result, ctx)
        except ImportInProgress:
            _array_failed(job_id, uid, ARRAY_BUSY, "busy", started=started)
            return
        except ContractError as e:
            _array_failed(job_id, uid, str(e), e.code, started=started)
            return
        except Exception as e:  # noqa: BLE001
            log(f"load error: {type(e).__name__}")
            _array_failed(job_id, uid, ARRAY_FAILED, "error", started=started)
            return
        succeeded = True
    finally:
        # D1: the raw upload is gone whatever happened.
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log("could not remove the upload")

    primary = summary.detected.get("primary", True)
    src = next(r.values for r in result.records if r.table == "genome_sources")
    sites = (src.get("coverage") or {}).get("sites_assayed") or 0
    call_rate = (src.get("coverage") or {}).get("call_rate")
    unlifted = (src.get("counts") or {}).get("unlifted", 0)
    insights_note = ''
    if primary:
        try:
            from ..services.genome_qc import run_qc
            with get_db_context() as conn:
                run_qc(conn, uid, job_id=job_id, file_sha256=src.get("file_sha256"), platform="array", log=log)
        except Exception as e:  # noqa: BLE001
            log(f"QC error (non-fatal): {type(e).__name__}")
        from ..services.genome_bundle import after_variants_loaded
        if after_variants_loaded(str(uid), job_id, log=log):
            insights_note = ' DNA insights regenerating.'
        message = (f"Complete: {label} · {sites:,} sites assayed"
                   + (f", {call_rate:.1%} call rate" if call_rate is not None else "")
                   + f", {unlifted:,} not lifted to GRCh38.{insights_note}")
    else:
        conc = summary.detected.get("concordance") or {}
        rate = conc.get("rate")
        message = (f"Kept alongside your whole genome: {label} agrees at "
                   + (f"{rate:.1%} of {conc.get('sites', 0):,} shared sites" if rate is not None
                      else "no shared sites")
                   + ". Your whole-genome data was not replaced.")
    with get_db_context() as conn:
        _update_job_status(conn, job_id, 'completed', error_message=message,
                           progress_current=result.summary.parsed, progress_total=result.summary.parsed)
    log(f"complete in {(time.time() - started) / 60:.1f}min, primary={primary}")
    funnel.genome_import_event(uid, "genome_import_completed", kind="array", source="array",
                               vendor=d.get("vendor"),
                               chip=d.get("chip") or "unknown", primary=bool(primary),
                               sites_bucket=funnel.sites_bucket(sites),
                               duration_s=time.time() - started)
    if primary:
        funnel.genome_imported(uid, "array", sites)


def _array_label(detected: dict) -> str:
    from ..services.genome_sources import chip_label
    return chip_label({"kind": "array", "vendor": detected.get("vendor"), "chip": detected.get("chip")}) \
        or "Genotyping chip"


# The array importer's codes (contract.ImportError subclasses) that are not
# GENOME_ERRORS keys, mapped onto one.
_ARRAY_CODE = {"import_error": "error", "raw_too_large": "too_large"}


def _array_failed(job_id: str, user_id: int, message: str, reason: str, started=None) -> None:
    """`message` is a fixed sentence: ARRAY_* or the importer's own refusal
    (contract.ImportError: a sentence plus counts, never file content)."""
    code = _ARRAY_CODE.get(reason, reason)
    if code not in GENOME_ERRORS:
        code = "error"
    if message == ARRAY_FAILED:
        message = _genome_kept_line(user_id, job_id, message)
    try:
        _set_job_failed(job_id, code, message[:300])
    except Exception:  # noqa: BLE001
        print(f"[ARRAY {job_id[:8]}] could not record the failure", flush=True)
    from ..services import funnel
    funnel.genome_import_event(user_id, "genome_import_failed", kind="array", source="array",
                               reason=reason, code=code,
                               duration_s=(time.time() - started) if started else None)


def _classify_dna_filename(filename: str) -> tuple[str, str]:
    """(job_type, stored suffix) for a genome upload, or 400.

    A VCF is `.vcf` / `.vcf.gz`; anything in `is_bundle_filename` is a
    .genome bundle, stored with a suffix that says which archive it is."""
    from ..services.genome_bundle import is_bundle_filename

    name = (filename or "").lower()
    if name.endswith(('.vcf', '.vcf.gz')):
        return 'vcf', ('.vcf.gz' if name.endswith('.gz') else '.vcf')
    if name.endswith(('.txt', '.txt.gz')):
        # A 23andMe / AncestryDNA raw-data file; confirmed by content when
        # the upload is complete (`_resolve_by_content`).
        return 'array', ('.txt.gz' if name.endswith('.gz') else '.txt')
    if is_bundle_filename(name):
        # A .zip is either a .genome bundle or a vendor's zipped .txt; which
        # one is decided from its content, never its name.
        return 'genome', ('.genome.zip' if name.endswith('.zip') else '.genome.tar')
    raise _genome_refusal("unsupported_format")


# A genotyping-array raw-data file is a few tens of MB; anything bigger is
# not one (spec §7 R3).
MAX_ARRAY_UPLOAD_SIZE = 64 * 1024 * 1024

ARRAY_REFUSED = "This isn't a 23andMe or AncestryDNA raw-data file."
ARRAY_TOO_LARGE = "A raw-data file must be at most 64 MB."
ARRAY_ZIP_TOO_MANY = "The zip must contain exactly one .txt file."
DISPATCH_FAILED = "The upload couldn't be started. Try again."

# HUD-78: every genome refusal and every failed genome job carries one of
# these codes beside a fixed sentence. The HTTP refusals answer
# {"detail": <sentence>, "code": <code>} (backend/errors.py); a failed job
# stores them in upload_jobs.error_code / status_line, and error_message
# carries the same sentence for older iOS builds. No sentence ever echoes an
# exception, file content, a path, a hash or an id: the cause is logged.
# A code's sentence can vary with the case (the array and genome size caps,
# the array importer's own fixed refusals), so `detail` may override it.
GENOME_ERRORS: dict[str, tuple[int, str]] = {
    "unsupported_format": (400, "This file isn't a 23andMe or AncestryDNA raw-data file, a VCF or a "
                                ".genome file."),
    "refused_vendor": (400, "{vendor} raw-data files can't be imported. 23andMe and AncestryDNA "
                            "files are supported."),
    "too_large": (413, "This file is over {gb} GB."),
    "zip_contents": (400, ARRAY_ZIP_TOO_MANY),
    "damaged": (400, "The zip file is damaged."),
    "empty_file": (400, "This file is empty."),
    "malformed_input": (422, "This VCF couldn't be read. Export it again and upload it unedited."),
    # Why a VCF was refused, in fixed words (the loader's own reason, which
    # can quote the file, stays in the log).
    "multi_sample": (422, "This VCF has more than one sample. Export a single-sample VCF."),
    "no_sample": (422, "This VCF has no sample column, so it has no genotypes. Export a VCF with "
                       "your genotypes."),
    "no_variants": (422, "This VCF has no variant records."),
    "chrom_names": (422, "This VCF's chromosome names aren't recognized. Export it with chr1 to chrM "
                         "or 1 to MT names."),
    "wrong_build": (422, "This VCF uses a reference genome other than GRCh38. Download the GRCh38 (hg38) version "
                         "from your sequencing provider."),
    "unknown_build": (422, "We couldn't tell which reference genome this VCF uses. Download the GRCh38 "
                           "(hg38) version from your sequencing provider."),
    "would_overwrite": (409, "A genome is already imported, so nothing was changed."),
    "busy": (409, ARRAY_BUSY),
    "providers": (503, ARRAY_NO_REFERENCE),
    "no_room": (507, "The server doesn't have room for this file right now. Try again later."),
    "upload_interrupted": (400, "The upload stopped partway. Choose the file again to resume."),
    "interrupted": (500, "The import was interrupted by a server restart. Retry it to load it again."),
    "error": (500, ARRAY_FAILED),
}
# The chunked protocol's own codes: the client acts on them (resume from
# `received`), and the person never reads them.
CHUNK_PROTOCOL_CODES = ("offset_mismatch", "piece_too_large")
GENOME_BUNDLE_REFUSED = {
    "wrong_build": "This .genome file doesn't match GRCh38. "
                   "Download the GRCh38 (hg38) version from your sequencing provider.",
    "unknown_build": "We couldn't confirm this .genome file is GRCh38. Download the GRCh38 (hg38) version "
                     "from your sequencing provider.",
}
GENOME_BUNDLE_UNREADABLE = "This .genome file couldn't be read. Download it again and upload it unedited."


def _genome_text(code: str, detail: Optional[str] = None, **fmt) -> str:
    template = GENOME_ERRORS.get(code, GENOME_ERRORS["error"])[1]
    if detail is not None:
        return detail
    try:
        return template.format(**fmt)
    except (KeyError, IndexError):
        return GENOME_ERRORS["error"][1]


def _genome_refusal(code: str, detail=None, status: Optional[int] = None, **fmt):
    """The CodedHTTPException for a genome refusal. `detail` overrides the
    table's sentence (a dict for the chunked protocol's resumable answers)."""
    from ..errors import CodedHTTPException
    if code in GENOME_ERRORS:
        default_status = GENOME_ERRORS[code][0]
    else:
        default_status = 409 if code == "offset_mismatch" else 413
    text = detail if isinstance(detail, dict) else _genome_text(code, detail, **fmt)
    return CodedHTTPException(status_code=status or default_status, code=code, detail=text)


def _genome_too_large():
    return _genome_refusal("too_large", gb=_max_genome_upload_size() // (1024 ** 3))


GENOME_KEPT = "Your previous genome is unchanged."


def _genome_kept_line(user_id, job_id: str, line: str) -> str:
    """`line` plus GENOME_KEPT when the person still has a genome this job
    didn't write: a load is one transaction (HUD-133), so a failed one
    leaves the genome they had (HUD-400). A first import, or a job that
    failed after its own genome was committed, gets `line` alone. Never
    raises; on any doubt it says nothing extra."""
    try:
        uid = int(user_id)
        with get_db_context() as c:
            row = c.execute("SELECT job_id FROM genome_sources WHERE user_id = ? AND is_primary LIMIT 1",
                            (uid,)).fetchone()
            if row is not None:
                kept = row["job_id"] != job_id
            else:
                # A genome from before genome_sources has no source row.
                kept = c.execute("SELECT 1 FROM variants WHERE user_id = ? LIMIT 1",
                                 (uid,)).fetchone() is not None
    except Exception:  # noqa: BLE001
        return line
    return f"{line} {GENOME_KEPT}" if kept else line


def _set_job_failed(job_id: str, code: str, status_line: Optional[str] = None, conn=None) -> str:
    """Mark a job failed with a code and its fixed sentence, in error_code,
    status_line and error_message (older iOS builds read the last). Returns
    the sentence. `conn` is an open connection to use (the VCF worker's raw
    one, with %s placeholders), else one is opened."""
    line = (status_line or _genome_text(code))[:300]
    if conn is not None:
        conn.execute("UPDATE upload_jobs SET status = %s, error_message = %s, error_code = %s, "
                     "status_line = %s, completed_at = %s WHERE id = %s",
                     ('failed', line, code, line, datetime.now().isoformat(), job_id))
    else:
        with get_db_context() as c:
            _update_job_status(c, job_id, 'failed', error_message=line, error_code=code)
    return line


def _create_private(path: Path):
    """A new upload file, owner-only (T5: 0600, never pre-existing)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, 'wb')


def _head_vendor(head: bytes) -> Optional[str]:
    """The vendor a file's first bytes declare ("23andme", "ancestry",
    "refused:<vendor>"), or None — for the streaming size cap only, before
    the whole file is on disk. Plain text, gzip, or the first member of a
    zip (from its local header). Never raises."""
    import zlib
    from ..services.imports.genome_array.formats import sniff_vendor
    try:
        data = head
        if head[:2] == b"\x1f\x8b":
            data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(head, 16384)
        elif head[:4] == b"PK\x03\x04" and len(head) >= 30:
            import struct
            method = struct.unpack("<H", head[8:10])[0]
            n, m = struct.unpack("<HH", head[26:30])
            body = head[30 + n + m:]
            if method == 8:
                data = zlib.decompressobj(-zlib.MAX_WBITS).decompress(body, 16384)
            elif method == 0:
                data = body
            else:
                return None
        return sniff_vendor(data[:16384].decode("utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001
        return None


def _resolve_by_content(file_path: Path, job_type: str) -> str:
    """The job type from the file's bytes (spec §3, §7 R1). A zip with a
    bundle manifest stays a bundle; a vendor raw-data file, plain, gzipped
    or zipped, is an array; a raw-data file from a provider we don't read is
    refused by name. Raises a coded HTTPException (GENOME_ERRORS) with a
    fixed message."""
    if job_type not in ('array', 'genome'):
        return job_type
    if job_type == 'array' and file_path.stat().st_size > MAX_ARRAY_UPLOAD_SIZE:
        raise _genome_refusal("too_large", ARRAY_TOO_LARGE)
    from ..services.imports import genome_array as GA
    from ..services.imports.contract import MalformedInput
    from ..services.imports.genome_array.container import MAX_ZIP_ENTRIES, container_of, zip_entry_count
    from ..services.imports.genome_array.formats import refused_name
    with open(file_path, 'rb') as f:
        head = f.read(8)
    if container_of(head) == 'zip':
        # The declared entry count, read from the End-Of-Central-Directory
        # record, before anything calls ZipFile() (which parses every entry).
        try:
            entries = zip_entry_count(file_path)
        except MalformedInput:
            raise _genome_refusal("damaged")
        if entries > MAX_ZIP_ENTRIES:
            # Too many members to be a vendor's zipped .txt: only a bundle
            # can be this, and the bundle loader judges it.
            if job_type == 'array':
                raise _genome_refusal("zip_contents")
            return 'genome'
    kind = GA.sniff(file_path, head)
    if kind == 'bundle':
        return 'genome'
    if kind in GA.FORMATS:
        if file_path.stat().st_size > MAX_ARRAY_UPLOAD_SIZE:
            raise _genome_refusal("too_large", ARRAY_TOO_LARGE)
        return 'array'
    if kind and kind.startswith('refused:'):
        raise _genome_refusal("refused_vendor", vendor=refused_name(kind.split(':', 1)[1]))
    if job_type == 'array':
        raise _genome_refusal("unsupported_format", ARRAY_REFUSED)
    return job_type


def _dispatch_dna_job(user: User, original_filename: str, file_path: Path, job_type: str,
                      background_tasks: BackgroundTasks) -> dict:
    """Record the job and start the loader for it. Shared by the single-shot
    and chunked uploads so there is one place that decides which worker runs."""
    try:
        job_type = _resolve_by_content(file_path, job_type)
    except HTTPException:
        file_path.unlink(missing_ok=True)
        raise
    # Idempotent on the file's hash: the same file twice is one genome
    # record and one QC report, not a second load. Per person: someone
    # else's identical file is a different import.
    from ..services.annotation_runs import sha256_of
    digest = sha256_of(file_path)
    with get_db_context() as conn:
        dup = conn.execute("""
            SELECT id, status FROM upload_jobs
            WHERE user_id = ? AND file_sha256 = ? AND status IN ('completed', 'processing', 'pending')
            ORDER BY created_at DESC LIMIT 1
        """, [user.user_id, digest]).fetchone() if conn is not None else None
        if dup:
            try:
                file_path.unlink()
            except OSError:
                pass
            from ..services import funnel
            funnel.genome_import_event(user.user_id, "genome_import_duplicate",
                                       kind=_FUNNEL_KIND.get(job_type, job_type),
                                       source=_FUNNEL_SOURCE.get(job_type, "other"))
            # HUD-78: one answer for every kind, coded, and the message no
            # longer carries the hash or the job id.
            return {"job_id": dup["id"], "status": dup["status"], "duplicate": True,
                    "code": "already_imported", "message": "Already imported."}
        active = conn.execute("""
            SELECT id FROM upload_jobs
            WHERE user_id = ? AND job_type IN ('vcf', 'genome', 'array')
              AND status IN ('pending', 'processing')
            LIMIT 1
        """, [user.user_id]).fetchone() if conn is not None else None
        if active:
            file_path.unlink(missing_ok=True)
            raise CodedHTTPException(
                status_code=409,
                code="already_in_progress",
                detail="A genome import is already running. Wait for it to finish before uploading another.",
            )
        job_id = _create_job(conn, user.user_id, job_type, original_filename, str(file_path))
        if conn is not None:
            conn.execute("UPDATE upload_jobs SET file_sha256 = ? WHERE id = ?", [digest, job_id])
            conn.commit()
    worker = {'genome': _call_process_genome_background, 'array': _process_array_background}.get(
        job_type, _call_process_vcf_background)
    try:
        _enqueue_dna_worker(worker, job_id, str(file_path), user.user_id, user_id=user.user_id)
    except CodedHTTPException:
        with get_db_context() as conn:
            if conn is not None:
                _update_job_status(conn, job_id, 'failed', error_message='Server busy; please retry.')
                conn.commit()
        raise
    return {
        "job_id": job_id,
        "status": "pending",
        "duplicate": False,
        "code": None,
        "file_sha256": digest,
        "message": f"{job_type} upload started. Poll /api/upload/jobs/{job_id} for status.",
    }


def _refuse_without_room(user_dir: Path, size: int, job_type: str) -> None:
    """507 when the volume cannot hold the upload. A bundle is unpacked
    beside the archive before it loads, so it needs room for both. Refusing
    now beats a job that fails after the upload."""
    needed = size * (2 if job_type == 'genome' else 1)
    free = shutil.disk_usage(user_dir).free
    if free < needed:
        logger.warning("genome upload: not enough space (%d MB free, %d MB needed)",
                       free // (1024 ** 2), needed // (1024 ** 2))
        raise _genome_refusal("no_room")


@router.post("/dna")
async def upload_dna(
    request: Request,
    file: UploadFile = File(...),
    background_tasks: BackgroundTasks = None,
    user: User = Depends(require_auth),
):
    """
    Upload a genome in one request: a VCF (.vcf / .vcf.gz) or a .genome bundle
    from genome.computer, packaged as a tar or zip.

    Cloudflare stops any single request over 100 MB before it gets here, so
    the page uses the chunked endpoints below; this stays for small files and
    scripts. Processing is asynchronous - returns a job ID to poll for status.
    """
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/upload/dna")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many genome uploads in the last hour. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    job_type, suffix = _classify_dna_filename(file.filename)

    # Same ceiling and the same room-on-the-volume check the chunked session
    # makes; the multipart body's Content-Length is an upper bound on the file.
    declared = request.headers.get("content-length")
    declared = int(declared) if declared and declared.isdigit() else 0
    if declared > _max_genome_upload_size():
        raise _genome_too_large()

    # Save file to disk (streaming to handle large files, off the event loop)
    def _prep_target() -> Path:
        user_dir = _ensure_upload_dir(user.email)
        _refuse_without_room(user_dir, declared, job_type)
        return user_dir / f"dna_{uuid.uuid4()}{suffix}"

    file_path = await run_in_threadpool(_prep_target)

    try:
        # Stream file to disk. A raw-data file is capped at 64 MB while it
        # streams, as soon as it is known to be one: from its name, or from
        # its first bytes (a .zip is only known by content).
        total = 0
        array_known = job_type == 'array'
        head = b""
        f = await run_in_threadpool(_create_private, file_path)
        try:
            while chunk := await file.read(1024 * 1024):  # 1MB chunks
                total += len(chunk)
                if total > _max_genome_upload_size():
                    raise _genome_too_large()
                if not array_known and len(head) < 65536:
                    head += chunk[:65536 - len(head)]
                    if len(head) >= 65536 or total >= MAX_ARRAY_UPLOAD_SIZE:
                        array_known = _head_vendor(head) is not None
                if array_known and total > MAX_ARRAY_UPLOAD_SIZE:
                    raise _genome_refusal("too_large", ARRAY_TOO_LARGE)
                await run_in_threadpool(f.write, chunk)
        finally:
            await run_in_threadpool(f.close)
        if total == 0:
            raise _genome_refusal("empty_file")
        return await run_in_threadpool(_call_dispatch_dna_job, user, file.filename, file_path, job_type,
                                       background_tasks)

    except HTTPException:
        await run_in_threadpool(file_path.unlink, missing_ok=True)
        raise
    except Exception as e:
        # Log full traceback for debugging
        import traceback
        print(f"[UPLOAD ERROR] {scrub_text(str(e))}", flush=True)
        print(scrub_text(traceback.format_exc()), flush=True)
        # Cleanup on error
        if file_path.exists():
            file_path.unlink()
        raise _genome_refusal("error", DISPATCH_FAILED)


# =============================================================================
# Chunked genome upload
# =============================================================================
#
# The page cannot send a genome in one request: Cloudflare refuses any body
# over 100 MB at the edge, and a .genome bundle or a VCF is usually several
# times that. So the file goes up in pieces. A session is a part file on the
# volume plus a small JSON record beside it saying whose it is, what it will
# be called, how big it is, and how much has arrived. Pieces must arrive in
# order (offset == received); a retried piece the server already has gets a
# 409 carrying the current offset, and the page resumes from there. On finish
# the part file becomes the same `dna_<id><suffix>` a single-shot upload would
# have written and goes down the same job path.

_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# A session nobody has written to for this long is abandoned: the browser
# tab is gone and the part file would otherwise sit on the volume forever.
CHUNKED_SESSION_TTL_SECONDS = 24 * 3600

# Sessions with a PUT in flight. Two pieces for one session at once — a
# retry racing the request it retries — would both pass the offset check and
# both write at the same place; the second is refused with a 409 instead.
_INFLIGHT_PUTS: set[str] = set()
_INFLIGHT_LOCK = threading.Lock()


class ChunkedStart(BaseModel):
    filename: str
    size: int


def _session_files(user: User, session_id: str) -> tuple[Path, Path]:
    if not _SESSION_ID_RE.match(session_id or ""):
        raise _genome_refusal("upload_interrupted", status=404)
    user_dir = _ensure_upload_dir(user.email)
    return user_dir / f"chunked_{session_id}.part", user_dir / f"chunked_{session_id}.json"


def _load_session(user: User, session_id: str) -> tuple[dict, Path, Path]:
    part, meta_path = _session_files(user, session_id)
    if not meta_path.is_file() or not part.is_file():
        raise _genome_refusal("upload_interrupted", status=404)
    try:
        meta = json.loads(meta_path.read_text())
        if not isinstance(meta, dict):
            raise ValueError("not an object")
        int(meta["received"]); int(meta["size"])
    except (OSError, ValueError, KeyError, TypeError):
        # A record that cannot be read is a session that cannot be resumed;
        # the page starts over rather than seeing a 500 forever.
        raise _genome_refusal("upload_interrupted", status=404)
    if str(meta.get("user_id")) != str(user.user_id):
        raise _genome_refusal("upload_interrupted", status=404)
    return meta, part, meta_path


def _sweep_stale_sessions(now: Optional[float] = None) -> int:
    """Remove chunked sessions, any user's, idle for longer than the TTL.
    Runs when a session opens, which is the moment the space matters."""
    now = now if now is not None else time.time()
    removed = 0
    for meta_path in UPLOAD_DIR.glob("*/chunked_*.json"):
        part = meta_path.with_suffix(".part")
        try:
            newest = meta_path.stat().st_mtime
            if part.exists():
                newest = max(newest, part.stat().st_mtime)
            if now - newest < CHUNKED_SESSION_TTL_SECONDS:
                continue
            part.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    if removed:
        logger.info("chunked upload: swept %d stale session(s)", removed)
    return removed


@router.post("/dna/chunked")
async def chunked_start(body: ChunkedStart, user: User = Depends(require_auth)):
    """Open an upload session for a genome file. Returns the piece size to use."""
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/upload/dna/chunked")
    if not allowed:
        raise CodedHTTPException(
            status_code=429,
            code="rate_limited",
            detail="Too many genome uploads in the last hour. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    job_type, suffix = _classify_dna_filename(body.filename)
    if body.size <= 0:
        raise _genome_refusal("empty_file")
    if job_type == 'array' and body.size > MAX_ARRAY_UPLOAD_SIZE:
        raise _genome_refusal("too_large", ARRAY_TOO_LARGE)
    if body.size > _max_genome_upload_size():
        raise _genome_too_large()

    def _open_session() -> str:
        _sweep_stale_sessions()
        user_dir = _ensure_upload_dir(user.email)
        _refuse_without_room(user_dir, body.size, job_type)

        sid = uuid.uuid4().hex
        part, meta_path = _session_files(user, sid)
        part.touch(mode=0o600, exist_ok=False)
        with _create_private(meta_path) as mf:
            mf.write(json.dumps({
                "user_id": str(user.user_id),
                "filename": body.filename,
                "size": body.size,
                "job_type": job_type,
                "suffix": suffix,
                "received": 0,
                "created_at": datetime.now().isoformat(),
            }).encode())
        return sid

    session_id = await run_in_threadpool(_open_session)
    return {"session_id": session_id, "chunk_size": GENOME_CHUNK_SIZE, "received": 0}


@router.put("/dna/chunked/{session_id}")
async def chunked_put(
    session_id: str,
    request: Request,
    offset: int = Query(..., ge=0),
    user: User = Depends(require_auth),
):
    """Append one piece. The body is raw bytes; `offset` must equal what has
    already arrived. A mismatch is a 409 whose detail carries the server's
    offset, so a client that lost a response can resume without guessing."""
    meta, part, meta_path = await run_in_threadpool(_load_session, user, session_id)
    received = int(meta["received"])

    with _INFLIGHT_LOCK:
        if session_id in _INFLIGHT_PUTS:
            raise _genome_refusal("offset_mismatch", {
                "received": received, "message": "Another piece of this upload is still being written"})
        _INFLIGHT_PUTS.add(session_id)
    try:
        if offset != received:
            raise _genome_refusal("offset_mismatch", {"received": received})

        declared = request.headers.get("content-length")
        if declared and int(declared) > GENOME_CHUNK_SIZE:
            raise _genome_refusal("piece_too_large",
                                  f"A piece must be at most {GENOME_CHUNK_SIZE // (1024**2)} MB")

        written = 0
        # Positioned, not appended: a piece that was cut off mid-stream left
        # its bytes in the file with the record unchanged, and the retry used
        # to append after them, so every later byte was in the wrong place.
        # Buffer up to 1 MiB and flush on the threadpool so disk writes never
        # block uvicorn's single event loop (HUD-536).
        def _open_positioned():
            fh = open(part, 'r+b')
            fh.truncate(received)
            fh.seek(received)
            return fh

        f = await run_in_threadpool(_open_positioned)
        buf = bytearray()
        _FLUSH_BYTES = 1024 * 1024
        try:
            try:
                async for chunk in request.stream():
                    if received + written + len(chunk) > int(meta["size"]):
                        await run_in_threadpool(f.truncate, received)
                        raise _genome_refusal("upload_interrupted")
                    buf.extend(chunk)
                    written += len(chunk)
                    if len(buf) >= _FLUSH_BYTES:
                        data = bytes(buf)
                        buf.clear()
                        await run_in_threadpool(f.write, data)
                if buf:
                    await run_in_threadpool(f.write, bytes(buf))
                    buf.clear()
            except HTTPException:
                raise
            except Exception:
                await run_in_threadpool(f.truncate, received)
                raise
        finally:
            await run_in_threadpool(f.close)

        meta["received"] = received + written
        await run_in_threadpool(meta_path.write_text, json.dumps(meta))
    finally:
        with _INFLIGHT_LOCK:
            _INFLIGHT_PUTS.discard(session_id)
    return {"received": meta["received"], "size": meta["size"]}


@router.post("/dna/chunked/{session_id}/finish")
async def chunked_finish(
    session_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_auth),
):
    """Every piece is in: name the file as a single-shot upload would have and
    start the job."""
    def _finalize_part() -> tuple[dict, Path]:
        meta, part, meta_path = _load_session(user, session_id)
        size = int(meta["size"])
        # The file, not the record: the record says what the server accepted,
        # the file says what is on the disk, and it is the file the job reads.
        actual = part.stat().st_size
        if actual < int(meta["received"]):
            meta["received"] = actual
            meta_path.write_text(json.dumps(meta))
        if int(meta["received"]) != size or actual != size:
            raise _genome_refusal(
                "upload_interrupted",
                {"message": "Upload is incomplete", "received": meta["received"], "size": size})
        fp = part.with_name(f"dna_{session_id}{meta['suffix']}")
        part.rename(fp)
        # A part file from before 0600 was enforced (or a umask that widened it)
        # is owner-only from here on.
        os.chmod(fp, 0o600)
        meta_path.unlink()
        return meta, fp

    meta, file_path = await run_in_threadpool(_finalize_part)
    try:
        return await run_in_threadpool(_call_dispatch_dna_job, user, meta["filename"], file_path,
                                       meta["job_type"], background_tasks)
    except HTTPException:
        await run_in_threadpool(file_path.unlink, missing_ok=True)
        raise
    except Exception as e:  # noqa: BLE001 — the upload must not outlive a failed dispatch
        await run_in_threadpool(file_path.unlink, missing_ok=True)
        logger.warning("chunked upload: dispatch failed: %s", type(e).__name__)
        raise _genome_refusal("error", DISPATCH_FAILED)


@router.delete("/dna/chunked/{session_id}")
async def chunked_abort(session_id: str, user: User = Depends(require_auth)):
    """Drop a session and its part file."""
    def _drop():
        _, part, meta_path = _load_session(user, session_id)
        part.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)

    await run_in_threadpool(_drop)
    return {"success": True}


