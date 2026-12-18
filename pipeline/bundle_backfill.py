"""Backfill a bundle's callability for a genome already loaded (HUD-321).

Bundles imported before HUD-321 left `user_locus_depth` empty: the importer
read only the calls. A full re-import fixes that, but it replaces 5M rows
and restarts the insights. This writes only what was dropped: the gVCF
block verdicts at the asserted sites, the source profile, and (opt-in) the
call quality of the calls that need it.

Three steps, so the 800 MB `callable_regions.parquet` never has to reach
the server:

    # 1. on the server: the asserted sites, with deletion spans
    python3 -m pipeline.cli bundle-depth export-sites --out sites.tsv.gz
    # 2. where the bundle is (no database): verdicts at those sites
    python3 -m pipeline.cli bundle-depth extract BUNDLE --sites sites.tsv.gz --out-dir out/
    # 3. on the server: store them, then recompute APOE, PharmCAT depth, WGS stages
    python3 -m pipeline.cli bundle-depth load --user-id N --dir out/ [--with-quality]

`extract` also writes provenance.json (the manifest's digest, generated_at,
the declared variant count, the archive's sha256), and `load` refuses unless
it matches the person's latest genome_bundles row. There is no override.
Directories are created owner-only, and one others can read is refused.

Or, where the bundle and the database are both reachable, `bundle-depth run
--user-id N BUNDLE`. Nothing here starts an insights run.

The files in `out/` hold a person's genotype-derived data (depth and
call status per site; with --with-quality, call quality per variant):
treat them like the bundle, and delete them once loaded.
"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

Log = Callable[[str], None]

DEPTH_FILE = "depth.tsv.gz"
QUALITY_FILE = "quality.tsv.gz"
PROFILE_FILE = "source_profile.json"
PROVENANCE_FILE = "provenance.json"


class ProvenanceMismatch(RuntimeError):
    """The extract directory is not from the bundle the person's genome was
    loaded from. There is no override: the remedy is a re-import."""


def _private_dir(path: Path) -> None:
    """Create `path` owner-only, or accept it if it already is; refuse one
    that group or others can read (its files are genotype-derived)."""
    import os
    import stat
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise PermissionError(f"{path} is readable by group or others (mode {mode:o}); "
                                  "use a new directory or chmod 700 it")
        return
    path.mkdir(parents=True, mode=0o700)
    os.chmod(path, 0o700)       # mkdir's mode is masked by the umask


def _private_file(path: Path) -> None:
    import os
    os.chmod(path, 0o600)

# Per-variant quality worth writing: anything the call-quality gate reads
# as other than a plain high-confidence observed call. Everything else is
# left NULL, which the gate reads the same way; writing all 5M rows would
# rewrite the person's whole variants table for nothing (Sep 26 2026).
AB_HET = (0.25, 0.75)
AB_HOM_MIN = 0.90


def _open(path: Path, mode: str = "rt"):
    return gzip.open(path, mode) if str(path).endswith(".gz") else open(path, mode)


# ---------------------------------------------------------------- sites --

def bundle_provenance(bundle, archive_path: Optional[Path] = None) -> dict:
    """What ties an extract to one import: the manifest's digest (as the
    importer stored it in genome_bundles.manifest), when it was generated,
    the declared variant count, and the archive's sha256 for a file."""
    from backend.services.genome_bundle import manifest_digest, sha256_of
    declared = ((bundle.manifest.get("files") or {}).get("variants.parquet") or {}).get("rows")
    return {"manifest_sha256": manifest_digest(bundle.manifest),
            "generated_at": bundle.manifest.get("generated_at"),
            "variant_count": declared,
            "archive_sha256": sha256_of(archive_path) if archive_path and archive_path.is_file() else None}


def check_provenance(cur, uid: int, prov: dict) -> dict:
    """Refuse unless `prov` matches the person's latest genome_bundles row."""
    from backend.services.genome_bundle import manifest_digest
    cur.execute("SELECT manifest, sha256 FROM genome_bundles WHERE user_id = %s "
                "ORDER BY imported_at DESC, id DESC LIMIT 1", (uid,))
    row = cur.fetchone()
    if not row:
        raise ProvenanceMismatch(f"user {uid} has no imported bundle to backfill")
    manifest = row[0] if isinstance(row[0], dict) else json.loads(row[0] or "{}")
    if manifest_digest(manifest) != prov.get("manifest_sha256"):
        raise ProvenanceMismatch(f"this extract is from a different bundle than user {uid}'s latest import "
                                 "(manifest differs)")
    if row[1] and prov.get("archive_sha256") and row[1] != prov["archive_sha256"]:
        raise ProvenanceMismatch(f"this extract's archive is not the one user {uid}'s genome was imported from")
    return {"manifest_sha256": prov["manifest_sha256"], "generated_at": prov.get("generated_at")}


def write_sites(sites: Iterable[tuple[str, int, int]], out: Path) -> int:
    n = 0
    with _open(out, "wt") as f:
        f.write("#chrom\tpos\tspan\n")
        for chrom, pos, span in sites:
            f.write(f"{chrom}\t{int(pos)}\t{int(span)}\n")
            n += 1
    return n


def read_sites(path: Path) -> list[tuple[str, int, int]]:
    out = []
    with _open(path, "rt") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            c = line.rstrip("\n").split("\t")
            out.append((c[0], int(c[1]), int(c[2]) if len(c) > 2 and c[2] else 1))
    return out


# -------------------------------------------------------------- extract --

def needs_quality(confidence, origin, zygosity, ab) -> bool:
    """Whether a call's quality differs from the gate's default reading."""
    if (confidence or "high") != "high" or (origin or "observed") != "observed":
        return True
    if ab is None:
        return False
    if zygosity == "heterozygous":
        return not (AB_HET[0] <= ab <= AB_HET[1])
    if zygosity == "homozygous_alt":
        return ab < AB_HOM_MIN
    return False


def iter_quality_lines(bundle) -> Iterator[str]:
    """chrom, pos, ref, alt, call_confidence, call_origin, allele_balance for
    the calls `needs_quality` keeps, from the bundle's variants.parquet,
    parsed exactly as the importer parses them (its own COPY lines)."""
    from backend.services.genome_bundle import COPY_COLUMNS, iter_copy_lines
    ix = {c: i for i, c in enumerate(COPY_COLUMNS)}

    def val(f, name):
        v = f[ix[name]]
        return None if v == "\\N" else v

    for lines in iter_copy_lines(bundle, "0"):
        for line in lines:
            f = line.split("\t")
            ab = val(f, "allele_balance")
            if needs_quality(val(f, "call_confidence"), val(f, "call_origin"), f[ix["zygosity"]],
                             float(ab) if ab is not None else None):
                yield "\t".join(f[ix[c]] for c in ("chrom", "pos", "ref", "alt", "call_confidence",
                                                    "call_origin", "allele_balance"))


def extract(bundle_path: Path, sites: list[tuple[str, int, int]], out_dir: Path, *,
            quality: bool = True, verify_hashes: bool = True, log: Log = print) -> dict:
    """Read a bundle (directory or archive) and write the depth verdicts,
    the quality lines and the source profile into `out_dir`. No database."""
    from backend.services.bundle_callability import bundle_site_depths
    from backend.services.genome_bundle import load_bundle, open_bundle

    _private_dir(out_dir)
    opened = open_bundle(bundle_path)
    try:
        bundle = load_bundle(opened.root, verify_hashes=verify_hashes)
        for w in bundle.warnings:
            log(f"warning: {w}")
        counts = {"sites": len(sites), "hom_ref": 0, "no_call": 0, "quality_rows": 0}
        prov = bundle_provenance(bundle, Path(bundle_path))
        (out_dir / PROVENANCE_FILE).write_text(json.dumps(prov))
        _private_file(out_dir / PROVENANCE_FILE)
        with _open(out_dir / DEPTH_FILE, "wt") as f:
            for r in bundle_site_depths(bundle.root, sites, log=log, warnings=bundle.warnings):
                f.write("\t".join((r.chrom, str(r.pos), str(r.depth), r.source, r.call_status,
                                   str(r.gq) if r.gq is not None else "\\N", r.filter)) + "\n")
                counts[r.call_status] += 1
        _private_file(out_dir / DEPTH_FILE)
        if quality:
            with _open(out_dir / QUALITY_FILE, "wt") as f:
                for line in iter_quality_lines(bundle):
                    f.write(line + "\n")
                    counts["quality_rows"] += 1
            _private_file(out_dir / QUALITY_FILE)
        profile = bundle.source_profile()      # allowlisted: no sample or accession ids
        if profile is not None:
            (out_dir / PROFILE_FILE).write_text(json.dumps(profile))
            _private_file(out_dir / PROFILE_FILE)
        counts["source_profile"] = profile is not None
        log(f"extracted: {counts}")
        return counts
    finally:
        opened.cleanup()


# ----------------------------------------------------------------- load --

def load(user_id: int, in_dir: Path, *, with_quality: bool = False, dry_run: bool = False,
         log: Log = print) -> dict:
    """Store an `extract` directory for one person, under the import lock,
    in one transaction; then recompute what reads depth. No insights run."""
    from psycopg2.extras import Json

    from backend.database import get_db_connection, get_raw_connection, return_raw_connection
    from backend.services.genome_bundle import write_bundle_depth
    from backend.services.genome_store import WGS_KINDS, acquire_import_lock

    from backend.services.genome_bundle import filter_source_profile

    uid = int(user_id)
    depth_in = in_dir / DEPTH_FILE
    if not depth_in.is_file():
        raise FileNotFoundError(f"{depth_in} not found; run bundle-depth extract first")
    prov_in = in_dir / PROVENANCE_FILE
    if not prov_in.is_file():
        raise ProvenanceMismatch(f"{prov_in} not found; run bundle-depth extract again")
    prov = json.loads(prov_in.read_text())
    work = in_dir / ".load"
    if work.exists():
        shutil.rmtree(work)
    _private_dir(work)
    copy_path = work / "depth.copy"
    n_lines = 0
    with _open(depth_in, "rt") as src, open(copy_path, "w") as dst:
        for line in src:
            if line.strip():
                dst.write(f"{uid}\t{line.rstrip(chr(10))}\n")
                n_lines += 1
    quality_in = in_dir / QUALITY_FILE
    profile_in = in_dir / PROFILE_FILE
    out: dict = {"user_id": uid, "depth_lines": n_lines}

    raw = get_raw_connection()
    cur = raw.cursor()
    try:
        cur.execute("SELECT kind FROM genome_sources WHERE user_id = %s AND is_primary", (uid,))
        row = cur.fetchone()
        if not row or row[0] not in WGS_KINDS:
            raise RuntimeError(f"user {uid}'s primary genome is {row[0] if row else 'missing'}; "
                               "block depth belongs to a whole-genome bundle")
        out["primary_kind"] = row[0]
        if dry_run:
            out["provenance"] = check_provenance(cur, uid, prov)
            log(f"dry run: would write {n_lines:,} site depths for user {uid}")
            return out
        # Checked under the lock, so a re-import can't land between the check
        # and the write and leave this depth on a newer bundle.
        acquire_import_lock(cur, uid)
        out["provenance"] = check_provenance(cur, uid, prov)
        out["depth_rows"] = write_bundle_depth(cur, uid, copy_path)
        if with_quality and quality_in.is_file():
            out["quality_rows"] = _write_quality(cur, uid, quality_in)
        if profile_in.is_file():
            cur.execute("""
                UPDATE genome_bundles SET source_profile = %s
                WHERE id = (SELECT id FROM genome_bundles WHERE user_id = %s ORDER BY imported_at DESC LIMIT 1)
            """, (Json(filter_source_profile(json.loads(profile_in.read_text()))), uid))
            out["source_profile"] = cur.rowcount == 1
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        return_raw_connection(raw)
        shutil.rmtree(work, ignore_errors=True)
    log(f"stored: {out}")

    from pipeline.depth import after_depth_loaded
    conn = get_db_connection()
    try:
        out["after"] = after_depth_loaded(conn, uid, log=log)
    finally:
        conn.close()
    return out


def _write_quality(cur, uid: int, path: Path) -> int:
    cur.execute("CREATE TEMP TABLE IF NOT EXISTS _incoming_quality (chrom TEXT, pos INTEGER, ref TEXT, alt TEXT, "
                "call_confidence TEXT, call_origin TEXT, allele_balance REAL) ON COMMIT DROP")
    cur.execute("TRUNCATE _incoming_quality")
    with _open(path, "rt") as f:
        cur.copy_from(f, "_incoming_quality", null="\\N")
    cur.execute("""
        UPDATE variants v SET call_confidence = q.call_confidence, call_origin = q.call_origin,
                              allele_balance = q.allele_balance
        FROM _incoming_quality q
        WHERE v.user_id = %s AND v.chrom = q.chrom AND v.pos = q.pos AND v.ref = q.ref AND v.alt = q.alt
          AND (v.call_confidence IS DISTINCT FROM q.call_confidence
               OR v.call_origin IS DISTINCT FROM q.call_origin
               OR v.allele_balance IS DISTINCT FROM q.allele_balance)
    """, (uid,))
    return cur.rowcount
