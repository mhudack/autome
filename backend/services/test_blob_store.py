#!/usr/bin/env python3
"""Unit tests for unified R2 + local-disk blob_store and backfill script (HUD-508)."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services import blob_store, r2_storage  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


UP_CFG = r2_storage.R2Config(
    account_id="acct0123456789abcdef",
    bucket="autome-uploads",
    access_key_id="UP_KEY",
    secret_access_key="UP_SECRET",
)
REF_CFG = r2_storage.R2Config(
    account_id="acct0123456789abcdef",
    bucket="autome-reference",
    access_key_id="REF_KEY",
    secret_access_key="REF_SECRET",
)


class _MemR2:
    """In-memory fake R2 backend keyed by (bucket, key)."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], tuple[bytes, str]] = {}

    def put_object(self, key: str, data: bytes, *, content_type="application/octet-stream", cfg=None):
        assert cfg is not None
        self.store[(cfg.bucket, key)] = (bytes(data), content_type)
        return {"etag": "fake", "size": len(data)}

    def upload_file(self, key: str, local_path, *, content_type="application/octet-stream", cfg=None, **_kw):
        assert cfg is not None
        data = Path(local_path).read_bytes()
        self.store[(cfg.bucket, key)] = (data, content_type)
        return {"etag": "fake", "size": len(data)}

    def get_object(self, key: str, *, cfg=None, max_bytes=None):
        assert cfg is not None
        hit = self.store.get((cfg.bucket, key))
        if hit is None:
            return None
        data, ctype = hit
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("too large")
        return data, ctype

    def iter_object(self, key: str, *, cfg=None, chunk_size=1024):
        hit = self.get_object(key, cfg=cfg)
        if hit is None:
            return None
        data, ctype = hit
        return iter([data]), len(data), ctype

    def head_object(self, key: str, *, cfg=None):
        assert cfg is not None
        hit = self.store.get((cfg.bucket, key))
        if hit is None:
            return None
        return {"content_length": len(hit[0]), "content_type": hit[1], "etag": "fake"}

    def delete_object(self, key: str, *, cfg=None):
        assert cfg is not None
        self.store.pop((cfg.bucket, key), None)
        return True

    def delete_objects_with_failures(self, keys: list[str], *, cfg=None):
        assert cfg is not None
        removed = 0
        for k in dict.fromkeys(k for k in keys if k):
            self.store.pop((cfg.bucket, k), None)
            removed += 1
        return removed, []

    def list_objects(self, prefix: str = "", *, cfg=None, max_keys=None):
        assert cfg is not None
        out = [
            {"key": k, "size": len(v[0]), "etag": "fake"}
            for (b, k), v in sorted(self.store.items())
            if b == cfg.bucket and k.startswith(prefix)
        ]
        return out[:max_keys] if max_keys is not None else out

    def download_file(self, key: str, dest_path, *, cfg=None, mode=None):
        hit = self.get_object(key, cfg=cfg)
        if hit is None:
            return False
        p = Path(dest_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(hit[0])
        if mode is not None:
            os.chmod(p, mode)
        return True


def _patch_r2(mem: _MemR2, *, uploads_cfg=UP_CFG, ref_cfg=REF_CFG):
    return [
        patch.object(r2_storage, "load_uploads_config", return_value=uploads_cfg),
        patch.object(r2_storage, "is_uploads_configured", return_value=uploads_cfg is not None),
        patch.object(r2_storage, "load_reference_config", return_value=ref_cfg),
        patch.object(r2_storage, "is_reference_configured", return_value=ref_cfg is not None),
        patch.object(r2_storage, "put_object", side_effect=mem.put_object),
        patch.object(r2_storage, "upload_file", side_effect=mem.upload_file),
        patch.object(r2_storage, "get_object", side_effect=mem.get_object),
        patch.object(r2_storage, "iter_object", side_effect=mem.iter_object),
        patch.object(r2_storage, "head_object", side_effect=mem.head_object),
        patch.object(r2_storage, "delete_object", side_effect=mem.delete_object),
        patch.object(r2_storage, "delete_objects_with_failures", side_effect=mem.delete_objects_with_failures),
        patch.object(r2_storage, "list_objects", side_effect=mem.list_objects),
        patch.object(r2_storage, "download_file", side_effect=mem.download_file),
    ]


def test_path_containment_and_key_mapping() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "uploads"
        root.mkdir()
        outside = Path(td) / "secret.txt"
        outside.write_text("TOP_SECRET")
        link = root / "evil.txt"
        link.symlink_to(outside)

        check("valid upload maps to uploads/<rel>",
              blob_store.upload_key_for_path(root / "abc12345" / "food_photos" / "x.jpg", root=root)
              == "uploads/abc12345/food_photos/x.jpg")
        check("root itself is rejected", blob_store.upload_key_for_path(root, root=root) is None)
        check("parent traversal is rejected",
              blob_store.upload_key_for_path(root / ".." / "secret.txt", root=root) is None)
        check("embedded .. is rejected",
              blob_store.upload_key_for_path(str(root) + "/a/../b.jpg", root=root) is None)
        check("symlink escape is rejected",
              blob_store.upload_key_for_path(link, root=root) is None)
        # Non-existent leaf inside a symlinked directory inside root must ALSO be rejected
        victim_dir = root / "victim"
        victim_dir.mkdir()
        attacker_dir = root / "attacker"
        attacker_dir.mkdir()
        (attacker_dir / "link_to_victim").symlink_to(victim_dir)
        check("non-existent leaf under symlinked subdir is rejected",
              blob_store.upload_key_for_path(attacker_dir / "link_to_victim" / "new.jpg", root=root) is None)
        # Symlinked root itself (e.g. /var -> /private/var) still works
        root_link = Path(td) / "uploads_link"
        root_link.symlink_to(root)
        check("symlinked upload_root itself is allowed",
              blob_store.upload_key_for_path(root_link / "u1" / "ok.jpg", root=root_link)
              == "uploads/u1/ok.jpg")
        check("null byte is rejected",
              blob_store.upload_key_for_path(str(root / "a\x00.jpg"), root=root) is None)
        check("backslash is rejected",
              blob_store.upload_key_for_path(str(root) + "/a\\b.jpg", root=root) is None)
        check("legacy /data/uploads rejected when R2 off",
              blob_store.upload_key_for_path("/data/uploads/abc/x.jpg", root=root, allow_legacy_data_prefix=False) is None)
        check("legacy /data/uploads accepted when R2 on",
              blob_store.upload_key_for_path("/data/uploads/abc/x.jpg", root=root, allow_legacy_data_prefix=True)
              == "uploads/abc/x.jpg")
        check("legacy /data/uploads still rejects traversal",
              blob_store.upload_key_for_path("/data/uploads/../../etc/passwd", root=root, allow_legacy_data_prefix=True) is None)

        check("wiki_image_key accepts clean filename",
              blob_store.wiki_image_key("a" * 64 + ".png") == "uploads/wiki-images/" + "a" * 64 + ".png")
        for bad in ("", "../x.png", "sub/x.png", "a\\b.png", ".hidden.png", "x\x00.png"):
            check(f"wiki_image_key rejects {bad!r}", blob_store.wiki_image_key(bad) is None)


def test_r2_write_dual_read_and_delete() -> None:
    mem = _MemR2()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "uploads"
        root.mkdir()
        # Pre-existing local file (not yet backfilled to R2)
        legacy = root / "u1" / "progress_photos" / "old.jpg"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"\xff\xd8\xffOLD")

        new_path = root / "u1" / "progress_photos" / "new.jpg"
        patches = _patch_r2(mem)
        for p in patches:
            p.start()
        try:
            # Write goes directly to R2 and does NOT write local file
            blob_store.put_upload_bytes(new_path, b"\xff\xd8\xffNEW", content_type="image/jpeg", root=root)
            check("R2 write stores object in autome-uploads",
                  (UP_CFG.bucket, "uploads/u1/progress_photos/new.jpg") in mem.store)
            check("R2 write skips local disk", not new_path.exists())

            # Read hits R2 for new file
            got_new = blob_store.read_upload_bytes(new_path, root=root)
            check("read_upload_bytes returns R2 bytes",
                  got_new == (b"\xff\xd8\xffNEW", "image/jpeg"), got_new)

            # Read falls back to local disk for not-yet-backfilled file
            got_old = blob_store.read_upload_bytes(legacy, root=root)
            check("read_upload_bytes falls back to local disk",
                  got_old is not None and got_old[0] == b"\xff\xd8\xffOLD", got_old)

            # Delete removes from R2 AND local disk
            ok1, fail1 = blob_store.delete_upload(new_path, root=root)
            ok2, fail2 = blob_store.delete_upload(legacy, root=root)
            check("delete_upload erases R2 object",
                  ok1 and fail1 is None and (UP_CFG.bucket, "uploads/u1/progress_photos/new.jpg") not in mem.store)
            check("delete_upload erases local fallback file",
                  ok2 and fail2 is None and not legacy.exists())
        finally:
            for p in patches:
                p.stop()


def test_account_deletion_collection_and_storage_dedup() -> None:
    mem = _MemR2()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "uploads"
        user_dir = root / "abcd1234"
        (user_dir / "food_photos").mkdir(parents=True)
        # Same file exists in both local disk and R2 (mid-backfill state)
        (user_dir / "food_photos" / "meal.jpg").write_bytes(b"X" * 100)
        mem.store[(UP_CFG.bucket, "uploads/abcd1234/food_photos/meal.jpg")] = (b"X" * 100, "image/jpeg")
        mem.store[(UP_CFG.bucket, "uploads/abcd1234/imaging/7/1/im01.dcm")] = (b"D" * 250, "application/dicom")
        mem.store[(UP_CFG.bucket, "uploads/wiki-images/onlymine.png")] = (b"W" * 50, "image/png")
        mem.store[(UP_CFG.bucket, "uploads/wiki-images/shared.png")] = (b"S" * 50, "image/png")

        patches = _patch_r2(mem)
        for p in patches:
            p.start()
        try:
            keys = blob_store.collect_user_r2_upload_keys(
                dirs=[str(user_dir)],
                files=[str(user_dir / "imaging" / "7")],
                wiki_images=[
                    (str(root / "wiki-images" / "onlymine.png"), False),
                    (str(root / "wiki-images" / "shared.png"), True),
                ],
                root=root,
            )
            check("collect_user_r2_upload_keys collects folder + imaging + unshared wiki only",
                  set(keys) == {
                      "uploads/abcd1234/food_photos/meal.jpg",
                      "uploads/abcd1234/imaging/7/1/im01.dcm",
                      "uploads/wiki-images/onlymine.png",
                  },
                  keys)

            sizes = blob_store.measure_r2_upload_bytes(
                dirs=[str(user_dir)],
                files=[],
                wiki_images=[
                    (str(root / "wiki-images" / "onlymine.png"), False),
                    (str(root / "wiki-images" / "shared.png"), True),
                ],
                root=root,
            )
            check("measure_r2_upload_bytes totals R2 objects without shared wiki image",
                  sum(sizes.values()) == 400, sizes)
        finally:
            for p in patches:
                p.stop()


def test_reference_hydration_and_publish() -> None:
    mem = _MemR2()
    mem.store[(REF_CFG.bucket, "cache/reference/hg38.fa.bgz")] = (b"BGZ_BYTES", "application/octet-stream")
    with tempfile.TemporaryDirectory() as td:
        dest = Path(td) / "reference" / "hg38.fa.bgz"
        patches = _patch_r2(mem)
        for p in patches:
            p.start()
        try:
            ok = blob_store.hydrate_reference_file(dest, "reference/hg38.fa.bgz")
            check("hydrate_reference_file downloads missing file from autome-reference",
                  ok and dest.is_file() and dest.read_bytes() == b"BGZ_BYTES")
            new_ref = Path(td) / "clinvar.vcf.gz"
            new_ref.write_bytes(b"VCF_BYTES")
            pub = blob_store.publish_reference_file(new_ref, "clinvar.vcf.gz")
            check("publish_reference_file uploads to autome-reference",
                  pub and mem.store.get((REF_CFG.bucket, "cache/clinvar.vcf.gz"))[0] == b"VCF_BYTES")
            check("reference bucket never touches uploads bucket",
                  not any(b == UP_CFG.bucket for b, _k in mem.store))
        finally:
            for p in patches:
                p.stop()


def test_backfill_script_filtering_and_verify() -> None:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "backfill-r2-data.py"
    spec = importlib.util.spec_from_file_location("backfill_r2_data", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    mem = _MemR2()
    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td)
        (data_dir / "uploads" / "u1").mkdir(parents=True)
        (data_dir / "uploads" / "u1" / "photo.jpg").write_bytes(b"JPG")
        (data_dir / "uploads" / "u1" / "temp.part").write_bytes(b"SKIP")
        (data_dir / "uploads" / "u1" / "chunked_123.json").write_bytes(b"SKIP")
        (data_dir / "tools" / "preproc-venv" / "bin").mkdir(parents=True)
        (data_dir / "tools" / "preproc-venv" / "bin" / "python").write_bytes(b"SKIP")
        (data_dir / "tools" / "pharmcat.jar").write_bytes(b"JAR")

        patches = _patch_r2(mem)
        for p in patches:
            p.start()
        try:
            stats_u = mod.sync_tree(data_dir / "uploads", "uploads", UP_CFG)
            stats_t = mod.sync_tree(data_dir / "tools", "tools", REF_CFG)
            check("backfill skips .part and chunked_ files",
                  stats_u["uploaded"] == 1
                  and (UP_CFG.bucket, "uploads/u1/photo.jpg") in mem.store
                  and len([k for b, k in mem.store if b == UP_CFG.bucket]) == 1,
                  (stats_u, mem.store))
            check("backfill skips preproc-venv but uploads JARs",
                  stats_t["uploaded"] == 1
                  and (REF_CFG.bucket, "tools/pharmcat.jar") in mem.store,
                  (stats_t, mem.store))
            # Second run skips everything
            stats_u2 = mod.sync_tree(data_dir / "uploads", "uploads", UP_CFG)
            check("second backfill run is idempotent (0 uploads, 1 skipped)",
                  stats_u2["uploaded"] == 0 and stats_u2["skipped"] == 1, stats_u2)
            verified, problems = mod.verify_tree(data_dir / "uploads", "uploads", UP_CFG)
            check("verify_tree passes on matched files", verified == 1 and not problems, (verified, problems))

            # Reference cache skips hg38.fa.bgz.sha256 / .fai / .gzi sidecars
            ref_dir = data_dir / "cache" / "reference"
            ref_dir.mkdir(parents=True)
            (ref_dir / "hg38.fa.bgz").write_bytes(b"FASTA")
            (ref_dir / "hg38.fa.bgz.sha256").write_text("deadbeef\n")
            (ref_dir / "hg38.fa.bgz.fai").write_text("chr1\t10\n")
            stats_ref = mod.sync_tree(data_dir / "cache", "cache", REF_CFG)
            check("reference backfill uploads hg38.fa.bgz but skips .sha256/.fai sidecars",
                  stats_ref["uploaded"] == 1
                  and (REF_CFG.bucket, "cache/reference/hg38.fa.bgz") in mem.store
                  and (REF_CFG.bucket, "cache/reference/hg38.fa.bgz.sha256") not in mem.store
                  and (REF_CFG.bucket, "cache/reference/hg38.fa.bgz.fai") not in mem.store,
                  (stats_ref, mem.store))

            # verify_tree catches size mismatches
            (data_dir / "uploads" / "u1" / "photo.jpg").write_bytes(b"JPG_LONGER")
            v_bad, probs_bad = mod.verify_tree(data_dir / "uploads", "uploads", UP_CFG)
            check("verify_tree reports size mismatch",
                  v_bad == 0 and len(probs_bad) == 1 and "size mismatch" in probs_bad[0],
                  (v_bad, probs_bad))
        finally:
            for p in patches:
                p.stop()


def test_relative_upload_root_does_not_double_prefix() -> None:
    mem = _MemR2()
    orig_cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)
        try:
            rel_root = Path("./data/uploads")
            rel_file = rel_root / "u1" / "progress_photos" / "pic.jpg"
            # Local-disk mode (R2 off): write, exists, read, delete with relative UPLOAD_DIR
            with patch.object(r2_storage, "load_uploads_config", return_value=None), \
                 patch.object(r2_storage, "is_uploads_configured", return_value=False):
                blob_store.put_upload_bytes(rel_file, b"\xff\xd8\xffLOC", content_type="image/jpeg", root=rel_root)
                check("relative local write creates data/uploads/... (not doubled)",
                      rel_file.is_file() and not (rel_root / "data").exists())
                check("relative upload_exists finds local file",
                      blob_store.upload_exists(rel_file, root=rel_root))
                check("relative read_upload_bytes reads local file",
                      blob_store.read_upload_bytes(rel_file, root=rel_root) == (b"\xff\xd8\xffLOC", "image/jpeg"))
                check("arbitrary relative path outside root is rejected",
                      blob_store.upload_key_for_path("secret.txt", root=rel_root) is None)
                ok, _ = blob_store.delete_upload(rel_file, root=rel_root)
                check("relative delete_upload removes local file", ok and not rel_file.exists())

            # R2-enabled mode with relative root maps cleanly to uploads/u1/... (not uploads/data/uploads/...)
            patches = _patch_r2(mem)
            for p in patches:
                p.start()
            try:
                blob_store.put_upload_bytes(rel_file, b"\xff\xd8\xffR2", content_type="image/jpeg", root=rel_root)
                check("relative R2 key does not double prefix",
                      (UP_CFG.bucket, "uploads/u1/progress_photos/pic.jpg") in mem.store
                      and (UP_CFG.bucket, "uploads/data/uploads/u1/progress_photos/pic.jpg") not in mem.store,
                      list(mem.store.keys()))
            finally:
                for p in patches:
                    p.stop()
        finally:
            os.chdir(orig_cwd)


def test_no_redundant_list_objects_and_streaming_headers() -> None:
    import asyncio
    mem = _MemR2()
    list_calls: list[str] = []
    head_calls: list[str] = []

    orig_list = mem.list_objects
    orig_head = mem.head_object

    def tracked_list(prefix="", *, cfg=None, max_keys=None):
        list_calls.append(prefix)
        return orig_list(prefix, cfg=cfg, max_keys=max_keys)

    def tracked_head(key, *, cfg=None):
        head_calls.append(key)
        return orig_head(key, cfg=cfg)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "uploads"
        user_dir = root / "abcd1234"
        mem.store[(UP_CFG.bucket, "uploads/abcd1234/food_photos/1.jpg")] = (b"A" * 50, "application/octet-stream")
        mem.store[(UP_CFG.bucket, "uploads/abcd1234/food_photos/2.jpg")] = (b"B" * 60, "image/jpeg")
        mem.store[(UP_CFG.bucket, "uploads/abcd1234/imaging/9/1/im1.dcm")] = (b"D" * 90, "application/dicom")

        patches = _patch_r2(mem)
        for p in patches:
            p.start()
        try:
            with patch.object(r2_storage, "list_objects", side_effect=tracked_list), \
                 patch.object(r2_storage, "head_object", side_effect=tracked_head):
                sizes = blob_store.measure_r2_upload_bytes(
                    dirs=[str(user_dir)],
                    files=[
                        str(user_dir / "food_photos" / "1.jpg"),
                        str(user_dir / "food_photos" / "2.jpg"),
                        str(user_dir / "imaging" / "9"),
                    ],
                    wiki_images=[],
                    root=root,
                )
            check("measure_r2_upload_bytes runs only 1 ListObjectsV2 and 0 HEADs for files under listed dirs",
                  len(list_calls) == 1 and len(head_calls) == 0 and sum(sizes.values()) == 200,
                  (list_calls, head_calls, sizes))

            # upload_dir_has_files detects R2-only imaging directory
            check("upload_dir_has_files returns True for R2-only imaging dir",
                  blob_store.upload_dir_has_files(user_dir / "imaging" / "9", root=root))
            check("upload_dir_has_files returns False for empty/absent dir",
                  not blob_store.upload_dir_has_files(user_dir / "imaging" / "999", root=root))

            # Streaming response: generic octet-stream falls back to extension MIME,
            # non-ASCII filename gets safe fallback stem + RFC 5987 filename*,
            # and delete_after=True deletes the R2 object after streaming.
            resp = blob_store.upload_http_response(
                user_dir / "food_photos" / "1.jpg",
                filename="日本語レポート.pdf",
                root=root,
                delete_after=True,
            )
            check("octet-stream in R2 falls back to guessed image/jpeg MIME",
                  resp is not None and resp.media_type == "image/jpeg",
                  getattr(resp, "media_type", None))
            cd = resp.headers.get("content-disposition", "")
            check("non-ASCII filename keeps download.pdf stem and RFC 5987 filename*",
                  'filename="download.pdf"' in cd and "filename*=UTF-8''" in cd, cd)

            async def _drain(r):
                out = bytearray()
                async for chunk in r.body_iterator:
                    out.extend(chunk)
                return bytes(out)

            body = asyncio.run(_drain(resp))
            check("delete_after=True streams bytes and deletes R2 object",
                  body == b"A" * 50
                  and (UP_CFG.bucket, "uploads/abcd1234/food_photos/1.jpg") not in mem.store,
                  len(body))
        finally:
            for p in patches:
                p.stop()


def test_sweep_exports_retries_failed_r2_delete() -> None:
    from datetime import datetime, timedelta, timezone
    from backend.services import account_data as A

    rows_state = [{
        "id": "exp-1",
        "path": "/tmp/fake_uploads/abcd1234/exports/exp-1.zip",
        "status": "ready",
        "expires_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
        "downloaded_at": None,
    }]

    class _Cur:
        def __init__(self, rows):
            self._rows = rows
        def fetchall(self):
            return list(self._rows)

    class _Conn:
        def execute(self, sql, params=()):
            if sql.startswith("SELECT id, path, expires_at, status"):
                wanted = set(params[0])
                return _Cur([dict(r) for r in rows_state if r["status"] in wanted])
            if sql.startswith("SELECT id, path, status, downloaded_at"):
                wanted = set(params[0])
                return _Cur([dict(r) for r in rows_state if r["status"] in wanted and r["path"] is not None])
            if "SET status = %s, path = NULL" in sql:
                for r in rows_state:
                    if r["id"] == params[1]:
                        r["status"] = params[0]
                        r["path"] = None
                return _Cur([])
            if "SET status = %s WHERE id" in sql:
                for r in rows_state:
                    if r["id"] == params[1]:
                        r["status"] = params[0]
                return _Cur([])
            if "SET path = NULL WHERE id" in sql:
                for r in rows_state:
                    if r["id"] == params[0]:
                        r["path"] = None
                return _Cur([])
            return _Cur([])
        def commit(self):
            pass

    outcomes = iter([False, True])
    with patch.object(A, "_unlink_archive", side_effect=lambda _p: next(outcomes)):
        # Pass 1: R2 delete fails -> row expires, path stays set for retry
        n1 = A.sweep_exports(_Conn())
        check("sweep_exports retains path on failed R2 delete",
              n1 == 0 and rows_state[0]["status"] == "expired" and rows_state[0]["path"] is not None,
              (n1, rows_state[0]))
        # Pass 2: R2 delete succeeds -> expired row is re-selected and path cleared
        n2 = A.sweep_exports(_Conn())
        check("next sweep_exports retries expired row and clears path",
              n2 == 1 and rows_state[0]["path"] is None,
              (n2, rows_state[0]))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
