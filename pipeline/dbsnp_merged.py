"""dbSNP merged rsIDs: an old id still joins.

NCBI retires rsIDs by merging them into a current one. A catalog row
written under the old id (GWAS Catalog entries a decade old, SNPedia
pages) then fails to join a genome whose VCF carries the current id, or
the other way round. `rsid_merges` holds old -> current from NCBI's
refsnp-merged JSON (streamed; the file is large), and `resolve_rsids`
maps a batch of ids to their current spelling.

    python3 -m pipeline.cli import-dbsnp-merged [--path refsnp-merged.json.bz2]
"""

from __future__ import annotations

import bz2
import json
import os
import urllib.request
from pathlib import Path
from typing import Callable, Iterable, Optional

Log = Callable[[str], None]

MERGED_URL = "https://ftp.ncbi.nih.gov/snp/latest_release/JSON/refsnp-merged.json.bz2"
CACHE_DIR = Path(os.environ.get("FULLDNA_CACHE", "/data/cache"))


def iter_merges(path: Path | str) -> Iterable[tuple[str, str]]:
    """(old_rsid, current_rsid) pairs from refsnp-merged.json(.bz2): one
    JSON object per line with refsnp_id and merged_snapshot_data.merged_into."""
    opener = bz2.open if str(path).endswith(".bz2") else open
    with opener(path, "rt") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            old = d.get("refsnp_id")
            into = (d.get("merged_snapshot_data") or {}).get("merged_into") or []
            if old and into:
                yield f"rs{old}", f"rs{into[-1]}"


def import_merges(conn, path: Optional[Path | str] = None, *, release: Optional[str] = None,
                  download: bool = True, log: Optional[Log] = None) -> int:
    log = log or (lambda _m: None)
    p = Path(path) if path else CACHE_DIR / "refsnp-merged.json.bz2"
    if not p.exists():
        if not download:
            raise FileNotFoundError(p)
        log(f"downloading {MERGED_URL} → {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(MERGED_URL, p)
    n = 0
    batch: list[tuple] = []

    def flush() -> None:
        if batch:
            conn.executemany("INSERT INTO rsid_merges (old_rsid, current_rsid, release) VALUES (?, ?, ?) "
                             "ON CONFLICT (old_rsid) DO UPDATE SET current_rsid = EXCLUDED.current_rsid, "
                             "release = EXCLUDED.release", batch)
            batch.clear()
    for old, cur in iter_merges(p):
        batch.append((old, cur, release))
        n += 1
        if len(batch) >= 20_000:
            flush()
            if n % 1_000_000 == 0:
                log(f"  {n:,} merges")
    flush()
    conn.commit()
    try:
        from backend.services.annotation_runs import record_run, sha256_of
        record_run(conn, "dbsnp_merged", release=release, url=MERGED_URL, checksum=sha256_of(p),
                   build="n/a", n_rows=n, stamp_rows=False)
    except Exception:
        pass
    log(f"rsid merges: {n:,} loaded")
    return n


def resolve_rsids(conn, rsids: Iterable[str]) -> dict[str, str]:
    """{given: current} for the ids that have a merge record; ids with no
    record map to themselves. Follows one hop, which is what NCBI stores."""
    ids = sorted({r.lower() for r in rsids if r})
    out = {r: r for r in ids}
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        placeholders = ",".join("?" for _ in chunk)
        try:
            for row in conn.execute(f"SELECT old_rsid, current_rsid FROM rsid_merges WHERE old_rsid IN ({placeholders})",
                                    chunk).fetchall():
                out[row["old_rsid"]] = row["current_rsid"]
        except Exception:
            conn.rollback()
            break
    return out
