"""ClinGen client for fetching expert-curated gene and variant data."""

import csv
import io
from pathlib import Path
from typing import Optional, Dict, Any, Generator, List
from tqdm import tqdm
import requests

from .database import get_connection

# ClinGen download URLs
GENE_VALIDITY_URL = "https://search.clinicalgenome.org/kb/gene-validity/download"
VARIANT_PATH_URL = "http://erepo.clinicalgenome.org/evrepo/api/classifications/all?format=tabbed"
DOSAGE_URL = "https://search.clinicalgenome.org/kb/gene-dosage/download"

# Use /data/cache for persistence on Fly.io, fall back to local for development
_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"


def download_clingen_data(url: str, cache_name: str, force_refresh: bool = False) -> Optional[str]:
    """
    Download ClinGen data file.

    Returns:
        Content as string, or None on failure
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / cache_name

    if not force_refresh and not cache_file.exists():
        from backend.services import blob_store
        blob_store.hydrate_reference_file(cache_file, cache_name)

    if cache_file.exists() and not force_refresh:
        print(f"Using cached {cache_name}")
        return cache_file.read_text(encoding='utf-8')

    print(f"Downloading {cache_name}...")
    print(f"URL: {url}")

    try:
        response = requests.get(url, timeout=120)
        response.raise_for_status()
        content = response.text

        # Cache the file
        cache_file.write_text(content, encoding='utf-8')
        from backend.services import blob_store
        blob_store.publish_reference_file(cache_file, cache_name)
        print(f"Downloaded {len(content):,} bytes")
        return content

    except Exception as e:
        print(f"Download failed: {e}")
        return None


def parse_gene_validity(content: str) -> Generator[Dict[str, Any], None, None]:
    """Parse ClinGen gene-disease validity CSV."""
    lines = content.strip().split('\n')

    # Find the header row (contains "GENE SYMBOL")
    # The file has: metadata rows, separator, header, separator, data
    header_idx = None
    for i, line in enumerate(lines):
        if '"GENE SYMBOL"' in line:
            header_idx = i
            break

    if header_idx is None:
        print("WARNING: Could not find header row in gene validity data")
        return

    # Start reading from header row, skip the separator row after header
    data_lines = [lines[header_idx]]  # header
    for line in lines[header_idx + 1:]:
        # Skip separator rows
        if line.startswith('"+++'):
            continue
        data_lines.append(line)

    reader = csv.DictReader(data_lines)

    for row in reader:
        gene = row.get('GENE SYMBOL', '').strip()
        if not gene:
            continue

        yield {
            'gene_symbol': gene,
            'hgnc_id': row.get('GENE ID (HGNC)', ''),
            'disease': row.get('DISEASE LABEL', ''),
            'mondo_id': row.get('DISEASE ID (MONDO)', ''),
            'moi': row.get('MOI', ''),
            'classification': row.get('CLASSIFICATION', ''),
            'online_report': row.get('ONLINE REPORT', ''),
            'classification_date': row.get('CLASSIFICATION DATE', ''),
            'gcep': row.get('GCEP', ''),
        }


def parse_variant_pathogenicity(content: str) -> Generator[Dict[str, Any], None, None]:
    """Parse ClinGen variant pathogenicity TSV."""
    lines = content.strip().split('\n')
    if not lines:
        return

    # Find header line - starts with #Variation (not a comment, it's the header)
    header_idx = 0
    for i, line in enumerate(lines):
        if line.startswith('#Variation'):
            header_idx = i
            break

    # The header starts with # so we need to fix it for csv.DictReader
    # Replace "#Variation" with "Variation" in the header line
    lines[header_idx] = lines[header_idx].replace('#Variation', 'Variation', 1)

    reader = csv.DictReader(lines[header_idx:], delimiter='\t')

    for row in reader:
        # Use actual column names from ClinGen Evidence Repo API
        # ClinVar Variation Id can be used to map to rsID later
        clinvar_var_id = row.get('ClinVar Variation Id', '')
        # Try to parse as integer, default to None
        try:
            clinvar_var_id = int(clinvar_var_id) if clinvar_var_id else None
        except ValueError:
            clinvar_var_id = None

        yield {
            'variant_id': row.get('Variation', ''),
            'gene_symbol': row.get('HGNC Gene Symbol', ''),
            'caid': row.get('Allele Registry Id', ''),
            'clinvar_variation_id': clinvar_var_id,
            'disease': row.get('Disease', ''),
            'classification': row.get('Assertion', ''),
            'criteria': row.get('Applied Evidence Codes (Met)', ''),
            'report_link': row.get('Evidence Repo Link', ''),
            'vcep': row.get('Expert Panel', ''),
        }


def parse_dosage_sensitivity(content: str) -> Generator[Dict[str, Any], None, None]:
    """Parse ClinGen dosage sensitivity CSV."""
    lines = content.strip().split('\n')

    # Find the header row (contains "GENE SYMBOL")
    header_idx = None
    for i, line in enumerate(lines):
        if '"GENE SYMBOL"' in line:
            header_idx = i
            break

    if header_idx is None:
        print("WARNING: Could not find header row in dosage sensitivity data")
        return

    # Start reading from header row, skip separator rows
    data_lines = [lines[header_idx]]
    for line in lines[header_idx + 1:]:
        if line.startswith('"+++'):
            continue
        data_lines.append(line)

    reader = csv.DictReader(data_lines)

    for row in reader:
        gene = row.get('GENE SYMBOL', '').strip()
        if not gene:
            continue

        haplo_desc = row.get('HAPLOINSUFFICIENCY', '')
        triplo_desc = row.get('TRIPLOSENSITIVITY', '')

        yield {
            'gene_symbol': gene,
            'hgnc_id': row.get('HGNC ID', ''),
            'haploinsufficiency': '',
            'haploinsufficiency_desc': haplo_desc,
            'triplosensitivity': '',
            'triplosensitivity_desc': triplo_desc,
            'online_report': row.get('ONLINE REPORT', ''),
        }


def backfill_clingen_rsids(db_path: Optional[Path] = None, log=print) -> int:
    """clingen_variants.rsid from the ClinVar variation each row is filed
    under. One ClinVar variation can have several rows in
    clinvar_annotations (one per normalized allele), so the source row is
    picked deterministically: the first by id per variation. Runs at the
    end of the ClinGen import and after every ClinVar rebuild, since the
    rebuild is what changes the mapping."""
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("""
            UPDATE clingen_variants cv
            SET rsid = ca.rsid
            FROM (
                SELECT DISTINCT ON (variation_id) variation_id, rsid
                FROM clinvar_annotations
                WHERE variation_id IS NOT NULL AND rsid IS NOT NULL
                ORDER BY variation_id, id
            ) ca
            WHERE cv.clinvar_variation_id = ca.variation_id
              AND cv.rsid IS DISTINCT FROM ca.rsid
        """)
        conn.commit()
        mapped = conn.execute("SELECT COUNT(*) FROM clingen_variants WHERE rsid IS NOT NULL").fetchone()[0]
    finally:
        conn.close()
    log(f"Mapped {mapped:,} ClinGen variants to rsIDs")
    return mapped


def import_clingen_annotations(
    db_path: Optional[Path] = None,
    force_refresh: bool = False
) -> Dict[str, int]:
    """
    Download and import ClinGen annotations into the database.

    Returns:
        Dict with counts for each data type imported
    """
    results = {
        'gene_validity': 0,
        'variant_pathogenicity': 0,
        'dosage_sensitivity': 0,
        'gene_matches': 0,
    }

    # Check if already imported
    conn = get_connection(db_path, optimize=True)
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM clingen_gene_validity")
        existing = cursor.fetchone()[0]
        if existing > 0 and not force_refresh:
            print(f"ClinGen data already imported ({existing:,} gene validity records). Use --force to reimport.")
            return {'gene_validity': existing, 'already_imported': True}
    except:
        pass
    finally:
        conn.close()

    # Create tables
    print("Preparing database for ClinGen import...")
    conn = get_connection(db_path, optimize=True)
    try:
        # Gene-Disease Validity table
        conn.execute("DROP TABLE IF EXISTS clingen_gene_validity")
        conn.execute("""
            CREATE TABLE clingen_gene_validity (
                id SERIAL PRIMARY KEY,
                gene_symbol TEXT NOT NULL,
                hgnc_id TEXT,
                disease TEXT,
                mondo_id TEXT,
                moi TEXT,
                classification TEXT,
                online_report TEXT,
                classification_date TEXT,
                gcep TEXT
            )
        """)

        # Variant Pathogenicity table
        conn.execute("DROP TABLE IF EXISTS clingen_variants")
        conn.execute("""
            CREATE TABLE clingen_variants (
                id SERIAL PRIMARY KEY,
                variant_id TEXT,
                gene_symbol TEXT,
                caid TEXT,
                clinvar_variation_id INTEGER,
                rsid TEXT,
                disease TEXT,
                classification TEXT,
                criteria TEXT,
                report_link TEXT,
                vcep TEXT
            )
        """)

        # Dosage Sensitivity table
        conn.execute("DROP TABLE IF EXISTS clingen_dosage")
        conn.execute("""
            CREATE TABLE clingen_dosage (
                id SERIAL PRIMARY KEY,
                gene_symbol TEXT NOT NULL,
                hgnc_id TEXT,
                haploinsufficiency TEXT,
                haploinsufficiency_desc TEXT,
                triplosensitivity TEXT,
                triplosensitivity_desc TEXT,
                online_report TEXT
            )
        """)
        conn.commit()
    finally:
        conn.close()

    # Import Gene-Disease Validity
    print("\n=== Importing Gene-Disease Validity ===")
    content = download_clingen_data(GENE_VALIDITY_URL, "clingen_gene_validity.csv", force_refresh)
    if content:
        batch = []
        for record in tqdm(parse_gene_validity(content), desc="Parsing gene validity"):
            batch.append((
                record['gene_symbol'],
                record['hgnc_id'],
                record['disease'],
                record['mondo_id'],
                record['moi'],
                record['classification'],
                record['online_report'],
                record['classification_date'],
                record['gcep'],
            ))

        if batch:
            conn = get_connection(db_path, optimize=True)
            try:
                conn.executemany("""
                    INSERT INTO clingen_gene_validity
                    (gene_symbol, hgnc_id, disease, mondo_id, moi, classification, online_report, classification_date, gcep)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, batch)
                conn.commit()
                results['gene_validity'] = len(batch)
                print(f"Imported {len(batch):,} gene-disease validity records")
            finally:
                conn.close()

    # Import Variant Pathogenicity
    print("\n=== Importing Variant Pathogenicity ===")
    content = download_clingen_data(VARIANT_PATH_URL, "clingen_variants.tsv", force_refresh)
    if content:
        batch = []
        for record in tqdm(parse_variant_pathogenicity(content), desc="Parsing variants"):
            batch.append((
                record['variant_id'],
                record['gene_symbol'],
                record['caid'],
                record['clinvar_variation_id'],
                record['disease'],
                record['classification'],
                record['criteria'],
                record['report_link'],
                record['vcep'],
            ))

        if batch:
            conn = get_connection(db_path, optimize=True)
            try:
                conn.executemany("""
                    INSERT INTO clingen_variants
                    (variant_id, gene_symbol, caid, clinvar_variation_id, disease, classification, criteria, report_link, vcep)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, batch)
                conn.commit()
                results['variant_pathogenicity'] = len(batch)
                print(f"Imported {len(batch):,} variant pathogenicity records")
            finally:
                conn.close()

        # Map rsIDs from ClinVar annotations
        print("\n=== Mapping rsIDs from ClinVar ===")
        results['rsid_mapped'] = backfill_clingen_rsids(db_path)

    # Import Dosage Sensitivity
    print("\n=== Importing Dosage Sensitivity ===")
    content = download_clingen_data(DOSAGE_URL, "clingen_dosage.csv", force_refresh)
    if content:
        batch = []
        for record in tqdm(parse_dosage_sensitivity(content), desc="Parsing dosage"):
            batch.append((
                record['gene_symbol'],
                record['hgnc_id'],
                record['haploinsufficiency'],
                record['haploinsufficiency_desc'],
                record['triplosensitivity'],
                record['triplosensitivity_desc'],
                record['online_report'],
            ))

        if batch:
            conn = get_connection(db_path, optimize=True)
            try:
                conn.executemany("""
                    INSERT INTO clingen_dosage
                    (gene_symbol, hgnc_id, haploinsufficiency, haploinsufficiency_desc, triplosensitivity, triplosensitivity_desc, online_report)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, batch)
                conn.commit()
                results['dosage_sensitivity'] = len(batch)
                print(f"Imported {len(batch):,} dosage sensitivity records")
            finally:
                conn.close()

    # Create indexes
    print("\nCreating indexes...")
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_gv_gene ON clingen_gene_validity(gene_symbol)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_gv_class ON clingen_gene_validity(classification)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_var_gene ON clingen_variants(gene_symbol)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_var_class ON clingen_variants(classification)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_var_rsid ON clingen_variants(rsid)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_var_clinvar ON clingen_variants(clinvar_variation_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clingen_dosage_gene ON clingen_dosage(gene_symbol)")
        conn.commit()

        # Count gene matches with user's variants via SNPedia gene annotations
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT cgv.gene_symbol)
            FROM clingen_gene_validity cgv
            WHERE EXISTS (
                SELECT 1 FROM snpedia_annotations s
                WHERE s.gene = cgv.gene_symbol
            )
        """)
        results['gene_matches'] = cursor.fetchone()[0]
    finally:
        conn.close()

    try:
        from backend.database import get_db_connection
        from backend.services.annotation_runs import record_run
        import datetime as _dt
        _c = get_db_connection()
        try:
            record_run(_c, "clingen", release=_dt.date.today().isoformat(), url="https://search.clinicalgenome.org/",
                       build="GRCh38", n_rows=results.get('variant_pathogenicity'))
        finally:
            _c.close()
    except Exception as e:  # noqa: BLE001
        print(f"annotation run not recorded: {e}")
    print(f"\n=== ClinGen Import Complete ===")
    print(f"Gene-Disease Validity: {results['gene_validity']:,}")
    print(f"Variant Pathogenicity: {results['variant_pathogenicity']:,}")
    print(f"  - Mapped to rsIDs: {results.get('rsid_mapped', 0):,}")
    print(f"Dosage Sensitivity: {results['dosage_sensitivity']:,}")
    print(f"Genes matching your variants: {results['gene_matches']:,}")

    return results
