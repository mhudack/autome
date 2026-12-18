"""AlphaMissense pathogenicity scores, filtered to the variants you carry.

DeepMind published a predicted pathogenicity score for every possible missense
substitution in the proteome (Cheng et al., Science 2023). ClinVar's honest
answer for most rare missense variants is "uncertain significance"; this gives
each of those a computational second opinion — "uncertain, but predicted
benign" reads very differently from "uncertain, and predicted damaging".

The full hg38 file is ~640MB gzipped, ~71M rows. We stream it once and keep
only rows matching a variant the user actually carries (SNVs only — that is
all a missense can be), which lands in the tens of thousands. Anything not in
the file is by definition not a missense change, so absence is informative
too: no score means "not a protein-altering substitution", not "unknown".

Licence note: AlphaMissense predictions are CC BY-NC-SA 4.0 — fine for this
personal, non-commercial dashboard.
"""

import gzip
from pathlib import Path
from typing import Optional

import requests
from tqdm import tqdm

from .database import get_connection

ALPHAMISSENSE_URL = (
    "https://storage.googleapis.com/dm_alphamissense/AlphaMissense_hg38.tsv.gz"
)

_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"


def download_alphamissense(force_refresh: bool = False) -> Optional[Path]:
    """Download the hg38 scores file to the cache. ~640MB; the volume has the
    room, and caching means a crashed import doesn't re-pay the transfer."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "AlphaMissense_hg38.tsv.gz"

    if not force_refresh and not cache_file.exists():
        from backend.services import blob_store
        blob_store.hydrate_reference_file(cache_file, cache_file.name)

    if cache_file.exists() and not force_refresh:
        print(f"Using cached AlphaMissense data: {cache_file}")
        return cache_file

    print(f"Downloading AlphaMissense scores (~640MB)...\nURL: {ALPHAMISSENSE_URL}")
    response = requests.get(ALPHAMISSENSE_URL, stream=True, timeout=60)
    response.raise_for_status()

    tmp = cache_file.with_suffix(".part")
    with open(tmp, "wb") as f:
        for chunk in response.iter_content(chunk_size=1 << 20):
            f.write(chunk)
    tmp.rename(cache_file)  # atomic: a half-download never poses as a cache hit

    from backend.services import blob_store
    blob_store.publish_reference_file(cache_file, cache_file.name)
    print(f"Downloaded to: {cache_file}")
    return cache_file


def import_alphamissense(
    db_path: Optional[Path] = None,
    user_id: Optional[int] = None,
    force_refresh: bool = False,
) -> int:
    """Stream the scores file and keep the rows for variants the user carries.

    Same staging discipline as the GWAS importer: build the table under a
    staging name and swap only after a complete pass over the file, so an
    interrupted import can never leave a half-filtered table looking real.
    """
    scores_file = download_alphamissense(force_refresh)
    if not scores_file:
        return 0

    # The user's SNVs, as a membership set. ~5M keys is a few hundred MB of
    # process memory — fine on this box, and the alternative (71M probe
    # queries against Postgres) is not.
    print("Loading your SNV positions...")
    conn = get_connection(db_path, optimize=True)
    try:
        cursor = conn.execute("""
            SELECT chrom, pos, ref, alt FROM variants
            WHERE user_id = ?
              AND LENGTH(ref) = 1 AND LENGTH(alt) = 1
              AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """, [user_id])
        carried = {f"{r['chrom']}:{r['pos']}:{r['ref']}:{r['alt']}" for r in cursor}
    finally:
        conn.close()
    print(f"  {len(carried):,} SNVs to match against")

    conn = get_connection(db_path, optimize=True)
    try:
        conn.execute("DROP TABLE IF EXISTS alphamissense_scores_staging")
        conn.execute("""
            CREATE TABLE alphamissense_scores_staging (
                id SERIAL PRIMARY KEY,
                chrom TEXT NOT NULL,
                pos INTEGER NOT NULL,
                ref TEXT NOT NULL,
                alt TEXT NOT NULL,
                transcript_id TEXT,
                protein_variant TEXT,
                am_pathogenicity DOUBLE PRECISION,
                am_class TEXT
            )
        """)
        conn.commit()
    finally:
        conn.close()

    insert_sql = """
        INSERT INTO alphamissense_scores_staging
        (chrom, pos, ref, alt, transcript_id, protein_variant, am_pathogenicity, am_class)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """

    print("Streaming AlphaMissense (71M rows, keeping only yours)...")
    matched = 0
    batch = []
    with gzip.open(scores_file, "rt") as f:
        for line in tqdm(f, desc="Scanning", unit=" rows", unit_scale=True):
            if line.startswith("#"):
                continue
            # CHROM POS REF ALT genome uniprot transcript protein_variant score class
            fields = line.rstrip("\n").split("\t")
            if len(fields) < 10:
                continue
            key = f"{fields[0]}:{fields[1]}:{fields[2]}:{fields[3]}"
            if key not in carried:
                continue
            batch.append((fields[0], int(fields[1]), fields[2], fields[3],
                          fields[6], fields[7], float(fields[8]), fields[9]))
            if len(batch) >= 5000:
                conn = get_connection(db_path, optimize=True)
                try:
                    conn.executemany(insert_sql, batch)
                    conn.commit()
                finally:
                    conn.close()
                matched += len(batch)
                batch = []

    if batch:
        conn = get_connection(db_path, optimize=True)
        try:
            conn.executemany(insert_sql, batch)
            conn.commit()
        finally:
            conn.close()
        matched += len(batch)

    if matched == 0:
        raise RuntimeError(
            "AlphaMissense matched zero variants — chrom naming mismatch? "
            "(file uses 'chr1'; check the variants table uses the same). "
            "Staging table left in place for inspection; live table untouched."
        )

    # Complete pass, plausible yield: swap it live.
    conn = get_connection(db_path, optimize=True)
    try:
        print("Swapping staging table live...")
        conn.execute("DROP TABLE IF EXISTS alphamissense_scores")
        conn.execute("ALTER TABLE alphamissense_scores_staging RENAME TO alphamissense_scores")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_am_pos
            ON alphamissense_scores(chrom, pos, ref, alt)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_am_class
            ON alphamissense_scores(am_class)
        """)
        conn.commit()

        counts = conn.execute("""
            SELECT am_class, COUNT(*) AS n FROM alphamissense_scores
            GROUP BY am_class ORDER BY n DESC
        """).fetchall()
    finally:
        conn.close()

    print(f"\nImported {matched:,} AlphaMissense scores for your variants:")
    for row in counts:
        print(f"  {row['am_class']}: {row['n']:,}")
    return matched
