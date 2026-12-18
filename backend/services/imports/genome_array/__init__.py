"""23andMe and AncestryDNA raw-data importer (HUD-29).

Implements backend/services/imports/contract.py:

    FORMATS                  ("23andme", "ancestry")
    detect(path, head)       → "23andme" | "ancestry" | None
    parse(path, ctx)         → ParseResult   (pure; needs ctx.providers
                                              "liftover" and "reference")
    load(conn, result, ctx)  → ImportSummary (genome_store.load_genome)

`detect` returns None for anything that isn't a supported vendor file,
including a `.genome` bundle zip, MyHeritage/FTDNA/LivingDNA files (parse
refuses those by name with UnsupportedFormat), and non-genetic text.
A 23andMe build-36 file *is* detected as "23andme"; parse refuses it.

Providers for production: `production_providers()` (the pinned UCSC chain,
the verified hg38 FASTA through samtools, and the known allele sets for the
A/T–C/G strand rule). Tests pass their own; "alleles" is optional.

Spec: docs/plans/hud-29-array-import.md §3, §4, §7.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Optional

from .container import container_of, head_text
from .formats import FORMATS, sniff_vendor
from .liftover import CHAIN_SHA256, ChainLiftover, production_liftover
from .load import load
from .parse import NO_CALL_ROW_REASONS, SKIP_REASONS, parse
from .reference import FastaSliceReference, SamtoolsReference, production_reference

__all__ = ["FORMATS", "SKIP_REASONS", "NO_CALL_ROW_REASONS", "detect", "sniff", "parse", "load",
           "ChainLiftover", "FastaSliceReference", "SamtoolsReference", "production_providers",
           "is_bundle_zip", "CHAIN_SHA256"]


def is_bundle_zip(path: Path) -> bool:
    """A zip whose members include a `.genome` bundle manifest."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
    except Exception:  # noqa: BLE001
        return False
    return any(n == "manifest.json" or n.endswith("/manifest.json") for n in names)


def sniff(path: Path, head: Optional[bytes] = None) -> Optional[str]:
    """"23andme", "ancestry", "refused:<vendor>", "bundle" (a zip with a
    bundle manifest), or None. For the upload path, which needs to know why
    a file isn't ours."""
    path = Path(path)
    if head is None:
        with path.open("rb") as f:
            head = f.read(8)
    if container_of(head) == "zip" and is_bundle_zip(path):
        return "bundle"
    return sniff_vendor(head_text(path))


def detect(path: Path, head: bytes) -> Optional[str]:
    """The format id when the content is a 23andMe or AncestryDNA raw-data
    file (plain, gzip, or a single-member zip), else None. Never raises."""
    try:
        v = sniff(path, head)
    except Exception:  # noqa: BLE001
        return None
    return v if v in FORMATS else None


def production_providers(log=print) -> dict:
    from .known_alleles import production_known_alleles
    return {"liftover": production_liftover(log=log), "reference": production_reference(log=log),
            "alleles": production_known_alleles(log=log)}
