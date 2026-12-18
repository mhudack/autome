"""GWAS Catalog client for fetching trait associations.

One row per SNP per catalog association. The catalog lists several SNPs
on one line for haplotypes (`rs1; rs2`) and for interactions (`rs1 x
rs2`), and gives the risk alleles in the same order in a separate column
(`rs1-A; rs2-G`). The first version split the SNPs and stored the whole
unsplit allele string on every row, so a haplotype's second SNP was
credited with the first SNP's allele, and an interaction row produced one
unjoinable rsID. Now the two columns are split in lockstep, each SNP's own
token is kept, and a token that names a different rsID than the row it
lands on is stored as NULL and counted rather than trusted.

The effect column (`OR or BETA`) is a number with no type; the type and
direction live in the `95% CI (TEXT)` column: `[0.02-0.05] unit increase`
is a beta, `[1.1-1.3]` alone is an odds ratio. Both are parsed into
`effect_type` and `effect_direction` here so a consumer never has to
call a 0.02 SD beta a "large protective effect" again.
"""

import csv
import hashlib
import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Optional, Dict, Any, Generator

from tqdm import tqdm

from .database import get_connection

# GWAS Catalog FTP download URL (full associations with ontology annotations - now ZIP format)
GWAS_FTP_URL = "ftp://ftp.ebi.ac.uk/pub/databases/gwas/releases/latest/gwas-catalog-associations_ontology-annotated-full.zip"

# Use /data/cache for persistence on Fly.io, fall back to local for development
_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"

_RS_TOKEN = re.compile(r"^(rs\d+)", re.I)
_RS_ALLELE = re.compile(r"^(rs\d+)\s*-\s*(\S+)$", re.I)
_INTERACTION_SEP = re.compile(r"\s+x\s+", re.I)


def download_gwas_catalog(force_refresh: bool = False) -> Optional[Path]:
    """
    Download the GWAS Catalog associations file.

    Returns:
        Path to the downloaded TSV file
    """
    import urllib.request

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "gwas_catalog.tsv"
    cache_zip = CACHE_DIR / "gwas_catalog.zip"

    if not force_refresh and not cache_file.exists():
        from backend.services import blob_store
        blob_store.hydrate_reference_file(cache_file, cache_file.name)

    if cache_file.exists() and not force_refresh:
        print(f"Using cached GWAS Catalog: {cache_file}")
        return cache_file

    print("Downloading GWAS Catalog (~60 MB compressed)...")
    print(f"URL: {GWAS_FTP_URL}")

    try:
        # Use urllib for FTP download (works without curl)
        print("Downloading via FTP (this may take a few minutes)...")
        urllib.request.urlretrieve(GWAS_FTP_URL, cache_zip)

        if not cache_zip.exists():
            print("Download failed - file not created")
            return None

        print("Extracting...")
        # Extract the TSV from the ZIP
        with zipfile.ZipFile(cache_zip, 'r') as zf:
            # Find the TSV file inside
            for name in zf.namelist():
                if name.endswith('.tsv'):
                    print(f"  Extracting: {name}")
                    with zf.open(name) as src, open(cache_file, 'wb') as dst:
                        dst.write(src.read())
                    break

        # Clean up ZIP
        cache_zip.unlink()

        if cache_file.exists():
            from backend.services import blob_store
            blob_store.publish_reference_file(cache_file, cache_file.name)
            print(f"Downloaded to: {cache_file}")
            return cache_file
        else:
            print("No TSV file found in ZIP")
            return None

    except Exception as e:
        print(f"Download failed: {e}")
        print("\nPlease download manually from:")
        print(f"  {GWAS_FTP_URL}")
        print(f"Extract and save TSV to: {cache_file}")
        return None


# ---------------------------------------------------------------- parse --

def split_snp_cell(cell: Optional[str]) -> tuple[list[str], bool]:
    """A SNPS or STRONGEST SNP-RISK ALLELE cell → (tokens, is_interaction).

    Interactions are joined with ` x `, haplotypes and multi-SNP entries
    with `;`. The same split is applied to both columns so their tokens
    line up by position."""
    s = (cell or "").strip()
    if not s:
        return [], False
    if _INTERACTION_SEP.search(s):
        return [t.strip() for t in _INTERACTION_SEP.split(s) if t.strip()], True
    return [t.strip() for t in s.split(";") if t.strip()], False


def risk_allele_for(rsid: str, token: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """The per-SNP risk allele token for `rsid`, validated.

    Returns (stored_value, problem). The stored value is the catalog's
    own `rs123-A` spelling, or None when the study reported `?`, when the
    token names a different rsID, or when there is no token; `problem`
    names why it is None so the importer can count it."""
    if not token:
        return None, "missing"
    m = _RS_ALLELE.match(token.strip())
    if not m:
        return None, "unparseable"
    if m.group(1).lower() != rsid.lower():
        return None, "rsid mismatch"
    allele = m.group(2).upper()
    if allele == "?" or not re.fullmatch(r"[ACGT]+", allele):
        return None, None
    return f"{rsid}-{allele}", None


_UNIT_ALIASES = {
    "z score": "z-score", "z-score": "z-score", "zscore": "z-score", "(zscore)": "z-score",
    "z-unit": "z-score", "z units": "z-score", "z unit": "z-score",
    "sd units": "SD", "sd unit": "SD", "sd": "SD", "s.d.": "SD",
    "unit": "unit", "units": "unit",
}


def _unit_text(ci_text: str) -> str:
    """What is left of the CI text once the range, notes, NR and the
    direction word are gone: the catalog's unit, as written."""
    rest = re.sub(r"\[[^\]]*\]", "", ci_text)
    rest = re.sub(r"\((?!zscore)[^)]*\)", "", rest)
    rest = re.sub(r"\b(NR|NA|N/A)\b", "", rest, flags=re.I)
    rest = re.sub(r"\b(increase|decrease)\b", "", rest, flags=re.I)
    return re.sub(r"\s+", " ", rest).strip(" ,;-")


def normalize_unit(unit: Optional[str]) -> Optional[str]:
    """The catalog spells z-scores nine ways and SD three; one spelling
    each, other units kept as written."""
    if not unit:
        return None
    return _UNIT_ALIASES.get(unit.strip().lower(), unit.strip())


def parse_effect_full(ci_text: Optional[str], or_beta: Optional[float]
                      ) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(effect_type, effect_direction, beta_unit) from the `95% CI (TEXT)` column.

    `unit increase` / `unit decrease` (any unit word) mark a beta with its
    direction. A bracketed range with no unit text is an odds ratio; its
    direction is read from the value (above 1 raises risk, below 1 lowers
    it). Unit text with no direction word is a beta of unknown direction.
    Empty text is unknown. The unit comes back only for betas."""
    t = (ci_text or "").strip()
    low = t.lower()
    if "increase" in low:
        return "beta", "increase", normalize_unit(_unit_text(t))
    if "decrease" in low:
        return "beta", "decrease", normalize_unit(_unit_text(t))
    if not t:
        return None, None, None
    rest = _unit_text(t)
    if not rest:
        if "[" not in t:
            return None, None, None
        if or_beta is None or or_beta == 1:
            return "or", None, None
        return "or", ("increase" if or_beta > 1 else "decrease"), None
    return "beta", None, normalize_unit(rest)


def parse_effect(ci_text: Optional[str], or_beta: Optional[float]) -> tuple[Optional[str], Optional[str]]:
    """(effect_type, effect_direction); see parse_effect_full."""
    kind, direction, _ = parse_effect_full(ci_text, or_beta)
    return kind, direction


def typed_effect(or_beta: Optional[float], effect_type: Optional[str], effect_direction: Optional[str]
                 ) -> tuple[Optional[float], Optional[float]]:
    """(odds_ratio, beta) from the raw column and its parsed type.

    The catalog writes betas unsigned with the sign in the CI text, so a
    beta is returned signed: negative when the effect allele lowers the
    trait. A beta whose direction the text did not give has no sign and
    stays None here — its magnitude is still on or_beta."""
    if or_beta is None or effect_type is None:
        return None, None
    if effect_type == "or":
        return or_beta, None
    if effect_direction == "increase":
        return None, abs(or_beta)
    if effect_direction == "decrease":
        return None, -abs(or_beta)
    return None, None


def study_key(pubmed_id: str, rsid: str, trait: str, risk_allele: Optional[str]) -> str:
    """A stable key for the association that survives a re-import: the
    serial id does not. Not unique — a study can report one SNP for one
    trait more than once — but stable, which is what a stored match row
    needs to be checked against."""
    raw = "|".join([(pubmed_id or "").strip(), rsid.lower(), (trait or "").strip(), (risk_allele or "").upper()])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _float(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_gwas_row(row: Dict[str, str], stats: Optional[Counter] = None) -> Generator[Dict[str, Any], None, None]:
    """One catalog line → one dict per rsID on it."""
    stats = stats if stats is not None else Counter()
    snps, interaction = split_snp_cell(row.get('SNPS', ''))
    allele_tokens, _ = split_snp_cell(row.get('STRONGEST SNP-RISK ALLELE', ''))
    lockstep = len(allele_tokens) == len(snps)
    if snps and not lockstep:
        stats["allele column out of step"] += 1

    p_value = _float(row.get('P-VALUE', ''))
    or_beta = _float(row.get('OR or BETA', ''))
    raf = _float(row.get('RISK ALLELE FREQUENCY', ''))
    ci_95 = (row.get('95% CI (TEXT)') or '').strip() or None
    effect_type, effect_direction, beta_unit = parse_effect_full(ci_95, or_beta)
    odds_ratio, beta = typed_effect(or_beta, effect_type, effect_direction)
    first_author = (row.get('FIRST AUTHOR') or '').strip() or None
    trait = row.get('DISEASE/TRAIT', '')
    pubmed_id = row.get('PUBMEDID', '')

    for i, snp in enumerate(snps):
        m = _RS_TOKEN.match(snp)
        if not m:
            stats["non-rs snp"] += 1
            continue
        rsid = m.group(1).lower()
        risk_allele, problem = risk_allele_for(rsid, allele_tokens[i] if lockstep else None)
        if problem:
            stats[f"risk allele {problem}"] += 1
        yield {
            'rsid': rsid,
            'trait': trait,
            'mapped_trait': (row.get('MAPPED_TRAIT') or '').strip() or None,
            'p_value': p_value,
            'or_beta': or_beta,
            'ci_95': ci_95,
            'risk_allele': risk_allele,
            'risk_allele_freq': raf,
            'gene': row.get('REPORTED GENE(S)', ''),
            'mapped_gene': (row.get('MAPPED_GENE') or '').strip() or None,
            'study': row.get('STUDY', ''),
            'pubmed_id': pubmed_id,
            'sample_size': row.get('INITIAL SAMPLE SIZE', ''),
            'platform': row.get('PLATFORM [SNPS PASSING QC]', ''),
            'date': row.get('DATE', ''),
            'study_key': study_key(pubmed_id, rsid, trait, risk_allele),
            'interaction': interaction,
            'effect_type': effect_type,
            'effect_direction': effect_direction,
            'beta_unit': beta_unit,
            'odds_ratio': odds_ratio,
            'beta': beta,
            'first_author': first_author,
        }


def parse_gwas_catalog(file_path: Path, stats: Optional[Counter] = None) -> Generator[Dict[str, Any], None, None]:
    """
    Parse the GWAS Catalog TSV file.

    Yields:
        Dict with association data for each SNP of each association
    """
    with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
        reader = csv.DictReader(f, delimiter='\t')
        for row in reader:
            yield from parse_gwas_row(row, stats)


# --------------------------------------------------------------- import --

STAGING_DDL = """
    CREATE TABLE gwas_associations_staging (
        id SERIAL PRIMARY KEY,
        rsid TEXT NOT NULL,
        trait TEXT,
        mapped_trait TEXT,
        p_value DOUBLE PRECISION,
        or_beta DOUBLE PRECISION,
        ci_95 TEXT,
        risk_allele TEXT,
        risk_allele_freq DOUBLE PRECISION,
        gene TEXT,
        mapped_gene TEXT,
        study TEXT,
        pubmed_id TEXT,
        sample_size TEXT,
        date TEXT,
        study_key TEXT,
        interaction BOOLEAN,
        effect_type TEXT,
        effect_direction TEXT,
        beta_unit TEXT,
        odds_ratio DOUBLE PRECISION,
        beta DOUBLE PRECISION,
        first_author TEXT
    )
"""

INSERT_COLUMNS = ('rsid', 'trait', 'mapped_trait', 'p_value', 'or_beta', 'ci_95', 'risk_allele',
                  'risk_allele_freq', 'gene', 'mapped_gene', 'study', 'pubmed_id', 'sample_size', 'date',
                  'study_key', 'interaction', 'effect_type', 'effect_direction',
                  'beta_unit', 'odds_ratio', 'beta', 'first_author')


def import_gwas_annotations(
    db_path: Optional[Path] = None,
    force_refresh: bool = False
) -> int:
    """
    Download and import GWAS Catalog annotations into the database.

    Returns:
        Number of annotations imported
    """
    gwas_file = download_gwas_catalog(force_refresh)

    if not gwas_file:
        return 0

    # Check if already imported
    conn = get_connection(db_path, optimize=True)
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM gwas_associations")
        existing_count = cursor.fetchone()[0]
        if existing_count > 0 and not force_refresh:
            print(f"GWAS data already imported ({existing_count:,} records). Use --force to reimport.")
            return existing_count
    except:
        pass
    finally:
        conn.close()

    # Import into a staging table and swap at the end. The live table once
    # held exactly 600,000 rows — 12 clean batches of 50,000 — because a
    # mid-run crash after batch 12 left a truncated import that *looked*
    # complete for six months. With a staging table, a crashed import
    # leaves the live data untouched, and the swap below only happens after
    # the parsed and imported counts agree.
    print("Preparing staging table for GWAS import...")
    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("DROP TABLE IF EXISTS gwas_associations_staging")
        conn.execute(STAGING_DDL)
        conn.commit()
    finally:
        conn.close()

    print("Parsing GWAS Catalog...")

    insert_sql = (
        f"INSERT INTO gwas_associations_staging ({', '.join(INSERT_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in INSERT_COLUMNS)})"
    )

    imported = 0
    parsed = 0
    batch = []
    batch_size = 50000
    stats: Counter = Counter()

    for assoc in tqdm(parse_gwas_catalog(gwas_file, stats), desc="Importing GWAS", unit=" associations"):
        parsed += 1
        batch.append(tuple(assoc[c] for c in INSERT_COLUMNS))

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

    if stats:
        print("Parse notes: " + ", ".join(f"{k}: {v:,}" for k, v in stats.most_common()))

    # The completeness gate, then the swap. Both counts came from this run:
    # if the loop above died, we never get here and the live table is
    # untouched; if the parser yielded rows the batches didn't land, the
    # mismatch aborts before any swap.
    if imported == 0 or imported != parsed:
        raise RuntimeError(
            f"GWAS import incomplete: parsed {parsed:,} but imported {imported:,} — "
            "live table left untouched"
        )

    conn = get_connection(db_path, optimize=True)
    try:
        prior = 0
        try:
            prior = conn.execute("SELECT COUNT(*) FROM gwas_associations").fetchone()[0]
        except Exception:
            conn.rollback()  # first-ever import: no live table
        if prior and imported < prior * 0.9:
            raise RuntimeError(
                f"GWAS import suspiciously small: {imported:,} rows vs {prior:,} live — "
                "refusing to swap; pass --force after checking the catalog release"
            )

        print("Swapping staging table live...")
        conn.execute("DROP TABLE IF EXISTS gwas_associations")
        conn.execute("ALTER TABLE gwas_associations_staging RENAME TO gwas_associations")
        conn.commit()

        print("Creating indexes...")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_gwas_rsid ON gwas_associations(rsid)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_gwas_trait ON gwas_associations(trait)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_gwas_pvalue ON gwas_associations(p_value)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_gwas_study_key ON gwas_associations(study_key)")
        conn.commit()

        # Count matches with our variants
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT v.id)
            FROM variants v
            JOIN gwas_associations g ON LOWER(v.rsid) = g.rsid
            WHERE v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """)
        matched = cursor.fetchone()[0]

        # Count unique traits matched
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT g.trait)
            FROM variants v
            JOIN gwas_associations g ON LOWER(v.rsid) = g.rsid
            WHERE v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """)
        trait_count = cursor.fetchone()[0]
    finally:
        conn.close()

    try:
        from backend.database import get_db_connection
        from backend.services.annotation_runs import record_run, sha256_of
        import datetime as _dt
        _c = get_db_connection()
        try:
            record_run(_c, "gwas", release=_dt.datetime.fromtimestamp(gwas_file.stat().st_mtime).strftime("%Y-%m-%d"),
                       url=GWAS_FTP_URL, checksum=sha256_of(gwas_file), build="GRCh38", n_rows=imported)
        finally:
            _c.close()
    except Exception as e:  # noqa: BLE001
        print(f"annotation run not recorded: {e}")
    print(f"\nImported {imported:,} GWAS associations")
    print(f"Your variants with GWAS data: {matched:,}")
    print(f"Unique traits/diseases covered: {trait_count:,}")

    # The live table has new serial ids; every match row keyed on the old
    # ones now points at a different study. Rebuild them before anything
    # reads them.
    from backend.services.allele_matches import refresh_all_allele_matches
    print("Rebuilding allele matches...")
    refresh_all_allele_matches(log=print)

    return imported


def get_trait_associations(conn, rsid: str) -> list:
    """Get all GWAS associations for a variant."""
    cursor = conn.execute("""
        SELECT * FROM gwas_associations
        WHERE rsid = ?
        ORDER BY p_value ASC
    """, (rsid.lower(),))

    return [dict(row) for row in cursor.fetchall()]
