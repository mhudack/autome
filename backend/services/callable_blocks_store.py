"""Per-user `bgzip` + `tabix`-indexed WGS callable block store on `/data` + R2 (HUD-518).

A real 30x DRAGEN `.genome` bundle's `callable_regions.parquet` (~91M rows)
coalesces to ~23M disjoint reference-block ranges — ~2.5 GB/user in Postgres,
which exhausts small database volumes. Storing the exact same coalesced blocks
as a sorted, `bgzip`-compressed, `tabix`-indexed 1-based TSV (`blocks.tsv.gz` +
`blocks.tsv.gz.tbi`) takes ~180 MB on `/data` + Cloudflare R2 ($0/mo extra) and
answers 500-locus batch lookups in single-digit milliseconds.

Layout & isolation:
  * Local:  `<upload_root>/callable_blocks/<uid-hash>/blocks.tsv.gz{,.tbi}`
  * R2:     `uploads/callable_blocks/<uid-hash>/blocks.tsv.gz{,.tbi}` (via `blob_store`)
  * Tenant isolation: enforces HUD-438 `db_context` principal checks before any
    local/R2 read or hydration so off-Postgres reads cannot bypass `hh_app` RLS.
  * Account deletion: registered in `account_data.plan_files()` so local files
    and R2 objects are erased automatically alongside every other user folder.
  * APOE disclosure: `query_tabix_blocks()` defaults to `hide_apoe=True`
    (fail-closed), dropping both requested loci and returned intervals that
    touch `disclosure.HIDDEN_HULL` (+/- 1000 bp, matching `disclosure.range_sql()`).
"""

from __future__ import annotations

import bisect
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from . import blob_store
from . import db_context
from . import disclosure as DISC
from . import r2_storage
from .bundle_callability import MAX_INT32, SOURCE_BLOCK, _VALID_CHROM_RE

logger = logging.getLogger(__name__)
Log = Callable[[str], None]

BLOCKS_FILENAME = "blocks.tsv.gz"
INDEX_FILENAME = "blocks.tsv.gz.tbi"
_TABIX_QUERY_CHUNK = 2_000
_TABIX_TIMEOUT_S = 30.0
_NEG_CACHE_TTL_S = 60.0

_NEG_LOCK = threading.Lock()
_NEG_MISS: dict[tuple[str, int], float] = {}

_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS: dict[int, threading.Lock] = {}


def _validate_user_id(user_id: int | str) -> int:
    if isinstance(user_id, bool):
        raise ValueError("user_id must be a positive integer")
    try:
        uid = int(user_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("user_id must be a positive integer") from exc
    if uid <= 0:
        raise ValueError("user_id must be a positive integer")
    return uid


def _user_lock(uid: int) -> threading.Lock:
    with _USER_LOCKS_GUARD:
        lk = _USER_LOCKS.get(uid)
        if lk is None:
            lk = threading.Lock()
            _USER_LOCKS[uid] = lk
        return lk


def _assert_tenant_access(uid: int) -> None:
    """Enforce HUD-438 principal isolation on off-Postgres tabix reads/hydrations."""
    if db_context.mode() != "bound":
        return
    p = db_context.current()
    if p is None:
        if db_context.is_strict():
            raise db_context.NoDbContext("callable_blocks_store requires a bound principal")
        return
    if p is db_context.MAINTENANCE:
        return
    if isinstance(p, db_context.Person):
        if p.user_id != uid:
            raise db_context.PrincipalConflict(
                "callable_blocks_store: principal does not match requested user_id"
            )
        return
    if isinstance(p, db_context.CrossUser):
        if p.subject is not None and p.subject != uid:
            raise db_context.PrincipalConflict(
                "callable_blocks_store: cross_user subject does not match requested user_id"
            )
        return
    raise db_context.PrincipalConflict("callable_blocks_store: principal may not access user blocks")


def tabix_available() -> bool:
    """True when both `bgzip` and `tabix` binaries are on PATH."""
    return bool(shutil.which("bgzip") and shutil.which("tabix"))


def user_callable_folder_name(user_id: int | str) -> str:
    """Stable private per-user directory name under `<upload_root>/callable_blocks/`."""
    uid = _validate_user_id(user_id)
    return hashlib.sha256(f"uid:{uid}".encode()).hexdigest()[:16]


def user_callable_dir(user_id: int | str, *, root: Optional[Path] = None) -> Path:
    base = root if root is not None else blob_store.upload_root()
    return base / "callable_blocks" / user_callable_folder_name(user_id)


def user_tabix_paths(user_id: int | str, *, root: Optional[Path] = None) -> tuple[Path, Path]:
    d = user_callable_dir(user_id, root=root)
    return d / BLOCKS_FILENAME, d / INDEX_FILENAME


def _cache_key(uid: int, root: Optional[Path]) -> tuple[str, int]:
    base = root if root is not None else blob_store.upload_root()
    return (str(Path(base).resolve()), uid)


def _clear_neg_cache(uid: int, root: Optional[Path] = None) -> None:
    key = _cache_key(uid, root)
    with _NEG_LOCK:
        _NEG_MISS.pop(key, None)


def _is_safe_path(path: Path, root: Path) -> bool:
    return blob_store._local_rel_inside(path, root) is not None


def _overlaps_apoe(chrom: str, start_pos: int, end_pos: int) -> bool:
    """True when `[start_pos, end_pos]` touches `disclosure.HIDDEN_HULL` (+/- 1000 bp),
    matching `disclosure.range_sql()` including `FAIL_CLOSED_WINDOW`."""
    lo, hi = DISC.HIDDEN_HULL
    return DISC._chrom(chrom) == "chr19" and start_pos <= hi + 1000 and end_pos >= lo - 1000


def _normalize_chrom(chrom: Any) -> str:
    c = str(chrom or "").strip()
    if not c:
        return ""
    return c if c.startswith("chr") else f"chr{c}"


def _ensure_private_parent(dest_dir: Path) -> None:
    cb_root = dest_dir.parent
    cb_root.mkdir(parents=True, exist_ok=True)
    os.chmod(cb_root, 0o700)
    dest_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(dest_dir, 0o700)


def _atomic_copy(src: Path, dest: Path) -> None:
    _ensure_private_parent(dest.parent)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    tmp = Path(tmp_name)
    try:
        os.fchmod(tmp_fd, 0o600)
        with os.fdopen(tmp_fd, "wb") as out_f, open(src, "rb") as in_f:
            shutil.copyfileobj(in_f, out_f, length=1024 * 1024)
            out_f.flush()
            os.fsync(out_f.fileno())
        os.replace(tmp, dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def install_prepared_tabix(
    user_id: int | str,
    gz_src: Path,
    tbi_src: Path,
    *,
    root: Optional[Path] = None,
    log: Optional[Log] = None,
) -> tuple[Path, Path]:
    """Atomically install prepared `blocks.tsv.gz` + `.tbi` for `user_id` and
    publish both to `autome-uploads` R2 when configured."""
    uid = _validate_user_id(user_id)
    base = root if root is not None else blob_store.upload_root()
    gz_dest, tbi_dest = user_tabix_paths(uid, root=base)
    if not (_is_safe_path(gz_dest, base) and _is_safe_path(tbi_dest, base)):
        raise ValueError("unsafe callable_blocks destination path")

    with _user_lock(uid):
        _atomic_copy(gz_src, gz_dest)
        _atomic_copy(tbi_src, tbi_dest)
        try:
            os.utime(tbi_dest, None)
        except OSError:
            pass
        _clear_neg_cache(uid, base)

        # Mirror to R2 (best-effort when configured; local copy already serves).
        # On ANY upload error (including first-file failure on a replacement),
        # purge the R2 prefix so R2 never holds a torn pair or superseded blocks.
        if r2_storage.is_uploads_configured():
            cfg = r2_storage.load_uploads_config()
            if cfg is not None:
                try:
                    for local_p in (gz_dest, tbi_dest):
                        key = blob_store.upload_key_for_path(local_p, root=base)
                        if key:
                            r2_storage.upload_file(
                                key, local_p, content_type="application/octet-stream", cfg=cfg,
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("callable_blocks: R2 publish failed (%s)", type(exc).__name__)
                    if log:
                        log(f"warning: callable blocks R2 upload failed ({type(exc).__name__})")
                    try:
                        blob_store.delete_upload_prefix(gz_dest.parent, root=base)
                    except Exception:  # noqa: BLE001
                        pass

    if log:
        mb = gz_dest.stat().st_size / 1_000_000
        log(f"callable blocks indexed: {mb:.1f} MB bgzip+tabix")
    return gz_dest, tbi_dest


def delete_tabix_blocks(
    user_id: int | str,
    *,
    root: Optional[Path] = None,
    delete_r2: bool = True,
) -> bool:
    """Remove R2 (first) and local tabix callable blocks for `user_id`.

    Returns `True` when both R2 (if configured and requested) and local cleanup
    succeeded cleanly, `False` if any R2 key failed to delete."""
    uid = _validate_user_id(user_id)
    base = root if root is not None else blob_store.upload_root()
    d = user_callable_dir(uid, root=base)
    ok = True

    with _user_lock(uid):
        _clear_neg_cache(uid, base)
        if delete_r2 and _is_safe_path(d, base) and r2_storage.is_uploads_configured():
            try:
                res = blob_store.delete_upload_prefix(d, root=base)
                if isinstance(res, tuple) and len(res) == 2 and res[1]:
                    ok = False
                    logger.error(
                        "callable_blocks: R2 delete failed for %d key(s)", len(res[1]),
                    )
            except Exception as exc:  # noqa: BLE001
                ok = False
                logger.error("callable_blocks: R2 delete failed (%s)", type(exc).__name__)

        if _is_safe_path(d, base):
            if d.exists():
                try:
                    shutil.rmtree(d)
                except OSError:
                    ok = False
                    for p in user_tabix_paths(uid, root=base):
                        if _is_safe_path(p, base):
                            try:
                                p.unlink(missing_ok=True)
                            except OSError:
                                pass
    return ok


def _hydrate_from_r2(uid: int, base: Path) -> str:
    """Download `blocks.tsv.gz{,.tbi}` from R2.

    Returns `"ok"` on success, `"not_found"` when R2 is unconfigured or either
    object is confirmed absent (404), or `"error"` on transient failure so
    transient hiccups do not poison `_NEG_MISS`."""
    if not r2_storage.is_uploads_configured():
        return "not_found"
    cfg = r2_storage.load_uploads_config()
    if cfg is None:
        return "not_found"
    gz_dest, tbi_dest = user_tabix_paths(uid, root=base)
    if not (_is_safe_path(gz_dest, base) and _is_safe_path(tbi_dest, base)):
        return "not_found"
    gz_key = blob_store.upload_key_for_path(gz_dest, root=base)
    tbi_key = blob_store.upload_key_for_path(tbi_dest, root=base)
    if not gz_key or not tbi_key:
        return "not_found"

    # Do not pre-create `gz_dest.parent` before confirming HTTP 200 so non-tabix
    # users do not accumulate empty directories on R2 404.
    tmp_gz = gz_dest.parent / f".hydrate.{os.getpid()}.{threading.get_ident()}.tsv.gz"
    tmp_tbi = gz_dest.parent / f".hydrate.{os.getpid()}.{threading.get_ident()}.tsv.gz.tbi"
    try:
        if not r2_storage.download_file(gz_key, tmp_gz, cfg=cfg, mode=0o600):
            return "not_found"
        if not r2_storage.download_file(tbi_key, tmp_tbi, cfg=cfg, mode=0o600):
            return "not_found"
        _ensure_private_parent(gz_dest.parent)
        os.replace(tmp_gz, gz_dest)
        os.replace(tmp_tbi, tbi_dest)
        try:
            os.utime(tbi_dest, None)
        except OSError:
            pass
        return "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("callable_blocks: R2 hydrate failed (%s)", type(exc).__name__)
        return "error"
    finally:
        tmp_gz.unlink(missing_ok=True)
        tmp_tbi.unlink(missing_ok=True)
        # If `.tbi` missed after `.gz` created the dir, remove empty dir cleanly.
        if gz_dest.parent.is_dir() and not gz_dest.exists() and not tbi_dest.exists():
            try:
                gz_dest.parent.rmdir()
            except OSError:
                pass


def ensure_local_tabix(user_id: int | str, *, root: Optional[Path] = None) -> Optional[Path]:
    """Return local `blocks.tsv.gz` path when both `.gz` and `.tbi` exist
    (hydrating from R2 on local miss), else `None`."""
    uid = _validate_user_id(user_id)
    _assert_tenant_access(uid)
    if not tabix_available():
        return None
    base = root if root is not None else blob_store.upload_root()
    gz_dest, tbi_dest = user_tabix_paths(uid, root=base)
    if not (_is_safe_path(gz_dest, base) and _is_safe_path(tbi_dest, base)):
        return None
    if gz_dest.is_file() and tbi_dest.is_file():
        return gz_dest

    ck = _cache_key(uid, base)
    now = time.monotonic()
    with _NEG_LOCK:
        exp = _NEG_MISS.get(ck)
        if exp is not None and now < exp:
            return None

    with _user_lock(uid):
        # Re-check after acquiring per-user lock to prevent concurrent R2
        # hydration stampedes.
        if gz_dest.is_file() and tbi_dest.is_file():
            return gz_dest
        with _NEG_LOCK:
            exp = _NEG_MISS.get(ck)
            if exp is not None and time.monotonic() < exp:
                return None
        status = _hydrate_from_r2(uid, base)
        if status == "ok":
            _clear_neg_cache(uid, base)
            return gz_dest
        if status == "not_found":
            now2 = time.monotonic()
            with _NEG_LOCK:
                if len(_NEG_MISS) >= 1024:
                    expired = [k for k, v in _NEG_MISS.items() if v <= now2]
                    for k in expired:
                        _NEG_MISS.pop(k, None)
                    if len(_NEG_MISS) >= 1024:
                        _NEG_MISS.clear()
                _NEG_MISS[ck] = now2 + _NEG_CACHE_TTL_S
    return None


def has_tabix_blocks(user_id: int | str, *, root: Optional[Path] = None) -> bool:
    return ensure_local_tabix(user_id, root=root) is not None


def query_tabix_blocks(
    user_id: int | str,
    loci: Iterable[tuple[str, int]],
    *,
    hide_apoe: bool = True,
    root: Optional[Path] = None,
) -> dict[tuple[str, int], dict[str, Any]]:
    """Query coalesced callable blocks for `loci` from `user_id`'s tabix index.

    Returns `{(chrom, pos): block_dict}` matching `site_calls.fetch_blocks()`.
    Defaults to `hide_apoe=True` (fail-closed) so APOE intervals are never
    returned unless the caller explicitly verified APOE disclosure is `show`.
    """
    gz_path = ensure_local_tabix(user_id, root=root)
    if gz_path is None:
        return {}
    tabix_bin = shutil.which("tabix")
    if not tabix_bin:
        return {}

    cleaned: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for raw_c, raw_p in loci:
        c = _normalize_chrom(raw_c)
        if not c or not _VALID_CHROM_RE.match(c):
            continue
        try:
            p = int(raw_p)
        except (TypeError, ValueError):
            continue
        if not (1 <= p <= MAX_INT32):
            continue
        if hide_apoe and (DISC.position_hidden(c, p) or _overlaps_apoe(c, p, p)):
            continue
        key = (c, p)
        if key not in seen:
            seen.add(key)
            cleaned.append(key)

    if not cleaned:
        return {}

    cleaned.sort()
    by_chrom_pos: dict[str, list[int]] = {}
    for c, p in cleaned:
        by_chrom_pos.setdefault(c, []).append(p)

    out: dict[tuple[str, int], dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="tabix_q_") as tmpdir:
        # Must NOT end in `.bed`: `tabix -R` treats `.bed` as 0-based half-open
        # `[start, end)` and `.tsv` as 1-based inclusive `[start, end]`.
        reg_path = Path(tmpdir) / "regions.tsv"
        for i in range(0, len(cleaned), _TABIX_QUERY_CHUNK):
            chunk = cleaned[i:i + _TABIX_QUERY_CHUNK]
            reg_path.write_text(
                "".join(f"{c}\t{p}\t{p}\n" for c, p in chunk),
                encoding="utf-8",
            )
            try:
                proc = subprocess.run(
                    [tabix_bin, "-R", str(reg_path), str(gz_path)],
                    capture_output=True,
                    text=True,
                    timeout=_TABIX_TIMEOUT_S,
                    check=False,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                logger.warning("callable_blocks: tabix query failed (%s)", type(exc).__name__)
                continue
            if proc.returncode != 0:
                logger.warning("callable_blocks: tabix query exited %d", proc.returncode)
                continue
            for line in proc.stdout.splitlines():
                if not line:
                    continue
                parts = line.split("\t")
                if len(parts) < 7:
                    continue
                chrom = parts[0]
                try:
                    start_pos = int(parts[1])
                    end_pos = int(parts[2])
                    min_depth = int(parts[3]) if parts[3] != "" else None
                    gq = int(parts[4]) if parts[4] not in ("", "\\N") else None
                except ValueError:
                    continue
                if hide_apoe and _overlaps_apoe(chrom, start_pos, end_pos):
                    continue
                call_status = parts[5]
                filt = parts[6]
                source = parts[7] if len(parts) > 7 and parts[7] else SOURCE_BLOCK
                positions = by_chrom_pos.get(chrom)
                if not positions:
                    continue
                lo = bisect.bisect_left(positions, start_pos)
                hi = bisect.bisect_right(positions, end_pos)
                for idx in range(lo, hi):
                    pos = positions[idx]
                    out[(chrom, pos)] = {
                        "chrom": chrom,
                        "pos": pos,
                        "depth": min_depth,
                        "call_status": call_status,
                        "gq": gq,
                        "filter": filt,
                        "source": source,
                        "block_start": start_pos,
                        "block_end": end_pos,
                    }
    return out
