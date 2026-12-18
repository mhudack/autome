"""GRCh37 → GRCh38 liftover with an in-house UCSC chain parser (spec §3, §4.2).

No new dependency: the chain format is small. A chain is a header line

    chain score tName tSize tStrand tStart tEnd qName qSize qStrand qStart qEnd id

followed by `size dt dq` lines (an ungapped block of `size` bases, then a gap
of `dt` bases in the target and `dq` in the query) and a final `size` line.
In a liftOver chain the target is the old assembly (hg19) and the query the
new one (hg38); coordinates are 0-based, half-open, and a query on the `-`
strand counts from the end of the query chromosome.

The chain is UCSC's `hg19ToHg38.over.chain.gz`, downloaded once into the
cache and **pinned by SHA-256 in this file, re-verified every time it is
loaded, fail closed** (S1, S2): a file whose hash differs is never parsed.
Nothing downloaded is ever executed. A plain (uncompressed) chain file is
accepted too, so a test can pass a small slice.

chrM is not here on purpose: GRCh37's MT and GRCh38's chrM are both the rCRS
in 23andMe and AncestryDNA files, so MT is an identity map (spec §4.2).
"""

from __future__ import annotations

import bisect
import gzip
import hashlib
import io
from pathlib import Path
from typing import Callable, Optional

from ..contract import MalformedInput

CHAIN_URL = "https://hgdownload.soe.ucsc.edu/goldenPath/hg19/liftOver/hg19ToHg38.over.chain.gz"
# Fetched from CHAIN_URL on Oct 10, 2026: 227,698 bytes.
CHAIN_SHA256 = "5c0598e500ceb5a78c73086929e8ef993aec309bcafb595139b53d440b125a1d"
CHAIN_BYTES = 227_698
CHAIN_FILENAME = "hg19ToHg38.over.chain.gz"

Log = Callable[[str], None]


class ChainVerificationError(RuntimeError):
    """The chain on disk is not the pinned file. Never parsed; never retried silently."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _chrom38(name: str) -> str:
    return name


def _norm37(chrom: str) -> str:
    c = str(chrom).strip()
    return c if c.startswith("chr") else f"chr{c}"


class ChainLiftover:
    """`lift(chrom37, pos37)` → [(chrom38, pos38, strand)], 1-based.

    Empty list: unmapped. More than one: multi-mapped. The caller decides
    what an `_alt` contig or another chromosome means."""

    def __init__(self, blocks: dict[str, list[tuple[int, int, int, str, int, str]]]):
        # tName → sorted [(tStart, size, qStart, qName, qSize, qStrand)]
        self._blocks = blocks
        self._starts = {k: [b[0] for b in v] for k, v in blocks.items()}
        self._maxsize = {k: max((b[1] for b in v), default=0) for k, v in blocks.items()}

    @classmethod
    def from_file(cls, path: Path, expected_sha256: Optional[str] = CHAIN_SHA256) -> "ChainLiftover":
        """Parse a chain file, gzip or plain. With `expected_sha256` (the
        default, the pinned production chain) the file's hash is checked
        first and a mismatch raises ChainVerificationError without parsing."""
        path = Path(path)
        if expected_sha256 is not None:
            got = sha256_file(path)
            if got != expected_sha256:
                raise ChainVerificationError(
                    f"liftover chain {path.name} has SHA-256 {got}, expected the pinned {expected_sha256}; "
                    "refusing to use it")
        with path.open("rb") as f:
            magic = f.read(2)
        opener = gzip.open if magic == b"\x1f\x8b" else open
        with opener(path, "rb") as fb:
            return cls.from_text(io.TextIOWrapper(fb, encoding="ascii", errors="strict"))

    @classmethod
    def from_text(cls, lines) -> "ChainLiftover":
        blocks: dict[str, list] = {}
        header = None
        t = q = 0
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if parts[0] == "chain":
                if len(parts) < 12:
                    raise MalformedInput("liftover chain header is malformed")
                t_name, q_name = parts[2], parts[7]
                q_size, q_strand = int(parts[8]), parts[9]
                if parts[4] != "+":
                    raise MalformedInput("liftover chain has a minus-strand target")
                header = (t_name, q_name, q_size, q_strand)
                t, q = int(parts[5]), int(parts[10])
                continue
            if header is None:
                raise MalformedInput("liftover chain block before any header")
            size = int(parts[0])
            t_name, q_name, q_size, q_strand = header
            blocks.setdefault(t_name, []).append((t, size, q, q_name, q_size, q_strand))
            if len(parts) >= 3:
                t += size + int(parts[1])
                q += size + int(parts[2])
            else:
                header = None
        for v in blocks.values():
            v.sort(key=lambda b: b[0])
        return cls(blocks)

    def lift(self, chrom37: str, pos37: int) -> list[tuple[str, int, str]]:
        name = _norm37(chrom37)
        blocks = self._blocks.get(name)
        if not blocks:
            return []
        p = int(pos37) - 1                      # 0-based
        starts = self._starts[name]
        i = bisect.bisect_right(starts, p) - 1
        floor = p - self._maxsize[name]
        out = []
        while i >= 0 and starts[i] > floor - 1:
            t0, size, q0, q_name, q_size, q_strand = blocks[i]
            if t0 <= p < t0 + size:
                q = q0 + (p - t0)
                if q_strand == "-":
                    q = q_size - 1 - q
                out.append((_chrom38(q_name), q + 1, q_strand))
            i -= 1
        out.sort()
        return out


def ensure_chain(cache_dir: Optional[Path] = None, log: Log = print) -> Path:
    """The pinned chain in the cache, downloaded once. Verified here and
    again by `ChainLiftover.from_file` on every load."""
    from pipeline.clinvar_vcf import CACHE_DIR, _download
    cache_dir = Path(cache_dir or CACHE_DIR)
    dest = cache_dir / "liftover" / CHAIN_FILENAME
    if not dest.exists():
        _download(CHAIN_URL, dest, False, log)
    got = sha256_file(dest)
    if got != CHAIN_SHA256:
        bad = dest.with_suffix(dest.suffix + ".rejected")
        dest.rename(bad)
        raise ChainVerificationError(f"downloaded liftover chain has SHA-256 {got}, expected {CHAIN_SHA256}; "
                                     f"moved aside to {bad.name}")
    return dest


_PRODUCTION: Optional[ChainLiftover] = None


def production_liftover(cache_dir: Optional[Path] = None, log: Log = print) -> ChainLiftover:
    """The chain provider for real imports. Re-verifies the hash on every
    call (the parsed chain is cached only while the hash still matches)."""
    global _PRODUCTION
    path = ensure_chain(cache_dir, log=log)       # verifies the hash
    if _PRODUCTION is None:
        _PRODUCTION = ChainLiftover.from_file(path, expected_sha256=CHAIN_SHA256)
    return _PRODUCTION
