"""ClinVar, rebuilt from the GRCh38 VCF, one row per normalized allele.

A single rsID can describe multiple alleles with different classifications.
Match normalized alleles to avoid assigning another allele's significance.

This module loads the VCF instead. Every record is split to one alternate
allele and left-normalized against the reference with bcftools, so the
(chrom, pos, ref, alt) tuple here is the same tuple a normalized user
genome produces, and the join can be exact. Records with no alternate
allele, ref equal to alt, or no classification are rejected and counted.

Review status becomes a star count as well as the text, so a caller can
gate on evidence ("criteria provided" is one star or more) without parsing
prose. `last_evaluated` is not in the VCF; it is filled from the
variant_summary file by variation id when that file is available.

Loading (HUD-73) never shows a reader an empty or partial table. Rows are
stamped with their evidence tier and run provenance, then COPYed into a
staging table. The live table is not touched unless staging passes a gate:
parsed == staged, every row stamped, the allele key unique, and at least
95% of the live row count. The swap is then one transaction, DELETE plus
INSERT … SELECT, with the live indexes kept in place, so readers see the
old rows through MVCC until the commit. A plain VACUUM (ANALYZE) follows.
"""

from __future__ import annotations

import gzip
import io
import logging
import os
import re
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Iterator, Optional

logger = logging.getLogger(__name__)

CLINVAR_VCF_URL = "https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/clinvar.vcf.gz"
VARIANT_SUMMARY_URL = "https://ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited/variant_summary.txt.gz"
# UCSC hg38: chr-prefixed contigs, which is what the user's variants use.
REFERENCE_URL = "https://hgdownload.soe.ucsc.edu/goldenPath/hg38/bigZips/hg38.fa.gz"
# Fetched from REFERENCE_URL on Oct 10, 2026 (983,659,424 bytes, Last-Modified
# Jan 16, 2014). Checked before the file is re-blocked; a mismatch is refused.
REFERENCE_SHA256 = "c1dd87068c254eb53d944f71e51d1311964fce8de24d6fc0effc9c61c01527d4"

_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir() and os.access(_data_dir, os.W_OK):
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"

PRIMARY_CONTIGS = [f"chr{i}" for i in range(1, 23)] + ["chrX", "chrY", "chrM"]
# ClinVar's VCF names contigs 1..22, X, Y, MT; the app's genomes say chr1..chrM.
CHROM_RENAME = {**{str(i): f"chr{i}" for i in range(1, 23)}, "X": "chrX", "Y": "chrY", "MT": "chrM"}

# ClinVar's own star scale for CLNREVSTAT. A status not on it is NULL, not
# zero: "criteria provided, multiple submitters" without the no-conflicts
# suffix was being filed as unreviewed.
REVIEW_STARS = {
    "practice guideline": 4,
    "reviewed by expert panel": 3,
    "criteria provided, multiple submitters, no conflicts": 2,
    "criteria provided, multiple submitters": 2,
    "criteria provided, conflicting classifications": 1,
    "criteria provided, single submitter": 1,
    "no assertion criteria provided": 0,
    "no classification provided": 0,
    "no classification for the single variant": 0,
    "no classifications from unflagged records": 0,
    "no assertion for the individual variant": 0,
}

ORIGIN_FLAGS = [
    (1, "germline"), (2, "somatic"), (4, "inherited"), (8, "paternal"), (16, "maternal"),
    (32, "de novo"), (64, "biparental"), (128, "uniparental"), (256, "not tested"),
    (512, "tested inconclusive"), (1073741824, "other"),
]

Log = Callable[[str], None]


# ----------------------------------------------------------------- files --

def _download(url: str, dest: Path, force: bool, log: Log) -> Path:
    if dest.exists() and not force:
        log(f"using cached {dest.name}")
        return dest
    import requests
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    log(f"downloading {url}")
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
    tmp.rename(dest)
    log(f"downloaded {dest.name}: {dest.stat().st_size / 1e6:,.0f} MB")
    return dest


def ensure_reference(cache_dir: Path = CACHE_DIR, force: bool = False, log: Log = print) -> Path:
    """The GRCh38 reference as a bgzipped FASTA that bcftools can index.

    UCSC ships plain gzip, which htslib cannot random-access, so it is
    re-blocked once through bgzip (about 3 GB streamed, ~900 MB kept).
    bcftools builds the .fai and .gzi beside it on first use.
    """
    ref_dir = cache_dir / "reference"
    ref = ref_dir / "hg38.fa.bgz"
    if not force and not ref.exists():
        from backend.services import blob_store
        from backend.services.imports.genome_array.reference import verify_reference
        if blob_store.hydrate_reference_file(ref, "reference/hg38.fa.bgz", log=log):
            # Never trust remote .sha256/.fai/.gzi sidecars: verify the
            # hydrated FASTA against code-pinned REFERENCE_FASTA_SHA256.
            for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                (ref_dir / sidecar).unlink(missing_ok=True)
            try:
                verify_reference(ref, log=log)
            except Exception:
                ref.unlink(missing_ok=True)
                for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                    (ref_dir / sidecar).unlink(missing_ok=True)
                raise
    if ref.exists() and not force:
        return ref
    raw = _download(REFERENCE_URL, ref_dir / "hg38.fa.gz", force, log)
    import hashlib
    h = hashlib.sha256()
    with open(raw, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    if h.hexdigest() != REFERENCE_SHA256:
        raw.rename(raw.with_suffix(raw.suffix + ".rejected"))
        raise RuntimeError(f"hg38.fa.gz has SHA-256 {h.hexdigest()}, expected the pinned "
                           f"{REFERENCE_SHA256}; refusing to use it")
    log("re-blocking the reference with bgzip (a few minutes)")
    with gzip.open(raw, "rb") as src, open(ref.with_suffix(".tmp"), "wb") as out:
        proc = subprocess.Popen(["bgzip", "-c", "-@", "4"], stdin=subprocess.PIPE, stdout=out)
        shutil.copyfileobj(src, proc.stdin, length=1 << 20)
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("bgzip failed")
    ref.with_suffix(".tmp").rename(ref)
    raw.unlink(missing_ok=True)
    # The re-blocked file isn't byte-reproducible across bgzip builds, so it
    # is pinned by the hash recorded here; the array importer re-verifies it
    # on every load (backend/services/imports/genome_array/reference.py).
    hb = hashlib.sha256()
    with open(ref, "rb") as f:
        while chunk := f.read(1 << 20):
            hb.update(chunk)
    sha_file = ref.with_name(ref.name + ".sha256")
    sha_file.write_text(hb.hexdigest() + "\n")
    from backend.services import blob_store
    blob_store.publish_reference_file(ref, "reference/hg38.fa.bgz", log=log)
    return ref


def vcf_file_date(path: Path) -> Optional[str]:
    """The ##fileDate of a VCF header (ClinVar writes the release date there)."""
    import gzip
    try:
        with gzip.open(path, "rt", errors="replace") as f:
            for line in f:
                if not line.startswith("##"):
                    break
                if line.startswith("##fileDate="):
                    return line.split("=", 1)[1].strip()
    except Exception:
        return None
    return None


def download_clinvar_vcf(cache_dir: Path = CACHE_DIR, force: bool = False, log: Log = print) -> Path:
    from backend.services import blob_store
    vcf_dest = cache_dir / "clinvar.vcf.gz"
    tbi_dest = cache_dir / "clinvar.vcf.gz.tbi"
    if not force:
        blob_store.hydrate_reference_file(vcf_dest, "clinvar.vcf.gz", log=log)
        blob_store.hydrate_reference_file(tbi_dest, "clinvar.vcf.gz.tbi", log=log)
    existed = vcf_dest.exists() and not force
    vcf = _download(CLINVAR_VCF_URL, vcf_dest, force, log)
    _download(CLINVAR_VCF_URL + ".tbi", tbi_dest, force, log)
    if force or not existed:
        blob_store.publish_reference_file(vcf, "clinvar.vcf.gz", log=log)
        blob_store.publish_reference_file(tbi_dest, "clinvar.vcf.gz.tbi", log=log)
    return vcf


# ------------------------------------------------------------ normalize --

def normalize_vcf(src: Path, reference: Path, dest: Path, *, rename_chroms: bool = False,
                  primary_only: bool = True, log: Log = print) -> dict:
    """`bcftools norm -m - -f ref`: split multiallelic records, left-align,
    trim shared bases. The one transformation both sides of the join must
    have had, or two spellings of one indel never meet.

    `rename_chroms` maps ClinVar's `1`/`MT` to `chr1`/`chrM` first.
    `-c w` warns on a REF that disagrees with the reference rather than
    stopping; the count of those is returned so a wrong build shows up as
    a number, not a silent mismatch.
    """
    if shutil.which("bcftools") is None:
        raise RuntimeError("bcftools is not installed")
    dest.parent.mkdir(parents=True, exist_ok=True)
    steps: list[list[str]] = []
    if rename_chroms:
        mapping = dest.parent / "chrom_rename.txt"
        mapping.write_text("".join(f"{a}\t{b}\n" for a, b in CHROM_RENAME.items()))
        steps.append(["bcftools", "annotate", "--rename-chrs", str(mapping), "-Ou", str(src)])
    if primary_only:
        steps.append(["bcftools", "view", "-t", ",".join(PRIMARY_CONTIGS), "-Ou"] + ([] if steps else [str(src)]))
    steps.append(["bcftools", "norm", "-m", "-", "-f", str(reference), "-c", "w", "-Oz", "-o", str(dest)]
                 + ([] if steps else [str(src)]))

    procs = []
    prev = None
    stderr_tail = io.StringIO()
    for i, cmd in enumerate(steps):
        last = i == len(steps) - 1
        p = subprocess.Popen(cmd, stdin=prev.stdout if prev else None,
                             stdout=None if last else subprocess.PIPE,
                             stderr=subprocess.PIPE if last else subprocess.DEVNULL)
        if prev:
            prev.stdout.close()
        procs.append(p)
        prev = p
    err = procs[-1].communicate()[1].decode(errors="replace")
    for p in procs[:-1]:
        p.wait()
    if any(p.returncode != 0 for p in procs):
        raise RuntimeError(f"bcftools failed: {err[-2000:]}")
    stats = {"ref_mismatch_warnings": err.count("REF_MISMATCH") + err.count("does not match")}
    summary = next((l for l in err.splitlines() if l.startswith("Lines")), "")
    if summary:
        log(f"bcftools norm: {summary}")
    if stats["ref_mismatch_warnings"]:
        log(f"warning: {stats['ref_mismatch_warnings']} REF mismatches against the reference")
    tbx = subprocess.run(["tabix", "-f", "-p", "vcf", str(dest)], capture_output=True, text=True)
    stats["tabix_ok"] = tbx.returncode == 0
    if tbx.returncode != 0:
        log(f"warning: tabix failed on {dest.name}: {tbx.stderr.strip()[-500:]}")
    return stats


# ---------------------------------------------------------------- parse --

def _clean(s: Optional[str]) -> Optional[str]:
    """ClinVar's INFO strings: underscores for spaces, `|` between values.
    The table has always held `variant_summary`'s spellings — spaces, and
    `; ` between classifications — and every consumer's LIKE pattern is
    written against those, so the VCF's spellings are converted here."""
    if s is None:
        return None
    return s.replace("_", " ").strip() or None


_UNMAPPED_REVIEW: set[str] = set()


def review_stars(review_status: Optional[str]) -> Optional[int]:
    """The star count for a review status, or None for one not on the
    scale. Each unmapped spelling is logged once, so a new ClinVar status
    shows up in the log rather than as a silent zero."""
    if not review_status:
        return None
    key = review_status.strip().lower()
    stars = REVIEW_STARS.get(key)
    if stars is None and key not in _UNMAPPED_REVIEW:
        _UNMAPPED_REVIEW.add(key)
        logger.warning("ClinVar review status not on the star scale: %r", key)
    return stars


def _origin_text(value) -> Optional[str]:
    """ORIGIN is a bit set; the VCF may carry several values (`1|2`, or a
    tuple from cyvcf2 for a Number=. field). All of them are ORed."""
    if value is None or value == "":
        return None
    parts = [str(p) for p in value] if isinstance(value, (tuple, list)) else re.split(r"[|,]", str(value))
    bits = 0
    seen = False
    for p in parts:
        p = p.strip()
        if not p or p == ".":
            continue
        try:
            bits |= int(p)
            seen = True
        except ValueError:
            continue
    if not seen:
        return None
    names = [name for flag, name in ORIGIN_FLAGS if bits & flag]
    return ";".join(names) if names else ("unknown" if bits == 0 else None)


def _rsid_from(rs) -> Optional[str]:
    """The first rs number in an RS value: a bare number, `rs123`, several
    joined with `|`, or a tuple from cyvcf2."""
    if rs is None:
        return None
    if isinstance(rs, (tuple, list)):
        rs = "|".join(str(x) for x in rs)
    m = re.search(r"\d+", str(rs))
    return f"rs{m.group(0)}" if m else None


def _af(value) -> Optional[float]:
    """One AF_* INFO value as a float in [0, 1], or None."""
    if value is None:
        return None
    if isinstance(value, (tuple, list)):
        value = value[0] if value else None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if 0.0 <= f <= 1.0 else None


def parse_clinvar_vcf(path: Path, rejects: Optional[Counter] = None) -> Iterator[dict]:
    """One dict per usable record. Rejections are counted by reason into
    `rejects`, never silently dropped."""
    from cyvcf2 import VCF

    rejects = rejects if rejects is not None else Counter()
    for v in VCF(str(path)):
        alt = v.ALT[0] if v.ALT else None
        if not alt or alt in (".", "*", "<*>") or alt.startswith("<"):
            rejects["no alternate allele"] += 1
            continue
        if len(v.ALT) > 1:
            rejects["multiallelic (not split)"] += 1
            continue
        ref = v.REF
        if ref == alt:
            rejects["ref equals alt"] += 1
            continue
        if not all(c in "ACGTN" for c in ref + alt):
            rejects["non-nucleotide allele"] += 1
            continue
        sig = v.INFO.get("CLNSIG")
        sig_text = ((_clean(str(sig)) if sig else None) or "").replace("|", "; ").strip() or None
        if sig_text in ("-", "."):
            sig_text = None
        if not sig_text:
            rejects["no classification"] += 1
            continue
        chrom = v.CHROM if v.CHROM.startswith("chr") else CHROM_RENAME.get(v.CHROM)
        if chrom not in PRIMARY_CONTIGS:
            rejects["not a primary contig"] += 1
            continue

        geneinfo = v.INFO.get("GENEINFO") or ""
        genes = [g.split(":")[0] for g in str(geneinfo).split("|") if g] if geneinfo else []
        review = _clean(v.INFO.get("CLNREVSTAT"))
        yield {
            "rsid": _rsid_from(v.INFO.get("RS")),
            "chrom": chrom,
            "pos": v.POS,
            "ref": ref,
            "alt": alt,
            "allele_id": v.INFO.get("ALLELEID"),
            "clinical_significance": sig_text,
            "review_status": review,
            "review_stars": review_stars(review),
            # First symbol for the equality joins the gene page makes; the
            # whole list beside it for anything that wants the others.
            "gene_symbol": genes[0] if genes else None,
            "gene_symbols": ";".join(genes) if genes else None,
            "phenotype_list": _clean(v.INFO.get("CLNDN")),
            "origin": _origin_text(v.INFO.get("ORIGIN")),
            "last_evaluated": None,
            "variation_id": int(v.ID) if v.ID and str(v.ID).isdigit() else None,
            "conflict_summary": _clean(v.INFO.get("CLNSIGCONF")),
            # ClinVar's own population frequencies; the array gate reads the
            # highest of them (spec §4.6, m156).
            "af_exac": _af(v.INFO.get("AF_EXAC")),
            "af_tgp": _af(v.INFO.get("AF_TGP")),
            "af_esp": _af(v.INFO.get("AF_ESP")),
        }


def _allele_rank(r: dict) -> tuple[int, int]:
    """Higher review stars first, then the lowest variation id."""
    stars = r.get("review_stars")
    vid = r.get("variation_id")
    return (stars if stars is not None else -1, -(vid if vid is not None else 2 ** 62))


def dedupe_alleles(rows: Iterator[dict], rejects: Optional[Counter] = None) -> Iterator[dict]:
    """One row per (chrom, pos, ref, alt), keeping the best-reviewed and
    then the lowest variation id. Two ClinVar records can normalize to the
    same allele; before this they both loaded, and every LEFT JOIN on the
    allele then doubled that row.

    Streams: the normalized VCF is position-sorted, so the rows at one
    (chrom, pos) are a contiguous group and only that group is held."""
    rejects = rejects if rejects is not None else Counter()
    key = None
    group: dict[tuple, dict] = {}
    order: list[tuple] = []
    for r in rows:
        k = (r["chrom"], r["pos"])
        if k != key:
            for ak in order:
                yield group[ak]
            group, order, key = {}, [], k
        ak = (r["ref"], r["alt"])
        cur = group.get(ak)
        if cur is None:
            group[ak] = r
            order.append(ak)
        else:
            rejects["duplicate allele"] += 1
            if _allele_rank(r) > _allele_rank(cur):
                group[ak] = r
    for ak in order:
        yield group[ak]


def last_evaluated_by_variation(summary_path: Path, log: Log = print) -> dict[int, str]:
    """VariationID → LastEvaluated from variant_summary.txt.gz (GRCh38 rows)."""
    out: dict[int, str] = {}
    with gzip.open(summary_path, "rt", encoding="utf-8", errors="replace") as f:
        header = f.readline().lstrip("#").rstrip("\n").split("\t")
        try:
            i_id = header.index("VariationID")
            i_date = header.index("LastEvaluated")
            i_asm = header.index("Assembly")
        except ValueError:
            log("variant_summary header not recognised; last_evaluated left empty")
            return out
        for line in f:
            cols = line.rstrip("\n").split("\t")
            if len(cols) <= max(i_id, i_date, i_asm) or cols[i_asm] != "GRCh38":
                continue
            date = cols[i_date]
            if date and date != "-":
                try:
                    out[int(cols[i_id])] = date
                except ValueError:
                    pass
    log(f"last_evaluated known for {len(out):,} variations")
    return out


# ----------------------------------------------------------------- load --

COLUMNS = ("rsid", "chrom", "pos", "ref", "alt", "allele_id", "clinical_significance",
           "review_status", "review_stars", "gene_symbol", "gene_symbols", "phenotype_list", "origin",
           "last_evaluated", "variation_id", "conflict_summary", "af_exac", "af_tgp", "af_esp",
           # Stamped per row before staging (stamp_row), so rows go live
           # whole: no later full-table UPDATE fills them in.
           "evidence_tier", "tier_rule", "annotation_run_id", "source_release")
STAMPED = ("evidence_tier", "tier_rule", "annotation_run_id")

# (chrom, pos) carries the join. The allele index is unique and partial:
# some ClinVar deletions have ref alleles over a kilobase, past the B-tree
# row limit, and those few rows are left out of it; for everything else it
# is the guard that dedupe_alleles did its job.
INDEXES = (
    ("idx_clinvar_rsid", "CREATE INDEX idx_clinvar_rsid ON clinvar_annotations(rsid)"),
    ("idx_clinvar_pos", "CREATE INDEX idx_clinvar_pos ON clinvar_annotations(chrom, pos)"),
    ("idx_clinvar_significance", "CREATE INDEX idx_clinvar_significance ON clinvar_annotations(clinical_significance)"),
    ("idx_clinvar_allele_unique",
     "CREATE UNIQUE INDEX idx_clinvar_allele_unique ON clinvar_annotations(chrom, pos, ref, alt) "
     "WHERE octet_length(ref) + octet_length(alt) <= 1000"),
)


def _copy_value(v) -> str:
    if v is None:
        return "\\N"
    return str(v).replace("\\", "\\\\").replace("\t", " ").replace("\n", " ").replace("\r", " ")


STAGING = "clinvar_annotations_staging"
# A rebuild smaller than this fraction of the live table is refused unless
# the caller allows it: COPY is all-or-error, so parsed == staged cannot
# catch an input that was short to begin with (a truncated download, a
# bcftools step that stopped early).
SHRINK_FLOOR = 0.95


class ClinvarLoadIncomplete(RuntimeError):
    """The staging load is short, unstamped or smaller than the live table.
    The live table was not touched."""


def stamp_row(r: dict, run_id: str, release: Optional[str]) -> dict:
    """Evidence tier and provenance on the row itself, computed by the same
    rule `retier` applies (backend/services/evidence_tiers.py), so `retier`
    and `record_run`'s stamping find nothing to change afterwards."""
    from backend.services.evidence_tiers import tier_clinvar
    r["evidence_tier"], r["tier_rule"] = tier_clinvar(
        r.get("clinical_significance"), r.get("review_stars"), r.get("gene_symbol"))
    r["annotation_run_id"] = run_id
    r["source_release"] = release
    return r


def _copy_batch(cur, buf: list[str], table: str) -> None:
    cur.copy_from(io.StringIO("\n".join(buf) + "\n"), table, columns=COLUMNS, null="\\N")


def _stage(cur, raw, rows: Iterator[dict], log: Log, batch_size: int) -> tuple[int, int]:
    """COPY every row into a fresh staging table. Returns (parsed, copied).
    Readers of the live table see nothing of this."""
    cur.execute(f"DROP TABLE IF EXISTS {STAGING}")
    # Exactly the loaded columns and their types, no id, no constraints.
    # UNLOGGED: it lives for one run and a crash should simply lose it.
    cur.execute(f"CREATE UNLOGGED TABLE {STAGING} AS "
                f"SELECT {', '.join(COLUMNS)} FROM clinvar_annotations WITH NO DATA")
    raw.commit()

    parsed = copied = 0
    buf: list[str] = []
    started = time.time()
    for r in rows:
        parsed += 1
        buf.append("\t".join(_copy_value(r.get(c)) for c in COLUMNS))
        if len(buf) >= batch_size:
            _copy_batch(cur, buf, STAGING)
            raw.commit()
            copied += len(buf)
            buf = []
            if copied % 1_000_000 == 0:
                log(f"  {copied:,} rows staged in {time.time() - started:.0f}s")
    if buf:
        _copy_batch(cur, buf, STAGING)
        raw.commit()
        copied += len(buf)
    return parsed, copied


def _gate(cur, raw, parsed: int, copied: int, log: Log, allow_shrink: bool) -> int:
    """Stop here, with the live table untouched, unless staging is whole:
    parsed == copied == staged, every row stamped, the allele key unique,
    and at least SHRINK_FLOOR of the live row count. Returns the staged
    count. The GWAS import served a catalog cut off at 600,000 rows for six
    months; this is that check, and the floor is the part COPY can't do."""
    cur.execute(f"SELECT COUNT(*) FROM {STAGING}")
    staged = cur.fetchone()[0]
    if parsed == 0 or not (parsed == copied == staged):
        raise ClinvarLoadIncomplete(
            f"ClinVar load incomplete: parsed {parsed:,}, copied {copied:,}, staged {staged:,} "
            "— live table left untouched")
    cur.execute(f"SELECT COUNT(*) FROM {STAGING} WHERE "
                + " OR ".join(f"{c} IS NULL" for c in STAMPED))
    unstamped = cur.fetchone()[0]
    if unstamped:
        raise ClinvarLoadIncomplete(
            f"{unstamped:,} staged rows lack {'/'.join(STAMPED)} — live table left untouched")
    cur.execute("SELECT COUNT(*) FROM clinvar_annotations")
    live = cur.fetchone()[0]
    if live and staged < SHRINK_FLOOR * live and not allow_shrink:
        raise ClinvarLoadIncomplete(
            f"ClinVar rebuild suspiciously small: {staged:,} staged vs {live:,} live "
            f"(floor {SHRINK_FLOOR:.0%}) — live table left untouched; pass --allow-shrink "
            "after checking the release")
    # The live table's partial unique index, on staging: a duplicate allele
    # fails here, before the swap, rather than minutes into it.
    log(f"staged {staged:,} rows (live {live:,}); checking allele uniqueness")
    cur.execute(f"CREATE UNIQUE INDEX {STAGING}_allele ON {STAGING}(chrom, pos, ref, alt) "
                "WHERE octet_length(ref) + octet_length(alt) <= 1000")
    raw.commit()
    return staged


def _swap(cur, raw, staged: int, run: dict, log: Log, lock_timeout: str, lock_attempts: int) -> None:
    """Replace the live rows with staging's in one transaction:
    DELETE every row, INSERT … SELECT from staging, record the run, COMMIT.

    DELETE, not TRUNCATE: TRUNCATE takes ACCESS EXCLUSIVE until COMMIT, and
    with the live indexes (three GIN trigram among them) that is 4–9 minutes
    of readers queuing — enough to take every connection in the app's pool.
    DELETE takes ROW EXCLUSIVE, which no reader waits on: under MVCC every
    reader sees the old rows, through the old indexes, until the commit, and
    the new ones whole after it. The cost is one table's worth of dead
    tuples, which the VACUUM after the commit marks reusable.

    Not DROP or RENAME either: the materialized views (m069, m124, m156) are
    bound to this table's OID, so the table stays and only its rows change.

    `lock_timeout` bounds the wait for the DELETE's lock (only DDL, VACUUM
    FULL or a CREATE INDEX hold one that conflicts) so the swap gives up and
    retries rather than queue for long."""
    cols = ", ".join(COLUMNS)
    for attempt in range(1, lock_attempts + 1):
        try:
            cur.execute(f"SET LOCAL lock_timeout = '{lock_timeout}'")
            cur.execute("SET LOCAL statement_timeout = 0")
            cur.execute("DELETE FROM clinvar_annotations")
            break
        except Exception as e:  # noqa: BLE001 — psycopg2's LockNotAvailable, without importing it here
            raw.rollback()
            if getattr(e, "pgcode", None) != "55P03" or attempt == lock_attempts:
                raise
            log(f"swap: lock not available (attempt {attempt}/{lock_attempts}); retrying")
            time.sleep(min(30, 5 * attempt))

    started = time.time()
    cur.execute(f"INSERT INTO clinvar_annotations ({cols}) SELECT {cols} FROM {STAGING}")
    inserted = cur.rowcount
    if inserted != staged:
        raise ClinvarLoadIncomplete(f"swap inserted {inserted:,} of {staged:,} staged rows")
    # The run row commits with the rows that carry its id.
    cur.execute("INSERT INTO annotation_runs (run_id, source, release, release_date, url, checksum, "
                "build, n_rows, started_at) VALUES (%s, 'clinvar', %s, %s, %s, %s, 'GRCh38', %s, %s)",
                [run["run_id"], run.get("release"), run.get("release"), run.get("url"),
                 run.get("checksum"), inserted, run.get("started_at")])
    raw.commit()
    log(f"swapped {inserted:,} rows live in {time.time() - started:.0f}s")


def _after_swap(raw, log: Log) -> None:
    """VACUUM (ANALYZE) outside any transaction: marks the deleted
    generation reusable (so next month's load fills it rather than growing
    the table) and refreshes the planner's statistics. Plain VACUUM, not
    FULL: FULL would take the ACCESS EXCLUSIVE lock this design avoids.
    Then any INDEXES entry the live table lacks (a fresh database) is
    created; on a live table each is a no-op."""
    cur = raw.cursor()
    prior = raw.autocommit
    raw.autocommit = True
    try:
        # The swap has already committed, so a failed VACUUM must not report
        # the import as failed: the rows are live and correct, autovacuum will
        # reclaim the old generation eventually. Log it and carry on.
        started = time.time()
        try:
            cur.execute("VACUUM (ANALYZE) clinvar_annotations")
            log(f"vacuumed clinvar_annotations in {time.time() - started:.0f}s")
        except Exception as e:  # noqa: BLE001
            log(f"VACUUM after the swap failed ({type(e).__name__}); the swap is committed, "
                "autovacuum will reclaim the old rows")
        for _, sql in INDEXES:
            cur.execute(sql.replace("INDEX ", "INDEX IF NOT EXISTS ", 1))
    finally:
        raw.autocommit = prior


def load_clinvar_rows(rows: Iterator[dict], log: Log = print, batch_size: int = 100_000, *,
                      run: dict, conn=None, allow_shrink: bool = False,
                      lock_timeout: str = "10s", lock_attempts: int = 6) -> int:
    """Stage, check, swap, vacuum. The live table changes only in the swap,
    in one transaction, and only after staging passes the gate. `rows` must
    already be stamped (stamp_row) with `run["run_id"]`.

    `conn` is a psycopg2-style connection (tests pass a fake); by default a
    raw connection is taken from the app's pool."""
    own = conn is None
    if own:
        from backend.database import get_raw_connection
        conn = get_raw_connection()
    cur = conn.cursor()
    try:
        parsed, copied = _stage(cur, conn, rows, log, batch_size)
        staged = _gate(cur, conn, parsed, copied, log, allow_shrink)
        _swap(cur, conn, staged, run, log, lock_timeout, lock_attempts)
        try:
            cur.execute(f"DROP TABLE IF EXISTS {STAGING}")
            conn.commit()
        except Exception:  # noqa: BLE001 — dropped again below / by the next run
            conn.rollback()
        _after_swap(conn, log)
        return staged
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            cur.execute(f"DROP TABLE IF EXISTS {STAGING}")
            conn.commit()
        except Exception:  # noqa: BLE001 — the next run drops it first anyway
            conn.rollback()
        if own:
            from backend.database import return_raw_connection
            return_raw_connection(conn)


def rebuild_clinvar(force_download: bool = False, cache_dir: Path = CACHE_DIR,
                    log: Log = print, with_last_evaluated: bool = True,
                    allow_shrink: bool = False) -> dict:
    """Download, normalize, parse, stamp, load. Returns the run's counts.

    `allow_shrink` lets a rebuild below SHRINK_FLOOR of the live row count
    through; it is separate from `force_download` because the refresh
    script always forces the download."""
    import uuid
    from datetime import datetime, timezone
    from backend.services.annotation_runs import sha256_of

    started = time.time()
    vcf = download_clinvar_vcf(cache_dir, force_download, log)
    ref = ensure_reference(cache_dir, log=log)
    normalized = cache_dir / "clinvar.normalized.vcf.gz"
    norm_stats = normalize_vcf(vcf, ref, normalized, rename_chroms=True, log=log)

    dates: dict[int, str] = {}
    if with_last_evaluated:
        try:
            summary = _download(VARIANT_SUMMARY_URL, cache_dir / "variant_summary.txt.gz",
                                force_download, log)
            dates = last_evaluated_by_variation(summary, log)
        except Exception as e:  # noqa: BLE001
            log(f"variant_summary unavailable ({e}); last_evaluated left empty")

    # Provenance is decided before the parse, so every staged row carries
    # it and the run row commits in the same transaction as the rows.
    release = vcf_file_date(vcf)
    run = {"run_id": f"clinvar-{uuid.uuid4().hex[:10]}", "release": release, "url": CLINVAR_VCF_URL,
           "checksum": sha256_of(vcf), "started_at": datetime.now(timezone.utc)}

    rejects: Counter = Counter()

    def rows():
        for r in parse_clinvar_vcf(normalized, rejects):
            if dates and r["variation_id"] in dates:
                r["last_evaluated"] = dates[r["variation_id"]]
            yield r

    def stamped():
        for r in dedupe_alleles(rows(), rejects):
            yield stamp_row(r, run["run_id"], release)

    loaded = load_clinvar_rows(stamped(), log, run=run, allow_shrink=allow_shrink)
    result = {"loaded": loaded, "rejected": dict(rejects), **norm_stats,
              "run_id": run["run_id"], "seconds": round(time.time() - started)}
    log(f"clinvar_annotations rebuilt: {loaded:,} rows; rejected {sum(rejects.values()):,} "
        f"({', '.join(f'{k}: {v:,}' for k, v in rejects.most_common())}) in {result['seconds']}s")
    return result
