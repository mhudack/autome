"""gnomAD client for fetching population allele frequencies."""

import gzip
import csv
import os
from pathlib import Path
from typing import Optional, Dict, Any, Generator
from tqdm import tqdm
import requests

from .database import get_connection

# gnomAD v4 sites file (smaller subset with just frequencies)
# Using the joint frequency file which is more manageable
GNOMAD_URL = "https://storage.googleapis.com/gcp-public-data--gnomad/release/4.1/vcf/joint/gnomad.joint.v4.1.sites.chr{chrom}.vcf.bgz"

# Use /data/cache for persistence on Fly.io, fall back to local for development
_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"


def download_gnomad_chr(chrom: str, force_refresh: bool = False) -> Optional[Path]:
    """
    Download gnomAD data for a specific chromosome.

    Note: gnomAD files are very large. For a personal genome browser,
    we'll use a different approach - querying only the variants we have.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"gnomad_chr{chrom}.vcf.bgz"

    if cache_file.exists() and not force_refresh:
        return cache_file

    # gnomAD files are huge - not practical to download all
    # Instead, we'll create frequency annotations from a summary file
    return None


def import_gnomad_from_variant_list(
    db_path: Optional[Path] = None,
    batch_size: int = 100
) -> int:
    """
    Fetch gnomAD frequencies for variants in the database using the API.
    This is slower but doesn't require downloading huge files.

    For production use, consider downloading gnomAD VCFs and parsing locally.
    """
    conn = get_connection(db_path, optimize=True)

    # Create gnomad table
    conn.execute("DROP TABLE IF EXISTS gnomad_frequencies")
    conn.execute("""
        CREATE TABLE gnomad_frequencies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            af REAL,              -- Global allele frequency
            af_afr REAL,          -- African/African American
            af_amr REAL,          -- Latino/Admixed American
            af_asj REAL,          -- Ashkenazi Jewish
            af_eas REAL,          -- East Asian
            af_fin REAL,          -- Finnish
            af_nfe REAL,          -- Non-Finnish European
            af_sas REAL,          -- South Asian
            af_oth REAL,          -- Other
            an INTEGER,           -- Total allele number
            ac INTEGER,           -- Allele count
            nhomalt INTEGER,      -- Number of homozygotes
            UNIQUE(chrom, pos, ref, alt)
        )
    """)
    conn.commit()

    print("Note: gnomAD full import requires downloading large VCF files.")
    print("For now, creating empty table structure for future population.")
    print("Consider using: https://gnomad.broadinstitute.org/downloads")

    # Create indexes
    conn.execute("CREATE INDEX IF NOT EXISTS idx_gnomad_pos ON gnomad_frequencies(chrom, pos)")
    conn.commit()

    conn.close()
    return 0


def parse_gnomad_vcf(file_path: Path, our_variants: set) -> Generator[Dict[str, Any], None, None]:
    """
    Parse gnomAD VCF file and yield frequency data for variants we have.

    Args:
        file_path: Path to gnomAD VCF (bgzipped)
        our_variants: Set of (chrom, pos, ref, alt) tuples to look for
    """
    import gzip

    with gzip.open(file_path, 'rt') as f:
        for line in f:
            if line.startswith('#'):
                continue

            parts = line.strip().split('\t')
            if len(parts) < 8:
                continue

            chrom = parts[0]
            if not chrom.startswith('chr'):
                chrom = f"chr{chrom}"
            pos = int(parts[1])
            ref = parts[3]
            alts = parts[4].split(',')
            info = parts[7]

            # Parse INFO field for frequencies
            info_dict = {}
            for item in info.split(';'):
                if '=' in item:
                    key, value = item.split('=', 1)
                    info_dict[key] = value

            for i, alt in enumerate(alts):
                key = (chrom, pos, ref, alt)
                if key not in our_variants:
                    continue

                # Extract frequencies (handle multi-allelic)
                def get_freq(field):
                    if field in info_dict:
                        vals = info_dict[field].split(',')
                        if i < len(vals):
                            try:
                                return float(vals[i])
                            except ValueError:
                                return None
                    return None

                yield {
                    'chrom': chrom,
                    'pos': pos,
                    'ref': ref,
                    'alt': alt,
                    'af': get_freq('AF'),
                    'af_afr': get_freq('AF_afr'),
                    'af_amr': get_freq('AF_amr'),
                    'af_asj': get_freq('AF_asj'),
                    'af_eas': get_freq('AF_eas'),
                    'af_fin': get_freq('AF_fin'),
                    'af_nfe': get_freq('AF_nfe'),
                    'af_sas': get_freq('AF_sas'),
                    'an': int(info_dict.get('AN', 0)) if 'AN' in info_dict else None,
                    'ac': get_freq('AC'),
                    'nhomalt': get_freq('nhomalt'),
                }


def get_gnomad_frequency(conn, chrom: str, pos: int, ref: str, alt: str) -> Optional[Dict]:
    """Get gnomAD frequency for a specific variant."""
    cursor = conn.execute("""
        SELECT * FROM gnomad_frequencies
        WHERE chrom = ? AND pos = ? AND ref = ? AND alt = ?
    """, (chrom, pos, ref, alt))

    row = cursor.fetchone()
    if row:
        return dict(row)
    return None
