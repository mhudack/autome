"""Read depth at the sites the product asserts about.

The genome table is a variants-only VCF; the aligned reads (CRAM/BAM)
that could say whether an absent position was covered are not on the
server and, at 40x, would not fit the volume. So the depth step runs
where the reads are, on a small list of sites, and only the result
comes here:

    # 1. export the sites (0-based BED, one line per site)
    python3 -m pipeline.cli assertion-sites --out sites.bed
    # 2. where the CRAM is (needs the same reference it was aligned to)
    samtools depth -a -b sites.bed --reference hg38.fa SAMPLE0001.cram > depth.tsv
    #    or: mosdepth --by sites.bed -n prefix SAMPLE0001.cram  → prefix.regions.bed.gz
    # 3. import (or upload depth.tsv on the Upload page)
    python3 -m pipeline.cli import-depth --email user@example.com depth.tsv

Which sites: APOE's two, every ClinVar pathogenic / likely pathogenic
site, every PharmCAT position, and every site in the polygenic-score
artifacts. That is the set at which "you don't carry X" or "scored as
reference" is ever said. With samtools present on the server and reads
on the volume, `compute_depth` runs the same command locally.
"""

from __future__ import annotations

import gzip
import io
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

Log = Callable[[str], None]


# ------------------------------------------------------------------ sites --

def _chrom(c: str) -> str:
    c = (c or "").strip()
    return c if c.startswith("chr") else f"chr{c}"


def assertion_sites(conn, log: Optional[Log] = None) -> list[tuple[str, int, str]]:
    """(chrom, pos, label) for every site a negative statement or a
    reference assumption can rest on. Deduplicated, sorted."""
    log = log or (lambda _m: None)
    sites: dict[tuple[str, int], str] = {}

    from backend.services.apoe import SITES as APOE
    for rsid, s in APOE.items():
        sites[(s["chrom"], s["pos"])] = f"APOE {rsid}"

    from backend.services.clinvar_rules import PATHOGENIC_SQL
    n = 0
    for r in conn.execute(f"""
        SELECT DISTINCT chrom, pos, rsid FROM clinvar_annotations
        WHERE {PATHOGENIC_SQL} AND chrom IS NOT NULL AND pos IS NOT NULL
    """).fetchall():
        key = (_chrom(r["chrom"]), int(r["pos"]))
        sites.setdefault(key, f"ClinVar {r['rsid'] or ''}".strip())
        n += 1
    log(f"ClinVar P/LP sites: {n:,}")

    try:
        from pipeline.genome_tools import TOOLS, PHARMCAT_VERSION
        from pipeline.pgx_export import read_positions
        path = TOOLS / f"pharmcat_positions_{PHARMCAT_VERSION}.vcf"
        if path.exists():
            n = 0
            for (chrom, pos), spec in read_positions(path).items():
                sites.setdefault((_chrom(chrom), int(pos)), f"PharmCAT {spec.get('gene') or ''}".strip())
                n += 1
            log(f"PharmCAT positions: {n:,}")
        else:
            log(f"PharmCAT positions file not present ({path.name}); skipped")
    except Exception as e:  # noqa: BLE001
        log(f"PharmCAT positions skipped: {e}")

    try:
        from backend.services.prs_scoring import _artifact, _index
        n = 0
        for entry in _index():
            art = _artifact(entry["pgs_id"])
            for v in art.get("variants") or []:
                sites.setdefault((_chrom(v["chrom"]), int(v["pos"])), f"PRS {entry['pgs_id']}")
                n += 1
        log(f"PRS sites: {n:,}")
    except Exception as e:  # noqa: BLE001
        log(f"PRS sites skipped: {e}")

    try:
        from backend.services.prior_phenotype import load_map as load_prior_map
        n = 0
        for entry in load_prior_map().get("entries") or []:
            for s in (entry.get("prior") or {}).get("sites") or []:
                if s.get("chrom") and s.get("pos"):
                    sites.setdefault((_chrom(s["chrom"]), int(s["pos"])), f"Prior {s.get('rsid') or entry.get('key', '')}".strip())
                    n += 1
        log(f"Prior phenotype sites: {n:,}")
    except Exception as e:  # noqa: BLE001
        log(f"Prior phenotype sites skipped: {e}")

    def order(k: tuple[str, int]) -> tuple[int, str, int]:
        c = k[0][3:]
        return (int(c) if c.isdigit() else 100, c, k[1])
    return [(c, p, sites[(c, p)]) for c, p in sorted(sites, key=order)]


def assertion_loci(conn, log: Optional[Log] = None) -> list[tuple[str, int, int]]:
    """(chrom, pos, span) for every assertion site: `span` is the longest
    ClinVar P/LP reference allele at the position (1 elsewhere), so a
    deletion's site is judged over every base it removes. Used by the
    bundle importer to read reference blocks (HUD-321)."""
    from backend.services.clinvar_rules import PATHOGENIC_SQL
    spans: dict[tuple[str, int], int] = {}
    for r in conn.execute(f"""
        SELECT chrom, pos, MAX(LENGTH(ref)) AS span FROM clinvar_annotations
        WHERE {PATHOGENIC_SQL} AND chrom IS NOT NULL AND pos IS NOT NULL AND ref IS NOT NULL
        GROUP BY chrom, pos
    """).fetchall():
        spans[(_chrom(r["chrom"]), int(r["pos"]))] = int(r["span"] or 1)
    return [(c, p, spans.get((c, p), 1)) for c, p, _ in assertion_sites(conn, log)]


def write_bed(sites: Iterable[tuple[str, int, str]], out) -> int:
    """0-based half-open BED, one site per line, label in column 4."""
    n = 0
    for chrom, pos, label in sites:
        out.write(f"{chrom}\t{pos - 1}\t{pos}\t{label}\n")
        n += 1
    return n


# ----------------------------------------------------------------- parse --

def _open(path: Path | str):
    p = Path(path)
    if p.suffix == ".gz":
        return gzip.open(p, "rt")
    return open(p)


def parse_depth(lines: Iterable[str]) -> Iterator[tuple[str, int, int]]:
    """Rows of `samtools depth` (chrom, pos, depth; 1-based) or a mosdepth
    regions/per-base BED (chrom, start, end, depth; 0-based), yielding
    (chrom, pos, depth) per covered base. A 4-column line is a BED
    interval and is expanded; depth is rounded to an integer."""
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        c = line.rstrip("\n").split("\t")
        if len(c) == 3:
            yield _chrom(c[0]), int(c[1]), int(round(float(c[2])))
        elif len(c) >= 4:
            chrom, start, end = _chrom(c[0]), int(c[1]), int(c[2])
            depth = int(round(float(c[3])))
            if end - start > 10_000:
                raise ValueError(f"{chrom}:{start}-{end} is not a per-site interval; "
                                 "run mosdepth with --by sites.bed")
            for pos in range(start + 1, end + 1):
                yield chrom, pos, depth
        else:
            raise ValueError(f"unrecognized depth line: {line[:80]!r}")


# ---------------------------------------------------------------- import --

# How long a depth upload waits for a genome load on the same person. A load
# runs for minutes, so the upload is refused as busy rather than hold a request.
DEPTH_LOCK_WAIT_S = 5.0


def _take_import_lock(conn, user_id) -> None:
    """Take the person's import lock for this transaction, or raise
    `ImportInProgress` (HUD-424). A genome load is one transaction that
    deletes and rewrites the person's depth rows; writing them from here at
    the same time deadlocks. Held to the commit or rollback, so it covers
    every write below."""
    import time
    from backend.services.genome_store import (
        IMPORT_BUSY, IMPORT_LOCK_NAMESPACE, IMPORT_LOCK_POLL_S, ImportInProgress, _lock_key)
    deadline = time.monotonic() + DEPTH_LOCK_WAIT_S
    while True:
        row = conn.execute("SELECT pg_try_advisory_xact_lock(?, ?) AS ok",
                           (IMPORT_LOCK_NAMESPACE, _lock_key(user_id))).fetchone()
        if row and row["ok"]:
            return
        if time.monotonic() >= deadline:
            conn.rollback()
            raise ImportInProgress(IMPORT_BUSY)
        time.sleep(IMPORT_LOCK_POLL_S)


def import_depth(conn, user_id, path: Path | str, *, source: Optional[str] = None,
                 log: Optional[Log] = None, only_sites: bool = True) -> dict[str, Any]:
    """Load a depth file into user_locus_depth for one person, replacing
    depths at the same sites. With `only_sites`, rows outside the
    assertion set are ignored so a whole-genome per-base file does not
    become 3 billion rows."""
    log = log or (lambda _m: None)
    _take_import_lock(conn, user_id)
    from backend.services.app_rls import set_local_timeouts
    set_local_timeouts(conn, statement="10min", idle_in_transaction="15min")
    keep: Optional[set[tuple[str, int]]] = None
    if only_sites:
        keep = {(c, p) for c, p, _ in assertion_sites(conn, log)}
    src = source or Path(path).name
    n_read = n_kept = 0
    batch: list[tuple] = []

    def flush() -> None:
        if not batch:
            return
        conn.executemany("""
            INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (user_id, chrom, pos) DO UPDATE SET
                depth = EXCLUDED.depth, source = EXCLUDED.source, imported_at = now()
        """, batch)
        batch.clear()

    with _open(path) as f:
        for chrom, pos, depth in parse_depth(f):
            n_read += 1
            if keep is not None and (chrom, pos) not in keep:
                continue
            n_kept += 1
            batch.append((user_id, chrom, pos, depth, src))
            if len(batch) >= 5000:
                flush()
    flush()
    conn.commit()
    log(f"depth: read {n_read:,} sites, stored {n_kept:,}")
    return {"read": n_read, "stored": n_kept, "source": src}


def after_depth_loaded(conn, user_id, log: Optional[Log] = None) -> dict[str, Any]:
    """Everything that reads absence as reference is recomputed once depth
    arrives: the APOE call, PharmCAT's missing-position check, the PRS
    cache (its coverage now has a depth-backed figure)."""
    log = log or (lambda _m: None)
    # import_depth's lock ended with its commit; a load that started since
    # rewrites the rows these read (HUD-424).
    _take_import_lock(conn, user_id)
    out: dict[str, Any] = {}
    from backend.services.apoe import refresh_apoe
    apoe = refresh_apoe(conn, user_id)
    out["apoe"] = apoe["diplotype"] or apoe["status"]
    # HUD-66: never emit the raw APOE diplotype to worker/server logs.
    log(f"APOE refresh: {apoe.get('status') or 'updated'}")
    try:
        from pipeline.pgx_export import depth_check_pharmcat
        out["pharmcat"] = depth_check_pharmcat(conn, user_id)
        log(f"PharmCAT missing-position depth: {out['pharmcat']}")
    except Exception as e:  # noqa: BLE001
        log(f"PharmCAT depth check skipped: {e}")
    try:
        from backend.services.prs_scoring import invalidate_cache
        invalidate_cache(str(user_id))
    except Exception:  # noqa: BLE001
        pass
    try:
        from backend.services.wgs_stages import run_stage as wgs_stage
        out["wgs"] = wgs_stage(conn, user_id, log=log)
    except Exception as e:  # noqa: BLE001
        log(f"WGS stages skipped: {e}")
    return out


# --------------------------------------------------------------- compute --

def compute_depth(reads: Path | str, sites_bed: Path | str, out: Path | str,
                  reference: Optional[Path | str] = None, log: Optional[Log] = None) -> Path:
    """`samtools depth -a -b sites.bed reads` → out (3-column TSV). For
    reads on the volume; needs samtools in the image."""
    log = log or (lambda _m: None)
    cmd = ["samtools", "depth", "-a", "-b", str(sites_bed)]
    if reference:
        cmd += ["--reference", str(reference)]
    cmd.append(str(reads))
    log(" ".join(cmd))
    with open(out, "w") as f:
        subprocess.run(cmd, check=True, stdout=f)
    return Path(out)
