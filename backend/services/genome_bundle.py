"""Import of `.genome` bundles from genome.computer.

A `.genome/1.x` bundle (spec: github.com/genome-computer/genome-spec) is a
directory — usually shipped as a tar or zip — with a `manifest.json`, a
hive-partitioned `variants.parquet/` of one row per normalized biallelic
variant, and optional tables for pharmacogenomic diplotypes, polygenic
scores, and a `findings.json`. Everything is GRCh38 and already
left-normalized and atomized, which is more than the VCF path can say.

What goes where:

  * `variants.parquet`  → `variants`, replacing the user's rows wholesale,
    exactly as a VCF upload does. Genotypes land in the same shape the VCF
    loader writes (`0/1`, `homozygous_alt`, `chr17`) so every downstream
    join — ClinVar, SNPedia, the density view, the MCP tools — reads a
    bundle-imported genome without knowing the difference.
  * `callable_regions.parquet` / `callability.parquet` → `user_locus_depth`,
    one row per site the product asserts about that a gVCF reference block
    covers (source `bundle:gvcf_block`): hom_ref or no_call, with the
    block's minimum depth, GQ and filter (bundle_callability.py, HUD-321).
    Without these, a site with no call has no depth on record.
  * the manifest, PGx calls, PRS scores, findings and `source_profile.json`
    → one `genome_bundles` row. The bundle's own annotations are a dated snapshot under someone
    else's rules; they are kept as provenance rather than merged into the
    app's annotation tables, which it rebuilds itself after the load.

Only the durable layer of the bundle is imported into `variants`: position,
alleles, rsid, genotype, depth, genotype quality, and the call's
confidence, origin (observed / imputed) and allele balance. The bundle's ClinVar,
gnomAD and predictor columns are deliberately not copied — the app's
annotation pass re-derives them from its own corpora against the loaded
genotypes, the same way it does for a VCF.
"""

from __future__ import annotations

from ..database import get_db_context

import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import Callable, Iterator, Optional

SUPPORTED_SCHEMA_MAJOR = 1
# The whole app — ClinVar import, the genome page, PharmCAT — is GRCh38, and
# a bundle on another build would load without error and then join every
# annotation to the wrong base. Refuse rather than record.
REQUIRED_BUILD = "GRCh38"

# Filenames the upload endpoint accepts as a bundle. A directory can't come
# through a file input, so this is the archive the bundle was packaged as.
BUNDLE_SUFFIXES = (".genome", ".genome.tar", ".genome.tar.gz", ".genome.tgz",
                   ".genome.zip", ".tar", ".tar.gz", ".tgz", ".zip")

# The index list, the import lock and the load itself live in genome_store,
# the one writer of `variants`; re-exported here for older imports.
from .genome_store import (  # noqa: E402,F401
    IMPORT_LOCK_NAMESPACE, VARIANT_INDEXES, GenomeSource, ImportInProgress,
    acquire_import_lock, load_genome, release_import_lock, report_progress)

COPY_COLUMNS = ("chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity",
                "depth", "genotype_quality", "user_id",
                "call_confidence", "call_origin", "allele_balance")

# The values spec §QualityStruct allows; anything else is stored as NULL
# rather than trusted into a column the call-quality gate reads.
CALL_CONFIDENCE = ("high", "medium", "low")
CALL_ORIGIN = ("observed", "imputed")

# Text columns of variants.parquet that may arrive null-typed (all values
# null in a partition) and are read as strings.
TEXT_COLUMNS = ("variant_id", "chrom", "rsid", "ref", "alt", "variant_type")

# The parquet columns a bundle must carry for `variants` to be written at all.
REQUIRED_VARIANT_COLUMNS = ("variant_id", "pos", "ref", "alt", "genotype")

Log = Callable[[str], None]


class BundleError(ValueError):
    """The bundle cannot be imported. The message is safe to show the user.

    `code` is the GENOME_ERRORS key the person reads: `wrong_build` or
    `unknown_build` when the marker rows don't bear out the manifest's
    GRCh38 (HUD-131), else `malformed_input`."""

    def __init__(self, message: str, code: str = "malformed_input"):
        super().__init__(message)
        self.code = code


MAX_SOURCE_PROFILE_BYTES = 1_000_000

# The source_profile.json fields kept (HUD-321 security review): what the
# genome was made from. Everything else, sample and accession ids, the
# source filename and its hash, retention notes, is dropped.
SOURCE_PROFILE_KEYS = (
    "generated_at", "variant_caller", "variant_caller_version", "trusted_lab_wgs",
    "can_infer_reference_calls", "pipeline_mode", "expected_imputed",
)
SOURCE_PROFILE_DETECTED_KEYS = (
    "kind", "source_kind", "genome_build", "is_gvcf", "contains_reference_confidence_blocks",
    "variant_caller", "variant_caller_version", "looks_imputed", "can_infer_reference_calls",
)


def _scalar(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        return v[:200]
    return None


def filter_source_profile(raw) -> Optional[dict]:
    """The allowlisted, scalar-only part of a source profile, or None."""
    if not isinstance(raw, dict):
        return None
    out = {k: _scalar(raw[k]) for k in SOURCE_PROFILE_KEYS if k in raw and _scalar(raw[k]) is not None}
    det = raw.get("detected_input")
    if isinstance(det, dict):
        d = {k: _scalar(det[k]) for k in SOURCE_PROFILE_DETECTED_KEYS
             if k in det and _scalar(det[k]) is not None}
        if d:
            out["detected_input"] = d
    return out or None


def is_bundle_filename(name: str) -> bool:
    return name.lower().endswith(BUNDLE_SUFFIXES)


# ---------------------------------------------------------------------------
# Opening: directory, tar, or zip → a directory with manifest.json at its root
# ---------------------------------------------------------------------------

@dataclass
class OpenedBundle:
    root: Path
    # Set when the bundle was extracted from an archive; the caller removes it.
    scratch: Optional[Path] = None

    def cleanup(self) -> None:
        if self.scratch and self.scratch.exists():
            shutil.rmtree(self.scratch, ignore_errors=True)


def open_bundle(path: Path | str, scratch_parent: Optional[Path] = None) -> OpenedBundle:
    """Return the bundle's root directory, extracting an archive if needed.

    The archive type is sniffed from content, not the name: a download named
    `sample.genome` is a tar, and a `.zip` renamed by a browser is still a
    zip. Extraction refuses absolute paths, `..`, links, and device files —
    the spec forbids them in a bundle and `tarfile`'s data filter enforces it.
    """
    path = Path(path)
    if not path.exists():
        raise BundleError(f"{path} does not exist")
    if path.is_dir():
        return OpenedBundle(root=_locate_root(path))

    scratch = Path(tempfile.mkdtemp(prefix="genome_bundle_", dir=scratch_parent))
    try:
        if zipfile.is_zipfile(path):
            _extract_zip(path, scratch)
        elif tarfile.is_tarfile(path):
            with tarfile.open(path) as tar:
                tar.extractall(scratch, filter="data")
        else:
            raise BundleError("not a directory, tar, or zip — a .genome bundle "
                              "is a folder packaged as one of those")
        return OpenedBundle(root=_locate_root(scratch), scratch=scratch)
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as e:
        shutil.rmtree(scratch, ignore_errors=True)
        raise BundleError(f"could not unpack bundle: {e}") from None
    except BundleError:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def _extract_zip(path: Path, dest: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = info.filename
            parts = Path(name).parts
            if name.startswith(("/", "\\")) or ".." in parts or Path(name).is_absolute():
                raise BundleError(f"zip member escapes the bundle: {name}")
            target = dest / name
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _locate_root(directory: Path) -> Path:
    """manifest.json at the top, or inside the one folder the archive wraps."""
    if (directory / "manifest.json").is_file():
        return directory
    children = [p for p in directory.iterdir()
                if p.is_dir() and not p.name.startswith(("__MACOSX", "."))]
    if len(children) == 1 and (children[0] / "manifest.json").is_file():
        return children[0]
    raise BundleError("no manifest.json found — this is not a .genome bundle")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

@dataclass
class Bundle:
    root: Path
    manifest: dict
    schema_version: str
    genome_build: str
    warnings: list[str] = field(default_factory=list)

    @property
    def variants_dir(self) -> Path:
        return self.root / "variants.parquet"

    def optional_table(self, name: str) -> Optional[Path]:
        p = self.root / f"{name}.parquet"
        return p if p.is_file() else None

    def source_profile(self) -> Optional[dict]:
        """`source_profile.json`, reduced to what the bundle was made from
        (assay, caller and version, whether it was a gVCF, the build). The
        file also names the sample, the lab's accession and the source
        filename; none of that is kept (`filter_source_profile`)."""
        p = self.root / "source_profile.json"
        if not p.is_file():
            return None
        try:
            if p.stat().st_size > MAX_SOURCE_PROFILE_BYTES:
                self.warnings.append("source_profile.json is over 1 MB; skipped")
                return None
            v = json.loads(p.read_text())
        except (ValueError, RecursionError, OSError):
            self.warnings.append("source_profile.json is not valid JSON; skipped")
            return None
        return filter_source_profile(v)

    def findings(self) -> Optional[dict]:
        p = self.root / "findings.json"
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text())
        except ValueError:
            self.warnings.append("findings.json is not valid JSON; skipped")
            return None


def load_bundle(root: Path, verify_hashes: bool = True) -> Bundle:
    """Parse and validate the manifest; check hashes of every listed file.

    Hash verification is the one check that catches a truncated upload,
    which is otherwise an import that finishes with fewer chromosomes than
    the person has and no error anywhere.
    """
    manifest_path = root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as e:
        raise BundleError(f"manifest.json unreadable: {e}") from None

    sv = str(manifest.get("schema_version") or "")
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", sv)
    if not m or int(m.group(1)) != SUPPORTED_SCHEMA_MAJOR:
        raise BundleError(f"schema_version {sv!r} is not a .genome/1.x bundle")

    build = str(manifest.get("genome_build") or "")
    if build != REQUIRED_BUILD:
        # An honest label of another build is the person's file being the
        # wrong one, not an unreadable one (HUD-131).
        known = re.sub(r"[^a-z0-9]", "", build.lower()) in (
            "grch37", "hg19", "b37", "grch36", "hg18", "ncbi36", "ncbi35", "hg17")
        raise BundleError(f"genome_build is {build or 'unset'}; only {REQUIRED_BUILD} "
                          "can be imported (every annotation here is GRCh38)",
                          "wrong_build" if known else "unknown_build")

    if not (root / "variants.parquet").is_dir():
        raise BundleError("variants.parquet/ is missing")

    warnings: list[str] = []
    if verify_hashes:
        for rel, meta in (manifest.get("files") or {}).items():
            expected = (meta or {}).get("sha256")
            target = root / rel
            if not target.exists():
                raise BundleError(f"manifest lists {rel} but it is not in the bundle")
            if not expected or sha256_of(target) == expected:
                continue
            if target.is_dir():
                # The spec says to hash "every file declared" and never says
                # how to hash a directory; ours is its reference reader's
                # algorithm. Genome Computer's staging bundles (Oct 2026)
                # hash directories some other way — every plain file in them
                # matched, every directory didn't. So a directory mismatch
                # alone isn't proof of damage: open every Parquet file in it
                # (a truncated or corrupted one has no valid footer) and only
                # then let it through, with the mismatch kept as a warning.
                # Transit damage is also caught by the archive's own CRC.
                _check_parquet_dir(target, rel)
                warnings.append(f"{rel}: directory hash differs from the manifest's "
                                "(provider hashes directories differently); every "
                                "Parquet file in it opened cleanly")
                continue
            raise BundleError(f"{rel} does not match its hash in the manifest — "
                              "the archive is corrupt or truncated")

    gen = manifest.get("generated_at")
    if gen:
        try:
            from datetime import datetime, timezone
            when = datetime.fromisoformat(str(gen).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - when).days
            if age > 180:
                warnings.append(f"bundle generated {age} days ago")
        except ValueError:
            pass

    return Bundle(root=root, manifest=manifest, schema_version=sv,
                  genome_build=build, warnings=warnings)


def _check_parquet_dir(path: Path, rel: str) -> None:
    """Every .parquet file under `path` must open and report its row groups."""
    import pyarrow.parquet as pq
    for f in sorted(path.rglob("*.parquet")):
        try:
            pq.ParquetFile(f).metadata  # reads and validates the footer
        except Exception as e:
            raise BundleError(f"{rel} does not match its hash in the manifest, and "
                              f"{f.relative_to(path).as_posix()} in it is damaged ({e}) — "
                              "the archive is corrupt or truncated") from None


def manifest_digest(manifest: dict) -> str:
    """A stable digest of a manifest, the same whether it is read from the
    bundle or back from genome_bundles.manifest (JSONB reorders keys)."""
    canon = json.dumps(_jsonable(manifest), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canon.encode()).hexdigest()


def sha256_of(path: Path) -> str:
    """The spec's hash: a file's bytes, or for a directory every file in
    sorted relative-path order with the path and a NUL before each one."""
    h = hashlib.sha256()
    if path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.is_file():
                h.update(p.relative_to(path).as_posix().encode())
                h.update(b"\0")
                _feed(h, p)
    else:
        _feed(h, path)
    return h.hexdigest()


def _feed(h, path: Path) -> None:
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)


# ---------------------------------------------------------------------------
# Variant rows → COPY lines in the VCF loader's shape
# ---------------------------------------------------------------------------

def _copy_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def genotype_fields(gt, *, phased: bool = False) -> tuple[str, str]:
    """(`genotype`, `zygosity`) as the VCF loader writes them.

    `gt` is the bundle's list of allele indices: `[0, 1]`, `[1, 1]`, a single
    `[1]` on a haploid contig, or something with a null / negative entry for
    a no-call. When `phased` is True (and the call has no missing allele),
    diploid/polyploid calls preserve the `|` separator (`0|1`, `1|0`, `1|1`)
    so downstream tools like PharmCAT can resolve cis/trans haplotypes.
    Zygosity is computed from the indices rather than copied from the
    bundle's own column so the loaders agree by construction. The vocabulary
    is spec §1's: homozygous_ref, heterozygous, homozygous_alt, hemizygous
    (a haploid non-reference call), missing. This is the only copy;
    pipeline/vcf_parser.py and the VCF worker import it.
    """
    alleles = list(gt or [])
    if not alleles:
        return "./.", "missing"
    missing = any(a is None or a < 0 for a in alleles)
    sep = "|" if (bool(phased) and not missing) else "/"
    text = sep.join("." if (a is None or a < 0) else str(a) for a in alleles)
    if missing:
        return text, "missing"
    first = alleles[0]
    if len(alleles) == 1:
        # A haploid call (male X/Y outside the PARs, chrM): one allele.
        return text, ("homozygous_ref" if first == 0 else "hemizygous")
    if all(a == first for a in alleles):
        return text, ("homozygous_ref" if first == 0 else "homozygous_alt")
    return text, "heterozygous"


def open_variants_dataset(bundle: Bundle):
    """The `variants.parquet/` dataset with its columns checked.

    This is the schema check, and it runs before `import_bundle` deletes
    anything: a bundle whose parquet lacks a column the table needs used to
    be found out by the first batch, after the user's genome was gone.
    """
    import pyarrow.dataset as ds

    import pyarrow as pa

    try:
        dataset = ds.dataset(str(bundle.variants_dir), format="parquet", partitioning="hive")
        # A column with no values in a partition is written with Arrow's
        # null type: a chromosome where no call has an rsID (chrM, a short
        # chrY) has a null-typed `rsid`. The dataset takes its schema from
        # one file, so every filter or comparison on that column then fails
        # ("null vs string"), or a later file's strings fail to read. Open it
        # with the null-typed text columns as strings; null casts to anything.
        nulls = [f.name for f in dataset.schema if pa.types.is_null(f.type) and f.name in TEXT_COLUMNS]
        if nulls:
            schema = pa.schema([pa.field(f.name, pa.string()) if f.name in nulls else f
                                for f in dataset.schema])
            dataset = ds.dataset(str(bundle.variants_dir), format="parquet", partitioning="hive",
                                 schema=schema)
        names = set(dataset.schema.names)
    except Exception as e:  # noqa: BLE001 — pyarrow raises its own hierarchy
        raise BundleError(f"variants.parquet could not be opened: {e}") from None
    missing = [c for c in REQUIRED_VARIANT_COLUMNS if c not in names]
    if missing:
        raise BundleError(f"variants.parquet has no {', '.join(missing)} column"
                          + ("s" if len(missing) > 1 else ""))
    return dataset


def _marker_positions(dataset) -> dict:
    """{marker rsid: pos} read from the bundle's rows, the way the VCF path
    reads its own (`upload._vcf_marker_positions`): a row counts by its rsID
    on the marker's chromosome, or by sitting at the marker's GRCh37 or
    GRCh38 position, with an rsID hit winning. Only rows at a marker's rsID
    or at either of its positions are read."""
    import pyarrow.compute as pc
    from .prs_scoring import _BUILD_MARKERS

    chrom_of = {m[0]: m[1] for m in _BUILD_MARKERS}
    at: dict[tuple[str, int], str] = {}
    for rsid, chrom, p37, p38 in _BUILD_MARKERS:
        at[(chrom, p37)] = rsid
        at[(chrom, p38)] = rsid
    names = set(dataset.schema.names)
    cols = [c for c in ("variant_id", "chrom", "pos", "rsid") if c in names]
    flt = pc.field("pos").isin(sorted({p for _, p in at}))
    if "rsid" in names:
        flt = flt | pc.field("rsid").isin(list(chrom_of))
    by_id: dict[str, int] = {}
    by_pos: dict[str, int] = {}
    for batch in dataset.scanner(columns=cols, filter=flt).to_batches():
        n = batch.num_rows
        vids = batch.column("variant_id").to_pylist() if "variant_id" in names else [None] * n
        chroms = batch.column("chrom").to_pylist() if "chrom" in names else [None] * n
        rsids = batch.column("rsid").to_pylist() if "rsid" in names else [None] * n
        for vid, chrom, pos, rs in zip(vids, chroms, batch.column("pos").to_pylist(), rsids):
            chrom = str(chrom or str(vid).split(":", 1)[0])
            if chrom[:3].lower() == "chr":
                chrom = "chr" + chrom[3:]
            else:
                chrom = "chrM" if chrom == "MT" else "chr" + chrom
            if (chrom, pos) in at:
                by_pos.setdefault(at[(chrom, pos)], pos)
            if rs and chrom_of.get(rs) == chrom:
                by_id.setdefault(rs, pos)
    return {**by_pos, **by_id}


def verify_build(dataset) -> dict:
    """Refuse a bundle whose rows don't bear out its manifest's GRCh38.

    The manifest's claim is not evidence: a GRCh37 genome labelled GRCh38
    would load, and its APOE rows would sit outside every GRCh38 position
    gate (HUD-131, as HUD-127 for VCFs). The marker rows must vote GRCh38
    at quorum. Votes for GRCh37 are `wrong_build`; anything undecided,
    including a bundle with too few marker rows, is `unknown_build`. Runs
    before anything is deleted."""
    from .prs_scoring import _vote_build

    try:
        positions = _marker_positions(dataset)
    except Exception as e:  # noqa: BLE001 — pyarrow raises its own hierarchy (a mistyped pos column)
        raise BundleError(f"the marker rows could not be read: {e}", "unknown_build") from None
    vote = _vote_build(positions)
    if vote["build"] == "GRCh38":
        return vote
    if vote["build"] == "GRCh37":
        raise BundleError(f"manifest says {REQUIRED_BUILD} but the marker rows vote GRCh37 "
                          f"({vote['votes']})", "wrong_build")
    raise BundleError(f"manifest says {REQUIRED_BUILD} but the marker rows do not confirm it: "
                      f"{vote['reason']}", "unknown_build")


def iter_copy_lines(bundle: Bundle, user_id: str, batch_size: int = 50_000,
                    dataset=None) -> Iterator[list[str]]:
    """Yield batches of tab-separated lines for COPY into `variants`.

    Reads the parquet partitions column-wise per batch. Only the columns the
    `variants` table stores are pulled; the annotation structs stay on disk.
    """
    if dataset is None:
        dataset = open_variants_dataset(bundle)
    names = set(dataset.schema.names)
    wanted = [c for c in ("variant_id", "chrom", "pos", "ref", "alt", "rsid",
                          "quality", "genotype") if c in names]

    user = _copy_escape(str(user_id))
    scanner = dataset.scanner(columns=wanted, batch_size=batch_size)
    for batch in scanner.to_batches():
        n = batch.num_rows
        if n == 0:
            continue
        variant_ids = batch.column("variant_id").to_pylist()
        chroms = batch.column("chrom").to_pylist() if "chrom" in names else [None] * n
        poss = batch.column("pos").to_pylist()
        refs = batch.column("ref").to_pylist()
        alts = batch.column("alt").to_pylist()
        rsids = batch.column("rsid").to_pylist() if "rsid" in names else [None] * n
        gts = _struct_values(batch, "genotype", "gt", n)
        phased_flags = _struct_values(batch, "genotype", "phased", n)
        dps = _struct_values(batch, "quality", "dp", n)
        gqs = _struct_values(batch, "quality", "gq", n)
        confs = _struct_values(batch, "quality", "call_confidence", n)
        origins = _struct_values(batch, "quality", "origin", n)
        abs_ = _struct_values(batch, "genotype", "allele_balance", n)

        lines = []
        for i in range(n):
            chrom = chroms[i] or str(variant_ids[i]).split(":", 1)[0]
            genotype, zygosity = genotype_fields(gts[i], phased=bool(phased_flags[i]))
            rsid = rsids[i]
            lines.append("\t".join((
                _copy_escape(str(chrom)),
                str(int(poss[i])),
                _copy_escape(str(rsid)) if rsid else "\\N",
                _copy_escape(str(refs[i])),
                _copy_escape(str(alts[i])),
                genotype,
                zygosity,
                str(int(dps[i])) if dps[i] is not None else "\\N",
                str(int(gqs[i])) if gqs[i] is not None else "\\N",
                user,
                _enum(confs[i], CALL_CONFIDENCE),
                _enum(origins[i], CALL_ORIGIN),
                _fraction(abs_[i]),
            )))
        yield lines


def _enum(value, allowed: tuple) -> str:
    v = str(value).strip().lower() if value is not None else ""
    return v if v in allowed else "\\N"


def _fraction(value) -> str:
    """An allele balance as a COPY field: a finite number in [0, 1], else NULL."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return "\\N"
    if f != f or f < 0 or f > 1:
        return "\\N"
    return repr(round(f, 4))


def _struct_values(batch, col: str, name: str, n: int) -> list:
    """One struct child as a Python list, or Nones if the column or the
    child is absent — both are optional in the spec."""
    import pyarrow as pa

    if col not in batch.schema.names:
        return [None] * n
    arr = batch.column(col)
    typ = arr.type
    if not pa.types.is_struct(typ) or typ.get_field_index(name) < 0:
        return [None] * n
    return arr.field(name).to_pylist()


# ---------------------------------------------------------------------------
# Reference blocks → user_locus_depth (HUD-321)
# ---------------------------------------------------------------------------

def prepare_bundle_depth(root: Path, user_id, sites, out_path: Path, log: Log = print,
                         warnings: Optional[list] = None) -> dict:
    """Write the bundle's verdicts at `sites` ((chrom, pos, span) triples)
    as COPY lines for user_locus_depth to `out_path`. Reads files only;
    returns counts by call_status."""
    from .bundle_callability import bundle_site_depths, copy_line
    counts = {"hom_ref": 0, "no_call": 0}
    with open(out_path, "w") as out:
        for row in bundle_site_depths(root, sites, log=log, warnings=warnings):
            out.write(copy_line(int(user_id), row) + "\n")
            counts[row.call_status] = counts.get(row.call_status, 0) + 1
    return counts


def prepare_bundle_blocks(root: Path, user_id, out_path: Path, log: Log = print) -> dict:
    """Write the bundle's coalesced callable block ranges from
    `callable_regions.parquet` as COPY lines for `user_callable_blocks` to
    `out_path` (HUD-507). Reads files only; returns counts by call_status."""
    from .bundle_callability import block_copy_line, callable_blocks_from_regions
    counts = {"hom_ref": 0, "no_call": 0}
    regions = Path(root) / "callable_regions.parquet"
    if not regions.exists():
        return counts
    with open(out_path, "w") as out:
        for blk in callable_blocks_from_regions(regions):
            out.write(block_copy_line(int(user_id), blk) + "\n")
            counts[blk.call_status] = counts.get(blk.call_status, 0) + 1
    return counts


def prepare_bundle_callability(
    root: Path,
    user_id,
    sites,
    depth_out: Path,
    blocks_out: Optional[Path],
    log: Log = print,
    warnings: Optional[list] = None,
    *,
    blocks_tabix_out: Optional[Path] = None,
) -> tuple[dict, dict, bool]:
    """Single-pass preparation of both `user_locus_depth` (depth_out) and
    coalesced callable blocks (`blocks_tabix_out` as `bgzip` + `tabix` when
    given, or `blocks_out` as Postgres COPY lines) from
    `callable_regions.parquet` plus optional `callability.parquet`.

    Returns `(depth_counts, block_counts, blocks_ok)`. Reads
    `callable_regions.parquet` once instead of twice; if block coalescing or
    indexing hits a cap or ordering error, logs a warning, discards the block
    artifacts, and still finishes site-depth extraction cleanly."""
    from .bundle_callability import (
        MAX_TABIX_CALLABLE_BLOCKS,
        CallabilityTooLarge,
        block_copy_line,
        copy_line,
        group_sites,
        scan_regions_for_depth_and_blocks,
        site_depths_from_callability,
        tabix_block_line,
    )

    root = Path(root)
    uid = int(user_id)
    grouped = group_sites(sites)
    depth_counts = {"hom_ref": 0, "no_call": 0}
    block_counts = {"hom_ref": 0, "no_call": 0}
    regions = root / "callable_regions.parquet"
    use_tabix = bool(blocks_tabix_out is not None and regions.exists())
    blocks_ok = bool((use_tabix or blocks_out is not None) and regions.exists())

    with open(depth_out, "w") as d_out:
        if regions.exists():
            if use_tabix and blocks_tabix_out is not None:
                bgzip_bin = shutil.which("bgzip")
                tabix_bin = shutil.which("tabix")
                if not bgzip_bin or not tabix_bin:
                    blocks_ok = False
                    msg = "callable block ranges not imported (bgzip/tabix not available)"
                    if warnings is not None:
                        warnings.append(msg)
                    log(f"warning: {msg}")
                    from .bundle_callability import site_depths_from_regions
                    for row in site_depths_from_regions(regions, grouped):
                        d_out.write(copy_line(uid, row) + "\n")
                        depth_counts[row.call_status] = depth_counts.get(row.call_status, 0) + 1
                else:
                    tbi_out = Path(f"{blocks_tabix_out}.tbi")
                    gz_fh = None
                    bgzip_proc = None

                    def _on_block_err(exc: Exception):
                        nonlocal blocks_ok
                        if not blocks_ok:
                            return
                        blocks_ok = False
                        msg = f"callable block ranges not imported ({exc})"
                        if warnings is not None:
                            warnings.append(msg)
                        log(f"warning: {msg}")

                    def _on_block_tabix(blk):
                        if not blocks_ok or bgzip_proc is None or bgzip_proc.stdin is None:
                            return
                        try:
                            bgzip_proc.stdin.write((tabix_block_line(blk) + "\n").encode("utf-8"))
                            block_counts[blk.call_status] = block_counts.get(blk.call_status, 0) + 1
                        except OSError as exc:
                            _on_block_err(exc)

                    completed = False
                    bgzip_rc = -1
                    try:
                        try:
                            gz_fh = open(blocks_tabix_out, "wb")
                            bgzip_proc = subprocess.Popen(
                                [bgzip_bin, "-c"],
                                stdin=subprocess.PIPE,
                                stdout=gz_fh,
                                stderr=subprocess.DEVNULL,
                                bufsize=1024 * 1024,
                            )
                        except OSError as exc:
                            _on_block_err(exc)
                        for row in scan_regions_for_depth_and_blocks(
                            regions, grouped, _on_block_tabix,
                            max_blocks=MAX_TABIX_CALLABLE_BLOCKS,
                            on_block_error=_on_block_err,
                        ):
                            d_out.write(copy_line(uid, row) + "\n")
                            depth_counts[row.call_status] = depth_counts.get(row.call_status, 0) + 1
                        completed = True
                    finally:
                        if bgzip_proc is not None:
                            try:
                                if bgzip_proc.stdin is not None:
                                    bgzip_proc.stdin.close()
                            except OSError:
                                pass
                            if not (completed and blocks_ok) and bgzip_proc.poll() is None:
                                bgzip_proc.terminate()
                            try:
                                bgzip_rc = bgzip_proc.wait(timeout=60 if (completed and blocks_ok) else 15)
                            except subprocess.TimeoutExpired:
                                bgzip_proc.kill()
                                try:
                                    bgzip_proc.wait(timeout=10)
                                except subprocess.TimeoutExpired:
                                    pass
                                bgzip_rc = -1
                        if gz_fh is not None:
                            gz_fh.close()
                        if not (completed and blocks_ok):
                            block_counts = {"hom_ref": 0, "no_call": 0}
                            blocks_tabix_out.unlink(missing_ok=True)
                            tbi_out.unlink(missing_ok=True)

                    if completed and blocks_ok and bgzip_rc != 0:
                        _on_block_err(RuntimeError(f"bgzip exited {bgzip_rc}"))
                    if completed and blocks_ok and sum(block_counts.values()) > 0:
                        try:
                            idx_proc = subprocess.run(
                                [tabix_bin, "-f", "-s", "1", "-b", "2", "-e", "3", str(blocks_tabix_out)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=300,
                                check=False,
                            )
                            if idx_proc.returncode != 0 or not tbi_out.is_file():
                                _on_block_err(RuntimeError(f"tabix exited {idx_proc.returncode}"))
                        except (subprocess.TimeoutExpired, OSError) as exc:
                            _on_block_err(RuntimeError(f"tabix failed ({type(exc).__name__})"))
                    if not (completed and blocks_ok and sum(block_counts.values()) > 0):
                        if not (completed and blocks_ok):
                            block_counts = {"hom_ref": 0, "no_call": 0}
                        blocks_tabix_out.unlink(missing_ok=True)
                        tbi_out.unlink(missing_ok=True)
            elif blocks_ok and blocks_out is not None:
                b_out = open(blocks_out, "w")

                def _on_block(blk):
                    b_out.write(block_copy_line(uid, blk) + "\n")
                    block_counts[blk.call_status] = block_counts.get(blk.call_status, 0) + 1

                def _on_block_err(exc: Exception):
                    nonlocal blocks_ok
                    blocks_ok = False
                    msg = f"callable block ranges not imported ({exc})"
                    if warnings is not None:
                        warnings.append(msg)
                    log(f"warning: {msg}")

                completed = False
                try:
                    for row in scan_regions_for_depth_and_blocks(
                        regions, grouped, _on_block, on_block_error=_on_block_err,
                    ):
                        d_out.write(copy_line(uid, row) + "\n")
                        depth_counts[row.call_status] = depth_counts.get(row.call_status, 0) + 1
                    completed = True
                finally:
                    b_out.close()
                    if not (completed and blocks_ok):
                        block_counts = {"hom_ref": 0, "no_call": 0}
                        try:
                            blocks_out.unlink(missing_ok=True)
                        except OSError:
                            pass
            else:
                from .bundle_callability import site_depths_from_regions
                for row in site_depths_from_regions(regions, grouped):
                    d_out.write(copy_line(uid, row) + "\n")
                    depth_counts[row.call_status] = depth_counts.get(row.call_status, 0) + 1
        else:
            log("callable_regions.parquet not in the bundle; no reference blocks to import")

        cal = root / "callability.parquet"
        if cal.is_file():
            try:
                for row in site_depths_from_callability(cal, grouped):
                    d_out.write(copy_line(uid, row) + "\n")
                    depth_counts[row.call_status] = depth_counts.get(row.call_status, 0) + 1
            except CallabilityTooLarge as e:
                msg = f"{e}; per-site callability skipped"
                log(f"warning: {msg}")
                if warnings is not None:
                    warnings.append(msg)

    return depth_counts, block_counts, blocks_ok


def write_bundle_blocks(cur, user_id, path: Path) -> int:
    """Replace the person's `user_callable_blocks` rows with the COPY lines in
    `path` (from `prepare_bundle_blocks`), on the caller's cursor and
    transaction. Stages through a temp table and filters `WHERE user_id = %s`
    so COPY works under `hh_app` RLS and can never write rows for another
    tenant. Returns rows written."""
    from .bundle_callability import COPY_BLOCK_COLUMNS
    uid = int(user_id)
    cur.execute("SET LOCAL statement_timeout = '10min'")
    cur.execute("DELETE FROM user_callable_blocks WHERE user_id = %s", (uid,))
    if path.stat().st_size == 0:
        return 0
    cur.execute(
        "CREATE TEMP TABLE IF NOT EXISTS _incoming_blocks "
        "(user_id INTEGER, chrom TEXT, start_pos INTEGER, end_pos INTEGER, "
        "min_depth INTEGER, gq INTEGER, call_status TEXT, filter TEXT, source TEXT) "
        "ON COMMIT DROP"
    )
    cur.execute("TRUNCATE _incoming_blocks")
    with open(path) as f:
        cur.copy_from(f, "_incoming_blocks", columns=list(COPY_BLOCK_COLUMNS), null="\\N")
    cur.execute(
        """
        INSERT INTO user_callable_blocks
            (user_id, chrom, start_pos, end_pos, min_depth, gq, call_status, filter, source)
        SELECT %s, chrom, start_pos, end_pos, min_depth, gq, call_status, filter, source
        FROM _incoming_blocks
        WHERE user_id = %s
        """,
        (uid, uid),
    )
    n = cur.rowcount
    cur.execute("DROP TABLE IF EXISTS _incoming_blocks")
    return n


def write_bundle_depth(cur, user_id, path: Path) -> int:
    """Replace the person's bundle-derived depth rows with the lines in
    `path` (from `prepare_bundle_depth`), on the caller's cursor and
    transaction. A per-site callability row wins over a block row at the
    same site. Rows from samtools/mosdepth at other sites are kept; at the
    same site the bundle's verdict replaces them. Any bundle `no_call` row
    at a position where the person has a called variant is dropped so a
    variant call never collides with a stale no-call depth row (HUD-507).
    Returns rows written."""
    from .bundle_callability import COPY_DEPTH_COLUMNS, SOURCE_CALLABILITY, SOURCES
    uid = int(user_id)
    cur.execute("SET LOCAL statement_timeout = '10min'")
    cur.execute("DELETE FROM user_locus_depth WHERE user_id = %s AND source = ANY(%s)",
                (uid, list(SOURCES)))
    cur.execute("CREATE TEMP TABLE IF NOT EXISTS _incoming_depth "
                "(user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER, source TEXT, "
                "call_status TEXT, gq INTEGER, filter TEXT) ON COMMIT DROP")
    cur.execute("TRUNCATE _incoming_depth")
    with open(path) as f:
        cur.copy_from(f, "_incoming_depth", columns=list(COPY_DEPTH_COLUMNS), null="\\N")
    cur.execute("""
        INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source, call_status, gq, filter)
        SELECT DISTINCT ON (d.chrom, d.pos) %s, d.chrom, d.pos, d.depth, d.source, d.call_status, d.gq, d.filter
        FROM _incoming_depth d
        WHERE d.user_id = %s
          AND NOT (
              d.call_status = 'no_call'
              AND EXISTS (
                  SELECT 1 FROM variants v
                  WHERE v.user_id = %s AND v.chrom = d.chrom AND v.pos = d.pos
                    AND COALESCE(v.genotype, '') NOT IN ('', './.', '.', './')
                    AND LOWER(COALESCE(v.zygosity, '')) NOT IN ('nocall', 'missing')
              )
          )
        ORDER BY d.chrom, d.pos, (d.source = %s) DESC
        ON CONFLICT (user_id, chrom, pos) DO UPDATE SET
            depth = EXCLUDED.depth, source = EXCLUDED.source, call_status = EXCLUDED.call_status,
            gq = EXCLUDED.gq, filter = EXCLUDED.filter, imported_at = now()
    """, (uid, uid, uid, SOURCE_CALLABILITY))
    n = cur.rowcount
    cur.execute("DROP TABLE IF EXISTS _incoming_depth")
    return n


def bundle_assertion_sites(log: Log = print) -> list[tuple[str, int, int]]:
    """The sites the product asserts about, with deletion spans."""
    from pipeline.depth import assertion_loci
    with get_db_context() as conn:
        return assertion_loci(conn, log)


# ---------------------------------------------------------------------------
# The import
# ---------------------------------------------------------------------------

def _table_rows(path: Optional[Path]) -> Optional[list[dict]]:
    if path is None:
        return None
    import pyarrow.parquet as pq
    return pq.read_table(str(path)).to_pylist()


def _jsonable(obj):
    return json.loads(json.dumps(obj, default=str))


@dataclass
class ImportResult:
    variants: int
    bundle_id: Optional[int]
    schema_version: str
    generated_at: Optional[str]
    pgx_calls: int
    prs_scores: int
    warnings: list[str]
    seconds: float
    depth_sites: int = 0
    callable_blocks: int = 0


_MAX_PROGRESS_INT = 2_147_483_647


def _valid_row_count(value: object) -> Optional[int]:
    """Positive 32-bit Postgres INTEGER row count, or None for untrusted/out-of-range values."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value <= _MAX_PROGRESS_INT else None


def _progress_total_for_job(count: Optional[int]) -> Optional[int]:
    """Coarsen large unexcluded row counts to 10,000-row steps so live
    upload_jobs.progress_total never exposes an exact APOE hidden-site delta (HUD-109)."""
    valid = _valid_row_count(count)
    if valid is None:
        return None
    return (valid // 10_000) * 10_000 if valid >= 10_000 else valid


def import_bundle(path: Path | str, user_id: str, *, filename: Optional[str] = None,
                  archive_sha256: Optional[str] = None, job_id: Optional[str] = None,
                  log: Log = print, verify_hashes: bool = True,
                  scratch_parent: Optional[Path] = None,
                  stage_cb: Optional[Callable[..., None]] = None) -> ImportResult:
    """Load a bundle into `variants` and record it in `genome_bundles`.

    Replaces the user's variants wholesale, drops and rebuilds the same
    indexes the VCF loader does around its COPY, and writes progress into
    `upload_jobs` when a `job_id` is given. Raises `BundleError` for a bad
    bundle before anything is deleted; the user's existing genome is only
    removed once the manifest and hashes have checked out.

    Annotation, supplement regeneration and the materialized-view refresh
    are not run here — see `after_variants_loaded()`, which both this and
    the VCF path call once the rows are in.
    """
    from ..database import get_raw_connection, return_raw_connection
    from psycopg2.extras import Json

    user_id = str(user_id)
    started = time.time()
    if stage_cb:
        stage_cb("unpack", "running", "Unpacking bundle & verifying build…")
    opened = open_bundle(path, scratch_parent=scratch_parent)
    try:
        bundle = load_bundle(opened.root, verify_hashes=verify_hashes)
        for w in bundle.warnings:
            log(f"warning: {w}")
        declared = _valid_row_count(
            ((bundle.manifest.get("files") or {}).get("variants.parquet") or {}).get("rows")
        )
        log(f"bundle .genome/{bundle.schema_version}, {bundle.genome_build}, "
            f"generated {bundle.manifest.get('generated_at')}, "
            f"{declared or 'unknown'} variants declared")

        # Last check that can refuse the bundle; nothing has been deleted yet.
        dataset = open_variants_dataset(bundle)
        raw_total = declared
        if raw_total is None:
            # Some manifests leave variants.parquet.rows null (or invalid); read
            # Parquet footer row counts strictly for upload_jobs progress (never
            # stored in genome_sources.counts, HUD-109).
            try:
                raw_total = _valid_row_count(int(dataset.count_rows()))
            except Exception:  # noqa: BLE001
                raw_total = None
        progress_total = _progress_total_for_job(raw_total)
        vote = verify_build(dataset)
        log(f"build markers vote {vote['build']} {vote['votes']}")
        if stage_cb:
            stage_cb("unpack", "completed", f"Verified {bundle.genome_build} bundle")

        pgx = _table_rows(bundle.optional_table("pharmacogenomics")) or []
        prs = _table_rows(bundle.optional_table("prs")) or []
        findings = bundle.findings()
        source_profile = bundle.source_profile()

        # Reference blocks at the asserted sites AND coalesced genome-wide ranges
        # (HUD-507 / HUD-518), read before anything is deleted. Prefer `bgzip` +
        # `tabix` on `/data` + R2 so 20M+ WGS blocks stay off Postgres; fall back
        # to Postgres `user_callable_blocks` only when `bgzip`/`tabix` are absent.
        from . import callable_blocks_store as _cbs
        depth_file: Optional[Path] = None
        blocks_file: Optional[Path] = None
        blocks_tabix_gz: Optional[Path] = None
        blocks_tabix_tbi: Optional[Path] = None
        depth_dir: Optional[Path] = None
        depth_counts: dict = {}
        block_counts: dict = {}
        if (bundle.root / "callable_regions.parquet").exists() or bundle.optional_table("callability"):
            if stage_cb:
                stage_cb("callability", "running", "Reading & indexing callable regions…")
            try:
                sites = bundle_assertion_sites(log)
                depth_dir = Path(tempfile.mkdtemp(prefix="bundle_depth_", dir=scratch_parent))
                depth_file = depth_dir / "depth.tsv"
                has_regions = (bundle.root / "callable_regions.parquet").exists()
                use_tabix = has_regions and _cbs.tabix_available()
                blocks_candidate = (depth_dir / "blocks.tsv") if (has_regions and not use_tabix) else None
                tabix_candidate = (depth_dir / _cbs.BLOCKS_FILENAME) if use_tabix else None
                depth_counts, block_counts, blocks_ok = prepare_bundle_callability(
                    bundle.root, user_id, sites, depth_file, blocks_candidate, log,
                    warnings=bundle.warnings,
                    blocks_tabix_out=tabix_candidate,
                )
                total_blocks = sum(block_counts.values())
                if use_tabix and blocks_ok and tabix_candidate is not None and total_blocks > 0:
                    tbi_cand = Path(f"{tabix_candidate}.tbi")
                    if tabix_candidate.is_file() and tbi_cand.is_file():
                        blocks_tabix_gz = tabix_candidate
                        blocks_tabix_tbi = tbi_cand
                elif blocks_ok and blocks_candidate is not None:
                    blocks_file = blocks_candidate
                log(f"reference blocks: {depth_counts.get('hom_ref', 0):,} hom_ref and "
                    f"{depth_counts.get('no_call', 0):,} no_call of {len(sites):,} asserted sites")
                if blocks_tabix_gz is not None or blocks_file is not None:
                    mode = "tabix" if blocks_tabix_gz is not None else "postgres"
                    log(f"callable block ranges ({mode}): {block_counts.get('hom_ref', 0):,} hom_ref and "
                        f"{block_counts.get('no_call', 0):,} no_call coalesced ranges")
                if stage_cb:
                    total_blk = sum(block_counts.values())
                    detail = (
                        f"Indexed {total_blk:,} callable blocks"
                        if (blocks_tabix_gz is not None or blocks_file is not None) and total_blk > 0
                        else f"Read {sum(depth_counts.values()):,} asserted sites"
                    )
                    stage_cb("callability", "completed", detail)
            except Exception as e:  # noqa: BLE001
                msg = f"reference blocks not imported ({e}); absent sites have no depth on record"
                bundle.warnings.append(msg)
                log(f"warning: {msg}")
                depth_file = None
                blocks_file = None
                blocks_tabix_gz = None
                blocks_tabix_tbi = None
                if depth_dir is not None:
                    shutil.rmtree(depth_dir, ignore_errors=True)
                    depth_dir = None
                if stage_cb:
                    stage_cb("callability", "skipped", "Callable regions skipped")
        else:
            log("no callable_regions.parquet: absent sites have no depth on record")
            if stage_cb:
                stage_cb("callability", "skipped", "No callable regions in bundle")

        raw = get_raw_connection()
        status_cur = raw.cursor()
        bundle_id_box: list = [None]
        try:
            def job(msg: str, current: Optional[int] = None, total: Optional[int] = None):
                log(msg)
                if not job_id:
                    return
                sets, params = ["error_message = %s"], [msg]
                if current is not None:
                    sets.append("progress_current = %s"); params.append(current)
                if total is not None:
                    sets.append("progress_total = %s"); params.append(total)
                params.append(job_id)
                status_cur.execute(f"UPDATE upload_jobs SET {', '.join(sets)} WHERE id = %s", params)
                raw.commit()

            def snapshot(load_cur, platform):
                # On the load's cursor, inside its transaction (HUD-400).
                from .genome_qc import snapshot_concordance_sample
                snapshot_concordance_sample(load_cur, int(user_id), platform=platform, log=log)

            last = [0]
            last_stage_n = [0]
            last_stage_t = [time.monotonic()]

            def progress(n: int):
                now_t = time.monotonic()
                if stage_cb and (n - last_stage_n[0] >= 100_000 or now_t - last_stage_t[0] >= 5.0):
                    last_stage_n[0] = n
                    last_stage_t[0] = now_t
                    # Coarsen live progress to 10k steps / capped at progress_total (HUD-109).
                    shown_n = (n // 10_000) * 10_000 if n >= 10_000 else n
                    if progress_total:
                        shown_n = min(shown_n, progress_total)
                    msg_s = f"Loading variants: {shown_n:,}" + (f" / {progress_total:,}" if progress_total else "")
                    stage_cb("load_variants", "running", msg_s, shown_n, progress_total or 0)
                if n - last[0] >= 500_000:
                    last[0] = n
                    # Its own connection: job() commits `raw`, which would
                    # commit the half-loaded genome (HUD-133).
                    msg = f"Loading: {n:,}" + (f"/{progress_total:,}" if progress_total else "")
                    log(msg)
                    if job_id:
                        report_progress(job_id, msg, n, log)

            depth_box: list = [0]
            blocks_box: list = [0]

            def record_bundle(cur, source_id: int, rows: int):
                if depth_file is not None:
                    depth_box[0] = write_bundle_depth(cur, user_id, depth_file)
                if blocks_file is not None:
                    blocks_box[0] = write_bundle_blocks(cur, user_id, blocks_file)
                cur.execute(
                    """
                    INSERT INTO genome_bundles
                        (user_id, filename, sha256, schema_version, pipeline_version,
                         genome_build, generated_at, normalization, annotation_sources,
                         consensus_definitions, variant_count, pgx_calls, prs_scores,
                         findings, manifest, source_profile)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (user_id, filename, archive_sha256, bundle.schema_version,
                     bundle.manifest.get("pipeline_version"), bundle.genome_build,
                     bundle.manifest.get("generated_at"), bundle.manifest.get("normalization"),
                     Json(_jsonable(bundle.manifest.get("annotation_sources") or {})),
                     Json(_jsonable(bundle.manifest.get("consensus_definitions") or {})),
                     rows, Json(_jsonable(pgx)), Json(_jsonable(prs)),
                     Json(_jsonable(findings)) if findings is not None else None,
                     Json(_jsonable(bundle.manifest)),
                     Json(_jsonable(source_profile)) if source_profile is not None else None),
                )
                row = cur.fetchone()
                bundle_id_box[0] = row[0] if row else None

            def _sync_tabix_after_commit():
                # Runs strictly after `raw.commit()` and still inside the
                # per-user advisory lock (HUD-133 + concurrency safety).
                if blocks_tabix_gz is not None and blocks_tabix_tbi is not None:
                    try:
                        _cbs.install_prepared_tabix(user_id, blocks_tabix_gz, blocks_tabix_tbi, log=log)
                        blocks_box[0] = sum(block_counts.values())
                    except Exception as exc:  # noqa: BLE001
                        msg = f"callable block ranges not installed ({type(exc).__name__})"
                        bundle.warnings.append(msg)
                        log(f"warning: {msg}")
                        try:
                            _cbs.delete_tabix_blocks(user_id)
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    try:
                        _cbs.delete_tabix_blocks(user_id)
                    except Exception:  # noqa: BLE001
                        pass

            job("Replacing existing variants...", 0, progress_total or 0)
            if stage_cb:
                stage_cb("load_variants", "running", "Loading variants…", 0, progress_total or 0)
            outcome = load_genome(
                raw, user_id,
                GenomeSource(kind="genome_bundle", build_in=bundle.genome_build,
                             file_sha256=archive_sha256, job_id=job_id),
                iter_copy_lines(bundle, user_id, dataset=dataset), COPY_COLUMNS,
                log=log, progress=progress, snapshot=snapshot, clear_bundles=False,
                clear_tabix_blocks=False,
                on_loaded=record_bundle,
                on_committed=_sync_tabix_after_commit)
            # Reported counts leave the hidden positions out (HUD-109).
            processed = outcome.visible_rows if outcome.visible_rows is not None else outcome.rows
            bundle_id = bundle_id_box[0]
            job(f"Loaded {processed:,} variants.", processed, processed)
            if stage_cb:
                stage_cb("load_variants", "completed", f"Loaded {processed:,} variants", processed, processed)
        finally:
            return_raw_connection(raw)
            if depth_dir is not None:
                shutil.rmtree(depth_dir, ignore_errors=True)

        seconds = time.time() - started
        log(f"{processed:,} variants, {len(pgx)} PGx calls, {len(prs)} polygenic "
            f"scores, {depth_box[0]:,} site depths, {blocks_box[0]:,} callable ranges in {seconds:.0f}s")
        return ImportResult(variants=processed, bundle_id=bundle_id,
                            schema_version=bundle.schema_version,
                            generated_at=bundle.manifest.get("generated_at"),
                            pgx_calls=len(pgx), prs_scores=len(prs),
                            warnings=bundle.warnings, seconds=seconds,
                            depth_sites=depth_box[0],
                            callable_blocks=blocks_box[0])
    finally:
        opened.cleanup()


def after_variants_loaded(user_id: str, job_id: Optional[str], log: Log = print,
                          *, insights: bool = True) -> bool:
    """Everything that has to follow a write to `variants`, for either loader.

    Each step is non-fatal on its own: a loaded genome with stale annotations
    is recoverable by running them again, an import marked failed because a
    view didn't rebuild is not.

    Ends by starting a DNA insights run, because the insights are written by
    a model reading the genotypes and stay word-for-word as they were until
    something regenerates them — a new genome with last genome's insights
    looks fine and is wrong. The run is a thread in this process (see
    `dna_insights.start_generation`), so a caller that is about to exit has
    to wait for it; `insights=False` leaves it to the caller. Returns whether
    a run was started.
    """
    # A failed QC report blocks everything below: annotating and
    # interpreting a genome that failed its sex check or Ti/Tv is how a
    # wrong file becomes a page of wrong findings.
    try:
        from .genome_qc import qc_blocks
        from ..database import get_db_context
        with get_db_context() as conn:
            blocks = qc_blocks(conn, int(user_id))
        if blocks:
            log("QC FAILED; downstream stages not run: " + "; ".join(blocks))
            from . import dna_notify
            dna_notify.note_failure(job_id, "qc")
            return False
    except Exception as e:  # noqa: BLE001
        log(f"QC gate check error (continuing): {e}")

    try:
        from ..routers.upload import _run_annotations
        _run_annotations(user_id, job_id)
    except Exception as e:  # noqa: BLE001
        log(f"Annotation error (non-fatal): {e}")

    # The gene pages and the wiki [[gene:…]] resolver read this cache, not
    # `variants`; left alone it counts the previous genome and points at
    # variant ids the DELETE above removed.
    try:
        from .apoe import refresh_apoe
        from ..database import get_db_context
        with get_db_context() as conn:
            # The status only: the diplotype is not a log line (HUD-66).
            log(f"APOE call stored ({refresh_apoe(conn, user_id)['status']})")
    except Exception as e:
        log(f"APOE call error (non-fatal): {e}")
    try:
        from .gene_cache import refresh_user_gene_cache
        log(f"Gene cache: {refresh_user_gene_cache(user_id)} symbols")
    except Exception as e:  # noqa: BLE001
        log(f"Gene cache refresh error (non-fatal): {e}")

    try:
        from .supplement_engine import generate_recommendations
        log(f"Generated {generate_recommendations(user_id)} supplement recommendations")
    except Exception as e:  # noqa: BLE001
        log(f"Supplement generation error (non-fatal): {e}")

    try:
        from .genome_views import refresh_genome_views
        refresh_genome_views(log=log)
    except Exception as e:  # noqa: BLE001
        log(f"Genome view refresh error (non-fatal): {e}")

    # Bind GWAS, SNPedia and PharmGKB to the alleles actually carried; the
    # insights read this table rather than the rsID joins.
    try:
        from .allele_matches import refresh_allele_matches
        refresh_allele_matches(int(user_id), log=log)
    except Exception as e:  # noqa: BLE001
        log(f"Allele match refresh error (non-fatal): {e}")

    # The `prs` stage: every score in the panel, calibrated and stored with
    # its versions, before the insights that read it are generated.
    try:
        from .prs_stage import run_prs_stage
        with get_db_context() as conn:
            log(f"PRS stage: {run_prs_stage(conn, int(user_id), reason='genome loaded', log=log)}")
    except Exception as e:  # noqa: BLE001
        log(f"PRS stage error (non-fatal): {e}")

    # WGS-only analyses: carrier panel and ACMG SF coverage from the calls
    # and depth; the read-based analyses record why they could not run. Not
    # for a genotyping array: a chip's rare-variant calls are not a carrier
    # screen (spec §4.6).
    try:
        from .genome_sources import is_array_primary
        with get_db_context() as conn:
            array = is_array_primary(conn, user_id)
    except Exception:  # noqa: BLE001
        array = False
    if array:
        log("WGS stages skipped: the primary genome is a genotyping array")
    else:
        # Optional pre-filtered AlphaGenome AVI scoring (non-fatal; skips cleanly
        # when ALPHAGENOME_API_KEY is unset). Runs before wgs_stages so
        # rare_variant_annotation picks up freshly scored variants.
        try:
            from pipeline.alphagenome_client import seed_alphagenome_avi
            with get_db_context() as conn:
                avi_stats = seed_alphagenome_avi(conn, int(user_id), log=log)
                if avi_stats.get("skipped"):
                    log(f"AlphaGenome AVI skipped: {avi_stats.get('reason')}")
                else:
                    log(f"AlphaGenome AVI: {avi_stats}")
        except Exception as e:  # noqa: BLE001
            log(f"AlphaGenome AVI error (non-fatal): {type(e).__name__}")

        try:
            from .wgs_stages import run_stage as run_wgs_stage
            with get_db_context() as conn:
                log(f"WGS stages: {run_wgs_stage(conn, int(user_id), log=log)}")
        except Exception as e:  # noqa: BLE001
            log(f"WGS stages error (non-fatal): {e}")

    # PharmCAT diplotypes and haplogroups describe the genome that was in the
    # table when they ran; they are recomputed here rather than left frozen
    # from the previous import. `run_pgx_for_user` is being written in another
    # change, so its absence is logged, not fatal.
    try:
        from pipeline.genome_tools import run_pgx_for_user, run_haplogroups_for_user
    except ImportError as e:
        log(f"PGx recompute skipped: pipeline.genome_tools not available ({e})")
    else:
        try:
            run_pgx_for_user(int(user_id), log=log)
        except Exception as e:  # noqa: BLE001
            log(f"PGx recompute error (non-fatal): {e}")
        # HUD-336: haplogroups were only ever produced by the manual CLI, so
        # a second user's Ancestry tab had no deep-ancestry lines at all.
        # The old rows describe the genome that was replaced: clear them so a
        # file with no chrM/chrY calls shows none rather than the old lineage.
        try:
            from ..database import get_db_context
            with get_db_context() as conn:
                conn.execute("DELETE FROM user_haplogroups WHERE user_id = ?", [user_id])
                conn.commit()
        except Exception as e:  # noqa: BLE001
            log(f"Haplogroup clear error (non-fatal): {e}")
        try:
            run_haplogroups_for_user(int(user_id), log=log)
        except Exception as e:  # noqa: BLE001
            log(f"Haplogroup recompute error (non-fatal): {e}")

    # Best-effort non-fatal refresh of the ~1-page Genome & Labs Brief once
    # AlphaGenome AVI, wgs_stages, and PGx have finished. Always refreshes the
    # APOE-hidden brief (and APOE-aware brief if disclosure is 'show').
    if insights:
        try:
            from .genome_brief import refresh_briefs_after_import
            started_briefs = refresh_briefs_after_import(int(user_id), log=log)
            if started_briefs:
                log(f"Genome & Labs brief refresh queued ({len(started_briefs)} variant(s))")
        except Exception as e:  # noqa: BLE001
            log(f"Genome & Labs brief error (non-fatal): {type(e).__name__}")

    if not insights:
        return False
    try:
        from .dna_insights import start_generation
        started = start_generation(user_id)
        if started:
            log("DNA insights generation started")
        else:
            log("DNA insights generation already running; not restarted"
                + _stuck_insights_note(user_id))
        return started
    except Exception as e:  # noqa: BLE001
        log(f"DNA insights start error (non-fatal): {e}")
        return False


# A run whose last progress write is older than this is not running: every
# step in `_generate` heartbeats through `_set_run` far more often.
STALE_INSIGHTS_RUN_MINUTES = 30


def _stuck_insights_note(user_id: str) -> str:
    """Say so when `start_generation` refused because of a run that stopped
    heartbeating — a process restart mid-run leaves `generating` behind, and
    every later import then serves the previous genome's insights while
    logging "already running". Healing that run belongs to
    `start_generation`; this only makes the refusal legible."""
    try:
        from ..database import get_db_context
        with get_db_context() as conn:
            row = conn.execute(
                """SELECT status,
                          EXTRACT(EPOCH FROM (NOW() - updated_at)) / 60.0 AS idle_minutes
                   FROM dna_insights_runs WHERE user_id = ?""",
                (user_id,)).fetchone()
    except Exception:  # noqa: BLE001
        return ""
    if not row or row["status"] != "generating":
        return ""
    idle = row["idle_minutes"]
    if idle is not None and idle > STALE_INSIGHTS_RUN_MINUTES:
        return (f" — STUCK: that run last reported progress {idle:.0f} min ago and is "
                "not alive; the insights shown are for the previous genome until it is healed")
    return f" (last progress {idle:.0f} min ago)" if idle is not None else ""
