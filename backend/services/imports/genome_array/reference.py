"""GRCh38 reference bases for orientation (spec §3, §4.3).

`bases(loci)` → {(chrom, pos): base}, 1-based, uppercase, for chr-prefixed
GRCh38 contigs. Production reads the bgzipped hg38 FASTA the VCF normalizer
already keeps (`/data/cache/reference/hg38.fa.bgz`) with one batched
`samtools faidx -r <regions file>` call per import. Tests pass any object with
the same `bases` method — QA's provider reads a committed FASTA slice;
`FastaSliceReference` here reads a small plain FASTA the same way.

Supply chain (S1, S2): the upstream `hg38.fa.gz` is pinned by SHA-256
(pipeline.clinvar_vcf.REFERENCE_SHA256), checked by `pipeline.clinvar_vcf.ensure_reference`
before it is re-blocked. The re-blocked `.bgz` is not byte-reproducible
across bgzip builds, but what it decompresses to is: the FASTA text itself.
That is pinned here as REFERENCE_FASTA_SHA256 (the SHA-256 of the
decompressed stream of UCSC's hg38.fa.gz, md5-checked against UCSC's
md5sum.txt when it was computed). Every load checks the `.bgz` bytes against
the sidecar `<fasta>.sha256`, a fast path; with no sidecar, or one that
disagrees, the decompressed content is hashed and compared with the pinned
value. A match (re)writes the sidecar; a mismatch is refused, never recorded.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Iterable, Optional

from .liftover import sha256_file

Log = Callable[[str], None]


class ReferenceUnavailable(RuntimeError):
    """The reference can't be used: missing, unverified, or samtools failed."""


def _sidecar(fasta: Path) -> Path:
    return fasta.with_name(fasta.name + ".sha256")


# SHA-256 of the decompressed content of UCSC hg38.fa.gz
# (https://hgdownload.soe.ucsc.edu/goldenPath/hg38/bigZips/hg38.fa.gz, md5
# 1c9dcaddfa41027f17cd8f7a82c7293b per that directory's md5sum.txt), computed
# Oct 10, 2026 as `gzip -dc hg38.fa.gz | sha256sum`. A bgzip re-block of the
# same file decompresses to the same bytes, so it matches too.
REFERENCE_FASTA_SHA256 = "5be01555d98347fdb3714dc84c6f77c9d8bc774adcf32c6f7a8fa06f5baf5e51"


def _is_gzip(path: Path) -> bool:
    with Path(path).open("rb") as f:
        return f.read(2) == b"\x1f\x8b"


def content_sha256(fasta: Path) -> str:
    """SHA-256 of the FASTA text: the decompressed stream of a gzip/bgzip
    file (every member), or the bytes of a plain one."""
    h = hashlib.sha256()
    opener = gzip.open if _is_gzip(fasta) else open
    with opener(fasta, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def verify_reference(fasta: Path, log: Log = print, expected: Optional[str] = None) -> str:
    """The `.bgz` file's own SHA-256, once its content is known to be the
    pinned GRCh38 FASTA. Raises ReferenceUnavailable otherwise."""
    fasta = Path(fasta)
    want_content = expected or REFERENCE_FASTA_SHA256
    if not fasta.exists():
        raise ReferenceUnavailable("the GRCh38 reference is not on the volume")
    got = sha256_file(fasta)
    side = _sidecar(fasta)
    if side.exists():
        try:
            recorded = side.read_text().split()[0].strip()
        except (OSError, IndexError):
            recorded = ""
        if recorded == got:
            return got
        log(f"reference {fasta.name}: file hash differs from the sidecar; checking its content")
    content = content_sha256(fasta)
    if content != want_content:
        raise ReferenceUnavailable(f"reference {fasta.name} decompresses to SHA-256 {content}, "
                                   f"not the pinned {want_content}; refusing to use it")
    try:
        tmp = side.with_name(side.name + ".tmp")
        tmp.write_text(got + "\n")
        os.replace(tmp, side)
        log(f"reference {fasta.name}: content matches the pinned FASTA; sidecar set to {got[:12]}…")
    except OSError:
        log(f"reference {fasta.name}: content verified; could not write the sidecar")
    return got


class SamtoolsReference:
    """One `samtools faidx` per call over a verified bgzipped FASTA."""

    def __init__(self, fasta: Path, samtools: str = "samtools", verify: bool = True, log: Log = print):
        self.fasta = Path(fasta)
        self.samtools = samtools
        if verify:
            verify_reference(self.fasta, log=log)
        if shutil.which(samtools) is None:
            raise ReferenceUnavailable("samtools is not installed")

    def bases(self, loci: Iterable[tuple[str, int]],
              timeout: Optional[float] = None) -> dict[tuple[str, int], str]:
        """`timeout`: the seconds left of the caller's deadline (parse has
        one budget for the whole import); None means 600."""
        loci = sorted(set((c, int(p)) for c, p in loci))
        if not loci:
            return {}
        out: dict[tuple[str, int], str] = {}
        with tempfile.NamedTemporaryFile("w", suffix=".regions", delete=False) as f:
            for c, p in loci:
                f.write(f"{c}:{p}-{p}\n")
            regions = f.name
        try:
            proc = subprocess.run([self.samtools, "faidx", "--continue", str(self.fasta), "-r", regions],
                                  capture_output=True, text=True,
                                  timeout=600 if timeout is None else max(0.001, float(timeout)))
        except subprocess.TimeoutExpired:
            raise ReferenceUnavailable("samtools faidx timed out") from None
        finally:
            Path(regions).unlink(missing_ok=True)
        if proc.returncode != 0:
            raise ReferenceUnavailable("samtools faidx failed")
        name = None
        seq: list[str] = []

        def flush():
            if name is None:
                return
            chrom, rng = name.rsplit(":", 1)
            pos = int(rng.split("-")[0])
            s = "".join(seq).strip().upper()
            if len(s) == 1:
                out[(chrom, pos)] = s

        for line in proc.stdout.splitlines():
            if line.startswith(">"):
                flush()
                name, seq = line[1:].strip(), []
            else:
                seq.append(line)
        flush()
        return out


def _plain(chrom: str) -> str:
    c = chrom[3:] if chrom.startswith("chr") else chrom
    return "MT" if c == "M" else c


class FastaSliceReference:
    """A plain FASTA held in memory, for tests and small slices.

    Each record is `>chrom` or `>chrom:start-end` (1-based, inclusive start),
    so a slice can carry just the windows a fixture needs."""

    def __init__(self, path: Path):
        self._seqs: list[tuple[str, int, str]] = []
        name, start, buf = None, 1, []
        for line in Path(path).read_text().splitlines():
            if line.startswith(">"):
                if name is not None:
                    self._seqs.append((_plain(name), start, "".join(buf).upper()))
                head = line[1:].split()[0]
                if ":" in head:
                    name, rng = head.rsplit(":", 1)
                    start = int(rng.split("-")[0])
                else:
                    name, start = head, 1
                buf = []
            elif line.strip():
                buf.append(line.strip())
        if name is not None:
            self._seqs.append((_plain(name), start, "".join(buf).upper()))

    def bases(self, loci: Iterable[tuple[str, int]],
              timeout: Optional[float] = None) -> dict[tuple[str, int], str]:
        out = {}
        for c, p in loci:
            p = int(p)
            key = _plain(c)
            for name, start, seq in self._seqs:
                if name == key and start <= p < start + len(seq):
                    out[(c, p)] = seq[p - start]
                    break
        return out


def production_reference(cache_dir: Optional[Path] = None, log: Log = print) -> SamtoolsReference:
    from pipeline.clinvar_vcf import CACHE_DIR
    ref_dir = Path(cache_dir or CACHE_DIR) / "reference"
    fasta = ref_dir / "hg38.fa.bgz"
    if not fasta.exists():
        from backend.services import blob_store
        # Hydrate only the bgzipped FASTA — never trust remote .sha256, .fai,
        # or .gzi sidecars from autome-reference. verify_reference() verifies
        # the decompressed FASTA stream against code-pinned
        # REFERENCE_FASTA_SHA256 and samtools rebuilds local indices.
        if blob_store.hydrate_reference_file(fasta, "reference/hg38.fa.bgz", log=log):
            for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                (ref_dir / sidecar).unlink(missing_ok=True)
            try:
                verify_reference(fasta, log=log)
            except Exception:
                fasta.unlink(missing_ok=True)
                for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                    (ref_dir / sidecar).unlink(missing_ok=True)
                raise
    return SamtoolsReference(fasta, log=log)
