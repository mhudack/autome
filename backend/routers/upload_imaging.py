"""Imaging upload routes and DICOM / report PDF processors.

Mounted on backend.routers.upload.router (prefix /api/upload).
"""

import logging
import shutil
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from ..auth.dependencies import User, require_auth

logger = logging.getLogger(__name__)
router = APIRouter()


def get_db_context():
    from . import upload as _parent
    return _parent.get_db_context()


def _ensure_upload_dir(user_email: str) -> Path:
    from . import upload as _parent
    return _parent._ensure_upload_dir(user_email)


def _log_failure(*args, **kwargs):
    from . import upload as _parent
    return _parent._log_failure(*args, **kwargs)


from .upload import BLOOD_TEST_MAX_UPLOAD_SIZE, MAX_IMAGING_UPLOAD_SIZE, ImagingUploadResult  # noqa: E402

# =============================================================================
# Imaging Upload (CT/MRI/X-Ray - DICOM ZIP or Report PDF)
# =============================================================================

# Whose uid reads uploaded PDFs, said once at startup (HUD-75).
def _log_pdf_sandbox_mode() -> None:
    from ..services import pdf_sandbox
    pdf_sandbox.log_mode()


router.add_event_handler("startup", _log_pdf_sandbox_mode)

# A radiology report is a few pages of text: the blood-test cap fits it.
IMAGING_REPORT_MAX_UPLOAD_SIZE = BLOOD_TEST_MAX_UPLOAD_SIZE

# People with an imaging report PDF in flight: one at a time per person, so
# nobody holds both sandbox slots. Only touched on the event loop.
#
# Per process (HUD-102, accepted): uvicorn runs one worker (start.sh passes
# no --workers, and --reload allows only one), so this process is all of
# them. With several workers a person could hold one PDF per worker; the
# broker's own SLOTS cap still holds across all of them.
_IMAGING_REPORT_IN_FLIGHT: set = set()


def _imaging_refusal(status: int, code: str, detail: str, headers: Optional[dict] = None):
    from ..errors import CodedHTTPException
    return CodedHTTPException(status_code=status, code=code, detail=detail, headers=headers)


async def _read_imaging_report(report_file: UploadFile) -> bytes:
    """The report's bytes, refused before any parser sees them if they're
    over the cap or don't start like a PDF. Reads one byte past the cap
    rather than the whole body."""
    from ..services import pdf_sandbox
    from . import upload as _parent
    max_size = _parent.IMAGING_REPORT_MAX_UPLOAD_SIZE
    content = await report_file.read(max_size + 1)
    if len(content) > max_size:
        raise _imaging_refusal(
            400, "too_large", f"This PDF is over "
            f"{max_size // (1024 * 1024)} MB. Upload a smaller copy.")
    if not pdf_sandbox.looks_like_pdf(content):
        raise _imaging_refusal(400, "not_a_pdf", "This file isn't a PDF. Upload the PDF of your report.")
    return content


_IMAGING_STUDY_TYPES = ("ct", "mri", "xray")
_IMAGING_SHORT_FIELDS = {"body_part": 200, "facility_name": 300}
_IMAGING_LONG_FIELDS = {"summary": 2000, "findings": 20000, "impression": 20000}


def _clean_imaging_result(result) -> dict:
    """Only the fields the routes store, each checked: the child that
    produced them read a hostile file, so its reply is treated like any other
    input. A wrong type becomes None, text is cut to length, the date must be
    YYYY-MM-DD and the study type one of the three. raw_text is dropped."""
    from datetime import date
    if not isinstance(result, dict):
        result = {}

    def text(key, limit):
        v = result.get(key)
        if not isinstance(v, str):
            return None
        v = v.replace("\x00", "").strip()
        return v[:limit] or None

    study_type = result.get("study_type")
    study_date = result.get("study_date")
    try:
        study_date = date.fromisoformat(study_date).isoformat() \
            if isinstance(study_date, str) and len(study_date) == 10 else None
    except ValueError:
        study_date = None
    clean = {
        "study_type": study_type if study_type in _IMAGING_STUDY_TYPES else "xray",
        "study_date": study_date,
    }
    for key, limit in {**_IMAGING_SHORT_FIELDS, **_IMAGING_LONG_FIELDS}.items():
        clean[key] = text(key, limit)
    return clean


def _imaging_upload_failed(e: BaseException):
    """An unexpected failure saving an imaging upload: logged by type, and
    answered with fixed copy rather than the exception's text."""
    _log_failure("imaging upload failed", e)
    return _imaging_refusal(500, "upload_failed", "This upload couldn't be saved. Try again "
                                                  "in a few minutes.")


async def _parse_imaging_report(content: bytes) -> dict:
    """parse_imaging_report_pdf() on the bytes, in the PDF sandbox: never in
    this process (HUD-75). Refusals are coded; none carries exception text.
    The result is checked field by field (_clean_imaging_result)."""
    from ..services import pdf_sandbox
    try:
        return _clean_imaging_result(
            await pdf_sandbox.parse_imaging(content, pdf_sandbox.DEFAULT_LIMITS))
    except pdf_sandbox.PdfSandboxBusy:
        raise _imaging_refusal(429, "busy", "Another request is still running. Try this PDF "
                                            "again in a minute.", headers={"Retry-After": "30"})
    except pdf_sandbox.PdfRefused as e:
        if getattr(e, "kind", None) == "too_many_pages":
            raise _imaging_refusal(
                400, "too_complex", f"This PDF has {e.pages} pages. One upload can take up to "
                f"{pdf_sandbox.DEFAULT_LIMITS.max_pages}. Upload the report on its own.")
        if getattr(e, "code", None) == "nothing_found":
            raise _imaging_refusal(400, "nothing_found", "This PDF couldn't be read.")
        raise _imaging_refusal(400, "too_complex", str(e))
    except pdf_sandbox.PdfParseFailed:
        raise _imaging_refusal(400, "nothing_found", "This PDF couldn't be read.")
    except pdf_sandbox.PdfSandboxError as e:
        logger.error("imaging report: PDF sandbox unavailable (%s)", type(e).__name__)
        raise _imaging_refusal(503, "reader_unavailable", "Reading reports isn't working right "
                                                          "now. Try again in a few minutes.")


@router.post("/imaging", response_model=ImagingUploadResult)
async def upload_imaging(
    dicom_file: Optional[UploadFile] = File(None, description="ZIP file containing DICOM images"),
    report_file: Optional[UploadFile] = File(None, description="PDF radiology report"),
    file: Optional[UploadFile] = File(None, description="Single file upload (ZIP or PDF) - deprecated, use dicom_file/report_file"),
    study_type: Optional[str] = None,
    user: User = Depends(require_auth),
):
    """
    Upload imaging study files.

    Accepts:
    - dicom_file: ZIP file containing DICOM images
    - report_file: PDF radiology report
    - Both together (will be associated with the same study)
    - Or a single 'file' parameter for backwards compatibility

    If study_type is not provided, it will be auto-detected from the content.
    """
    # Validate study_type if provided
    if study_type and study_type not in ('ct', 'mri', 'xray'):
        raise HTTPException(
            status_code=400,
            detail="study_type must be 'ct', 'mri', or 'xray'"
        )

    # Handle backwards compatibility with single 'file' parameter
    if file and not dicom_file and not report_file:
        filename_lower = file.filename.lower()
        if filename_lower.endswith('.zip'):
            dicom_file = file
        elif filename_lower.endswith('.pdf'):
            report_file = file
        else:
            raise HTTPException(
                status_code=400,
                detail="Only ZIP (DICOM) or PDF (report) files are supported"
            )

    if not dicom_file and not report_file:
        raise HTTPException(
            status_code=400,
            detail="At least one file (dicom_file or report_file) is required"
        )

    # Validate file types
    if dicom_file and not dicom_file.filename.lower().endswith('.zip'):
        raise HTTPException(status_code=400, detail="dicom_file must be a ZIP file")
    if report_file and not report_file.filename.lower().endswith('.pdf'):
        raise HTTPException(status_code=400, detail="report_file must be a PDF file")

    if not report_file:
        return await _upload_imaging(dicom_file, None, study_type, user)

    # A report PDF is parsed in the PDF sandbox, under the same limits as a
    # blood test (HUD-75): one in flight per person, checked before the
    # hourly count so a busy refusal doesn't use one up.
    if user.user_id in _IMAGING_REPORT_IN_FLIGHT:
        raise _imaging_refusal(429, "busy", "Another request is still running. Try this PDF "
                                            "again in a minute.", headers={"Retry-After": "30"})
    from ..middleware.rate_limit import hit_user
    allowed, retry_after = hit_user(user.user_id, "POST", "/api/upload/imaging")
    if not allowed:
        raise _imaging_refusal(429, "rate_limited", "Too many uploads in the last hour. "
                                                    "Try again later.",
                               headers={"Retry-After": str(retry_after)})
    _IMAGING_REPORT_IN_FLIGHT.add(user.user_id)
    try:
        return await _upload_imaging(dicom_file, report_file, study_type, user)
    finally:
        _IMAGING_REPORT_IN_FLIGHT.discard(user.user_id)


async def _upload_imaging(
    dicom_file: Optional[UploadFile],
    report_file: Optional[UploadFile],
    study_type: Optional[str],
    user: User,
) -> ImagingUploadResult:
    # Read files and validate sizes. The report first: its checks are cheap.
    dicom_content = None
    report_content = None

    if report_file:
        report_content = await _read_imaging_report(report_file)

    if dicom_file:
        dicom_content = await dicom_file.read()
        if len(dicom_content) > MAX_IMAGING_UPLOAD_SIZE:
            raise HTTPException(
                status_code=400,
                detail=f"DICOM file too large. Max size: {MAX_IMAGING_UPLOAD_SIZE // (1024*1024)}MB"
            )

    # Create user upload directory
    user_dir = _ensure_upload_dir(user.email)

    # Process both files together if both provided
    if dicom_content and report_content:
        return await _process_dicom_with_report(
            dicom_content, dicom_file.filename,
            report_content, report_file.filename,
            user, user_dir, study_type
        )
    elif dicom_content:
        return await _process_dicom_zip(dicom_content, dicom_file.filename, user, user_dir, study_type)
    else:
        return await _process_imaging_report_pdf(report_content, report_file.filename, user, user_dir, study_type)


async def _process_dicom_zip(
    content: bytes,
    filename: str,
    user: User,
    user_dir: Path,
    study_type: Optional[str],
) -> ImagingUploadResult:
    """Process a ZIP file containing DICOM images."""
    import uuid as uuid_module

    # Save ZIP temporarily
    study_id_temp = str(uuid_module.uuid4())[:8]
    zip_path = user_dir / f"dicom_{study_id_temp}.zip"
    extract_path = user_dir / "imaging" / study_id_temp

    try:
        # Write ZIP to disk
        with open(zip_path, 'wb') as f:
            f.write(content)

        # Import and run parser
        import sys
        sys.path.insert(0, str(Path(__file__).parent.parent.parent))
        from pipeline.dicom_parser import extract_dicom_from_zip

        try:
            result = extract_dicom_from_zip(str(zip_path), str(extract_path))
        except ImportError as e:
            _log_failure("imaging: DICOM parser not available", e)
            raise _imaging_refusal(503, "reader_unavailable", "Reading DICOM files isn't "
                                                              "working right now.")
        except Exception as e:
            logger.warning("imaging: DICOM files could not be read (%s)", type(e).__name__)
            raise _imaging_refusal(400, "dicom_unreadable", "These DICOM files couldn't be read.")

        # Use provided study_type or detected one
        final_study_type = study_type or result.get('study_type', 'xray')

        # Calculate storage size
        storage_size = sum(
            f.stat().st_size
            for f in extract_path.rglob('*')
            if f.is_file()
        )

        # Save to database
        with get_db_context() as conn:
            cursor = conn.execute("""
                INSERT INTO imaging_studies
                (user_id, study_type, study_date, body_part, facility_name,
                 description, series_count, instance_count, storage_path, storage_size_bytes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
            """, (
                user.user_id,
                final_study_type,
                result.get('study_date'),
                result.get('body_part'),
                result.get('facility_name'),
                result.get('description'),
                result.get('series_count', 0),
                result.get('instance_count', 0),
                str(extract_path),
                storage_size,
            ))
            row = cursor.fetchone()
            study_id = row[0] if row else None

            if study_id is None:
                raise HTTPException(status_code=500, detail="Failed to create imaging study")

            # Insert series
            for series in result.get('series', []):
                # Coerce series_number strictly to int (guards against crafted DICOM tags).
                _raw_sn = series.get('series_number')
                _sn = _raw_sn if isinstance(_raw_sn, int) and not isinstance(_raw_sn, bool) else 0
                series_path = extract_path / str(_sn)
                series_path.mkdir(parents=True, exist_ok=True)

                # Move series files to organized structure
                for f in series.get('files', []):
                    src = Path(f)
                    if src.exists():
                        dst = series_path / src.name
                        if src != dst:
                            shutil.move(str(src), str(dst))

                conn.execute("""
                    INSERT INTO imaging_series
                    (study_id, series_uid, series_number, series_description,
                     modality, instance_count, storage_path)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    study_id,
                    series.get('series_uid'),
                    series.get('series_number'),
                    series.get('series_description'),
                    series.get('modality'),
                    series.get('instance_count', 0),
                    str(series_path),
                ))

            conn.commit()

            # Update storage path to final location
            final_path = user_dir / "imaging" / str(study_id)
            if extract_path != final_path:
                shutil.move(str(extract_path), str(final_path))
                conn.execute(
                    "UPDATE imaging_studies SET storage_path = ? WHERE id = ?",
                    (str(final_path), study_id)
                )
                # Update series storage paths to point to new location
                for series in result.get('series', []):
                    _raw_sn = series.get('series_number')
                    _sn = _raw_sn if isinstance(_raw_sn, int) and not isinstance(_raw_sn, bool) else 0
                    old_series_path = extract_path / str(_sn)
                    new_series_path = final_path / str(_sn)
                    conn.execute(
                        "UPDATE imaging_series SET storage_path = ? WHERE study_id = ? AND storage_path = ?",
                        (str(new_series_path), study_id, str(old_series_path))
                    )

            from ..services import blob_store, r2_storage
            from ..services.app_rls import set_local_timeouts
            if r2_storage.is_uploads_configured():
                set_local_timeouts(conn, idle_in_transaction="15min")
                try:
                    for dcm_file in sorted(final_path.rglob('*')):
                        if dcm_file.is_file() and not dcm_file.is_symlink():
                            blob_store.put_upload_file(
                                dcm_file, dcm_file,
                                content_type="application/dicom",
                                remove_src_on_r2=False,
                                root=user_dir.parent,
                            )
                except Exception:
                    blob_store.delete_upload_prefix(final_path, root=user_dir.parent)
                    raise
                conn.commit()
                shutil.rmtree(final_path, ignore_errors=True)
            else:
                conn.commit()

            return ImagingUploadResult(
                study_id=study_id,
                study_type=final_study_type,
                study_date=result.get('study_date'),
                body_part=result.get('body_part'),
                series_count=result.get('series_count', 0),
                instance_count=result.get('instance_count', 0),
                has_report=False,
            )

    except HTTPException:
        raise
    except Exception as e:
        raise _imaging_upload_failed(e)
    finally:
        # Cleanup ZIP file
        if zip_path.exists():
            zip_path.unlink()


async def _process_dicom_with_report(
    dicom_content: bytes,
    dicom_filename: str,
    report_content: bytes,
    report_filename: str,
    user: User,
    user_dir: Path,
    study_type: Optional[str],
) -> ImagingUploadResult:
    """Process a DICOM ZIP file and PDF report together as one study."""
    import uuid as uuid_module

    # Save files temporarily
    study_id_temp = str(uuid_module.uuid4())[:8]
    zip_path = user_dir / f"dicom_{study_id_temp}.zip"
    extract_path = user_dir / "imaging" / study_id_temp
    pdf_temp_path = user_dir / f"imaging_report_{study_id_temp}.pdf"

    try:
        # Parse the report first, in the PDF sandbox: a refused PDF costs no
        # DICOM extraction and leaves nothing on disk.
        report_result = await _parse_imaging_report(report_content)

        # Write ZIP to disk
        with open(zip_path, 'wb') as f:
            f.write(dicom_content)

        # Write PDF to disk
        with open(pdf_temp_path, 'wb') as f:
            f.write(report_content)

        # Import and run parsers
        import sys
        sys.path.insert(0, str(Path(__file__).parent.parent.parent))
        from pipeline.dicom_parser import extract_dicom_from_zip

        # Parse DICOM
        try:
            dicom_result = extract_dicom_from_zip(str(zip_path), str(extract_path))
        except ImportError as e:
            _log_failure("imaging: DICOM parser not available", e)
            raise _imaging_refusal(503, "reader_unavailable", "Reading DICOM files isn't "
                                                              "working right now.")
        except Exception as e:
            logger.warning("imaging: DICOM files could not be read (%s)", type(e).__name__)
            raise _imaging_refusal(400, "dicom_unreadable", "These DICOM files couldn't be read.")

        # Use provided study_type, or from DICOM, or from report
        final_study_type = study_type or dicom_result.get('study_type') or report_result.get('study_type', 'xray')

        # Prefer DICOM metadata, fall back to report data
        study_date = dicom_result.get('study_date') or report_result.get('study_date')
        body_part = dicom_result.get('body_part') or report_result.get('body_part')
        facility_name = dicom_result.get('facility_name') or report_result.get('facility_name')
        description = dicom_result.get('description') or report_result.get('summary')

        # Calculate storage size
        storage_size = sum(
            f.stat().st_size
            for f in extract_path.rglob('*')
            if f.is_file()
        )

        # Save to database
        with get_db_context() as conn:
            # Create reports directory
            reports_dir = user_dir / "imaging" / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)

            cursor = conn.execute("""
                INSERT INTO imaging_studies
                (user_id, study_type, study_date, body_part, facility_name,
                 description, series_count, instance_count, storage_path, storage_size_bytes,
                 report_summary, report_findings, report_impression)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
            """, (
                user.user_id,
                final_study_type,
                study_date,
                body_part,
                facility_name,
                description,
                dicom_result.get('series_count', 0),
                dicom_result.get('instance_count', 0),
                str(extract_path),
                storage_size,
                report_result.get('summary'),
                report_result.get('findings'),
                report_result.get('impression'),
            ))
            row = cursor.fetchone()
            study_id = row[0] if row else None

            if study_id is None:
                raise HTTPException(status_code=500, detail="Failed to create imaging study")

            # Insert series
            for series in dicom_result.get('series', []):
                _raw_sn = series.get('series_number')
                _sn = _raw_sn if isinstance(_raw_sn, int) and not isinstance(_raw_sn, bool) else 0
                series_path = extract_path / str(_sn)
                series_path.mkdir(parents=True, exist_ok=True)

                for f in series.get('files', []):
                    src = Path(f)
                    if src.exists():
                        dst = series_path / src.name
                        if src != dst:
                            shutil.move(str(src), str(dst))

                conn.execute("""
                    INSERT INTO imaging_series
                    (study_id, series_uid, series_number, series_description,
                     modality, instance_count, storage_path)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    study_id,
                    series.get('series_uid'),
                    series.get('series_number'),
                    series.get('series_description'),
                    series.get('modality'),
                    series.get('instance_count', 0),
                    str(series_path),
                ))

            # Move PDF to permanent location (R2 when configured, else local disk)
            final_pdf_path = reports_dir / f"report_{study_id}.pdf"
            from ..services import blob_store, r2_storage
            from ..services.app_rls import set_local_timeouts
            if r2_storage.is_uploads_configured():
                set_local_timeouts(conn, idle_in_transaction="15min")
            blob_store.put_upload_file(
                final_pdf_path, pdf_temp_path,
                content_type="application/pdf",
                remove_src_on_r2=True,
                root=user_dir.parent,
            )

            # Update with PDF path and final storage path
            final_path = user_dir / "imaging" / str(study_id)
            if extract_path != final_path:
                shutil.move(str(extract_path), str(final_path))
                # Update series storage paths to point to new location
                for series in dicom_result.get('series', []):
                    _raw_sn = series.get('series_number')
                    _sn = _raw_sn if isinstance(_raw_sn, int) and not isinstance(_raw_sn, bool) else 0
                    old_series_path = extract_path / str(_sn)
                    new_series_path = final_path / str(_sn)
                    conn.execute(
                        "UPDATE imaging_series SET storage_path = ? WHERE study_id = ? AND storage_path = ?",
                        (str(new_series_path), study_id, str(old_series_path))
                    )

            conn.execute(
                "UPDATE imaging_studies SET storage_path = ?, pdf_report_path = ? WHERE id = ?",
                (str(final_path), str(final_pdf_path), study_id)
            )

            if r2_storage.is_uploads_configured():
                try:
                    for dcm_file in sorted(final_path.rglob('*')):
                        if dcm_file.is_file() and not dcm_file.is_symlink():
                            blob_store.put_upload_file(
                                dcm_file, dcm_file,
                                content_type="application/dicom",
                                remove_src_on_r2=False,
                                root=user_dir.parent,
                            )
                except Exception:
                    blob_store.delete_upload_prefix(final_path, root=user_dir.parent)
                    blob_store.delete_upload(final_pdf_path, root=user_dir.parent)
                    raise
                conn.commit()
                shutil.rmtree(final_path, ignore_errors=True)
            else:
                conn.commit()

            return ImagingUploadResult(
                study_id=study_id,
                study_type=final_study_type,
                study_date=study_date,
                body_part=body_part,
                series_count=dicom_result.get('series_count', 0),
                instance_count=dicom_result.get('instance_count', 0),
                has_report=True,
            )

    except HTTPException:
        raise
    except Exception as e:
        raise _imaging_upload_failed(e)
    finally:
        # Cleanup temp files
        if zip_path.exists():
            zip_path.unlink()
        if pdf_temp_path.exists():
            pdf_temp_path.unlink()


async def _process_imaging_report_pdf(
    content: bytes,
    filename: str,
    user: User,
    user_dir: Path,
    study_type: Optional[str],
) -> ImagingUploadResult:
    """Process a radiology report PDF."""
    import uuid as uuid_module

    # Kept until the study row exists, then moved beside the other reports.
    temp_path = user_dir / f"imaging_report_{uuid_module.uuid4()}.pdf"

    try:
        # Parsed in the PDF sandbox, from memory, before anything is written.
        result = await _parse_imaging_report(content)

        with open(temp_path, 'wb') as f:
            f.write(content)

        # Use provided study_type or detected one
        final_study_type = study_type or result.get('study_type', 'xray')

        # Save to database
        with get_db_context() as conn:
            # Create imaging reports directory
            reports_dir = user_dir / "imaging" / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)

            cursor = conn.execute("""
                INSERT INTO imaging_studies
                (user_id, study_type, study_date, body_part, facility_name,
                 description, report_summary, report_findings, report_impression)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
            """, (
                user.user_id,
                final_study_type,
                result.get('study_date'),
                result.get('body_part'),
                result.get('facility_name'),
                result.get('summary'),  # Use summary as description
                result.get('summary'),
                result.get('findings'),
                result.get('impression'),
            ))
            row = cursor.fetchone()
            study_id = row[0] if row else None

            if study_id is None:
                raise HTTPException(status_code=500, detail="Failed to create imaging study")

            # Move PDF to permanent location (R2 when configured, else local disk)
            final_pdf_path = reports_dir / f"report_{study_id}.pdf"
            from ..services import blob_store
            blob_store.put_upload_file(
                final_pdf_path, temp_path,
                content_type="application/pdf",
                remove_src_on_r2=True,
                root=user_dir.parent,
            )

            # Update with PDF path
            conn.execute(
                "UPDATE imaging_studies SET pdf_report_path = ? WHERE id = ?",
                (str(final_pdf_path), study_id)
            )
            conn.commit()

            return ImagingUploadResult(
                study_id=study_id,
                study_type=final_study_type,
                study_date=result.get('study_date'),
                body_part=result.get('body_part'),
                series_count=0,
                instance_count=0,
                has_report=True,
            )

    except HTTPException:
        raise
    except Exception as e:
        raise _imaging_upload_failed(e)
    finally:
        # Cleanup temp file if still exists
        if temp_path.exists():
            temp_path.unlink()


