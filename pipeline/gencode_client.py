"""GENCODE v46 MANE Select reference coordinates (HUD-510).

Downloads the AlphaGenome-hosted GRCh38 GENCODE v46 feather annotation table
(with Cloudflare R2 reference-cache hydration/publishing and pinned SHA-256
verification on both fresh downloads and cached/hydrated copies), converts its
0-based half-open `[Start, End)` PyRanges coordinates into 1-based closed
`[start_pos, end_pos]` GRCh38 coordinates, filters to protein-coding MANE Select
transcripts (falling back to the longest protein-coding transcript when a
protein-coding gene has no MANE Select tag), computes strand-aware canonical
splice donor/acceptor coordinates per exon, and atomically replaces the rows in
`gencode_features` via a staging table (preserving table OID, indexes, and
Postgres role grants).

Also provides `annotate_variant_genomic_context(conn, chrom, pos)` for fast
point lookup of gene symbol, transcript, functional region type (splice_donor,
splice_acceptor, cds, five_prime_utr, three_prime_utr, exon, splice_region,
promoter, intronic), exon number, and distance to the nearest splice boundary.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import requests

from .database import get_connection

logger = logging.getLogger(__name__)

GENCODE_V46_URL = (
    "https://storage.googleapis.com/alphagenome/reference/gencode/"
    "hg38/gencode.v46.annotation.gtf.gz.feather"
)
GENCODE_CACHE_FILENAME = "gencode.v46.annotation.gtf.gz.feather"
# Pinned SHA-256 of hg38/gencode.v46.annotation.gtf.gz.feather (333,040,258 bytes).
# Verified on both fresh GCS downloads and R2-hydrated/cached copies before pyarrow reads them.
GENCODE_V46_SHA256 = "7b10f643d96e1142ef058d9c08487f4360552cea29c8339f195a5a96489dbb4c"

SPLICE_CANONICAL_BP = 2
SPLICE_REGION_BP = 20
PROMOTER_WINDOW_BP = 2000

_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"

_WANTED_FEATURES = frozenset({
    "gene",
    "transcript",
    "exon",
    "cds",
    "utr",
    "five_prime_utr",
    "three_prime_utr",
})

_REGION_PRIORITY = {
    "splice_donor": 0,
    "splice_acceptor": 1,
    "cds": 2,
    "five_prime_utr": 3,
    "three_prime_utr": 4,
    "exon": 5,
    "splice_region": 6,
    "promoter": 7,
    "intronic": 8,
}

_COLUMNS = (
    "chrom", "start_pos", "end_pos", "strand", "feature_type",
    "gene_symbol", "gene_id", "transcript_id", "exon_number",
    "is_mane_select", "donor_pos", "acceptor_pos",
)

Log = Callable[[str], None]


def normalize_chrom(chrom: Any) -> str:
    """Normalize chromosome name to GRCh38 `chr`-prefixed form."""
    c = str(chrom or "").strip()
    if not c:
        return ""
    suffix = c[3:] if c[:3].lower() == "chr" else c
    if suffix.upper() in ("MT", "M"):
        return "chrM"
    if suffix.upper() in ("X", "Y"):
        return f"chr{suffix.upper()}"
    return f"chr{suffix}"


def _is_sqlite(conn) -> bool:
    mod = type(conn).__module__ or ""
    raw = getattr(conn, "_conn", conn)
    raw_mod = type(raw).__module__ or ""
    return "sqlite3" in mod or "sqlite3" in raw_mod


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def verify_gencode_sha256(path: Path, expected: str = GENCODE_V46_SHA256) -> str:
    """Verify `path` matches the pinned SHA-256; fail closed on mismatch."""
    digest = _sha256_file(path)
    if digest != expected:
        raise RuntimeError(
            f"{path.name} has SHA-256 {digest}, expected pinned {expected}; refusing to load"
        )
    return digest


def download_gencode(
    force_refresh: bool = False,
    *,
    verify_checksum: bool = True,
    log: Log = print,
) -> Path:
    """Download GENCODE v46 GRCh38 feather file with R2 caching and SHA-256 verification."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / GENCODE_CACHE_FILENAME

    if not force_refresh and not cache_file.exists():
        try:
            from backend.services import blob_store
            hydrated = blob_store.hydrate_reference_file(cache_file, cache_file.name)
        except Exception as e:  # noqa: BLE001
            logger.debug("gencode R2 hydrate skipped: %s", type(e).__name__)
            hydrated = False
        if hydrated and verify_checksum:
            try:
                verify_gencode_sha256(cache_file)
            except Exception:
                cache_file.unlink(missing_ok=True)
                raise

    if cache_file.exists() and not force_refresh:
        if verify_checksum:
            try:
                verify_gencode_sha256(cache_file)
            except Exception:
                cache_file.unlink(missing_ok=True)
                raise
        log(f"Using cached GENCODE v46 annotations: {cache_file}")
        return cache_file

    log(f"Downloading GENCODE v46 annotations...\nURL: {GENCODE_V46_URL}")
    tmp = cache_file.with_suffix(cache_file.suffix + ".part")
    h = hashlib.sha256()
    try:
        with requests.get(GENCODE_V46_URL, stream=True, timeout=60, allow_redirects=False) as response:
            response.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    if chunk:
                        f.write(chunk)
                        h.update(chunk)
        if verify_checksum and h.hexdigest() != GENCODE_V46_SHA256:
            raise RuntimeError(
                f"{cache_file.name} download has SHA-256 {h.hexdigest()}, "
                f"expected pinned {GENCODE_V46_SHA256}; refusing to use it"
            )
        tmp.rename(cache_file)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    try:
        from backend.services import blob_store
        blob_store.publish_reference_file(cache_file, cache_file.name)
    except Exception as e:  # noqa: BLE001
        logger.debug("gencode R2 publish skipped: %s", type(e).__name__)

    log(f"Downloaded to: {cache_file}")
    return cache_file


def _clean_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null"):
        return None
    return s


def _clean_int(val: Any) -> Optional[int]:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        f = float(val)
        if not math.isfinite(f):
            return None
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return None


def _has_mane_select(tag_val: Any) -> bool:
    s = _clean_str(tag_val)
    if not s:
        return False
    return "MANE_Select" in s


def _iter_source_rows(source: Any) -> Iterable[dict[str, Any]]:
    """Yield row dicts from a feather path, pyarrow Table, or iterable of dicts."""
    if isinstance(source, (str, Path)):
        import pyarrow.feather as pf
        table = pf.read_table(str(source))
        yield from _iter_arrow_table(table)
        return
    if hasattr(source, "column_names") and hasattr(source, "to_batches"):
        yield from _iter_arrow_table(source)
        return
    for row in source:
        yield dict(row)


def _iter_arrow_table(table) -> Iterable[dict[str, Any]]:
    """Stream dicts from a pyarrow Table in batches to keep memory bounded."""
    cols = set(table.column_names)
    wanted = [
        c for c in (
            "Chromosome", "Start", "End", "Strand", "Feature",
            "gene_name", "gene_symbol", "gene_id", "transcript_id",
            "exon_number", "gene_type", "transcript_type", "tag",
        )
        if c in cols
    ]
    sub = table.select(wanted)
    for batch in sub.to_batches(max_chunksize=50_000):
        pydict = batch.to_pydict()
        n = batch.num_rows
        keys = list(pydict.keys())
        for i in range(n):
            yield {k: pydict[k][i] for k in keys}


def extract_gencode_features(
    source: Any,
    *,
    zero_based_start: bool = True,
) -> list[dict[str, Any]]:
    """Filter GENCODE v46 rows to protein-coding MANE Select (or longest fallback)
    transcripts and emit normalized 1-based closed feature dicts ready for
    `gencode_features`.

    The upstream AlphaGenome GENCODE v46 feather uses PyRanges 0-based half-open
    `[Start, End)` coordinates (`zero_based_start=True`, default), so `start_pos`
    is stored as `Start + 1` and `end_pos` as `End` (1-based closed GRCh38,
    matching VCF / `variants.pos`).
    """
    gene_rows: dict[str, dict[str, Any]] = {}
    transcripts_by_gene: dict[str, list[dict[str, Any]]] = {}
    children_by_transcript: dict[str, list[dict[str, Any]]] = {}

    for raw in _iter_source_rows(source):
        feature_raw = _clean_str(raw.get("Feature") or raw.get("feature_type"))
        if not feature_raw:
            continue
        feature = feature_raw.lower()
        if feature not in _WANTED_FEATURES:
            continue

        gene_type = _clean_str(raw.get("gene_type"))
        if gene_type is not None and gene_type != "protein_coding":
            continue

        chrom = normalize_chrom(raw.get("Chromosome") or raw.get("chrom"))
        raw_start = _clean_int(raw.get("Start") if "Start" in raw else raw.get("start_pos"))
        raw_end = _clean_int(raw.get("End") if "End" in raw else raw.get("end_pos"))
        if not chrom or raw_start is None or raw_end is None:
            continue
        start_pos = (raw_start + 1) if zero_based_start else raw_start
        end_pos = raw_end
        if start_pos < 1 or end_pos < start_pos:
            continue

        strand = _clean_str(raw.get("Strand") or raw.get("strand"))
        gene_id = _clean_str(raw.get("gene_id"))
        gene_symbol = _clean_str(raw.get("gene_name") or raw.get("gene_symbol"))
        transcript_id = _clean_str(raw.get("transcript_id"))
        transcript_type = _clean_str(raw.get("transcript_type"))
        exon_number = _clean_int(raw.get("exon_number"))
        is_mane = _has_mane_select(raw.get("tag"))

        if not gene_id:
            continue

        rec = {
            "chrom": chrom,
            "start_pos": start_pos,
            "end_pos": end_pos,
            "strand": strand,
            "feature": feature,
            "gene_symbol": gene_symbol,
            "gene_id": gene_id,
            "transcript_id": transcript_id,
            "transcript_type": transcript_type,
            "exon_number": exon_number,
            "is_mane_select": is_mane,
        }

        if feature == "gene":
            gene_rows[gene_id] = rec
        elif feature == "transcript" and transcript_id:
            if transcript_type is not None and transcript_type != "protein_coding":
                continue
            transcripts_by_gene.setdefault(gene_id, []).append(rec)
        elif transcript_id:
            if transcript_type is not None and transcript_type != "protein_coding":
                continue
            children_by_transcript.setdefault(transcript_id, []).append(rec)

    out: list[dict[str, Any]] = []
    for gene_id in sorted(transcripts_by_gene):
        t_list = transcripts_by_gene[gene_id]
        mane = [t for t in t_list if t["is_mane_select"]]
        if mane:
            mane.sort(key=lambda t: (-(t["end_pos"] - t["start_pos"]), t["transcript_id"] or ""))
            selected = mane
            gene_is_mane = True
        else:
            longest = max(
                t_list,
                key=lambda t: (t["end_pos"] - t["start_pos"] + 1, -(len(t["transcript_id"] or "")), t["transcript_id"] or ""),
            )
            selected = [longest]
            gene_is_mane = False

        g_row = gene_rows.get(gene_id)
        if g_row is not None:
            out.append({
                "chrom": g_row["chrom"],
                "start_pos": g_row["start_pos"],
                "end_pos": g_row["end_pos"],
                "strand": g_row["strand"],
                "feature_type": "gene",
                "gene_symbol": g_row["gene_symbol"] or selected[0]["gene_symbol"],
                "gene_id": gene_id,
                "transcript_id": None,
                "exon_number": None,
                "is_mane_select": gene_is_mane,
                "donor_pos": None,
                "acceptor_pos": None,
            })
        else:
            out.append({
                "chrom": selected[0]["chrom"],
                "start_pos": min(t["start_pos"] for t in selected),
                "end_pos": max(t["end_pos"] for t in selected),
                "strand": selected[0]["strand"],
                "feature_type": "gene",
                "gene_symbol": selected[0]["gene_symbol"],
                "gene_id": gene_id,
                "transcript_id": None,
                "exon_number": None,
                "is_mane_select": gene_is_mane,
                "donor_pos": None,
                "acceptor_pos": None,
            })

        for t in selected:
            tid = t["transcript_id"]
            strand = t["strand"] or "+"
            is_mane = bool(t["is_mane_select"])
            gene_symbol = t["gene_symbol"] or (g_row["gene_symbol"] if g_row else None)

            out.append({
                "chrom": t["chrom"],
                "start_pos": t["start_pos"],
                "end_pos": t["end_pos"],
                "strand": strand,
                "feature_type": "transcript",
                "gene_symbol": gene_symbol,
                "gene_id": gene_id,
                "transcript_id": tid,
                "exon_number": None,
                "is_mane_select": is_mane,
                "donor_pos": None,
                "acceptor_pos": None,
            })

            children = children_by_transcript.get(tid, [])
            exons = [c for c in children if c["feature"] == "exon"]
            cds_rows = [c for c in children if c["feature"] == "cds"]
            utr_rows = [c for c in children if c["feature"] in ("utr", "five_prime_utr", "three_prime_utr")]

            # Sort exons in 5' -> 3' transcription order for splice donor/acceptor assignment.
            exons.sort(key=lambda e: e["start_pos"], reverse=(strand == "-"))
            n_exons = len(exons)
            for idx, ex in enumerate(exons):
                e_num = ex["exon_number"] if ex["exon_number"] is not None else (idx + 1)
                if n_exons <= 1:
                    acceptor_pos, donor_pos = None, None
                elif strand == "-":
                    acceptor_pos = ex["end_pos"] if idx > 0 else None
                    donor_pos = ex["start_pos"] if idx < n_exons - 1 else None
                else:
                    acceptor_pos = ex["start_pos"] if idx > 0 else None
                    donor_pos = ex["end_pos"] if idx < n_exons - 1 else None

                out.append({
                    "chrom": ex["chrom"],
                    "start_pos": ex["start_pos"],
                    "end_pos": ex["end_pos"],
                    "strand": strand,
                    "feature_type": "exon",
                    "gene_symbol": gene_symbol or ex["gene_symbol"],
                    "gene_id": gene_id,
                    "transcript_id": tid,
                    "exon_number": e_num,
                    "is_mane_select": is_mane,
                    "donor_pos": donor_pos,
                    "acceptor_pos": acceptor_pos,
                })

            min_cds = min((c["start_pos"] for c in cds_rows), default=None)
            max_cds = max((c["end_pos"] for c in cds_rows), default=None)

            for c in cds_rows:
                out.append({
                    "chrom": c["chrom"],
                    "start_pos": c["start_pos"],
                    "end_pos": c["end_pos"],
                    "strand": strand,
                    "feature_type": "cds",
                    "gene_symbol": gene_symbol or c["gene_symbol"],
                    "gene_id": gene_id,
                    "transcript_id": tid,
                    "exon_number": c["exon_number"],
                    "is_mane_select": is_mane,
                    "donor_pos": None,
                    "acceptor_pos": None,
                })

            for u in utr_rows:
                if u["feature"] in ("five_prime_utr", "three_prime_utr"):
                    utr_type = u["feature"]
                elif min_cds is not None and max_cds is not None:
                    mid = (u["start_pos"] + u["end_pos"]) / 2.0
                    if strand == "-":
                        utr_type = "five_prime_utr" if u["start_pos"] >= max_cds or mid > max_cds else "three_prime_utr"
                    else:
                        utr_type = "five_prime_utr" if u["end_pos"] <= min_cds or mid < min_cds else "three_prime_utr"
                else:
                    # Without CDS coordinates we cannot distinguish 5' vs 3' UTR.
                    utr_type = "exon"

                out.append({
                    "chrom": u["chrom"],
                    "start_pos": u["start_pos"],
                    "end_pos": u["end_pos"],
                    "strand": strand,
                    "feature_type": utr_type,
                    "gene_symbol": gene_symbol or u["gene_symbol"],
                    "gene_id": gene_id,
                    "transcript_id": tid,
                    "exon_number": u["exon_number"],
                    "is_mane_select": is_mane,
                    "donor_pos": None,
                    "acceptor_pos": None,
                })

    return out


def _copy_escape(val: Any) -> str:
    if val is None:
        return "\\N"
    if isinstance(val, bool):
        return "t" if val else "f"
    s = str(val)
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _bulk_stage_postgres(conn, features: list[dict[str, Any]]) -> None:
    """Fast bulk load into `gencode_features_staging` via COPY FROM on Postgres."""
    raw = getattr(conn, "_conn", conn)
    cur = raw.cursor()
    try:
        chunk_size = 50_000
        for i in range(0, len(features), chunk_size):
            buf = io.StringIO()
            for f in features[i:i + chunk_size]:
                buf.write("\t".join(_copy_escape(f[c]) for c in _COLUMNS) + "\n")
            buf.seek(0)
            cur.copy_from(buf, "gencode_features_staging", columns=list(_COLUMNS), null="\\N")
    finally:
        cur.close()


def import_gencode(
    db_path: Optional[Path] = None,
    *,
    force_refresh: bool = False,
    feather_path: Optional[Path | str] = None,
    source: Any = None,
    verify_checksum: bool = True,
    zero_based_start: bool = True,
    conn=None,
    log: Log = print,
) -> int:
    """Load GENCODE v46 MANE Select features into `gencode_features` via a
    staging table and atomic in-place row replacement (`DELETE` + `INSERT SELECT`
    inside one transaction, preserving table OID, indexes, and Postgres role
    grants — mirroring `pipeline/clinvar_vcf.py`).

    Pass `source` (iterable of dicts / pyarrow.Table) or `feather_path` with
    `verify_checksum=False` for synthetic test fixtures.
    """
    if source is None:
        if feather_path is not None:
            target_path = Path(feather_path)
            if verify_checksum:
                verify_gencode_sha256(target_path)
        else:
            target_path = download_gencode(
                force_refresh=force_refresh,
                verify_checksum=verify_checksum,
                log=log,
            )
        features = extract_gencode_features(target_path, zero_based_start=zero_based_start)
    else:
        features = extract_gencode_features(source, zero_based_start=zero_based_start)

    if not features:
        raise RuntimeError(
            "GENCODE v46 extraction produced zero features — aborting swap; live table untouched."
        )

    owns_conn = conn is None
    if owns_conn:
        conn = get_connection(db_path, optimize=True)

    sqlite = _is_sqlite(conn)
    id_col = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    cols_sql = ", ".join(_COLUMNS)
    try:
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS gencode_features (
                id              {id_col},
                chrom           TEXT NOT NULL,
                start_pos       INTEGER NOT NULL,
                end_pos         INTEGER NOT NULL,
                strand          TEXT,
                feature_type    TEXT NOT NULL,
                gene_symbol     TEXT,
                gene_id         TEXT,
                transcript_id   TEXT,
                exon_number     INTEGER,
                is_mane_select  BOOLEAN NOT NULL DEFAULT TRUE,
                donor_pos       INTEGER,
                acceptor_pos    INTEGER,
                CHECK (end_pos >= start_pos)
            )
        """)
        conn.execute("DROP TABLE IF EXISTS gencode_features_staging")
        conn.execute(f"""
            CREATE TABLE gencode_features_staging (
                id              {id_col},
                chrom           TEXT NOT NULL,
                start_pos       INTEGER NOT NULL,
                end_pos         INTEGER NOT NULL,
                strand          TEXT,
                feature_type    TEXT NOT NULL,
                gene_symbol     TEXT,
                gene_id         TEXT,
                transcript_id   TEXT,
                exon_number     INTEGER,
                is_mane_select  BOOLEAN NOT NULL DEFAULT TRUE,
                donor_pos       INTEGER,
                acceptor_pos    INTEGER,
                CHECK (end_pos >= start_pos)
            )
        """)

        if not sqlite and hasattr(getattr(conn, "_conn", conn), "cursor"):
            _bulk_stage_postgres(conn, features)
        else:
            insert_sql = f"""
                INSERT INTO gencode_features_staging ({cols_sql})
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            batch_size = 5000
            for i in range(0, len(features), batch_size):
                batch = [
                    (
                        f["chrom"], f["start_pos"], f["end_pos"], f["strand"],
                        f["feature_type"], f["gene_symbol"], f["gene_id"],
                        f["transcript_id"], f["exon_number"], bool(f["is_mane_select"]),
                        f["donor_pos"], f["acceptor_pos"],
                    )
                    for f in features[i:i + batch_size]
                ]
                conn.executemany(insert_sql, batch)
        conn.commit()

        # In-place swap inside a single transaction preserves table OID, indexes,
        # and Postgres GRANT SELECT privileges for hh_app / hh_ops / hh_readers.
        log(f"Swapping {len(features):,} GENCODE v46 features live...")
        if not sqlite:
            conn.execute("SET LOCAL lock_timeout = '30s'")
        conn.execute("DELETE FROM gencode_features")
        conn.execute(
            f"INSERT INTO gencode_features ({cols_sql}) "
            f"SELECT {cols_sql} FROM gencode_features_staging"
        )
        conn.execute("DROP TABLE gencode_features_staging")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_gencode_features_chrom_span
                ON gencode_features (chrom, start_pos, end_pos)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_gencode_features_gene_upper
                ON gencode_features (upper(gene_symbol))
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_gencode_features_type_chrom
                ON gencode_features (feature_type, chrom, start_pos)
        """)
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        if owns_conn:
            conn.close()

    log(f"Imported {len(features):,} GENCODE v46 features into gencode_features")
    return len(features)


def _is_canonical_donor(pos: int, donor_pos: Optional[int], strand: str) -> bool:
    if donor_pos is None:
        return False
    if strand == "-":
        return (donor_pos - SPLICE_CANONICAL_BP) <= pos < donor_pos
    return donor_pos < pos <= (donor_pos + SPLICE_CANONICAL_BP)


def _is_canonical_acceptor(pos: int, acceptor_pos: Optional[int], strand: str) -> bool:
    if acceptor_pos is None:
        return False
    if strand == "-":
        return acceptor_pos < pos <= (acceptor_pos + SPLICE_CANONICAL_BP)
    return (acceptor_pos - SPLICE_CANONICAL_BP) <= pos < acceptor_pos


def _is_upstream_promoter(pos: int, t_start: int, t_end: int, strand: str) -> bool:
    """Strictly upstream of TSS (never spilling past the 3' end of short genes)."""
    if strand == "-":
        return t_end < pos <= (t_end + PROMOTER_WINDOW_BP)
    return (t_start - PROMOTER_WINDOW_BP) <= pos < t_start


def _query_gencode_window(conn, norm_chrom: str, pos_i: int):
    from backend.services.site_calls import _query_with_savepoint

    def _run():
        return conn.execute(
            """
            SELECT chrom, start_pos, end_pos, strand, feature_type,
                   gene_symbol, gene_id, transcript_id, exon_number,
                   is_mane_select, donor_pos, acceptor_pos
            FROM gencode_features
            WHERE chrom = ?
              AND start_pos <= ?
              AND end_pos >= ?
            """,
            [norm_chrom, pos_i + PROMOTER_WINDOW_BP, pos_i - PROMOTER_WINDOW_BP],
        ).fetchall()

    return _query_with_savepoint(conn, "sp_gencode_ctx", _run)


def annotate_variant_genomic_context(
    conn,
    chrom: str,
    pos: int,
) -> Optional[dict[str, Any]]:
    """Return GENCODE v46 genomic context for a 1-based GRCh38 position.

    Returns a dict with:
      gene_symbol, gene_id, transcript_id, strand, is_mane_select,
      region_type (`splice_donor`, `splice_acceptor`, `cds`, `five_prime_utr`,
      `three_prime_utr`, `exon`, `splice_region`, `promoter`, `intronic`),
      exon_number, distance_to_splice.

    Returns None when the position is intergenic (no overlapping transcript or
    upstream promoter within 2 kb of TSS) or if `gencode_features` has not been
    populated.
    """
    norm_chrom = normalize_chrom(chrom)
    if not norm_chrom:
        return None
    try:
        pos_i = int(pos)
    except (TypeError, ValueError):
        return None

    rows = _query_gencode_window(conn, norm_chrom, pos_i)
    if not rows:
        return None

    by_tx: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        tid = d.get("transcript_id")
        if not tid:
            continue
        bucket = by_tx.setdefault(tid, {
            "transcript": None,
            "exons": [],
            "cds": [],
            "five_prime_utr": [],
            "three_prime_utr": [],
            "meta": d,
        })
        ft = d["feature_type"]
        if ft == "transcript":
            bucket["transcript"] = d
            bucket["meta"] = d
        elif ft == "exon":
            bucket["exons"].append(d)
        elif ft == "cds":
            bucket["cds"].append(d)
        elif ft == "five_prime_utr":
            bucket["five_prime_utr"].append(d)
        elif ft == "three_prime_utr":
            bucket["three_prime_utr"].append(d)

    candidates: list[tuple[tuple, dict[str, Any]]] = []
    for tid, b in by_tx.items():
        meta = b["transcript"] or b["meta"]
        strand = meta.get("strand") or "+"
        is_mane = bool(meta.get("is_mane_select"))
        gene_symbol = meta.get("gene_symbol")
        gene_id = meta.get("gene_id")

        nearest_dist: Optional[int] = None
        nearest_splice_exon: Optional[int] = None
        canonical_type: Optional[str] = None
        canonical_exon: Optional[int] = None

        for ex in b["exons"]:
            e_num = ex.get("exon_number")
            donor = ex.get("donor_pos")
            acceptor = ex.get("acceptor_pos")
            if _is_canonical_donor(pos_i, donor, strand):
                canonical_type = "splice_donor"
                canonical_exon = e_num
            elif _is_canonical_acceptor(pos_i, acceptor, strand) and canonical_type is None:
                canonical_type = "splice_acceptor"
                canonical_exon = e_num

            for sp in (donor, acceptor):
                if sp is not None:
                    dist = abs(pos_i - int(sp))
                    if nearest_dist is None or dist < nearest_dist:
                        nearest_dist = dist
                        nearest_splice_exon = e_num

        overlapping_exon = next(
            (ex for ex in b["exons"] if int(ex["start_pos"]) <= pos_i <= int(ex["end_pos"])),
            None,
        )
        overlapping_cds = next(
            (c for c in b["cds"] if int(c["start_pos"]) <= pos_i <= int(c["end_pos"])),
            None,
        )
        overlapping_utr5 = next(
            (u for u in b["five_prime_utr"] if int(u["start_pos"]) <= pos_i <= int(u["end_pos"])),
            None,
        )
        overlapping_utr3 = next(
            (u for u in b["three_prime_utr"] if int(u["start_pos"]) <= pos_i <= int(u["end_pos"])),
            None,
        )

        region_type: Optional[str] = None
        exon_number: Optional[int] = overlapping_exon.get("exon_number") if overlapping_exon else None

        if canonical_type is not None:
            region_type = canonical_type
            exon_number = canonical_exon
        elif overlapping_cds is not None:
            region_type = "cds"
            if exon_number is None:
                exon_number = overlapping_cds.get("exon_number")
        elif overlapping_utr5 is not None:
            region_type = "five_prime_utr"
            if exon_number is None:
                exon_number = overlapping_utr5.get("exon_number")
        elif overlapping_utr3 is not None:
            region_type = "three_prime_utr"
            if exon_number is None:
                exon_number = overlapping_utr3.get("exon_number")
        elif overlapping_exon is not None:
            region_type = "exon"
        elif nearest_dist is not None and nearest_dist <= SPLICE_REGION_BP:
            region_type = "splice_region"
            exon_number = nearest_splice_exon
        elif b["transcript"] is not None:
            t_start = int(b["transcript"]["start_pos"])
            t_end = int(b["transcript"]["end_pos"])
            if t_start <= pos_i <= t_end:
                region_type = "intronic"
            elif _is_upstream_promoter(pos_i, t_start, t_end, strand):
                region_type = "promoter"

        if region_type is None:
            continue

        result = {
            "gene_symbol": gene_symbol,
            "gene_id": gene_id,
            "transcript_id": tid,
            "strand": strand,
            "is_mane_select": is_mane,
            "region_type": region_type,
            "exon_number": exon_number,
            "distance_to_splice": nearest_dist,
        }
        rank_key = (
            _REGION_PRIORITY[region_type],
            0 if is_mane else 1,
            nearest_dist if nearest_dist is not None else 10**9,
            str(gene_symbol or ""),
            str(tid),
        )
        candidates.append((rank_key, result))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]
