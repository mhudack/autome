"""Per-record VCF helpers using cyvcf2.

This module used to carry `parse_vcf_to_database`, a SQLite-era loader that
wrote `variants` rows with no owner. It is gone: every genome is loaded by
the canonical loader (backend/services/genome_store.py) — `pipeline.cli
parse-vcf --email` runs the upload page's VCF worker. `genotype_fields` is
the bundle loader's, imported, so there is one definition (spec §2.3).
"""

from pathlib import Path
from typing import Optional, Dict, Any

try:
    from cyvcf2 import VCF
except ImportError:
    VCF = None
    print("Warning: cyvcf2 not installed. Run: pip install cyvcf2")

from backend.services.genome_bundle import genotype_fields  # noqa: E402,F401 — the one copy


def determine_zygosity(genotype: str) -> str:
    """Determine zygosity from a genotype string: diploid `0/1`, haploid
    `1`, or a no-call `./.` (a `.` or a negative index both mean missing)."""
    parts = genotype.replace('|', '/').split('/')
    alleles = []
    for p in parts:
        if p == '.':
            alleles.append(None)
            continue
        try:
            alleles.append(int(p))
        except ValueError:
            return 'unknown'
    return genotype_fields(alleles)[1]


def _format_int(variant, key: str) -> Optional[int]:
    """One integer FORMAT value for the first sample, or None when absent
    or missing."""
    try:
        arr = variant.format(key)
        if arr is None:
            return None
        v = int(arr[0][0])
    except Exception:  # noqa: BLE001 — KeyError from htslib, shape errors
        return None
    return v if v >= 0 else None


def _format_float(variant, key: str) -> Optional[float]:
    try:
        arr = variant.format(key)
        if arr is None:
            return None
        v = float(arr[0][0])
    except Exception:  # noqa: BLE001
        return None
    return None if v != v else v   # NaN is htslib's missing float


def parse_vcf_record(variant) -> Dict[str, Any]:
    """Parse a single VCF record into a dictionary."""
    # Get genotype (first sample). cyvcf2 hands back [allele, ..., phased],
    # so the trailing phase flag is not an allele; a haploid chrY call is
    # [1, False] and used to read as "1/False".
    raw_gt = list(variant.genotypes[0])
    phased = bool(raw_gt[-1]) if len(raw_gt) >= 2 else False
    gt = raw_gt[:-1]
    genotype_str, zygosity = genotype_fields(gt, phased=phased)

    # Optional FORMAT fields. cyvcf2 returns a (samples × values) array, and
    # spells a missing integer as INT32_MIN and a missing float as NaN.
    allele_freq = _format_float(variant, 'AF')
    depth = _format_int(variant, 'DP')
    gq = _format_int(variant, 'GQ')

    return {
        'chrom': variant.CHROM,
        'pos': variant.POS,
        'rsid': variant.ID if variant.ID and variant.ID != '.' else None,
        'ref': variant.REF,
        'alt': ','.join(variant.ALT) if variant.ALT else '',
        'qual': variant.QUAL,
        'filter': variant.FILTER if variant.FILTER else 'PASS',
        'genotype': genotype_str,
        'zygosity': zygosity,
        'allele_freq': allele_freq,
        'depth': depth,
        'genotype_quality': gq,
    }


def count_vcf_records(vcf_path: Path) -> int:
    """Count total records in VCF file (for progress bar)."""
    if VCF is None:
        raise ImportError("cyvcf2 is required. Install with: pip install cyvcf2")

    print(f"Counting records in {vcf_path.name}...")
    vcf = VCF(str(vcf_path))
    count = sum(1 for _ in vcf)
    print(f"Found {count:,} variants")
    return count
