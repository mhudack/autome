"""The curated indel probe map (spec §4.3, §11 G1).

A chip reports an indel as `D` (the deletion allele) and `I` (the insertion
allele), which says nothing about the bases. Only probes listed here are
interpreted; every other indel row is counted as `indel_unresolved` and
dropped.

A row is a curated probe only on an exact match — never a nearby position,
never a first-hit fallback:

  * written as an rs id: the id is the entry's own dbSNP id, and the row's
    GRCh37 chromosome and position are one the entry lists;
  * written as an `i` id: the id is in the vendor's curated internal-id list
    for that entry (per chip; when the chip can't be inferred from the file,
    the vendor's list across its chips), and the position matches the same
    way.

So rs80357783 (a BRCA1 insertion three bases from 185delAG) and
rs121908745 (CFTR I507del, two bases from F508del) never become those
variants, and an `i` id nobody curated is never read as one.

Every call at a curated probe goes through the map: II / DI / DD are calls;
anything else (`--`, a single letter, SNV letters) is a no-call at the
mapped GRCh38 position, so the site reads "no call", not "not assayed". The
stored rsid is the entry's dbSNP id, whatever id the vendor wrote.

Each entry gives the GRCh38 allele in left-normalized VCF form — the form
ClinVar's normalized table uses, so the ClinVar join meets it. All three
seeds are deletions, so `I` is the reference allele: II → 0/0, DI → 0/1,
DD → 1/1.

Coordinates checked Oct 10, 2026 against Ensembl (GRCh37 and GRCh38
variation endpoints) and the UCSC hg38 sequence, then left-aligned:

  rs113993960  CFTR F508del   GRCh37 7:117199645   GRCh38 chr7:117559590  ATCT>A
  rs80357914   BRCA1 185delAG GRCh37 17:41276045   GRCh38 chr17:43124027  ACT>A
  rs80359550   BRCA2 6174delT GRCh37 13:32914438   GRCh38 chr13:32340300  GT>G

The GRCh37 positions are Ensembl's variant starts. A vendor that reports a
probe at a different anchor is added here as another listed position once
seen on a real file — not absorbed by a tolerance window.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class IndelProbe:
    rsid: str                    # the dbSNP id stored on the variant
    gene: str
    chrom37: str
    positions37: tuple           # exact GRCh37 positions vendors report it at
    chrom38: str
    pos38: int
    ref: str
    alt: str


PROBES = {p.rsid: p for p in (
    IndelProbe("rs113993960", "CFTR F508del", "7", (117199645,), "chr7", 117559590, "ATCT", "A"),
    IndelProbe("rs80357914", "BRCA1 185delAG", "17", (41276045,), "chr17", 43124027, "ACT", "A"),
    IndelProbe("rs80359550", "BRCA2 6174delT", "13", (32914438,), "chr13", 32340300, "GT", "G"),
)}

# Vendor internal ids, per chip: (vendor, id) → (dbSNP id, chips that carry it).
# i3000001 is 23andMe's F508del probe; which of v3/v4/v5 carry it is to be
# confirmed on real files.
INTERNAL_IDS = {
    ("23andme", "i3000001"): ("rs113993960", frozenset({"v3", "v4", "v5"})),
}

_GENOTYPES = {"II": ("0/0", "homozygous_ref"), "DI": ("0/1", "heterozygous"),
              "ID": ("0/1", "heterozygous"), "DD": ("1/1", "homozygous_alt")}


def match(vendor: str, chip: Optional[str], probe_id: str, chrom37: str, pos37: int) -> Optional[IndelProbe]:
    """The curated probe this row is, or None. Exact id and position only."""
    pid = (probe_id or "").lower()
    if pid.startswith("rs"):
        entry = PROBES.get(pid)
    else:
        hit = INTERNAL_IDS.get((vendor, pid))
        if hit is None:
            return None
        rsid, chips = hit
        if chip is not None and chip not in chips:
            return None
        entry = PROBES.get(rsid)
    if entry is None or entry.chrom37 != chrom37 or int(pos37) not in entry.positions37:
        return None
    return entry


def call(genotype: str) -> Optional[tuple[str, str]]:
    """(genotype, zygosity) for a D/I call at a curated probe, or None for
    anything that is not a two-letter D/I call (a no-call at the probe)."""
    return _GENOTYPES.get(genotype)
