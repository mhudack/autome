"""Domain handlers for the unified async `import_worker` (HUD-513 / HUD-515).

Wires all 6 upload domains into `import_jobs` with granular stage progress,
periodic heartbeats, stage checkpointing, cooperative cancellation, D1 raw
array deletion, APOE hygiene (HUD-66 / HUD-109), and closed HUD-78 error codes:

  - `genome_bundle` / `vcf`  (`domain="genome"`)
  - `array`                  (`domain="array"`)
  - `lab_pdf`                (`domain="lab"`)
  - `strong_csv`             (`domain="workouts"`)
  - `food_export`            (`domain="food"`)
  - `imaging_study`          (`domain="imaging"`)
  - `depth`                  (`domain="depth"`)
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

from ..auth.dependencies import User
from ..database import get_db_context, get_raw_connection, return_raw_connection
from ..errors import CodedHTTPException
from ..services import blob_store, r2_storage
from ..services import disclosure as DISC
from ..services import import_jobs as IJ
from . import import_worker as W

logger = logging.getLogger(__name__)

_HEARTBEAT_INTERVAL_S = 20.0
_INSIGHTS_POLL_INTERVAL_S = 3.0
_INSIGHTS_WAIT_CAP_S = 1800.0  # 30 min max wait inside worker


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _lookup_user(uid: int) -> User:
    with get_db_context() as conn:
        row = conn.execute("SELECT id, email, name FROM users WHERE id = ?", (uid,)).fetchone()
    email = (row["email"] if row and row["email"] else f"user-{uid}@local")
    name = (row["name"] if row and row["name"] else "")
    return User(user_id=str(uid), email=email, name=name, picture="")


def _error_code_from_http(exc: HTTPException, default: str = "error") -> str:
    code = getattr(exc, "code", None)
    if code and code in IJ.IMPORT_ERRORS:
        return code
    if isinstance(exc.detail, dict):
        dc = exc.detail.get("code")
        if dc and dc in IJ.IMPORT_ERRORS:
            return dc
    if exc.status_code == 413:
        return "too_large"
    if exc.status_code == 429:
        return "busy"
    if exc.status_code == 503:
        return "reader_unavailable"
    return default


def _make_heartbeat_log(ctx: W.ImportJobContext, stage_key: str, prefix: str = ""):
    """Return a `log(msg)` callable that refreshes `heartbeat_at` every ~20s
    so long scoring/annotation steps never trip `STALE_HEARTBEAT_MINUTES`."""
    last_beat = [time.monotonic()]

    def _log(msg: str) -> None:
        # HUD-66: never log raw APOE calls from any downstream helper.
        if not DISC.mentions_apoe(str(msg)):
            logger.info("import[%s/%s] %s%s", ctx.job_id[:8], stage_key, prefix, msg)
        now = time.monotonic()
        if now - last_beat[0] >= _HEARTBEAT_INTERVAL_S:
            last_beat[0] = now
            ctx.stage(stage_key, status="running")

    return _log


# ---------------------------------------------------------------------------
# Shared post-load genome pipeline (`qc` -> `annotations` -> `scoring` -> `synthesis`)
# ---------------------------------------------------------------------------

def _run_post_load_genome_stages(
    ctx: W.ImportJobContext,
    *,
    platform: str,
    file_sha256: Optional[str] = None,
    vcf_path: Optional[str] = None,
) -> dict[str, Any]:
    """Run checkpointed downstream stages after `load_variants` has committed."""
    uid = int(ctx.user_id)
    uid_str = str(uid)
    done = ctx.completed_stages()
    meta: dict[str, Any] = {}

    # Stage: qc
    if "qc" not in done:
        ctx.stage("qc", status="running", detail="Running genotype quality checks…")
        from ..services import genome_qc
        qc_log = _make_heartbeat_log(ctx, "qc")
        with get_db_context() as conn:
            genome_qc.run_qc(
                conn, uid,
                job_id=None,
                vcf_path=vcf_path,
                file_sha256=file_sha256,
                platform=platform,
                log=qc_log,
            )
            blocks = genome_qc.qc_blocks(conn, uid)
        if blocks:
            raise W.ImportHandlerError("qc_failed")
        ctx.stage("qc", status="completed", detail="Quality checks passed")

    # Stage: annotations
    if "annotations" not in done:
        ctx.stage("annotations", status="running", detail="Annotating variants…")
        ann_log = _make_heartbeat_log(ctx, "annotations")
        try:
            from ..routers import upload as _U  # noqa: F401 — break upload_dna circular import
            from ..routers.upload_dna import _run_annotations
            _run_annotations(uid_str, None)
        except Exception as exc:  # noqa: BLE001
            ann_log(f"annotation error (non-fatal): {type(exc).__name__}")

        ctx.stage("annotations", status="running", detail="Updating APOE, gene cache & views…")
        try:
            from ..services.apoe import refresh_apoe
            with get_db_context() as conn:
                apoe_res = refresh_apoe(conn, uid_str)
                ann_log(f"APOE call stored ({apoe_res.get('status')})")
        except Exception as exc:  # noqa: BLE001
            ann_log(f"APOE refresh error (non-fatal): {type(exc).__name__}")

        try:
            from ..services.gene_cache import refresh_user_gene_cache
            n_sym = refresh_user_gene_cache(uid_str)
            ann_log(f"gene cache: {n_sym} symbols")
        except Exception as exc:  # noqa: BLE001
            ann_log(f"gene cache error (non-fatal): {type(exc).__name__}")

        try:
            from ..services.supplement_engine import generate_recommendations
            generate_recommendations(uid_str)
        except Exception as exc:  # noqa: BLE001
            ann_log(f"supplement refresh error (non-fatal): {type(exc).__name__}")

        try:
            from ..services.genome_views import refresh_genome_views
            refresh_genome_views(log=ann_log)
        except Exception as exc:  # noqa: BLE001
            ann_log(f"genome views error (non-fatal): {type(exc).__name__}")

        try:
            from ..services.allele_matches import refresh_allele_matches
            refresh_allele_matches(uid, log=ann_log)
        except Exception as exc:  # noqa: BLE001
            ann_log(f"allele matches error (non-fatal): {type(exc).__name__}")

        ctx.stage("annotations", status="completed", detail="Annotations updated", data_ready=True)

    # Stage: scoring (PRS, AlphaGenome AVI, WGS stages, PGx, haplogroups)
    if "scoring" not in done:
        ctx.stage("scoring", status="running", detail="Scoring polygenic risk…")
        score_log = _make_heartbeat_log(ctx, "scoring")
        try:
            from ..services.prs_stage import run_prs_stage
            with get_db_context() as conn:
                run_prs_stage(conn, uid, reason="genome loaded", log=score_log)
        except Exception as exc:  # noqa: BLE001
            score_log(f"PRS stage error (non-fatal): {type(exc).__name__}")

        is_array = platform == "array"
        if not is_array:
            ctx.stage("scoring", status="running", detail="Scoring regulatory impact (AlphaGenome)…")
            try:
                from pipeline.alphagenome_client import seed_alphagenome_avi
                with get_db_context() as conn:
                    avi_stats = seed_alphagenome_avi(conn, uid, log=score_log)
                    meta["avi_scored"] = int(avi_stats.get("scored") or 0)
            except Exception as exc:  # noqa: BLE001
                score_log(f"AlphaGenome AVI error (non-fatal): {type(exc).__name__}")

            ctx.stage("scoring", status="running", detail="Running clinical & carrier WGS panels…")
            try:
                from ..services.wgs_stages import run_stage as run_wgs_stage
                with get_db_context() as conn:
                    run_wgs_stage(conn, uid, log=score_log)
            except Exception as exc:  # noqa: BLE001
                score_log(f"WGS stages error (non-fatal): {type(exc).__name__}")

        ctx.stage("scoring", status="running", detail="Computing pharmacogenomics & ancestry…")
        try:
            from pipeline.genome_tools import run_haplogroups_for_user, run_pgx_for_user
        except ImportError:
            score_log("genome_tools unavailable; skipping PGx & haplogroups")
        else:
            try:
                run_pgx_for_user(uid, log=score_log)
            except Exception as exc:  # noqa: BLE001
                score_log(f"PGx error (non-fatal): {type(exc).__name__}")
            try:
                with get_db_context() as conn:
                    conn.execute("DELETE FROM user_haplogroups WHERE user_id = ?", (uid,))
                    conn.commit()
            except Exception as exc:  # noqa: BLE001
                score_log(f"haplogroup clear error (non-fatal): {type(exc).__name__}")
            try:
                run_haplogroups_for_user(uid, log=score_log)
            except Exception as exc:  # noqa: BLE001
                score_log(f"haplogroup error (non-fatal): {type(exc).__name__}")

        ctx.stage("scoring", status="completed", detail="PRS, PGx & ancestry complete")

    # Stage: synthesis (Genome & Labs Brief + DNA Insights)
    if "synthesis" not in done:
        ctx.stage("synthesis", status="running", detail="Generating Genome & Labs Brief…")
        synth_log = _make_heartbeat_log(ctx, "synthesis")
        try:
            from ..services.genome_brief import can_generate_brief, generate_and_store_brief
            if can_generate_brief():
                with get_db_context() as conn:
                    targets = [False]
                    if not DISC.apoe_hidden(conn, uid):
                        targets.append(True)
                for flag in targets:
                    ctx.check_canceled()
                    with get_db_context() as conn:
                        generate_and_store_brief(conn, uid, include_apoe=flag)
                meta["brief_generated"] = True
        except W.JobCanceled:
            raise
        except Exception as exc:  # noqa: BLE001
            synth_log(f"brief generation error (non-fatal): {type(exc).__name__}")

        ctx.stage("synthesis", status="running", detail="Generating DNA insights…")
        try:
            from ..services import dna_insights as DI
            started = DI.start_generation(uid_str)
            meta["insights_started"] = bool(started)
            # Poll `dna_insights_runs` so the import card tracks synthesis to completion
            # and forwards cooperative cancel cleanly.
            wait_started = time.monotonic()
            last_beat = wait_started
            last_msg = None
            while time.monotonic() - wait_started < _INSIGHTS_WAIT_CAP_S:
                try:
                    ctx.check_canceled()
                except W.JobCanceled:
                    try:
                        DI.request_cancel(uid_str)
                    except Exception:  # noqa: BLE001
                        pass
                    raise
                with get_db_context() as conn:
                    DI.heal_stale_run(conn, uid_str)
                    row = conn.execute(
                        "SELECT status, progress, progress_message FROM dna_insights_runs WHERE user_id = ?",
                        (uid,),
                    ).fetchone()
                if not row:
                    break
                st = row["status"]
                if st not in ("generating", "pending"):
                    meta["insights_status"] = st
                    break
                msg = row["progress_message"] or "Generating DNA insights…"
                now_t = time.monotonic()
                if msg != last_msg or (now_t - last_beat) >= _HEARTBEAT_INTERVAL_S:
                    last_msg = msg
                    last_beat = now_t
                    ctx.stage("synthesis", status="running", detail=msg)
                time.sleep(_INSIGHTS_POLL_INTERVAL_S)
        except W.JobCanceled:
            raise
        except Exception as exc:  # noqa: BLE001
            synth_log(f"DNA insights error (non-fatal): {type(exc).__name__}")

        ctx.stage("synthesis", status="completed", detail="Brief & DNA insights ready")

    return meta


# ---------------------------------------------------------------------------
# 1a. Whole Genome — `.genome` bundle
# ---------------------------------------------------------------------------

def handle_genome_bundle(ctx: W.ImportJobContext) -> None:
    from ..services import genome_bundle as GB
    from ..services.genome_store import ImportInProgress

    uid = int(ctx.user_id)
    done = ctx.completed_stages()
    summary: dict[str, Any] = dict(ctx.checkpoint.get("load_summary") or {})
    archive_sha = ctx.checkpoint.get("archive_sha256")

    if "load_variants" not in done:
        if not ctx.file_path or not ctx.file_path.is_file():
            raise W.ImportHandlerError("file_expired")

        if "verify" not in done:
            ctx.stage("verify", status="running", detail="Verifying archive checksum…")
            archive_sha = _sha256_file(ctx.file_path)
            ctx.stage(
                "verify",
                status="completed",
                detail="Archive verified",
                checkpoint_patch={"archive_sha256": archive_sha},
            )

        def _stage_cb(key: str, status: str, detail: Optional[str] = None,
                      current: Optional[int] = None, total: Optional[int] = None):
            ctx.stage(
                key,
                status=status,
                detail=detail,
                current=current,
                total=total,
                data_ready=(key == "load_variants" and status == "completed"),
            )

        try:
            res = GB.import_bundle(
                ctx.file_path,
                str(uid),
                filename=ctx.filename,
                archive_sha256=archive_sha,
                job_id=None,
                log=_make_heartbeat_log(ctx, "load_variants"),
                verify_hashes=True,
                scratch_parent=ctx.file_path.parent,
                stage_cb=_stage_cb,
            )
        except GB.BundleError as exc:
            raise W.ImportHandlerError(exc.code) from None
        except ImportInProgress:
            raise W.ImportHandlerError("busy") from None

        summary = {
            "variants": res.variants,
            "schema_version": res.schema_version,
            "pgx_calls": res.pgx_calls,
            "prs_scores": res.prs_scores,
            "depth_sites": res.depth_sites,
            "callable_blocks": res.callable_blocks,
        }
        ctx.stage(
            "load_variants",
            status="completed",
            detail=f"Loaded {res.variants:,} variants",
            current=res.variants,
            total=res.variants,
            data_ready=True,
            checkpoint_patch={"load_summary": summary},
        )

    post = _run_post_load_genome_stages(ctx, platform="wgs", file_sha256=archive_sha)
    summary.update(post)
    vcount = summary.get("variants")
    line = f"Imported {vcount:,} variants" if isinstance(vcount, int) and vcount > 0 else "Whole genome imported"
    ctx.complete(result_summary=summary, status_line=line, cleanup_files=True)


# ---------------------------------------------------------------------------
# 1b. Whole Genome — VCF / VCF.GZ
# ---------------------------------------------------------------------------

def handle_vcf(ctx: W.ImportJobContext) -> None:
    from ..routers import upload as _U  # noqa: F401 — break upload_dna circular import
    from ..routers import upload_dna as UD
    from ..services import genome_store as GS
    from ..services.genome_bundle import genotype_fields

    uid = int(ctx.user_id)
    done = ctx.completed_stages()
    summary: dict[str, Any] = dict(ctx.checkpoint.get("load_summary") or {})
    file_sha = ctx.checkpoint.get("archive_sha256")

    if "load_variants" not in done:
        if not ctx.file_path or not ctx.file_path.is_file():
            raise W.ImportHandlerError("file_expired")

        if "verify" not in done:
            ctx.stage("verify", status="running", detail="Verifying VCF file…")
            file_sha = _sha256_file(ctx.file_path)
            ctx.stage(
                "verify",
                status="completed",
                detail="File verified",
                checkpoint_patch={"archive_sha256": file_sha},
            )

        ctx.stage("unpack", status="running", detail="Inspecting VCF header & build…")
        try:
            from cyvcf2 import VCF
        except ImportError:
            raise W.ImportHandlerError("providers") from None

        log = _make_heartbeat_log(ctx, "unpack")
        try:
            pre = UD._preflight_vcf(str(ctx.file_path), VCF, log)
        except UD.VCFRejected as exc:
            raise W.ImportHandlerError(exc.code) from None
        except Exception:
            raise W.ImportHandlerError("malformed_input") from None

        est_total = UD._estimate_vcf_variant_count(str(ctx.file_path))
        coarsened_total = (est_total // 10_000) * 10_000 if est_total >= 10_000 else est_total

        normalized_path: Optional[Path] = None
        read_path = ctx.file_path
        rename_in_norm = pre["chrom_style"] == "ensembl"
        from pipeline.clinvar_vcf import CACHE_DIR, CHROM_RENAME, normalize_vcf
        try:
            ref_dir = CACHE_DIR / "reference"
            ref_path = ref_dir / "hg38.fa.bgz"
            if not ref_path.is_file():
                from ..services.imports.genome_array.reference import verify_reference
                if blob_store.hydrate_reference_file(ref_path, "reference/hg38.fa.bgz", log=log):
                    for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                        (ref_dir / sidecar).unlink(missing_ok=True)
                    try:
                        verify_reference(ref_path, log=log)
                    except Exception:
                        ref_path.unlink(missing_ok=True)
                        for sidecar in ("hg38.fa.bgz.sha256", "hg38.fa.bgz.fai", "hg38.fa.bgz.gzi"):
                            (ref_dir / sidecar).unlink(missing_ok=True)
                        raise
            if ref_path.is_file():
                ctx.stage("unpack", status="running", detail="Normalizing VCF variants…")
                norm_dir = Path(tempfile.mkdtemp(prefix="vcf_norm_", dir=ctx.file_path.parent))
                normalized_path = norm_dir / "normalized.vcf.gz"
                normalize_vcf(
                    ctx.file_path, ref_path, normalized_path,
                    rename_chroms=rename_in_norm, primary_only=False, log=log,
                )
                read_path = normalized_path
        except Exception as exc:  # noqa: BLE001 — fall back to direct VCF read if bcftools/ref unavailable
            log(f"normalization skipped ({type(exc).__name__}); reading VCF directly")
            if normalized_path and normalized_path.parent.exists():
                shutil.rmtree(normalized_path.parent, ignore_errors=True)
                normalized_path = None

        ctx.stage("unpack", status="completed", detail="Verified GRCh38 VCF")
        ctx.stage("callability", status="skipped", detail="VCF does not carry callable regions")

        try:
            ctx.stage("load_variants", status="running", detail="Loading VCF variants…", current=0, total=coarsened_total)
            vcf = VCF(str(read_path))
            has_dp = UD._header_has_format(vcf, "DP")
            has_gq = UD._header_has_format(vcf, "GQ")
            user_esc = str(uid)

            def _batches():
                buf: list[str] = []
                for variant in vcf:
                    lines = UD._vcf_record_lines(
                        variant, user_esc,
                        split_multiallelic=(normalized_path is None),
                        has_dp=has_dp,
                        has_gq=has_gq,
                        genotype_fields=genotype_fields,
                        chrom_rename=CHROM_RENAME,
                    )
                    if lines:
                        buf.extend(lines)
                        if len(buf) >= 50_000:
                            yield buf
                            buf = []
                if buf:
                    yield buf

            last_n = [0]
            last_t = [time.monotonic()]

            def _progress(n: int):
                now_t = time.monotonic()
                if n - last_n[0] >= 100_000 or now_t - last_t[0] >= 5.0:
                    last_n[0] = n
                    last_t[0] = now_t
                    shown = (n // 10_000) * 10_000 if n >= 10_000 else n
                    if coarsened_total:
                        shown = min(shown, coarsened_total)
                    msg = f"Loading variants: {shown:,}" + (f" / {coarsened_total:,}" if coarsened_total else "")
                    ctx.stage("load_variants", status="running", detail=msg, current=shown, total=coarsened_total)

            def _snapshot(load_cur, platform):
                from ..services.genome_qc import snapshot_concordance_sample
                snapshot_concordance_sample(load_cur, uid, platform=platform, log=log)

            raw = get_raw_connection()
            try:
                outcome = GS.load_genome(
                    raw, uid,
                    GS.GenomeSource(kind="wgs_vcf", build_in="GRCh38", file_sha256=file_sha),
                    _batches(),
                    UD.VCF_COPY_COLUMNS,
                    log=log,
                    progress=_progress,
                    snapshot=_snapshot,
                    clear_bundles=True,
                    clear_tabix_blocks=True,
                )
            finally:
                return_raw_connection(raw)
        except GS.ImportInProgress:
            raise W.ImportHandlerError("busy") from None
        except W.JobCanceled:
            raise
        except Exception as exc:
            logger.warning("vcf import failed (%s)", type(exc).__name__)
            raise W.ImportHandlerError("malformed_input") from None
        finally:
            if normalized_path and normalized_path.parent.exists():
                shutil.rmtree(normalized_path.parent, ignore_errors=True)

        visible = outcome.visible_rows if outcome.visible_rows is not None else outcome.rows
        summary = {"variants": visible}
        ctx.stage(
            "load_variants",
            status="completed",
            detail=f"Loaded {visible:,} variants",
            current=visible,
            total=visible,
            data_ready=True,
            checkpoint_patch={"load_summary": summary},
        )

    post = _run_post_load_genome_stages(
        ctx, platform="wgs", file_sha256=file_sha,
        vcf_path=str(ctx.file_path) if ctx.file_path and ctx.file_path.is_file() else None,
    )
    summary.update(post)
    vcount = summary.get("variants")
    line = f"Imported {vcount:,} variants" if isinstance(vcount, int) and vcount > 0 else "VCF imported"
    ctx.complete(result_summary=summary, status_line=line, cleanup_files=True)


# ---------------------------------------------------------------------------
# 1c. SNP Array (23andMe / AncestryDNA) — strict D1 immediate deletion
# ---------------------------------------------------------------------------

def handle_array(ctx: W.ImportJobContext) -> None:
    from ..services.imports import contract, genome_array as GA
    from ..services.genome_store import ImportInProgress

    uid = int(ctx.user_id)
    done = ctx.completed_stages()
    summary: dict[str, Any] = dict(ctx.checkpoint.get("load_summary") or {})
    file_sha = ctx.checkpoint.get("archive_sha256")
    is_primary = bool(ctx.checkpoint.get("is_primary", True))

    if "load_variants" not in done:
        if not ctx.file_path or not ctx.file_path.is_file():
            raise W.ImportHandlerError("file_expired")

        try:
            ctx.stage("parse", status="running", detail="Reading raw DNA data…")
            sniffed = GA.sniff(ctx.file_path)
            if sniffed and sniffed.startswith("refused:"):
                raise W.ImportHandlerError("refused_vendor")
            if sniffed not in ("23andme", "ancestry"):
                raise W.ImportHandlerError("unsupported_format")

            file_sha = _sha256_file(ctx.file_path)
            log = _make_heartbeat_log(ctx, "parse")
            try:
                providers = GA.production_providers(log=log)
            except Exception:
                raise W.ImportHandlerError("providers") from None

            ic = contract.ImportContext(
                user_id=uid,
                filename=ctx.filename,
                now=datetime.now(timezone.utc),
                providers=providers,
                options={"replace": bool(ctx.options.get("replace", True)), "log": log},
            )
            parsed = GA.parse(ctx.file_path, ic)
            # HUD-109: use the visible call count from genome_sources (excludes hidden APOE positions).
            _src = next((r.values for r in parsed.records if r.table == "genome_sources"), {})
            visible_calls = int((_src.get("counts") or {}).get("called") or 0)
            ctx.stage(
                "parse",
                status="completed",
                detail=f"Read {visible_calls:,} calls",
                checkpoint_patch={"archive_sha256": file_sha},
            )

            ctx.stage("load_variants", status="running", detail="Loading genotype calls…")
            imp_sum = GA.load(None, parsed, ic)
        except W.ImportHandlerError:
            raise
        except contract.ImportError as exc:
            raise W.ImportHandlerError(getattr(exc, "code", "malformed_input")) from None
        except ImportInProgress:
            raise W.ImportHandlerError("busy") from None
        finally:
            # D1 privacy rule: delete raw SNP array upload immediately after parse/load.
            IJ.safe_unlink_upload(str(ctx.file_path))
            if ctx.secondary_file_path:
                IJ.safe_unlink_upload(str(ctx.secondary_file_path))

        det = imp_sum.detected or {}
        is_primary = bool(det.get("primary", True))
        summary = {
            "vendor": det.get("vendor"),
            "chip": det.get("chip"),
            "primary": is_primary,
            "variants": visible_calls,
            "concordance": det.get("concordance"),
        }
        ctx.stage(
            "load_variants",
            status="completed",
            detail=(f"Loaded {visible_calls:,} calls" if is_primary else "Compared against whole genome"),
            current=visible_calls,
            total=visible_calls,
            data_ready=True,
            checkpoint_patch={"load_summary": summary, "is_primary": is_primary},
        )

    if not is_primary:
        for sk in ("qc", "annotations", "scoring", "synthesis"):
            ctx.stage(sk, status="skipped", detail="Whole genome remains primary")
        ctx.complete(
            result_summary=summary,
            status_line="Array compared against whole genome",
            cleanup_files=True,
        )
        return

    post = _run_post_load_genome_stages(ctx, platform="array", file_sha256=file_sha)
    summary.update(post)
    vcount = summary.get("variants")
    line = f"Imported {vcount:,} calls" if isinstance(vcount, int) and vcount > 0 else "DNA array imported"
    ctx.complete(result_summary=summary, status_line=line, cleanup_files=True)


# ---------------------------------------------------------------------------
# 2. Lab PDFs
# ---------------------------------------------------------------------------

def handle_lab_pdf(ctx: W.ImportJobContext) -> None:
    from ..routers import upload as U

    if not ctx.file_path or not ctx.file_path.is_file():
        raise W.ImportHandlerError("file_expired")
    if ctx.file_path.stat().st_size > U.BLOOD_TEST_MAX_UPLOAD_SIZE:
        raise W.ImportHandlerError("too_large")

    uid = int(ctx.user_id)
    user = _lookup_user(uid)
    content = ctx.file_path.read_bytes()
    sha = hashlib.sha256(content).hexdigest()

    ctx.stage("extract", status="running", detail="Checking report…")
    dup = U._lab_duplicate_by_file(user, sha)
    if dup is not None:
        ctx.stage("extract", status="completed", detail="Duplicate report detected")
        ctx.stage("parse", status="skipped", detail="Already imported")
        ctx.stage("save", status="skipped", detail="Already imported")
        ctx.complete(
            result_summary={
                "report_id": dup.report_id,
                "lab_name": dup.lab_name,
                "test_date": dup.test_date,
                "biomarkers_count": dup.biomarkers_count,
                "flagged_count": dup.flagged_count,
                "duplicate": True,
                "duplicate_match": dup.duplicate_match,
            },
            status_line="Already imported",
            cleanup_files=True,
        )
        return

    def _stage_cb(key: str, status: str, detail: Optional[str] = None):
        ctx.stage(key, status=status, detail=detail)

    token = U._LAB_UPLOAD_SHA.set(sha)
    try:
        res = asyncio.run(U._process_blood_test_bytes(content, ctx.filename, user, stage_cb=_stage_cb))
    except HTTPException as exc:
        code = _error_code_from_http(exc, default="upload_failed")
        raise W.ImportHandlerError(code) from None
    finally:
        U._LAB_UPLOAD_SHA.reset(token)

    summary = {
        "report_id": res.report_id,
        "lab_name": res.lab_name,
        "test_date": res.test_date,
        "biomarkers_count": res.biomarkers_count,
        "flagged_count": res.flagged_count,
        "abnormal_count": res.abnormal_count,
        "critical_count": res.critical_count,
        "parser": res.parser,
        "partial": res.partial,
        "duplicate": res.duplicate,
        "duplicate_match": res.duplicate_match,
        "dropped_count": res.dropped_count,
    }
    line = (
        "Already imported" if res.duplicate
        else f"Imported {res.biomarkers_count} biomarkers"
    )
    ctx.complete(result_summary=summary, status_line=line, cleanup_files=True)


# ---------------------------------------------------------------------------
# 3. Strong Workouts CSV
# ---------------------------------------------------------------------------

def handle_strong_csv(ctx: W.ImportJobContext) -> None:
    from ..routers import upload as _U  # noqa: F401 — break upload_workout circular import
    from ..routers import upload_workout as UW

    if not ctx.file_path or not ctx.file_path.is_file():
        raise W.ImportHandlerError("file_expired")

    uid = int(ctx.user_id)
    clear_existing = bool(ctx.options.get("clear_existing") or ctx.options.get("replace"))

    def _stage_cb(key: str, status: str, detail: Optional[str] = None):
        ctx.stage(key, status=status, detail=detail)

    try:
        with get_db_context() as conn:
            res = UW.import_strong_csv_path(
                conn, uid, ctx.file_path, clear_existing=clear_existing, stage_cb=_stage_cb,
            )
    except HTTPException as exc:
        raise W.ImportHandlerError(_error_code_from_http(exc, default="unsupported_format")) from None

    summary = {
        "workouts_imported": res.workouts_imported,
        "sets_imported": res.sets_imported,
        "first_date": res.first_date,
        "last_date": res.last_date,
    }
    line = f"Imported {res.workouts_imported:,} workouts ({res.sets_imported:,} sets)"
    ctx.complete(result_summary=summary, status_line=line, cleanup_files=True)


# ---------------------------------------------------------------------------
# 4. Food Log Exports (two-phase: preview -> awaiting_confirmation -> import)
# ---------------------------------------------------------------------------

def handle_food_export(ctx: W.ImportJobContext) -> None:
    from ..routers import food_import as FI
    from ..services.imports import contract, nutrition as N

    from ..services.imports.nutrition.load import conflicts_for, production_wall_time

    if not ctx.file_path or not ctx.file_path.is_file():
        raise W.ImportHandlerError("file_expired")

    uid = int(ctx.user_id)
    confirmed = bool(ctx.checkpoint.get("confirmed"))

    if not confirmed:
        ctx.stage("parse", status="running", detail="Reading food log export…")
        try:
            with open(ctx.file_path, "rb") as f:
                head = f.read(4096)
            vendor = N.detect(ctx.file_path, head)
            if not vendor:
                raise W.ImportHandlerError("unsupported_format")
            if vendor in N.DISABLED_VENDORS:
                raise W.ImportHandlerError("vendor_unavailable")

            ic = contract.ImportContext(
                user_id=uid,
                filename=ctx.filename,
                now=datetime.now(timezone.utc),
                options={"preview": True},
            )
            parsed = N.parse(ctx.file_path, ic)
            with get_db_context() as conn:
                conflicts = conflicts_for(conn, uid, parsed)
        except W.ImportHandlerError:
            raise
        except contract.ImportError as exc:
            raise W.ImportHandlerError(getattr(exc, "code", "malformed_input")) from None

        det = parsed.summary.detected or {}
        energy_unit = det.get("energy_unit") or "kcal"
        energy_src = FI.energy_unit_source(det)
        median_kcal = det.get("median_day_kcal")
        raw_gran = det.get("granularity") or []
        gran_list = list(raw_gran) if isinstance(raw_gran, (list, tuple)) else [str(raw_gran)]
        gran_labels = [N.LABELS["granularity"][g] for g in gran_list if g in N.LABELS["granularity"]]
        vendor_key = det.get("vendor") or vendor
        n_days = int(det.get("days") or 0)
        n_rows = int(parsed.summary.stored or 0)

        conflicts_msg = None
        if conflicts:
            conflicts_msg = N.LABELS["conflicts"].format(n=len(conflicts))

        preview = {
            "vendor": vendor_key,
            "vendor_label": N.VENDOR_LABEL.get(vendor_key, vendor_key),
            "container": det.get("container"),
            "granularity": gran_list,
            "granularity_label": gran_labels,
            "date_from": det.get("date_from"),
            "date_to": det.get("date_to"),
            "days": n_days,
            "rows": n_rows,
            "skipped": dict(parsed.summary.skipped or {}),
            "energy_unit": energy_unit,
            "energy_unit_source": energy_src,
            "median_day_kcal": median_kcal,
            "conflicts": conflicts,
            "conflicts_message": conflicts_msg,
        }
        ctx.stage("parse", status="completed", detail=f"{preview['vendor_label']} · {n_days} days")
        ctx.await_confirmation(result_summary=preview, status_line="Review & confirm")
        return

    # Phase 2: confirmed -> parse with chosen energy_unit and persist via N.load()
    ctx.stage("import", status="running", detail="Importing food log…")
    choices = ctx.options.get("choices") or {}
    raw_eu = ctx.options.get("energy_unit")
    energy_unit = str(raw_eu).lower() if isinstance(raw_eu, str) and raw_eu.lower() in ("kcal", "kj") else None
    try:
        ic = contract.ImportContext(
            user_id=uid,
            filename=ctx.filename,
            now=datetime.now(timezone.utc),
            providers={"wall_time": production_wall_time(uid)},
            options={
                **({"energy_unit": energy_unit} if energy_unit else {}),
                "choices": choices,
                "log": _make_heartbeat_log(ctx, "import"),
            },
        )
        parsed = N.parse(ctx.file_path, ic)
        imp_sum = N.load(None, parsed, ic)
    except contract.WouldOverwrite:
        ctx.stage("import", status="completed", detail="Already imported")
        ctx.complete(
            result_summary={"duplicate": True},
            status_line="Already imported",
            cleanup_files=True,
        )
        return
    except contract.ImportError as exc:
        raise W.ImportHandlerError(getattr(exc, "code", "malformed_input")) from None

    det = imp_sum.detected or {}
    summary = {
        "import_id": det.get("import_id"),
        "vendor": det.get("vendor"),
        "vendor_label": N.VENDOR_LABEL.get(det.get("vendor") or "", det.get("vendor") or ""),
        "container": det.get("container"),
        "date_from": det.get("date_from"),
        "date_to": det.get("date_to"),
        "days_imported": int(det.get("days_imported") or 0),
        "days_skipped_conflict": int(det.get("days_skipped_conflict") or 0),
        "rows_stored": int(imp_sum.stored or 0),
        "rows_replaced": int(det.get("rows_replaced") or 0),
        "skipped": dict(imp_sum.skipped or {}),
        "duplicate": False,
    }
    ctx.stage("import", status="completed", detail=f"Imported {summary['days_imported']} days")
    ctx.complete(
        result_summary=summary,
        status_line=f"Imported {summary['days_imported']} days ({summary['rows_stored']:,} entries)",
        cleanup_files=True,
    )


# ---------------------------------------------------------------------------
# 5. Imaging (DICOM ZIP, Radiology Report PDF, or paired ZIP + PDF)
# ---------------------------------------------------------------------------

def handle_imaging_study(ctx: W.ImportJobContext) -> None:
    from ..routers import upload as _U  # noqa: F401 — break upload_imaging circular import
    from ..routers import upload_imaging as UI
    from ..services import pdf_sandbox

    uid = int(ctx.user_id)
    user = _lookup_user(uid)
    study_type_override = (ctx.options.get("study_type") or "").strip().lower() or None
    if study_type_override not in (None, "ct", "mri", "xray"):
        study_type_override = None

    # Identify which file is DICOM ZIP vs Report PDF (supports single or paired).
    files: list[tuple[Path, str]] = []
    if ctx.file_path and ctx.file_path.is_file():
        files.append((ctx.file_path, ctx.filename))
    if ctx.secondary_file_path and ctx.secondary_file_path.is_file():
        files.append((ctx.secondary_file_path, ctx.secondary_filename or ctx.secondary_file_path.name))
    if not files:
        raise W.ImportHandlerError("file_expired")

    dicom_pair: Optional[tuple[Path, str]] = None
    pdf_pair: Optional[tuple[Path, str]] = None
    for path, fname in files:
        low = fname.lower()
        kind: Optional[str] = None
        if low.endswith(".pdf"):
            kind = "pdf"
        elif low.endswith(".zip"):
            kind = "zip"
        else:
            with open(path, "rb") as f:
                head = f.read(8)
            if pdf_sandbox.looks_like_pdf(head):
                kind = "pdf"
            elif head.startswith(b"PK\x03\x04"):
                kind = "zip"
            else:
                raise W.ImportHandlerError("unsupported_format")
        if kind == "pdf":
            if pdf_pair is not None:
                raise W.ImportHandlerError("unsupported_format")
            pdf_pair = (path, fname)
        else:
            if dicom_pair is not None:
                raise W.ImportHandlerError("unsupported_format")
            dicom_pair = (path, fname)

    user_dir = UI._ensure_upload_dir(user.email)
    upload_root = user_dir.parent
    imaging_dir = user_dir / "imaging"
    imaging_dir.mkdir(parents=True, exist_ok=True)
    reports_dir = imaging_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    dicom_info: Optional[dict[str, Any]] = None
    extract_path: Optional[Path] = None
    report_info: Optional[dict[str, Any]] = None
    report_bytes: Optional[bytes] = None
    r2_uploaded_prefix: Optional[Path] = None
    r2_uploaded_report: Optional[Path] = None
    final_study_dir: Optional[Path] = None
    final_report_path: Optional[Path] = None

    try:
        # Stage 1: extract DICOM ZIP (streaming directly from disk; bounded against zip bombs)
        if dicom_pair is not None:
            ctx.stage("extract", status="running", detail="Extracting DICOM study…")
            extract_path = imaging_dir / f"temp_{uuid.uuid4().hex[:10]}"
            extract_path.mkdir(parents=True, exist_ok=True)
            try:
                from pipeline.dicom_parser import extract_dicom_from_zip
                dicom_info = extract_dicom_from_zip(str(dicom_pair[0]), str(extract_path))
            except Exception as exc:
                logger.warning("imaging worker: dicom extract failed (%s)", type(exc).__name__)
                raise W.ImportHandlerError("dicom_unreadable") from None
            if not dicom_info or not dicom_info.get("instance_count"):
                raise W.ImportHandlerError("dicom_unreadable")
            ctx.stage(
                "extract",
                status="completed",
                detail=f"{dicom_info.get('series_count', 0)} series · {dicom_info.get('instance_count', 0)} slices",
            )
        else:
            ctx.stage("extract", status="skipped", detail="Report PDF only")

        # Stage 2: parse radiology report PDF strictly inside HUD-75 PDF sandbox
        if pdf_pair is not None:
            ctx.stage("parse", status="running", detail="Analyzing radiology report…")
            if pdf_pair[0].stat().st_size > UI.IMAGING_REPORT_MAX_UPLOAD_SIZE:
                raise W.ImportHandlerError("too_large")
            report_bytes = pdf_pair[0].read_bytes()
            if not pdf_sandbox.looks_like_pdf(report_bytes):
                raise W.ImportHandlerError("not_a_pdf")
            try:
                report_info = asyncio.run(UI._parse_imaging_report(report_bytes))
            except HTTPException as exc:
                raise W.ImportHandlerError(_error_code_from_http(exc, default="upload_failed")) from None
            ctx.stage("parse", status="completed", detail="Report parsed")
        else:
            ctx.stage("parse", status="skipped", detail="DICOM archive only")

        # Stage 3: save study, organized per-series dirs, permanent files & R2 mirror
        ctx.stage("save", status="running", detail="Saving imaging study…")
        d = dicom_info or {}
        r = report_info or {}
        detected_type = study_type_override or d.get("study_type") or r.get("study_type") or "xray"
        study_date = d.get("study_date") or r.get("study_date") or datetime.now(timezone.utc).date().isoformat()
        body_part = d.get("body_part") or r.get("body_part")
        facility_name = d.get("facility_name") or r.get("facility_name")
        description = d.get("description") or r.get("summary")
        series_list = d.get("series") or []
        series_count = int(d.get("series_count") or len(series_list))
        instance_count = int(d.get("instance_count") or 0)
        storage_size = (
            sum(f.stat().st_size for f in extract_path.rglob("*") if f.is_file() and not f.is_symlink())
            if extract_path is not None and extract_path.exists()
            else 0
        )
        r2_on = r2_storage.is_uploads_configured()

        with get_db_context() as conn:
            from backend.services.app_rls import set_local_timeouts
            set_local_timeouts(conn, idle_in_transaction="15min")
            cur = conn.execute(
                """
                INSERT INTO imaging_studies (
                    user_id, study_type, study_date, body_part, facility_name, description,
                    series_count, instance_count, storage_size_bytes, report_summary,
                    report_findings, report_impression, storage_path, pdf_report_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                RETURNING id
                """,
                (
                    uid,
                    detected_type,
                    study_date,
                    body_part,
                    facility_name,
                    description,
                    series_count,
                    instance_count,
                    storage_size,
                    r.get("summary"),
                    r.get("findings"),
                    r.get("impression"),
                ),
            )
            study_id = int(cur.fetchone()["id"])

            storage_path_str: Optional[str] = None
            report_path_str: Optional[str] = None

            if extract_path is not None and dicom_info is not None:
                def _safe_series_num(s_dict: dict[str, Any]) -> int:
                    val = s_dict.get("series_number")
                    if isinstance(val, int) and not isinstance(val, bool):
                        return val
                    return 0

                # Organize files into per-series subdirectories (matches upload_imaging.py & imaging.py reader).
                for s in series_list:
                    series_sub = extract_path / str(_safe_series_num(s))
                    series_sub.mkdir(parents=True, exist_ok=True)
                    for f in s.get("files") or []:
                        src = Path(f)
                        if src.exists():
                            dst = series_sub / src.name
                            if src != dst:
                                shutil.move(str(src), str(dst))

                final_study_dir = imaging_dir / str(study_id)
                if final_study_dir.exists():
                    shutil.rmtree(final_study_dir)
                shutil.move(str(extract_path), str(final_study_dir))
                extract_path = None
                storage_path_str = str(final_study_dir)

                for s in series_list:
                    s_num = _safe_series_num(s)
                    series_final = final_study_dir / str(s_num)
                    conn.execute(
                        """
                        INSERT INTO imaging_series (
                            study_id, series_uid, series_number, series_description,
                            modality, instance_count, storage_path
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            study_id,
                            s.get("series_uid"),
                            s_num,
                            s.get("series_description"),
                            s.get("modality"),
                            int(s.get("instance_count") or 0),
                            str(series_final),
                        ),
                    )
                if r2_on:
                    r2_uploaded_prefix = final_study_dir
                    for fp in sorted(final_study_dir.rglob("*")):
                        if fp.is_file() and not fp.is_symlink():
                            blob_store.put_upload_file(
                                fp, fp, content_type="application/dicom",
                                remove_src_on_r2=False, root=upload_root,
                            )

            if report_bytes is not None:
                final_report_path = reports_dir / f"report_{study_id}.pdf"
                final_report_path.write_bytes(report_bytes)
                os.chmod(final_report_path, 0o600)
                report_path_str = str(final_report_path)
                if r2_on:
                    r2_uploaded_report = final_report_path
                    blob_store.put_upload_file(
                        final_report_path, final_report_path,
                        content_type="application/pdf",
                        remove_src_on_r2=True, root=upload_root,
                    )

            conn.execute(
                "UPDATE imaging_studies SET storage_path = ?, pdf_report_path = ? WHERE id = ? AND user_id = ?",
                (storage_path_str, report_path_str, study_id, uid),
            )
            conn.commit()

        # Commit succeeded: clear rollback guards so a late cancel cannot delete committed blobs.
        local_dicom_cleanup = final_study_dir if r2_on else None
        r2_uploaded_prefix = None
        r2_uploaded_report = None
        final_study_dir = None
        final_report_path = None

        # After commit, remove local DICOM dir when mirrored to R2.
        if local_dicom_cleanup is not None and local_dicom_cleanup.exists():
            shutil.rmtree(local_dicom_cleanup, ignore_errors=True)

        ctx.stage("save", status="completed", detail="Study saved")
        summary = {
            "study_id": study_id,
            "study_type": detected_type,
            "study_date": study_date,
            "body_part": body_part,
            "series_count": series_count,
            "instance_count": instance_count,
            "has_report": bool(report_info is not None),
        }
        label = (detected_type or "imaging").upper()
        ctx.complete(result_summary=summary, status_line=f"Saved {label} study", cleanup_files=True)
    except BaseException:
        if r2_uploaded_prefix is not None:
            try:
                blob_store.delete_upload_prefix(r2_uploaded_prefix, root=upload_root)
            except Exception:  # noqa: BLE001
                pass
        if r2_uploaded_report is not None:
            try:
                blob_store.delete_upload(r2_uploaded_report, root=upload_root)
            except Exception:  # noqa: BLE001
                pass
        if final_study_dir is not None and final_study_dir.exists():
            shutil.rmtree(final_study_dir, ignore_errors=True)
        if final_report_path is not None and final_report_path.exists():
            final_report_path.unlink(missing_ok=True)
        raise
    finally:
        if extract_path is not None and extract_path.exists():
            shutil.rmtree(extract_path, ignore_errors=True)


# ---------------------------------------------------------------------------
# 6. Read Depth (`depth.tsv` / `mosdepth` `.bed(.gz)`)
# ---------------------------------------------------------------------------

def handle_depth(ctx: W.ImportJobContext) -> None:
    from pipeline import depth as D
    from ..services.genome_store import ImportInProgress

    if not ctx.file_path or not ctx.file_path.is_file():
        raise W.ImportHandlerError("file_expired")

    uid = int(ctx.user_id)
    log = _make_heartbeat_log(ctx, "load_depth")

    ctx.stage("load_depth", status="running", detail="Loading read depth…")
    try:
        with get_db_context() as conn:
            stats = D.import_depth(conn, uid, ctx.file_path, source=ctx.filename, log=log)
    except ImportInProgress:
        raise W.ImportHandlerError("busy") from None
    except (ValueError, gzip.BadGzipFile, UnicodeDecodeError, OSError):
        raise W.ImportHandlerError("malformed_input") from None

    stored = int(stats.get("stored") or 0)
    read_n = int(stats.get("read") or 0)
    ctx.stage("load_depth", status="completed", detail=f"Loaded {stored:,} asserted sites")

    ctx.stage("recall_apoe", status="running", detail="Updating callability & panels…")
    recall_log = _make_heartbeat_log(ctx, "recall_apoe")
    try:
        with get_db_context() as conn:
            after = D.after_depth_loaded(conn, uid, log=recall_log)
            conn.commit()
    except ImportInProgress:
        raise W.ImportHandlerError("busy") from None

    ctx.stage("recall_apoe", status="completed", detail="Callability updated")
    # HUD-66: never persist raw APOE diplotype into `import_jobs.result_summary_json`.
    summary = {
        "sites_read": read_n,
        "sites_stored": stored,
        "apoe_recalled": True,
        "pharmcat": after.get("pharmcat") if isinstance(after, dict) else None,
    }
    ctx.complete(
        result_summary=summary,
        status_line=f"Loaded depth at {stored:,} sites",
        cleanup_files=True,
    )


def register_default_handlers() -> None:
    """Register all 6 Imports v2 domain handlers on `import_worker`."""
    W.register_handler("genome_bundle", handle_genome_bundle)
    W.register_handler("vcf", handle_vcf)
    W.register_handler("array", handle_array)
    W.register_handler("lab_pdf", handle_lab_pdf)
    W.register_handler("strong_csv", handle_strong_csv)
    W.register_handler("food_export", handle_food_export)
    W.register_handler("imaging_study", handle_imaging_study)
    W.register_handler("depth", handle_depth)
