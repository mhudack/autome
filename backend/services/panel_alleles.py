"""PRS panel alleles at A/T and C/G sites (HUD-71 §1).

The vendored table `backend/data/pgs_catalog/panel_alleles.tsv.gz`, written
by scripts/build_panel_alleles.py from the harmonized scoring files of every
selected score, holds for each position the UNION of the alleles any score
names there — only positions whose union holds A and T, or C and G, and none
in the APOE region. m180 creates `prs_panel_alleles`; `ensure_loaded` fills
it from the vendored file, off the boot path (a startup background task in
main.py: 4M rows would hold the app past Fly's health-check grace period).
The chip importer's known-allele provider reads it
(imports/genome_array/known_alleles.py) to confirm a homozygous call of the
reference's complement at a palindromic site, and only once a build of the
pinned file is recorded (`available`); until then PRS contributes nothing.

The file is pinned by VENDORED_SHA256: a file whose bytes differ is refused
before anything is deleted. The header's selection_hash names the score
selection, not the contents. scripts/build_panel_alleles.py prints the new
hash to paste here.

Shared reference data: no person's rows, no user_id.
"""

from __future__ import annotations

import gzip
import io
import json
import re
from pathlib import Path
from typing import Callable, Iterator, Optional

VENDORED = Path(__file__).resolve().parent.parent / "data" / "pgs_catalog" / "panel_alleles.tsv.gz"
_ALLELES = re.compile(r"^[ACGT]{2,4}$")
_CHROMS = {f"chr{c}" for c in list(range(1, 23)) + ["X", "Y", "M"]}
MAX_ROWS = 5_000_000     # the spec's ceiling (HUD-71 §1.3): over it, stop and ask
# SHA-256 of the committed panel_alleles.tsv.gz (scripts/build_panel_alleles.py prints it).
VENDORED_SHA256 = "9da03f4d533861a7fc0f8e99639b5c9bdc7a67365240015170d83da7d6680bd1"
_LOCK_KEY = 7_100_180     # pg advisory lock: one loader at a time


class PanelFileRefused(ValueError):
    """The panel file is not the pinned one."""


def file_sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _open(path: Path):
    path = Path(path)
    with path.open("rb") as f:
        gz = f.read(2) == b"\x1f\x8b"
    return gzip.open(path, "rt") if gz else path.open("r")


def read_header(path: Path = VENDORED) -> dict:
    """The `# key=json` lines at the top of the table."""
    out = {}
    with _open(path) as f:
        for line in f:
            if not line.startswith("#"):
                break
            k, _, v = line[1:].strip().partition("=")
            out[k.strip()] = json.loads(v) if v else None
    return out


def iter_rows(path: Path = VENDORED) -> Iterator[tuple[str, int, str, int]]:
    """(chrom, pos, alleles, n_scores), validated: a malformed line raises,
    because a table that loads partly confirms calls nobody checked."""
    with _open(path) as f:
        for n, line in enumerate(f, 1):
            if line.startswith("#") or line.startswith("chrom\t") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 4:
                raise ValueError(f"panel alleles line {n}: {len(parts)} fields")
            chrom, pos, alleles, n_scores = parts
            if chrom not in _CHROMS or not pos.isdigit() or not _ALLELES.match(alleles) \
                    or not n_scores.isdigit() or "".join(sorted(set(alleles))) != alleles:
                raise ValueError(f"panel alleles line {n}: {line.strip()!r}")
            yield chrom, int(pos), alleles, int(n_scores)


def can_confirm(alleles: str) -> bool:
    """Only a set holding A and T, or C and G, can confirm a call."""
    s = set(alleles)
    return {"A", "T"} <= s or {"C", "G"} <= s


def read_table(path: Path = VENDORED) -> dict[tuple[str, int], frozenset]:
    """{(chrom, pos): alleles} for the whole file (the fixtures' slice, tests)."""
    return {(c, p): frozenset(a) for c, p, a, _n in iter_rows(path)}


def load(conn, path: Path = VENDORED, log: Callable[[str], None] = print, batch: int = 250_000,
         expected_sha256: str = VENDORED_SHA256) -> dict:
    """Replace `prs_panel_alleles` with the vendored table and record the
    build, streaming it in batches (4M rows never sit in memory at once),
    in one transaction: a reader sees the old table or the new one.

    The file must hash to `expected_sha256` (the pin), checked before the
    DELETE; a mismatch raises PanelFileRefused and touches nothing. A
    malformed row found mid-load rolls the whole load back. Rows in the
    APOE region or without a complementary pair are refused at the door:
    the build drops them, so a table that has them was not built by it."""
    from .disclosure import in_apoe_region
    got = file_sha256(path)
    if got != expected_sha256:
        raise PanelFileRefused(f"panel alleles file {Path(path).name} has SHA-256 {got}, "
                               f"not the pinned {expected_sha256}: refused, table left as it was")
    try:
        return _load(conn, path, log, batch, got, in_apoe_region)
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise


def _load(conn, path, log, batch, sha, in_apoe_region) -> dict:
    header = read_header(path)
    conn.execute("SET LOCAL statement_timeout = '600s'")
    conn.execute("DELETE FROM prs_panel_alleles")
    cur = getattr(conn, "_cursor", None)
    copy = cur is not None and hasattr(cur, "copy_expert")
    n = dropped = 0
    rows: list[tuple] = []

    def flush():
        if not rows:
            return
        if copy:
            buf = io.StringIO("".join(f"{c}\t{p}\t{a}\t{k}\n" for c, p, a, k in rows))
            cur.copy_expert("COPY prs_panel_alleles (chrom, pos, alleles, n_scores) FROM STDIN", buf)
        else:
            conn.executemany("INSERT INTO prs_panel_alleles (chrom, pos, alleles, n_scores) VALUES (?, ?, ?, ?)",
                             rows)
        rows.clear()

    for chrom, pos, alleles, k in iter_rows(path):
        if in_apoe_region(chrom, pos) or not can_confirm(alleles):
            dropped += 1
            continue
        n += 1
        if n > MAX_ROWS:
            raise ValueError(f"over {MAX_ROWS:,} panel allele rows: more than the spec allows (HUD-71 §1.3)")
        rows.append((chrom, pos, alleles, min(k, 32767)))
        if len(rows) >= batch:
            flush()
    flush()
    sel = header.get("selection_hash") or "unbuilt"
    conn.execute("DELETE FROM prs_panel_allele_builds")
    conn.execute("INSERT INTO prs_panel_allele_builds "
                 "(selection_hash, n_scores, scores_missing, n_sites, file_sha256, loaded_at) "
                 "VALUES (?, ?, ?, ?, ?, now())",
                 [sel, header.get("n_scores"), json.dumps(header.get("scores_missing") or []), n, sha])
    conn.commit()
    info = {"selection_hash": sel, "n_sites": n, "dropped": dropped,
            "scores_missing": len(header.get("scores_missing") or [])}
    log(f"  prs_panel_alleles: {info}")
    return info


def available(conn, sha: str = VENDORED_SHA256) -> bool:
    """Whether the pinned file's build is the one loaded. Until it is, the
    known-allele provider asks ClinVar and PharmCAT only."""
    r = conn.execute("SELECT 1 FROM prs_panel_allele_builds WHERE file_sha256 = ? LIMIT 1", [sha]).fetchone()
    return r is not None


def ensure_loaded_at_startup(log=print) -> dict:
    """Startup wrapper: loads the shared reference table under maintenance()."""
    from ..database import get_db_context
    from . import db_context
    with db_context.maintenance(), get_db_context() as conn:
        return ensure_loaded(conn, log=log)


def ensure_loaded(conn, log: Callable[[str], None] = print) -> Optional[dict]:
    """Load the pinned file unless its build is already recorded. One loader
    at a time (an advisory lock; a second process skips). None when nothing
    was done."""
    if not VENDORED.exists() or available(conn):
        return None
    got = conn.execute("SELECT pg_try_advisory_lock(?) AS ok", [_LOCK_KEY]).fetchone()
    if not got or not got["ok"]:
        log("  prs_panel_alleles: another process is loading")
        return None
    try:
        return load(conn, VENDORED, log=log)
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(?)", [_LOCK_KEY])
            conn.commit()
        except Exception:  # noqa: BLE001
            pass


def lookup(conn, by_chrom: dict[str, list[int]], out: dict, end: Optional[float] = None) -> None:
    """Add each position's panel alleles to `out[(chrom, pos)]`, in chunks
    of 500 under the parse deadline (as the ClinVar lookup does)."""
    import time
    for chrom, positions in by_chrom.items():
        for i in range(0, len(positions), 500):
            chunk = positions[i:i + 500]
            if end is not None:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError("known-allele lookup ran past the parse deadline")
                conn.execute(f"SET statement_timeout = {max(1, int(left * 1000))}")
            marks = ", ".join("?" for _ in chunk)
            for r in conn.execute(f"SELECT chrom, pos, alleles FROM prs_panel_alleles "
                                  f"WHERE chrom = ? AND pos IN ({marks})", (chrom, *chunk)).fetchall():
                out[(r["chrom"], int(r["pos"]))].update(str(r["alleles"]))
