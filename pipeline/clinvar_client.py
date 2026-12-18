"""ClinVar data client for fetching and parsing clinical variant annotations."""

import gzip
import csv
import os
from pathlib import Path
from typing import Optional, Dict, Any, Generator
from tqdm import tqdm
import requests

from .database import get_connection

CLINVAR_URL = "https://ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited/variant_summary.txt.gz"

# Use /data/cache for persistence on Fly.io, fall back to local for development
_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"


def download_clinvar_summary(force_refresh: bool = False) -> Path:
    """
    Download the ClinVar variant_summary.txt.gz file.

    Args:
        force_refresh: Re-download even if cached file exists

    Returns:
        Path to the downloaded file
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "variant_summary.txt.gz"

    if not force_refresh and not cache_file.exists():
        from backend.services import blob_store
        blob_store.hydrate_reference_file(cache_file, cache_file.name)

    if cache_file.exists() and not force_refresh:
        print(f"Using cached ClinVar data: {cache_file}")
        return cache_file

    print(f"Downloading ClinVar variant summary (~420 MB)...")
    print(f"URL: {CLINVAR_URL}")

    response = requests.get(CLINVAR_URL, stream=True)
    response.raise_for_status()

    total_size = int(response.headers.get('content-length', 0))

    with open(cache_file, 'wb') as f:
        with tqdm(total=total_size, unit='B', unit_scale=True, desc="Downloading") as pbar:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
                pbar.update(len(chunk))

    from backend.services import blob_store
    blob_store.publish_reference_file(cache_file, cache_file.name)
    print(f"Downloaded to: {cache_file}")
    return cache_file


def parse_clinvar_summary(file_path: Path, assembly: str = "GRCh38") -> Generator[Dict[str, Any], None, None]:
    """
    Parse the ClinVar variant_summary.txt.gz file.

    Args:
        file_path: Path to the gzipped file
        assembly: Genome assembly to filter for (GRCh37 or GRCh38)

    Yields:
        Dict with variant data for each row
    """
    with gzip.open(file_path, 'rt', encoding='utf-8') as f:
        reader = csv.DictReader(f, delimiter='\t')

        for row in reader:
            # Filter by assembly
            if row.get('Assembly') != assembly:
                continue

            # Skip if no chromosome position
            if not row.get('Chromosome') or row.get('Chromosome') == 'na':
                continue

            # Normalize chromosome
            chrom = row.get('Chromosome', '')
            if not chrom.startswith('chr'):
                chrom = f"chr{chrom}"

            # Get position (use VCF-style position if available)
            pos_str = row.get('PositionVCF') or row.get('Start')
            if not pos_str or pos_str == '-1':
                continue

            try:
                pos = int(pos_str)
            except ValueError:
                continue

            # Get alleles (prefer VCF-style)
            ref = row.get('ReferenceAlleleVCF') or row.get('ReferenceAllele') or ''
            alt = row.get('AlternateAlleleVCF') or row.get('AlternateAllele') or ''

            # Skip if missing alleles
            if not ref or not alt or ref == 'na' or alt == 'na':
                continue

            # Get rsID (remove 'rs' prefix inconsistencies)
            rsid = row.get('RS# (dbSNP)', '')
            if rsid and rsid != '-1':
                rsid = f"rs{rsid}" if not rsid.startswith('rs') else rsid
            else:
                rsid = None

            yield {
                'rsid': rsid,
                'chrom': chrom,
                'pos': pos,
                'ref': ref,
                'alt': alt,
                'allele_id': int(row.get('AlleleID', 0)) or None,
                'clinical_significance': row.get('ClinicalSignificance', ''),
                'review_status': row.get('ReviewStatus', ''),
                'gene_symbol': row.get('GeneSymbol', ''),
                'phenotype_list': row.get('PhenotypeList', ''),
                'origin': row.get('OriginSimple', ''),
                'last_evaluated': row.get('LastEvaluated', ''),
                'variation_id': int(row.get('VariationID', 0)) or None,
            }


def import_clinvar_annotations(
    db_path: Optional[Path] = None,
    force_refresh: bool = False,
    assembly: str = "GRCh38",
    resume: bool = False
) -> int:
    """
    Download and import ClinVar annotations into the database.

    Args:
        db_path: Path to database
        force_refresh: Re-download ClinVar data
        assembly: Genome assembly (GRCh37 or GRCh38)
        resume: Resume from where we left off if interrupted

    Returns:
        Number of annotations imported
    """
    # Download ClinVar data first (before getting DB connection)
    clinvar_file = download_clinvar_summary(force_refresh)

    # Check if already imported
    conn = get_connection(db_path, optimize=True)
    existing_count = 0
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM clinvar_annotations")
        existing_count = cursor.fetchone()[0]
        if existing_count > 0 and not force_refresh and not resume:
            print(f"ClinVar data already imported ({existing_count:,} records). Use --force to reimport or --resume to continue.")
            return existing_count
    except:
        existing_count = 0
    finally:
        conn.close()

    # If resuming, skip table creation and continue from where we left off
    if resume and existing_count > 0:
        print(f"Resuming import from record {existing_count:,}...")
        skip_count = existing_count
    else:
        skip_count = 0
        # Drop and recreate table for fast bulk import
        print("Preparing database for bulk import...")
        conn = get_connection(db_path, optimize=True)
        try:
            # Truncate rather than drop: user_clinvar_variants (m069) depends on
            # this table, so DROP is refused — and the matview serving its last
            # snapshot during the reimport is exactly what we want anyway.
            # Indexes come off first so 4M inserts don't pay for three btrees;
            # the end of the import recreates them.
            conn.execute("DROP INDEX IF EXISTS idx_clinvar_rsid")
            conn.execute("DROP INDEX IF EXISTS idx_clinvar_pos")
            conn.execute("DROP INDEX IF EXISTS idx_clinvar_significance")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS clinvar_annotations (
                    id SERIAL PRIMARY KEY,
                    rsid TEXT,
                    chrom TEXT,
                    pos INTEGER,
                    ref TEXT,
                    alt TEXT,
                    allele_id INTEGER,
                    clinical_significance TEXT,
                    review_status TEXT,
                    gene_symbol TEXT,
                    phenotype_list TEXT,
                    origin TEXT,
                    last_evaluated TEXT,
                    variation_id INTEGER
                )
            """)
            conn.execute("TRUNCATE clinvar_annotations")
            conn.execute("""
                INSERT INTO processing_status
                (task_name, status, progress_current, progress_total, started_at)
                VALUES ('clinvar_import', 'in_progress', 0, 0, NOW())
                ON CONFLICT (task_name) DO UPDATE SET
                    status = 'in_progress',
                    progress_current = 0,
                    progress_total = 0,
                    started_at = NOW()
            """)
            conn.commit()
        finally:
            conn.close()

    print(f"Parsing ClinVar data for {assembly}...")

    insert_sql = """
        INSERT INTO clinvar_annotations
        (rsid, chrom, pos, ref, alt, allele_id, clinical_significance,
         review_status, gene_symbol, phenotype_list, origin, last_evaluated, variation_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    imported = 0
    skipped = 0
    batch = []
    batch_size = 50000  # Larger batch size for speed

    for variant in tqdm(parse_clinvar_summary(clinvar_file, assembly), desc="Importing ClinVar", unit=" variants"):
        # Skip records we've already imported (for resume)
        if skipped < skip_count:
            skipped += 1
            continue
        batch.append((
            variant['rsid'],
            variant['chrom'],
            variant['pos'],
            variant['ref'],
            variant['alt'],
            variant['allele_id'],
            variant['clinical_significance'],
            variant['review_status'],
            variant['gene_symbol'],
            variant['phenotype_list'],
            variant['origin'],
            variant['last_evaluated'],
            variant['variation_id'],
        ))

        if len(batch) >= batch_size:
            # Get connection, write batch, release connection
            conn = get_connection(db_path, optimize=True)
            try:
                conn.executemany(insert_sql, batch)
                conn.commit()
            finally:
                conn.close()
            imported += len(batch)
            batch = []

    # Insert remaining
    if batch:
        conn = get_connection(db_path, optimize=True)
        try:
            conn.executemany(insert_sql, batch)
            conn.commit()
        finally:
            conn.close()
        imported += len(batch)

    # Create indexes AFTER bulk import (much faster)
    print("Creating indexes...")
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clinvar_rsid ON clinvar_annotations(rsid)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clinvar_pos ON clinvar_annotations(chrom, pos)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clinvar_significance ON clinvar_annotations(clinical_significance)")
        conn.execute("""
            UPDATE processing_status
            SET status = 'completed', progress_current = ?, completed_at = NOW()
            WHERE task_name = 'clinvar_import'
        """, (imported,))
        conn.commit()
    finally:
        conn.close()

    total = imported + skip_count
    if skip_count > 0:
        print(f"\nResumed and imported {imported:,} new ClinVar annotations (total: {total:,})")
    else:
        print(f"\nImported {imported:,} ClinVar annotations")
    return total


def annotate_variants_from_clinvar(db_path: Optional[Path] = None) -> Dict[str, int]:
    """
    Cross-reference variants with ClinVar annotations.

    Returns:
        Dict with statistics about the matching
    """
    def log(msg):
        print(f"[ClinVar] {msg}", flush=True)

    log("=== STARTING ClinVar ANNOTATION ===")

    conn = get_connection(db_path, optimize=True)
    try:
        # First check if we have any ClinVar data
        from backend.services.app_rls import set_local_timeouts
        set_local_timeouts(conn, statement="5min")
        log("Checking ClinVar annotation count...")
        cursor = conn.execute("SELECT COUNT(*) FROM clinvar_annotations")
        clinvar_count = cursor.fetchone()[0]
        log(f"ClinVar annotations in database: {clinvar_count:,}")

        if clinvar_count == 0:
            log("No ClinVar data loaded - skipping matching")
            return {'rsid_matches': 0, 'position_matches': 0, 'note': 'No ClinVar data loaded'}

        # Match by rsID
        log("Matching by rsID...")
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT v.rsid)
            FROM variants v
            JOIN clinvar_annotations c ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
            WHERE v.rsid IS NOT NULL AND c.rsid IS NOT NULL AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """)
        rsid_matches = cursor.fetchone()[0]
        log(f"rsID matches: {rsid_matches:,}")

        # Match by position (chrom + pos + ref + alt)
        log("Matching by position...")
        cursor = conn.execute("""
            SELECT COUNT(*)
            FROM variants v
            JOIN clinvar_annotations c ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
            WHERE v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """)
        pos_matches = cursor.fetchone()[0]
        log(f"Position matches: {pos_matches:,}")

        # Get clinical significance breakdown for matching variants
        log("Getting clinical significance breakdown...")
        cursor = conn.execute("""
            SELECT c.clinical_significance, COUNT(*) as count
            FROM variants v
            JOIN clinvar_annotations c ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
            WHERE v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
            GROUP BY c.clinical_significance
            ORDER BY count DESC
            LIMIT 20
        """)
        log("Clinical significance for your variants:")
        for row in cursor:
            log(f"  {row[0]}: {row[1]:,}")
    finally:
        conn.close()
        log("Database connection released")

    log("=== ClinVar ANNOTATION COMPLETE ===")
    return {
        'rsid_matches': rsid_matches,
        'position_matches': pos_matches,
    }
