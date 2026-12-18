"""PharmGKB client for fetching drug-gene interaction data.

Two tables from one download: `pharmgkb_annotations`, one row per
(annotation, rsID), and `pharmgkb_alleles`, the per-genotype text from
`clinical_ann_alleles.tsv` beside it in the zip — the part that says what
the person's own genotype means rather than what the SNP is about.

Both are loaded into staging tables and swapped live in one transaction
after both loaded, the way the GWAS importer does it. The first version
rebuilt the annotations table in place, and extracted the per-genotype
file only on a forced download: an ordinary run found the cached
annotation TSV, skipped the zip, and left `pharmgkb_alleles` empty with
no error, which made every annotation variant-level again.
"""

import re
import zipfile
import csv
from pathlib import Path
from typing import Optional, Dict, Any, Generator, List
from tqdm import tqdm
import requests

from .database import get_connection

# PharmGKB download URLs (requires accepting license on website first)
# These are the direct download links after accepting terms
PHARMGKB_CLINICAL_URL = "https://s3.pgkb.org/data/clinicalAnnotations.zip"
PHARMGKB_VARIANTS_URL = "https://s3.pgkb.org/data/variantAnnotations.zip"

# Use /data/cache for persistence on Fly.io, fall back to local for development
_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"

_RS = re.compile(r"^rs\d+$", re.I)


def _extract_clinical_zip(clinical_zip: Path, clinical_tsv: Path, alleles_tsv: Path) -> None:
    """The annotation table and the per-genotype text beside it."""
    with zipfile.ZipFile(clinical_zip, 'r') as zf:
        for name in zf.namelist():
            base = name.lower().rsplit('/', 1)[-1]
            if base == 'clinical_annotations.tsv':
                with zf.open(name) as src, open(clinical_tsv, 'wb') as dst:
                    dst.write(src.read())
            elif base == 'clinical_ann_alleles.tsv':
                with zf.open(name) as src, open(alleles_tsv, 'wb') as dst:
                    dst.write(src.read())


def download_pharmgkb(force_refresh: bool = False) -> tuple[Optional[Path], Optional[Path]]:
    """
    Download PharmGKB clinical annotations.

    Returns:
        Tuple of (clinical_annotations_path, variant_annotations_path)
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    clinical_zip = CACHE_DIR / "pharmgkb_clinical.zip"
    clinical_tsv = CACHE_DIR / "clinical_annotations.tsv"
    alleles_tsv = CACHE_DIR / "clinical_ann_alleles.tsv"

    if not force_refresh:
        from backend.services import blob_store
        if not clinical_tsv.exists():
            blob_store.hydrate_reference_file(clinical_tsv, clinical_tsv.name)
        if not alleles_tsv.exists():
            blob_store.hydrate_reference_file(alleles_tsv, alleles_tsv.name)

    # A cache hit needs both files. The per-genotype file was added later;
    # a cache from before then has the annotations and nothing else.
    if clinical_tsv.exists() and alleles_tsv.exists() and not force_refresh:
        print(f"Using cached PharmGKB data: {clinical_tsv}")
        return clinical_tsv, None
    if clinical_tsv.exists() and not alleles_tsv.exists() and not force_refresh:
        print("Cached PharmGKB annotations lack clinical_ann_alleles.tsv; re-downloading")

    print("Downloading PharmGKB clinical annotations...")
    print(f"URL: {PHARMGKB_CLINICAL_URL}")

    try:
        response = requests.get(PHARMGKB_CLINICAL_URL, stream=True)
        response.raise_for_status()

        total_size = int(response.headers.get('content-length', 0))

        with open(clinical_zip, 'wb') as f:
            with tqdm(total=total_size, unit='B', unit_scale=True, desc="Downloading") as pbar:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
                    pbar.update(len(chunk))

        print("Extracting...")
        _extract_clinical_zip(clinical_zip, clinical_tsv, alleles_tsv)

        # Clean up zip
        clinical_zip.unlink()

        if not alleles_tsv.exists():
            print("WARNING: clinical_ann_alleles.tsv was not in the PharmGKB zip")
        from backend.services import blob_store
        if clinical_tsv.exists():
            blob_store.publish_reference_file(clinical_tsv, clinical_tsv.name)
        if alleles_tsv.exists():
            blob_store.publish_reference_file(alleles_tsv, alleles_tsv.name)
        print(f"Extracted to: {clinical_tsv}")
        return clinical_tsv, None

    except Exception as e:
        print(f"Error downloading PharmGKB: {e}")
        print("You may need to download manually from https://www.pharmgkb.org/downloads")
        return None, None


def rsids_in_cell(variant_cell: Optional[str]) -> List[str]:
    """Every rsID in a Variant/Haplotypes cell, lowercased, in order.

    The cell mixes star alleles and rsIDs (`CYP2C19*2, rs4244285`); the
    first version skipped any cell that did not begin with `rs`, so an
    annotation listed under its gene name first lost its rsID."""
    out = []
    for tok in (variant_cell or '').split(','):
        tok = tok.strip()
        if _RS.match(tok):
            out.append(tok.lower())
    return out


def parse_pharmgkb_clinical(file_path: Path) -> Generator[Dict[str, Any], None, None]:
    """
    Parse PharmGKB clinical annotations TSV file.

    Yields:
        Dict with annotation data for each variant-drug pair
    """
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f, delimiter='\t')

        for row in reader:
            for rsid in rsids_in_cell(row.get('Variant/Haplotypes', '')):
                yield {
                    'rsid': rsid,
                    'gene': row.get('Gene', ''),
                    'drug': row.get('Drug(s)', ''),
                    'phenotype_category': row.get('Phenotype Category', ''),
                    'significance': row.get('Significance', ''),
                    'phenotype': row.get('Phenotype(s)', ''),
                    'evidence_level': row.get('Level of Evidence', ''),
                    'clinical_annotation_id': row.get('Clinical Annotation ID', ''),
                    'pmid': row.get('PMID', ''),
                    'summary': row.get('Sentence', ''),
                }


def parse_pharmgkb_alleles(file_path: Path) -> Generator[Dict[str, Any], None, None]:
    """clinical_ann_alleles.tsv: one row per (annotation, genotype)."""
    with open(file_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f, delimiter='\t')
        for row in reader:
            ann = (row.get('Clinical Annotation ID') or '').strip()
            geno = (row.get('Genotype/Allele') or '').strip()
            if not ann or not geno:
                continue
            yield {
                'clinical_annotation_id': ann,
                'genotype': geno,
                'annotation_text': (row.get('Annotation Text') or '').strip() or None,
                'allele_function': (row.get('Allele Function') or '').strip() or None,
            }


ALLELES_DDL = """
    CREATE TABLE {table} (
        id SERIAL PRIMARY KEY,
        clinical_annotation_id TEXT NOT NULL,
        genotype TEXT NOT NULL,
        annotation_text TEXT,
        allele_function TEXT
    )
"""

ANNOTATIONS_DDL = """
    CREATE TABLE {table} (
        id SERIAL PRIMARY KEY,
        rsid TEXT NOT NULL,
        gene TEXT,
        drug TEXT,
        phenotype_category TEXT,
        significance TEXT,
        phenotype TEXT,
        evidence_level TEXT,
        clinical_annotation_id TEXT,
        pmid TEXT,
        summary TEXT
    )
"""


def load_pharmgkb_alleles_staging(db_path: Optional[Path] = None) -> int:
    """Load clinical_ann_alleles.tsv into pharmgkb_alleles_staging.

    Raises when the file is missing or yields no rows: an empty
    per-genotype table makes every annotation variant-level, and the
    first version reported that as success."""
    path = CACHE_DIR / "clinical_ann_alleles.tsv"
    if not path.exists():
        raise RuntimeError(f"{path.name} is not cached; the PharmGKB zip must be re-downloaded (--force)")
    rows = [(a['clinical_annotation_id'], a['genotype'], a['annotation_text'], a['allele_function'])
            for a in parse_pharmgkb_alleles(path)]
    if not rows:
        raise RuntimeError(f"{path.name} parsed to 0 rows; refusing to swap an empty pharmgkb_alleles live")
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("DROP TABLE IF EXISTS pharmgkb_alleles_staging")
        conn.execute(ALLELES_DDL.format(table="pharmgkb_alleles_staging"))
        conn.executemany(
            "INSERT INTO pharmgkb_alleles_staging (clinical_annotation_id, genotype, annotation_text, allele_function) "
            "VALUES (?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    print(f"Staged {len(rows):,} PharmGKB per-genotype rows")
    return len(rows)


def import_pharmgkb_annotations(
    db_path: Optional[Path] = None,
    force_refresh: bool = False
) -> int:
    """
    Download and import PharmGKB annotations into the database.

    Returns:
        Number of annotations imported
    """
    clinical_file, _ = download_pharmgkb(force_refresh)

    if not clinical_file or not clinical_file.exists():
        print("PharmGKB data not available. Please download manually from:")
        print("https://www.pharmgkb.org/downloads")
        return 0

    # Check if already imported
    conn = get_connection(db_path, optimize=True)
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM pharmgkb_annotations")
        existing_count = cursor.fetchone()[0]
        if existing_count > 0 and not force_refresh:
            print(f"PharmGKB data already imported ({existing_count:,} records). Use --force to reimport.")
            return existing_count
    except:
        pass
    finally:
        conn.close()

    print("Preparing staging table for PharmGKB import...")
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("DROP TABLE IF EXISTS pharmgkb_annotations_staging")
        conn.execute(ANNOTATIONS_DDL.format(table="pharmgkb_annotations_staging"))
        conn.commit()
    finally:
        conn.close()

    print("Parsing PharmGKB annotations...")

    insert_sql = """
        INSERT INTO pharmgkb_annotations_staging
        (rsid, gene, drug, phenotype_category, significance, phenotype,
         evidence_level, clinical_annotation_id, pmid, summary)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    imported = 0
    batch = []
    batch_size = 10000

    for anno in tqdm(parse_pharmgkb_clinical(clinical_file), desc="Importing PharmGKB"):
        batch.append((
            anno['rsid'],
            anno['gene'],
            anno['drug'],
            anno['phenotype_category'],
            anno['significance'],
            anno['phenotype'],
            anno['evidence_level'],
            anno['clinical_annotation_id'],
            anno['pmid'],
            anno['summary'],
        ))

        if len(batch) >= batch_size:
            conn = get_connection(db_path, optimize=True)
            try:
                conn.executemany(insert_sql, batch)
                conn.commit()
            finally:
                conn.close()
            imported += len(batch)
            batch = []

    if batch:
        conn = get_connection(db_path, optimize=True)
        try:
            conn.executemany(insert_sql, batch)
            conn.commit()
        finally:
            conn.close()
        imported += len(batch)

    if imported == 0:
        raise RuntimeError("PharmGKB import parsed 0 annotations — live tables left untouched")

    # Raises on a missing or empty file; nothing has been swapped yet.
    load_pharmgkb_alleles_staging(db_path)

    # Both staged: swap both live in one transaction, indexes included.
    print("Swapping staging tables live...")
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("DROP TABLE IF EXISTS pharmgkb_annotations")
        conn.execute("ALTER TABLE pharmgkb_annotations_staging RENAME TO pharmgkb_annotations")
        conn.execute("DROP TABLE IF EXISTS pharmgkb_alleles")
        conn.execute("ALTER TABLE pharmgkb_alleles_staging RENAME TO pharmgkb_alleles")
        conn.execute("CREATE INDEX idx_pharmgkb_rsid ON pharmgkb_annotations(rsid)")
        conn.execute("CREATE INDEX idx_pharmgkb_drug ON pharmgkb_annotations(drug)")
        conn.execute("CREATE INDEX idx_pharmgkb_gene ON pharmgkb_annotations(gene)")
        conn.execute("CREATE INDEX idx_pharmgkb_alleles_ann ON pharmgkb_alleles(clinical_annotation_id)")
        conn.commit()

        # Count matches with our variants
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT v.id)
            FROM variants v
            JOIN pharmgkb_annotations p ON LOWER(v.rsid) = p.rsid
            WHERE v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """)
        matched = cursor.fetchone()[0]
    finally:
        conn.close()

    try:
        from backend.database import get_db_connection
        from backend.services.annotation_runs import record_run, sha256_of
        import datetime as _dt
        _zip = CACHE_DIR / "pharmgkb_clinical.zip"
        _c = get_db_connection()
        try:
            record_run(_c, "pharmgkb",
                       release=(_dt.datetime.fromtimestamp(_zip.stat().st_mtime).strftime("%Y-%m-%d") if _zip.exists() else None),
                       url=PHARMGKB_CLINICAL_URL, checksum=(sha256_of(_zip) if _zip.exists() else None),
                       build="n/a (rsID-keyed)", n_rows=imported)
        finally:
            _c.close()
    except Exception as e:  # noqa: BLE001
        print(f"annotation run not recorded: {e}")
    print(f"\nImported {imported:,} PharmGKB annotations")
    print(f"Your variants with drug interactions: {matched:,}")

    # New serial ids on both tables: rebuild the match rows keyed on them.
    from backend.services.allele_matches import refresh_all_allele_matches
    print("Rebuilding allele matches...")
    refresh_all_allele_matches(log=print)

    return imported


def get_drug_interactions(conn, rsid: str) -> List[Dict]:
    """Get all drug interactions for a variant."""
    cursor = conn.execute("""
        SELECT * FROM pharmgkb_annotations
        WHERE rsid = ?
        ORDER BY evidence_level, drug
    """, (rsid.lower(),))

    return [dict(row) for row in cursor.fetchall()]
