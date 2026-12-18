#!/usr/bin/env python3
"""Unit tests for the per-user bgzip + tabix callable blocks store (HUD-518)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

# Never touch live R2 even when invoked in a shell with .env loaded.
for _r2_var in ("R2_UPLOADS_BUCKET", "R2_UPLOADS_ACCESS_KEY_ID", "R2_UPLOADS_SECRET_ACCESS_KEY"):
    os.environ.pop(_r2_var, None)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "tabix-callable-blocks-test")

from backend.services import account_data as AD  # noqa: E402
from backend.services import callable_blocks_store as CBS  # noqa: E402
from backend.services import db_context as DBC  # noqa: E402
from backend.services import disclosure as DISC  # noqa: E402
from backend.services import genome_bundle as GB  # noqa: E402
from backend.services import site_calls as SC  # noqa: E402
from backend.services.test_bundle_callability import _block, _write_bundle  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def _build_tabix_from_lines(lines: list[str], dest_dir: Path) -> tuple[Path, Path]:
    gz = dest_dir / CBS.BLOCKS_FILENAME
    tbi = dest_dir / CBS.INDEX_FILENAME
    bgzip = shutil.which("bgzip")
    tabix = shutil.which("tabix")
    assert bgzip and tabix, "bgzip and tabix must be on PATH for these tests"
    with open(gz, "wb") as out:
        proc = subprocess.run(
            [bgzip, "-c"],
            input="".join(ln + "\n" for ln in lines).encode("utf-8"),
            stdout=out,
            stderr=subprocess.PIPE,
            check=True,
        )
        assert proc.returncode == 0
    subprocess.run([tabix, "-f", "-s", "1", "-b", "2", "-e", "3", str(gz)], check=True)
    return gz, tbi


def test_tabix_roundtrip_and_boundaries():
    if not CBS.tabix_available():
        print("  skip tabix binary not on PATH")
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_roundtrip_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        bundle_root = _write_bundle(tmp / "b.genome", [
            _block("chr1", 1000, 1500, "hom_ref_block", "0/0", 35, 60, 32, "PASS"),
            _block("chr1", 1501, 2000, "hom_ref_block", "0/0", 40, 55, 30, "PASS"),
            _block("chr1", 3000, 3500, "hom_ref_block", "0/0", 30, 12, 28, "LowGQ"),
            _block("chr1", 4000, 4000, "hom_ref_block", "0/0", 25, 45, 25, "PASS"),
            _block("chr22", 43928000, 43929000, "hom_ref_block", "0/0", 42, 60, 38, "PASS"),
        ])
        depth_out = tmp / "depth.tsv"
        tabix_out = tmp / CBS.BLOCKS_FILENAME
        warnings: list[str] = []
        d_counts, b_counts, ok = GB.prepare_bundle_callability(
            bundle_root, 42, [("chr1", 1200, 1), ("chr1", 3100, 1)],
            depth_out, None, log=lambda _m: None, warnings=warnings,
            blocks_tabix_out=tabix_out,
        )
        check("prepare_bundle_callability succeeds with tabix", ok and not warnings, (ok, warnings))
        check("coalesced counts (3 hom_ref, 1 no_call)",
              b_counts == {"hom_ref": 3, "no_call": 1}, b_counts)
        check("site depth still extracted in same single pass",
              d_counts == {"hom_ref": 1, "no_call": 1}, d_counts)
        tbi_out = Path(f"{tabix_out}.tbi")
        check("both .tsv.gz and .tsv.gz.tbi produced", tabix_out.is_file() and tbi_out.is_file())

        CBS.install_prepared_tabix(42, tabix_out, tbi_out, root=upload_root, log=lambda _m: None)
        check("has_tabix_blocks true for owner, false for bystander",
              CBS.has_tabix_blocks(42, root=upload_root)
              and not CBS.has_tabix_blocks(43, root=upload_root))

        # Exact 1-based inclusive boundaries + single-base block + invalid inputs
        hits = CBS.query_tabix_blocks(
            42,
            [
                ("chr1", 999),        # start-1 -> miss
                ("chr1", 1000),       # exact start -> hit
                ("1", 1500),          # normalized chrom, mid -> hit
                ("chr1", 2000),       # exact end -> hit
                ("chr1", 2001),       # end+1 -> miss
                ("chr1", 3100),       # LowGQ -> no_call
                ("chr1", 4000),       # single-base block -> hit
                ("chr22", 43928847),  # PNPLA3 -> hom_ref
                ("chr1;rm", 1000),    # invalid chrom -> ignored
                ("chr1\n", 1000),     # trailing newline normalized -> valid hit (no crash)
                ("chr1", 0),          # invalid pos 0 -> ignored
                ("chr1", -5),         # invalid pos <0 -> ignored
            ],
            root=upload_root,
        )
        check("start-1 and end+1 are misses (exact 1-based inclusive)",
              ("chr1", 999) not in hits and ("chr1", 2001) not in hits, sorted(hits))
        check("start, mid, end, and single-base block all hit with exact 9 keys",
              hits.get(("chr1", 1000), {}).get("depth") == 30
              and hits.get(("chr1", 1000), {}).get("gq") == 55
              and hits.get(("chr1", 1500), {}).get("call_status") == "hom_ref"
              and hits.get(("chr1", 2000), {}).get("block_start") == 1000
              and hits.get(("chr1", 2000), {}).get("block_end") == 2000
              and hits.get(("chr1", 4000), {}).get("block_start") == 4000
              and set(hits[("chr1", 1000)].keys()) == {
                  "chrom", "pos", "depth", "call_status", "gq", "filter", "source",
                  "block_start", "block_end",
              },
              hits)
        check("LowGQ block returns no_call and chr22 returns hom_ref",
              hits.get(("chr1", 3100), {}).get("call_status") == "no_call"
              and hits.get(("chr22", 43928847), {}).get("call_status") == "hom_ref",
              hits)
        check("bystander sees empty results",
              CBS.query_tabix_blocks(43, [("chr1", 1000)], root=upload_root) == {})

        # Multi-chunk query (>2,000 loci): 1000..3199 hits chr1:1000..2000 (1,001) + chr1:3000..3199 (200) = 1,201
        many = [("chr1", 1000 + i) for i in range(2_200)]
        many_hits = CBS.query_tabix_blocks(42, many, root=upload_root)
        check("multi-chunk query (>2,000 loci) returns exact 1,201 hits across both blocks",
              len(many_hits) == 1_201
              and many_hits[("chr1", 1000)]["call_status"] == "hom_ref"
              and many_hits[("chr1", 2000)]["call_status"] == "hom_ref"
              and ("chr1", 2001) not in many_hits
              and many_hits[("chr1", 3199)]["call_status"] == "no_call",
              len(many_hits))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_parity_missing_gq_and_zero_depth():
    if not CBS.tabix_available():
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_nulls_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        gz, tbi = _build_tabix_from_lines([
            "chr3\t100\t200\t0\t\tno_call\tno_call\tbundle:gvcf_block",
            "chr3\t300\t400\t0\t0\tno_call\tLowDepth\tbundle:gvcf_block",
        ], tmp)
        CBS.install_prepared_tabix(44, gz, tbi, root=upload_root)
        hits = CBS.query_tabix_blocks(44, [("chr3", 150), ("chr3", 350)], root=upload_root)
        check("missing GQ decodes as None and depth=0 preserved as int 0",
              hits[("chr3", 150)]["gq"] is None and hits[("chr3", 150)]["depth"] == 0,
              hits.get(("chr3", 150)))
        check("zero GQ preserved as int 0 (not None)",
              hits[("chr3", 350)]["gq"] == 0 and hits[("chr3", 350)]["depth"] == 0,
              hits.get(("chr3", 350)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apoe_disclosure_fail_closed_and_hull_parity():
    if not CBS.tabix_available():
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_apoe_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        gz, tbi = _build_tabix_from_lines([
            "chr19\t19268000\t19269000\t35\t60\thom_ref\tPASS\tbundle:gvcf_block",
            "chr19\t44450000\t44451000\t35\t60\thom_ref\tPASS\tbundle:gvcf_block",
            "chr19\t44720000\t44720500\t35\t60\thom_ref\tPASS\tbundle:gvcf_block",
            "chr19\t44908000\t44909000\t40\t60\thom_ref\tPASS\tbundle:gvcf_block",
            "chr19\t45259366\t45259500\t35\t60\thom_ref\tPASS\tbundle:gvcf_block",
        ], tmp)
        CBS.install_prepared_tabix(99, gz, tbi, root=upload_root)

        loci = [
            ("chr19", 19268740),  # TM6SF2 (non-APOE)
            ("chr19", 44720100),  # just outside APOE start, inside block overlapping APOE
            ("chr19", 44908684),  # rs429358 inside APOE
            ("chr19", 45259400),  # just past APOE end+1000 -> visible under normal hull
        ]
        hidden = CBS.query_tabix_blocks(99, loci, root=upload_root)
        check("hide_apoe default hides APOE locus and overlapping block, keeps outside blocks",
              set(hidden.keys()) == {("chr19", 19268740), ("chr19", 45259400)}, hidden)

        shown = CBS.query_tabix_blocks(99, loci, hide_apoe=False, root=upload_root)
        check("hide_apoe=False returns APOE blocks when explicitly requested",
              set(shown.keys()) == set(loci), shown)

        # Dynamic FAIL_CLOSED_WINDOW parity: expanding DISC.HIDDEN_HULL hides 44450500 too
        with mock.patch.object(DISC, "HIDDEN_HULL", DISC.FAIL_CLOSED_WINDOW):
            fc = CBS.query_tabix_blocks(99, [("chr19", 19268740), ("chr19", 44450500)], root=upload_root)
            check("dynamic HIDDEN_HULL honors FAIL_CLOSED_WINDOW",
                  list(fc.keys()) == [("chr19", 19268740)], fc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_db_context_tenant_isolation():
    if not CBS.tabix_available():
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_dbc_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        gz, tbi = _build_tabix_from_lines([
            "chr1\t500\t600\t33\t60\thom_ref\tPASS\tbundle:gvcf_block",
        ], tmp)
        CBS.install_prepared_tabix(77, gz, tbi, root=upload_root)

        prev_mode, prev_strict = DBC.mode(), DBC.is_strict()
        try:
            DBC.configure(mode="bound", strict=True)
            # Unbound in strict mode raises NoDbContext
            raised_no_ctx = False
            try:
                CBS.query_tabix_blocks(77, [("chr1", 550)], root=upload_root)
            except DBC.NoDbContext:
                raised_no_ctx = True
            check("bound strict mode rejects unbound tabix read with NoDbContext", raised_no_ctx)

            # Mismatched Person raises PrincipalConflict
            raised_conflict = False
            with DBC.as_user(78):
                try:
                    CBS.has_tabix_blocks(77, root=upload_root)
                except DBC.PrincipalConflict:
                    raised_conflict = True
            check("bound mode rejects mismatched Person with PrincipalConflict", raised_conflict)

            # Matching Person succeeds
            with DBC.as_user(77):
                hits = CBS.query_tabix_blocks(77, [("chr1", 550)], root=upload_root)
            check("bound mode allows matching Person", ("chr1", 550) in hits, hits)
        finally:
            DBC.configure(mode=prev_mode, strict=prev_strict)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _DummyConn:
    """Fails loudly if SQL fallback is called when tabix should serve."""

    def __init__(self, fail_on_blocks: bool = True, apoe_state: str = "hide"):
        self.fail_on_blocks = fail_on_blocks
        self.apoe_state = apoe_state
        self.sql_calls: list[str] = []

    def execute(self, sql: str, params=None):
        self.sql_calls.append(sql)
        if "user_callable_blocks" in sql and self.fail_on_blocks:
            raise AssertionError("SQL user_callable_blocks should not be queried when tabix exists")
        return _DummyCur(self.apoe_state if "disclosure" in sql.lower() else None)


class _DummyCur:
    def __init__(self, val):
        self._val = val

    def fetchone(self):
        return None

    def fetchall(self):
        return []


def test_site_calls_integration_and_fallback():
    if not CBS.tabix_available():
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_sc_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        gz, tbi = _build_tabix_from_lines([
            "chr1\t500\t600\t33\t60\thom_ref\tPASS\tbundle:gvcf_block",
            "chr19\t44908600\t44908900\t40\t60\thom_ref\tPASS\tbundle:gvcf_block",
        ], tmp)
        with mock.patch.dict(os.environ, {"UPLOAD_DIR": str(upload_root)}):
            CBS.install_prepared_tabix(77, gz, tbi)
            conn = _DummyConn(fail_on_blocks=True)
            with mock.patch.object(DISC, "apoe_hidden", return_value=True):
                res = SC.fetch_blocks(conn, 77, [("chr1", 550), ("chr19", 44908684)])
                check("site_calls.fetch_blocks uses tabix without touching SQL and respects APOE hide",
                      list(res.keys()) == [("chr1", 550)]
                      and res[("chr1", 550)]["depth"] == 33, res)
                check("site_calls.has_block_data & has_depth_data return True from tabix without SQL blocks",
                      SC.has_block_data(conn, 77) and SC.has_depth_data(conn, 77))
            with mock.patch.object(DISC, "apoe_hidden", return_value=False):
                res_show = SC.fetch_blocks(conn, 77, [("chr1", 550), ("chr19", 44908684)])
                check("site_calls.fetch_blocks exposes APOE when disclosure=show",
                      ("chr19", 44908684) in res_show, res_show)

            # Delete tabix -> falls back to SQL cleanly
            CBS.delete_tabix_blocks(77)
            check("delete_tabix_blocks removes local files", not CBS.has_tabix_blocks(77))
            conn2 = _DummyConn(fail_on_blocks=False)
            with mock.patch.object(DISC, "apoe_hidden", return_value=True):
                SC.fetch_blocks(conn2, 77, [("chr1", 550)])
            check("after tabix deleted, site_calls falls back to SQL user_callable_blocks",
                  any("user_callable_blocks" in q for q in conn2.sql_calls), conn2.sql_calls)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r2_publish_hydrate_delete_and_failures():
    if not CBS.tabix_available():
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_r2_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        gz, tbi = _build_tabix_from_lines([
            "chr2\t100\t200\t28\t50\thom_ref\tPASS\tbundle:gvcf_block",
        ], tmp)
        bucket: dict[str, bytes] = {}
        deleted_prefixes: list[Path] = []
        dl_calls = [0]

        def fake_upload(key, path, content_type=None, cfg=None):
            bucket[key] = Path(path).read_bytes()

        def fake_download(key, dest, cfg=None, mode=None):
            dl_calls[0] += 1
            if key not in bucket:
                return False
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(bucket[key])
            return True

        def fake_delete_prefix(path, root=None):
            deleted_prefixes.append(Path(path))
            n = len(bucket)
            bucket.clear()
            return (n, [])

        with mock.patch("backend.services.r2_storage.is_uploads_configured", return_value=True), \
             mock.patch("backend.services.r2_storage.load_uploads_config", return_value=object()), \
             mock.patch("backend.services.r2_storage.upload_file", side_effect=fake_upload), \
             mock.patch("backend.services.r2_storage.download_file", side_effect=fake_download), \
             mock.patch("backend.services.blob_store.delete_upload_prefix", side_effect=fake_delete_prefix):
            CBS.install_prepared_tabix(88, gz, tbi, root=upload_root)
            check("install publishes both .tsv.gz and .tbi to R2", len(bucket) == 2, list(bucket))

            # Remove local copies -> ensure_local_tabix hydrates from R2 transparently
            local_gz, local_tbi = CBS.user_tabix_paths(88, root=upload_root)
            local_gz.unlink()
            local_tbi.unlink()
            hits = CBS.query_tabix_blocks(88, [("chr2", 150)], root=upload_root)
            check("query hydrates missing local tabix from R2",
                  hits.get(("chr2", 150), {}).get("depth") == 28
                  and local_gz.is_file() and local_tbi.is_file(), hits)

            # Delete cleans R2 + local and returns True
            ok_del = CBS.delete_tabix_blocks(88, root=upload_root)
            check("delete removes local files and calls R2 prefix delete",
                  ok_del and not local_gz.exists() and not local_tbi.exists() and len(deleted_prefixes) == 1)

            # Negative cache on confirmed 404 skips repeat R2 calls and does not create empty dir
            dl_before = dl_calls[0]
            check("404 returns False and creates no empty dir",
                  not CBS.has_tabix_blocks(88, root=upload_root)
                  and not CBS.user_callable_dir(88, root=upload_root).exists())
            dl_after_first = dl_calls[0]
            CBS.has_tabix_blocks(88, root=upload_root)
            check("second miss hits negative cache without extra R2 download",
                  dl_after_first == dl_before + 1 and dl_calls[0] == dl_after_first)

            # Partial R2 upload failure (.tbi fails) purges R2 prefix so no torn pair remains
            def fail_on_tbi(key, path, content_type=None, cfg=None):
                if key.endswith(".tbi"):
                    raise RuntimeError("transient R2 error")
                bucket[key] = Path(path).read_bytes()

            with mock.patch("backend.services.r2_storage.upload_file", side_effect=fail_on_tbi):
                CBS.install_prepared_tabix(88, gz, tbi, root=upload_root)
            check("partial R2 publish purges R2 prefix (no torn pair left in R2)",
                  len(bucket) == 0, list(bucket))

            # Transient R2 hydrate error does NOT poison negative cache
            CBS.delete_tabix_blocks(88, root=upload_root)
            err_calls = [0]

            def transient_err(key, dest, cfg=None, mode=None):
                err_calls[0] += 1
                raise RuntimeError("503")

            with mock.patch("backend.services.r2_storage.download_file", side_effect=transient_err):
                CBS.has_tabix_blocks(88, root=upload_root)
                CBS.has_tabix_blocks(88, root=upload_root)
            check("transient R2 error is not negative-cached", err_calls[0] == 2, err_calls[0])

            # R2 delete returning non-empty failures returns False
            with mock.patch("backend.services.blob_store.delete_upload_prefix", return_value=(0, ["k1"])):
                check("delete_tabix_blocks surfaces R2 failure via False return",
                      CBS.delete_tabix_blocks(88, root=upload_root) is False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_symlink_refusal_and_account_plan():
    tmp = Path(tempfile.mkdtemp(prefix="cbs_sec_"))
    try:
        upload_root = tmp / "uploads"
        upload_root.mkdir()
        outside = tmp / "outside"
        outside.mkdir()
        cb_parent = upload_root / "callable_blocks"
        cb_parent.mkdir()
        link = cb_parent / CBS.user_callable_folder_name(55)
        link.symlink_to(outside)

        check("symlinked user callable_blocks dir refused on ensure_local_tabix",
              CBS.ensure_local_tabix(55, root=upload_root) is None)
        raised = False
        try:
            CBS.install_prepared_tabix(55, outside / "a", outside / "b", root=upload_root)
        except ValueError:
            raised = True
        check("symlinked user callable_blocks dir refused on install_prepared_tabix", raised)

        # Invalid user_ids rejected
        bad_uid_ok = True
        for bad in (True, False, 0, -1):
            try:
                CBS.user_callable_folder_name(bad)
                bad_uid_ok = False
            except ValueError:
                pass
        check("bool and non-positive user_ids rejected", bad_uid_ok)

        # account_data.plan_files includes callable_blocks dir when local exists OR R2 enabled
        real_dir = CBS.user_callable_dir(56, root=upload_root)
        real_dir.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"UPLOAD_DIR": str(upload_root)}):
            person = AD.Person(56, ["p56@example.com"], set(), ["p56@example.com"])
            with mock.patch.object(AD, "_referenced", return_value=([], 0)), \
                 mock.patch.object(AD, "_rows", return_value=[]):
                plan = AD.plan_files(None, person)
            check("account_data.plan_files includes local callable_blocks dir",
                  str(real_dir) in plan.dirs, plan.dirs)

            # Even without local dir, R2-configured plan includes callable_blocks dir
            p57 = AD.Person(57, ["p57@example.com"], set(), ["p57@example.com"])
            dir57 = CBS.user_callable_dir(57, root=upload_root)
            with mock.patch("backend.services.r2_storage.is_uploads_configured", return_value=True), \
                 mock.patch.object(AD, "_referenced", return_value=([], 0)), \
                 mock.patch.object(AD, "_rows", return_value=[]):
                plan_r2 = AD.plan_files(None, p57)
            check("account_data.plan_files includes callable_blocks dir when R2 enabled and local absent",
                  str(dir57) in plan_r2.dirs, plan_r2.dirs)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_non_contiguous_chroms_and_empty_bundle():
    if not CBS.tabix_available():
        return
    tmp = Path(tempfile.mkdtemp(prefix="cbs_noncontig_"))
    try:
        # Interleaved chr1 -> chr2 -> chr1 (tabix rejects non-contiguous chroms)
        bundle_root = _write_bundle(tmp / "b.genome", [
            _block("chr1", 100, 200, "hom_ref_block", "0/0", 35, 60, 32, "PASS"),
            _block("chr2", 100, 200, "hom_ref_block", "0/0", 35, 60, 32, "PASS"),
            _block("chr1", 500, 600, "hom_ref_block", "0/0", 35, 60, 32, "PASS"),
        ])
        depth_out = tmp / "depth.tsv"
        tabix_out = tmp / CBS.BLOCKS_FILENAME
        warnings: list[str] = []
        d_counts, b_counts, ok = GB.prepare_bundle_callability(
            bundle_root, 71, [("chr1", 150, 1), ("chr2", 150, 1)],
            depth_out, None, log=lambda _m: None, warnings=warnings,
            blocks_tabix_out=tabix_out,
        )
        check("non-contiguous chroms: tabix fails gracefully with exit-code-only warning and unlinks artifacts",
              (not ok)
              and any("tabix exited" in w for w in warnings)
              and not any(str(tmp) in w for w in warnings)
              and not tabix_out.exists()
              and not Path(f"{tabix_out}.tbi").exists(),
              (ok, warnings))
        check("non-contiguous chroms: asserted site depths still written",
              d_counts == {"hom_ref": 2, "no_call": 0} and b_counts == {"hom_ref": 0, "no_call": 0},
              (d_counts, b_counts))

        # 0-block bundle (all UNKNOWN) cleans up empty .gz and leaves no .tbi
        empty_root = _write_bundle(tmp / "empty.genome", [
            _block("chr1", 100, 200, "hom_ref_block", "0/0", None, None, None, "PASS"),
        ])
        tabix_empty = tmp / "empty.tsv.gz"
        _dc, bc_empty, ok_empty = GB.prepare_bundle_callability(
            empty_root, 72, [("chr1", 150, 1)],
            tmp / "depth_empty.tsv", None, log=lambda _m: None,
            blocks_tabix_out=tabix_empty,
        )
        check("0-block bundle leaves no stale .gz or .tbi",
              ok_empty and sum(bc_empty.values()) == 0
              and not tabix_empty.exists() and not Path(f"{tabix_empty}.tbi").exists(),
              (ok_empty, bc_empty))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_tabix_roundtrip_and_boundaries()
    test_parity_missing_gq_and_zero_depth()
    test_apoe_disclosure_fail_closed_and_hull_parity()
    test_db_context_tenant_isolation()
    test_site_calls_integration_and_fallback()
    test_r2_publish_hydrate_delete_and_failures()
    test_symlink_refusal_and_account_plan()
    test_non_contiguous_chroms_and_empty_bundle()
    if failures:
        print(f"\n{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
