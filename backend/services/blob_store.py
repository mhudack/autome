"""Unified R2 + local-disk storage layer for `/data` uploads, genome outputs,
and bioinformatics reference caches (HUD-508).

Design:
  * Private user files live in `autome-uploads` (`R2_UPLOADS_BUCKET`) under
    deterministic keys matching the relative path under `/data/uploads`:
      - `uploads/<user_hash>/progress_photos/<uuid>.<ext>`
      - `uploads/<user_hash>/food_photos/<uuid>.<ext>`
      - `uploads/<user_hash>/supplement_images/<hash>.<ext>`
      - `uploads/<user_hash>/support/<uuid>.<ext>`
      - `uploads/<user_hash>/medical_documents/<uuid>.pdf`
      - `uploads/<user_hash>/imaging/<study_id>/<series>/<instance>`
      - `uploads/<user_hash>/imaging/reports/report_<study_id>.pdf`
      - `uploads/<user_hash>/exports/<export_id>.zip`
      - `uploads/wiki-images/<sha256>.<ext>`
      - `genome/<relpath>` and `pgsc_results/<relpath>`
  * Public bioinformatics reference caches & tools live in a separate bucket
    `autome-reference` (`R2_REFERENCE_BUCKET`) with separate credentials so
    reference credentials can never access user PII:
      - `cache/<relpath>` (e.g. `cache/reference/hg38.fa.bgz`, ClinVar, GWAS)
      - `tools/<relpath>` (e.g. `tools/pharmcat-3.4.0-all.jar`)
  * Zero-downtime dual-read: when `autome-uploads` is configured, writes go
    directly to R2 and reads check R2 first with transparent fallback to local
    disk for files not yet backfilled. When R2 is unconfigured (local dev and
    unit tests), everything uses local disk unchanged.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import Callable, Optional
from urllib.parse import quote

from . import r2_storage

logger = logging.getLogger(__name__)

_LEGACY_UPLOAD_ROOT = PurePosixPath("/data/uploads")


def upload_root() -> Path:
    """Match account_data.upload_root() and router UPLOAD_DIR conventions."""
    env = os.getenv("UPLOAD_DIR")
    if env:
        return Path(env)
    data = Path("/data")
    if data.exists() and os.access(data, os.W_OK):
        return Path("/data/uploads")
    return Path("./data/uploads")


def wiki_images_dir() -> Path:
    """Match account_data.wiki_images_dir()."""
    env = os.getenv("WIKI_IMAGES_DIR")
    if env:
        return Path(env).resolve()
    root = Path(os.getenv("UPLOAD_DIR", "/data/uploads"))
    if root.is_dir():
        return (root / "wiki-images").resolve()
    return (Path(__file__).resolve().parents[2] / "data" / "wiki-images").resolve()


def _clean_rel_parts(parts: tuple[str, ...]) -> Optional[str]:
    if not parts:
        return None
    clean: list[str] = []
    for seg in parts:
        if not seg or seg in (".", "..") or "\x00" in seg or "\\" in seg or "/" in seg:
            return None
        clean.append(seg)
    return "/".join(clean)


def _is_symlink_anywhere(path: Path, root: Path) -> bool:
    """True if `path` or any ancestor strictly below `root` is a symlink.

    Checking `cur == root` before `cur.is_symlink()` allows `root` itself to
    be a symlinked directory (e.g. macOS `/var` -> `/private/var`) while still
    rejecting any symlink placed inside `root` — even when the leaf does not
    exist yet.
    """
    try:
        abs_root = Path(os.path.abspath(str(root)))
        resolved_root = root.resolve()
        cur = Path(os.path.abspath(str(path)))
        while True:
            if cur == abs_root or cur == resolved_root:
                return False
            if cur.is_symlink():
                return True
            if cur.exists() and cur.resolve() == resolved_root:
                return False
            parent = cur.parent
            if parent == cur:
                return False
            cur = parent
    except OSError:
        return True


def _local_rel_inside(path: Path, root: Path) -> Optional[str]:
    """Return clean POSIX relative path if `path` is strictly inside `root`."""
    raw = str(path)
    if "\x00" in raw or "\\" in raw:
        return None
    # Reject explicit `..` components even if they would lexically stay inside root.
    if ".." in path.parts:
        return None
    # Always walk ancestors for symlinks — even for non-existent leaves under a
    # symlinked directory inside `root`.
    if _is_symlink_anywhere(path, root):
        return None
    try:
        resolved_root = root.resolve()
        resolved = path.resolve()
        rel = resolved.relative_to(resolved_root)
    except (ValueError, OSError):
        return None
    return _clean_rel_parts(rel.parts)


def _normalize_candidate_path(path_or_str: str | Path, root: Path) -> Path:
    """Normalize a path without doubling a relative `root` (e.g. `./data/uploads`).

    If `path_or_str` is relative, resolve it relative to CWD first so paths built
    by routers from relative `UPLOAD_DIR = Path("./data/uploads")` (such as
    `"data/uploads/<hash>/photo.jpg"`) stay inside `root.resolve()` instead of
    becoming `"data/uploads/data/uploads/<hash>/photo.jpg"`. Arbitrary relative
    paths outside `root` (like `"secret.txt"`) remain outside `root` and fail
    containment checks.
    """
    p = Path(path_or_str)
    if p.is_absolute():
        return p
    return Path(os.path.abspath(str(p)))


def upload_rel_for_path(
    path_or_str: str | Path,
    *,
    root: Optional[Path] = None,
    allow_legacy_data_prefix: Optional[bool] = None,
) -> Optional[str]:
    """Return the clean relative path under the upload root, or None if unsafe/outside.

    When `allow_legacy_data_prefix` is True (default: when `autome-uploads` R2
    is configured), also accepts clean `/data/uploads/<rel>` paths stored in
    Postgres from Fly even if `UPLOAD_DIR` points elsewhere on a container.
    """
    if not path_or_str:
        return None
    raw = str(path_or_str)
    if "\x00" in raw or "\\" in raw:
        return None
    base = root if root is not None else upload_root()
    p = _normalize_candidate_path(raw, base)
    rel = _local_rel_inside(p, base)
    if rel is not None:
        return rel

    if allow_legacy_data_prefix is None:
        allow_legacy_data_prefix = r2_storage.is_uploads_configured()
    if allow_legacy_data_prefix and raw.startswith("/data/uploads/"):
        posix = PurePosixPath(raw)
        if ".." in posix.parts:
            return None
        try:
            rel_parts = posix.relative_to(_LEGACY_UPLOAD_ROOT).parts
        except ValueError:
            return None
        return _clean_rel_parts(rel_parts)
    return None


def upload_key_for_path(
    path_or_str: str | Path,
    *,
    root: Optional[Path] = None,
    allow_legacy_data_prefix: Optional[bool] = None,
) -> Optional[str]:
    """Map an upload path to its R2 object key (`uploads/<rel>`), or None if invalid."""
    rel = upload_rel_for_path(
        path_or_str,
        root=root,
        allow_legacy_data_prefix=allow_legacy_data_prefix,
    )
    if rel is None:
        return None
    return f"uploads/{rel}"


def wiki_image_key(filename: str) -> Optional[str]:
    """Map a validated wiki image filename to its R2 key (`uploads/wiki-images/<name>`)."""
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or "\x00" in filename
        or filename.startswith(".")
    ):
        return None
    return f"uploads/wiki-images/{filename}"


def _resolve_local_file(path_or_str: str | Path, *, root: Optional[Path] = None) -> Optional[Path]:
    """Return a resolved local file Path strictly inside `root`, else None."""
    if not path_or_str:
        return None
    raw = str(path_or_str)
    if "\x00" in raw or "\\" in raw:
        return None
    base = root if root is not None else upload_root()
    p = _normalize_candidate_path(raw, base)
    if _local_rel_inside(p, base) is None:
        return None
    if p.is_symlink() or not p.is_file():
        return None
    return p.resolve()


def _atomic_write_local(dest: Path, data: bytes, *, mode: Optional[int] = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode if mode is not None else 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _guess_mime(path_or_str: str | Path, fallback: str = "application/octet-stream") -> str:
    guessed, _ = mimetypes.guess_type(str(path_or_str))
    return guessed or fallback


def _safe_disposition_filename(filename: str) -> str:
    raw = os.path.basename(str(filename).replace("\\", "/")).strip()
    clean = "".join(ch for ch in raw if 32 <= ord(ch) < 127 and ch not in ('"', "\\", ";"))
    clean = clean[:120].strip()
    if not clean or clean.startswith("."):
        ext = clean if (clean.startswith(".") and len(clean) > 1 and "." not in clean[1:]) else Path(clean).suffix
        return f"download{ext}"
    return clean


def _content_disposition_attachment(filename: str) -> str:
    raw = os.path.basename(str(filename).replace("\\", "/")).strip()
    raw = "".join(ch for ch in raw if ch >= " " and ch != "\x7f" and ch not in ('"', "\\", ";"))[:120]
    ascii_name = _safe_disposition_filename(raw)
    if raw and raw != ascii_name:
        encoded = quote(raw, safe="")
        return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'
    return f'attachment; filename="{ascii_name}"'


# ─── Upload bucket read / write / stream / delete ─────────────────────


def put_upload_bytes(
    path_or_str: str | Path,
    data: bytes,
    *,
    content_type: Optional[str] = None,
    mode: Optional[int] = None,
    root: Optional[Path] = None,
) -> str:
    """Store user upload bytes in R2 when configured, else atomically on local disk."""
    raw = str(path_or_str)
    if "\x00" in raw or ".." in Path(raw).parts:
        raise ValueError("Refusing to write unsafe upload path")
    ctype = content_type or _guess_mime(path_or_str)
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        key = upload_key_for_path(path_or_str, root=root)
        if key is None:
            raise ValueError("Refusing to write upload outside upload root")
        r2_storage.put_object(key, data, content_type=ctype, cfg=cfg)
        return str(path_or_str)
    dest = Path(path_or_str)
    base = root if root is not None else upload_root()
    if dest.is_symlink() or dest.parent.is_symlink() or _is_symlink_anywhere(dest, base):
        raise ValueError("Refusing to write through symlink")
    _atomic_write_local(dest, data, mode=mode)
    return str(path_or_str)


def put_upload_file(
    dest_path: str | Path,
    local_src: str | Path,
    *,
    content_type: Optional[str] = None,
    mode: Optional[int] = None,
    remove_src_on_r2: bool = True,
    root: Optional[Path] = None,
) -> str:
    """Store a local file into R2 (when configured) or move it into `dest_path`."""
    raw = str(dest_path)
    if "\x00" in raw or ".." in Path(raw).parts:
        raise ValueError("Refusing to write unsafe upload path")
    src = Path(local_src)
    ctype = content_type or _guess_mime(dest_path)
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        key = upload_key_for_path(dest_path, root=root)
        if key is None:
            raise ValueError("Refusing to write upload outside upload root")
        r2_storage.upload_file(key, src, content_type=ctype, cfg=cfg)
        if remove_src_on_r2:
            try:
                src.unlink(missing_ok=True)
            except OSError:
                pass
        return str(dest_path)
    dest = Path(dest_path)
    base = root if root is not None else upload_root()
    if dest.is_symlink() or dest.parent.is_symlink() or _is_symlink_anywhere(dest, base):
        raise ValueError("Refusing to write through symlink")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        shutil.move(str(src), str(dest))
    if mode is not None:
        os.chmod(dest, mode)
    return str(dest_path)


def put_wiki_image_bytes(
    filename: str,
    data: bytes,
    *,
    content_type: str,
    local_dir: Optional[Path] = None,
) -> None:
    """Write a content-addressed wiki image to R2 when configured, else `local_dir`."""
    key = wiki_image_key(filename)
    if key is None:
        raise ValueError("Invalid wiki image filename")
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        # Content-addressed: skip redundant PUT if object already exists.
        if r2_storage.head_object(key, cfg=cfg) is None:
            r2_storage.put_object(key, data, content_type=content_type, cfg=cfg)
        return
    base = local_dir if local_dir is not None else wiki_images_dir()
    base.mkdir(parents=True, exist_ok=True)
    target = base / filename
    if not target.exists():
        _atomic_write_local(target, data)


def read_wiki_image_bytes(
    filename: str,
    *,
    local_dir: Optional[Path] = None,
    max_bytes: Optional[int] = None,
) -> Optional[tuple[bytes, str]]:
    """Read a wiki image from R2 (first) or local disk fallback."""
    key = wiki_image_key(filename)
    if key is None:
        return None
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        res = r2_storage.get_object(key, cfg=cfg, max_bytes=max_bytes)
        if res is not None:
            return res
    base = (local_dir if local_dir is not None else wiki_images_dir()).resolve()
    raw = base / filename
    if raw.is_symlink():
        return None
    resolved = raw.resolve()
    if resolved.parent != base or not resolved.is_file():
        return None
    if max_bytes is not None and resolved.stat().st_size > max_bytes:
        raise ValueError(f"Wiki image exceeds max_bytes ({max_bytes})")
    return resolved.read_bytes(), _guess_mime(filename)


def read_upload_bytes(
    path_or_str: str | Path,
    *,
    max_bytes: Optional[int] = None,
    root: Optional[Path] = None,
) -> Optional[tuple[bytes, str]]:
    """Read an upload's bytes (R2 first when configured, then local fallback)."""
    key = upload_key_for_path(path_or_str, root=root)
    if key is None:
        return None
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        res = r2_storage.get_object(key, cfg=cfg, max_bytes=max_bytes)
        if res is not None:
            return res
    local = _resolve_local_file(path_or_str, root=root)
    if local is None:
        return None
    if max_bytes is not None and local.stat().st_size > max_bytes:
        raise ValueError(f"Upload exceeds max_bytes ({max_bytes})")
    return local.read_bytes(), _guess_mime(local)


def upload_exists(
    path_or_str: str | Path,
    *,
    root: Optional[Path] = None,
) -> bool:
    """True if the upload exists in R2 (when configured) or on local disk."""
    key = upload_key_for_path(path_or_str, root=root)
    if key is None:
        return False
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        if r2_storage.head_object(key, cfg=cfg) is not None:
            return True
    return _resolve_local_file(path_or_str, root=root) is not None


def upload_size(
    path_or_str: str | Path,
    *,
    root: Optional[Path] = None,
) -> Optional[int]:
    """Return byte size of an upload (R2 first, local fallback), or None if absent."""
    key = upload_key_for_path(path_or_str, root=root)
    if key is None:
        return None
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        meta = r2_storage.head_object(key, cfg=cfg)
        if meta is not None:
            return int(meta["content_length"])
    local = _resolve_local_file(path_or_str, root=root)
    if local is None:
        return None
    return local.stat().st_size


def upload_http_response(
    path_or_str: str | Path,
    *,
    media_type: Optional[str] = None,
    filename: Optional[str] = None,
    headers: Optional[dict[str, str]] = None,
    root: Optional[Path] = None,
    delete_after: bool = False,
):
    """Build a FastAPI FileResponse or StreamingResponse for an upload (R2-first).

    Returns None when the object does not exist (or the path is outside the
    upload root).
    """
    from fastapi.responses import FileResponse, StreamingResponse

    key = upload_key_for_path(path_or_str, root=root)
    if key is None:
        return None

    out_headers = dict(headers or {})
    safe_name: Optional[str] = None
    if filename:
        safe_name = _safe_disposition_filename(filename)
        if not any(k.lower() == "content-disposition" for k in out_headers):
            out_headers["Content-Disposition"] = _content_disposition_attachment(filename)

    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        stream = r2_storage.iter_object(key, cfg=cfg)
        if stream is not None:
            chunks, size, r2_ctype = stream
            if size is not None and not any(k.lower() == "content-length" for k in out_headers):
                out_headers["Content-Length"] = str(size)
            effective_r2 = r2_ctype if r2_ctype and r2_ctype != "application/octet-stream" else None
            resolved_media = media_type or effective_r2 or _guess_mime(path_or_str)

            def _body():
                try:
                    for chunk in chunks:
                        yield chunk
                finally:
                    if hasattr(chunks, "close"):
                        chunks.close()
                    if delete_after:
                        try:
                            r2_storage.delete_object(key, cfg=cfg)
                        except Exception:  # noqa: BLE001
                            logger.exception("blob_store: failed to delete R2 object after stream: %s", key)
                        local = _resolve_local_file(path_or_str, root=root)
                        if local is not None:
                            try:
                                local.unlink(missing_ok=True)
                            except OSError:
                                pass

            return StreamingResponse(_body(), media_type=resolved_media, headers=out_headers)

    local = _resolve_local_file(path_or_str, root=root)
    if local is None:
        return None
    resolved_media = media_type or _guess_mime(local)
    if delete_after:
        size = local.stat().st_size
        if not any(k.lower() == "content-length" for k in out_headers):
            out_headers["Content-Length"] = str(size)

        def _local_body():
            try:
                with open(local, "rb") as fh:
                    while True:
                        chunk = fh.read(1024 * 1024)
                        if not chunk:
                            break
                        yield chunk
            finally:
                try:
                    local.unlink(missing_ok=True)
                except OSError:
                    logger.exception("blob_store: failed to remove local file after stream")

        return StreamingResponse(_local_body(), media_type=resolved_media, headers=out_headers)

    return FileResponse(
        str(local),
        media_type=resolved_media,
        filename=safe_name if not any(k.lower() == "content-disposition" for k in (headers or {})) else None,
        headers=headers,
    )


def wiki_image_http_response(
    filename: str,
    *,
    local_dir: Optional[Path] = None,
    headers: Optional[dict[str, str]] = None,
):
    """Build a FastAPI response for a validated wiki image (R2-first, local fallback)."""
    from fastapi.responses import FileResponse, StreamingResponse

    key = wiki_image_key(filename)
    if key is None:
        return None

    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        stream = r2_storage.iter_object(key, cfg=cfg)
        if stream is not None:
            chunks, size, r2_ctype = stream
            out_headers = dict(headers or {})
            if size is not None:
                out_headers["Content-Length"] = str(size)
            media = r2_ctype if r2_ctype and r2_ctype != "application/octet-stream" else _guess_mime(filename)
            return StreamingResponse(chunks, media_type=media, headers=out_headers)

    base = (local_dir if local_dir is not None else wiki_images_dir()).resolve()
    raw = base / filename
    if raw.is_symlink():
        return None
    resolved = raw.resolve()
    if resolved.parent != base or not resolved.is_file():
        return None
    return FileResponse(resolved, headers=headers)


def delete_upload(
    path_or_str: str | Path,
    *,
    root: Optional[Path] = None,
) -> tuple[bool, Optional[str]]:
    """Delete a single upload from R2 (if configured) and local disk (if present).

    Returns `(ok, failed_r2_key_or_None)`.
    """
    key = upload_key_for_path(path_or_str, root=root)
    if key is None:
        return False, None
    failed_key: Optional[str] = None
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        try:
            r2_storage.delete_object(key, cfg=cfg)
        except Exception as e:  # noqa: BLE001
            logger.warning("blob_store: failed to delete R2 upload %s: %s", key, e)
            failed_key = key
    local = _resolve_local_file(path_or_str, root=root)
    if local is not None:
        try:
            local.unlink(missing_ok=True)
        except OSError:
            logger.warning("blob_store: failed to unlink local upload %s", local)
    return failed_key is None, failed_key


def delete_upload_prefix(
    dir_path: str | Path,
    *,
    root: Optional[Path] = None,
) -> tuple[int, list[str]]:
    """Delete all objects under a subdirectory inside `upload_root()` in R2 and locally.

    Refuses to delete the upload root itself or an empty prefix.
    """
    rel = upload_rel_for_path(dir_path, root=root)
    if not rel:
        return 0, []
    prefix = f"uploads/{rel.rstrip('/')}/"
    removed = 0
    failed: list[str] = []
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        try:
            objs = r2_storage.list_objects(prefix, cfg=cfg)
            keys = [o["key"] for o in objs]
            removed, failed = r2_storage.delete_objects_with_failures(keys, cfg=cfg)
        except Exception as e:  # noqa: BLE001
            logger.warning("blob_store: failed listing/deleting R2 prefix %s: %s", prefix, e)
            failed.append(prefix)

    base = root if root is not None else upload_root()
    p = _normalize_candidate_path(dir_path, base)
    if _local_rel_inside(p, base) is not None and p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    return removed, failed


def list_upload_dir_files(
    dir_path: str | Path,
    *,
    root: Optional[Path] = None,
    direct_only: bool = True,
) -> list[dict]:
    """List files inside an upload subdirectory, merging R2 and local disk.

    Returns `[{'name': str, 'rel_path': str, 'size_bytes': int}, ...]` sorted by
    `rel_path`.
    """
    rel = upload_rel_for_path(dir_path, root=root)
    if not rel:
        return []
    prefix = f"uploads/{rel.rstrip('/')}/"
    merged: dict[str, dict] = {}

    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        for obj in r2_storage.list_objects(prefix, cfg=cfg):
            tail = obj["key"][len(prefix):]
            if not tail or tail.endswith("/"):
                continue
            if direct_only and "/" in tail:
                continue
            merged[tail] = {
                "name": tail.rsplit("/", 1)[-1],
                "rel_path": tail,
                "size_bytes": int(obj["size"]),
            }

    base = root if root is not None else upload_root()
    p = _normalize_candidate_path(dir_path, base)
    if _local_rel_inside(p, base) is not None and p.is_dir() and not p.is_symlink():
        iterator = p.iterdir() if direct_only else p.rglob("*")
        for f in iterator:
            if not f.is_file() or f.is_symlink():
                continue
            try:
                tail = f.relative_to(p).as_posix()
            except ValueError:
                continue
            if tail not in merged:
                merged[tail] = {
                    "name": f.name,
                    "rel_path": tail,
                    "size_bytes": f.stat().st_size,
                }

    return [merged[k] for k in sorted(merged)]


def upload_dir_has_files(
    dir_path: str | Path,
    *,
    root: Optional[Path] = None,
) -> bool:
    """True if `dir_path` has at least one file in R2 (O(1) max_keys=1) or on local disk."""
    rel = upload_rel_for_path(dir_path, root=root)
    if not rel:
        return False
    cfg = r2_storage.load_uploads_config()
    if cfg is not None:
        prefix = f"uploads/{rel.rstrip('/')}/"
        if r2_storage.list_objects(prefix, cfg=cfg, max_keys=1):
            return True
    base = root if root is not None else upload_root()
    p = _normalize_candidate_path(dir_path, base)
    if _local_rel_inside(p, base) is not None and p.is_dir() and not p.is_symlink():
        return any(True for _ in p.iterdir())
    return False


# ─── Account deletion & storage snapshot helpers ──────────────────────


def collect_user_r2_upload_keys(
    dirs: list[str],
    files: list[str],
    wiki_images: list[tuple[str, bool]],
    *,
    root: Optional[Path] = None,
) -> list[str]:
    """Enumerate all `autome-uploads` R2 object keys that belong to a deletion plan.

    Returns an empty list when `autome-uploads` is not configured. Raises if R2
    is configured and listing fails, so account deletion never silently skips
    object erasure.
    """
    cfg = r2_storage.load_uploads_config()
    if cfg is None:
        return []
    keys: list[str] = []
    seen: set[str] = set()
    listed_prefixes: list[str] = []

    def _add(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            keys.append(k)

    for d in dirs:
        rel = upload_rel_for_path(d, root=root)
        if not rel:
            continue
        prefix = f"uploads/{rel.rstrip('/')}/"
        if prefix in listed_prefixes:
            continue
        listed_prefixes.append(prefix)
        for obj in r2_storage.list_objects(prefix, cfg=cfg):
            _add(obj["key"])

    for f in files:
        rel = upload_rel_for_path(f, root=root)
        if not rel:
            continue
        exact_key = f"uploads/{rel.rstrip('/')}"
        # Already covered by an unshared folder prefix listed above — avoid
        # O(N) redundant HEAD/ListObjectsV2 calls.
        if any(exact_key.startswith(p) for p in listed_prefixes):
            continue
        meta = r2_storage.head_object(exact_key, cfg=cfg)
        if meta is not None:
            _add(exact_key)
            continue
        # Directory-style reference (e.g. imaging study folder): require >= 2
        # path segments under uploads/ so a colliding top-level user_hash
        # folder can never be wiped via a single referenced row.
        if len(rel.strip("/").split("/")) >= 2:
            prefix = f"{exact_key}/"
            if prefix not in listed_prefixes:
                listed_prefixes.append(prefix)
                for obj in r2_storage.list_objects(prefix, cfg=cfg):
                    _add(obj["key"])

    for wpath, shared in wiki_images:
        if shared:
            continue
        name = Path(wpath).name
        k = wiki_image_key(name)
        if k is not None:
            _add(k)

    return keys


def delete_r2_upload_objects_with_failures(keys: list[str]) -> tuple[int, list[str]]:
    """Delete keys from `autome-uploads`, reporting any failures for hourly retry."""
    clean_keys: list[str] = []
    for k in keys:
        if k and k not in clean_keys:
            clean_keys.append(k)
    if not clean_keys:
        return 0, []
    cfg = r2_storage.load_uploads_config()
    if cfg is None:
        return 0, clean_keys
    return r2_storage.delete_objects_with_failures(clean_keys, cfg=cfg)


def measure_r2_upload_bytes(
    dirs: list[str],
    files: list[str],
    wiki_images: list[tuple[str, bool]],
    *,
    root: Optional[Path] = None,
) -> dict[str, int]:
    """Return `{rel_key: size_bytes}` for a user's objects in `autome-uploads`.

    Returns `{}` when `autome-uploads` is not configured. Raises on R2 errors
    so the cost snapshot records NULL ("not measured") rather than 0.
    """
    cfg = r2_storage.load_uploads_config()
    if cfg is None:
        return {}
    sizes: dict[str, int] = {}
    listed_prefixes: list[str] = []

    for d in dirs:
        rel = upload_rel_for_path(d, root=root)
        if not rel:
            continue
        prefix = f"uploads/{rel.rstrip('/')}/"
        if prefix in listed_prefixes:
            continue
        listed_prefixes.append(prefix)
        for obj in r2_storage.list_objects(prefix, cfg=cfg):
            sizes[obj["key"]] = int(obj["size"])

    for f in files:
        rel = upload_rel_for_path(f, root=root)
        if not rel:
            continue
        exact_key = f"uploads/{rel.rstrip('/')}"
        # Skip files already covered by an unshared folder prefix listed above.
        if any(exact_key.startswith(p) for p in listed_prefixes):
            continue
        if exact_key not in sizes:
            meta = r2_storage.head_object(exact_key, cfg=cfg)
            if meta is not None:
                sizes[exact_key] = int(meta["content_length"])
                continue
        if len(rel.strip("/").split("/")) >= 2:
            prefix = f"{exact_key}/"
            if prefix not in listed_prefixes:
                listed_prefixes.append(prefix)
                for obj in r2_storage.list_objects(prefix, cfg=cfg):
                    sizes[obj["key"]] = int(obj["size"])

    for wpath, shared in wiki_images:
        if shared:
            continue
        k = wiki_image_key(Path(wpath).name)
        if k and k not in sizes:
            meta = r2_storage.head_object(k, cfg=cfg)
            if meta is not None:
                sizes[k] = int(meta["content_length"])

    return sizes


# ─── Reference cache (`autome-reference`) & genome artifacts (`autome-uploads`) ─


def _clean_prefixed_key(prefix: str, rel_key: str) -> str:
    parts = PurePosixPath(rel_key.lstrip("/")).parts
    clean = _clean_rel_parts(parts)
    if not clean:
        raise ValueError(f"Invalid R2 key: {rel_key!r}")
    if clean.startswith(f"{prefix}/"):
        return clean
    return f"{prefix}/{clean}"


def hydrate_reference_file(
    local_path: Path | str,
    rel_key: str,
    *,
    prefix: str = "cache",
    log: Optional[Callable[[str], None]] = None,
) -> bool:
    """Ensure `local_path` exists by downloading from `autome-reference` on miss.

    Returns True if `local_path` is now present locally, False otherwise.
    """
    dest = Path(local_path)
    if dest.is_file():
        return True
    cfg = r2_storage.load_reference_config()
    if cfg is None:
        return False
    key = _clean_prefixed_key(prefix, rel_key)
    try:
        ok = r2_storage.download_file(key, dest, cfg=cfg)
        if ok and log:
            log(f"hydrated {dest.name} from R2 ({cfg.bucket}/{key})")
        return ok
    except Exception as e:  # noqa: BLE001 — fall through to upstream download
        logger.warning("blob_store: failed hydrating %s from R2: %s", key, e)
        return False


def publish_reference_file(
    local_path: Path | str,
    rel_key: str,
    *,
    prefix: str = "cache",
    log: Optional[Callable[[str], None]] = None,
) -> bool:
    """Best-effort upload of a local reference cache/tool file to `autome-reference`."""
    src = Path(local_path)
    if not src.is_file():
        return False
    cfg = r2_storage.load_reference_config()
    if cfg is None:
        return False
    key = _clean_prefixed_key(prefix, rel_key)
    try:
        r2_storage.upload_file(key, src, content_type=_guess_mime(src), cfg=cfg)
        if log:
            log(f"published {src.name} to R2 ({cfg.bucket}/{key})")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("blob_store: failed publishing %s to R2: %s", key, e)
        return False


def hydrate_genome_file(
    local_path: Path | str,
    rel_key: str,
    *,
    prefix: str = "genome",
    log: Optional[Callable[[str], None]] = None,
) -> bool:
    """Hydrate a durable genome/pgsc artifact from `autome-uploads` to local scratch."""
    dest = Path(local_path)
    if dest.is_file():
        return True
    cfg = r2_storage.load_uploads_config()
    if cfg is None:
        return False
    key = _clean_prefixed_key(prefix, rel_key)
    try:
        ok = r2_storage.download_file(key, dest, cfg=cfg)
        if ok and log:
            log(f"hydrated {dest.name} from R2 ({cfg.bucket}/{key})")
        return ok
    except Exception as e:  # noqa: BLE001
        logger.warning("blob_store: failed hydrating genome artifact %s: %s", key, e)
        return False


def publish_genome_file(
    local_path: Path | str,
    rel_key: str,
    *,
    prefix: str = "genome",
    log: Optional[Callable[[str], None]] = None,
) -> bool:
    """Persist a generated genome/pgsc artifact into `autome-uploads`."""
    src = Path(local_path)
    if not src.is_file():
        return False
    cfg = r2_storage.load_uploads_config()
    if cfg is None:
        return False
    key = _clean_prefixed_key(prefix, rel_key)
    try:
        r2_storage.upload_file(key, src, content_type=_guess_mime(src), cfg=cfg)
        if log:
            log(f"published {src.name} to R2 ({cfg.bucket}/{key})")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("blob_store: failed publishing genome artifact %s: %s", key, e)
        return False
