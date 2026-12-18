"""Imaging studies API endpoints for CT, MRI, and X-Ray results."""

import os
import shutil
from pathlib import Path
from typing import Optional, List

from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from ..database import get_db_context
from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/api/imaging", tags=["imaging"])

VALID_STUDY_TYPES = ('ct', 'mri', 'xray')


class ImagingStudy(BaseModel):
    id: int
    study_type: str
    study_date: str
    body_part: Optional[str]
    facility_name: Optional[str]
    description: Optional[str]
    series_count: int
    instance_count: int
    storage_path: Optional[str]
    storage_size_bytes: Optional[int]
    pdf_report_path: Optional[str]
    report_summary: Optional[str]
    report_findings: Optional[str]
    report_impression: Optional[str]
    created_at: Optional[str]
    # Whether the bytes are actually still there. The row outlives the files —
    # the CT angiogram was 2.2GB on a 10GB volume — and a study whose images
    # are gone was still advertising "View Images" and "View Report", buttons
    # that could only 404. The DB says what was recorded; these say what can
    # still be opened.
    files_present: bool = False
    report_present: bool = False


class ImagingSeries(BaseModel):
    id: int
    study_id: int
    series_uid: Optional[str]
    series_number: Optional[int]
    series_description: Optional[str]
    modality: Optional[str]
    instance_count: int
    storage_path: Optional[str]


class ImagingStudyDetail(BaseModel):
    study: ImagingStudy
    series: List[ImagingSeries]


class ImagingSummary(BaseModel):
    total_studies: int
    ct_count: int
    mri_count: int
    xray_count: int
    total_size_bytes: int
    last_study_date: Optional[str]


def _with_file_state(study: dict) -> dict:
    """Annotate a study row with what still exists in R2 or on local disk.

    Cheap — O(1) R2 check (max_keys=1 / HEAD) or local stat, and the
    alternative is a UI that hides or breaks links to stored imaging files.
    """
    from ..services import blob_store
    storage = study.get("storage_path")
    report = study.get("pdf_report_path")
    study["files_present"] = bool(storage) and blob_store.upload_dir_has_files(storage)
    study["report_present"] = bool(report) and blob_store.upload_exists(report)
    return study


@router.get("/studies")
def list_imaging_studies(
    study_type: Optional[str] = None,
    user: User = Depends(require_auth),
):
    """List all imaging studies for the current user."""
    with get_db_context() as conn:
        if study_type:
            if study_type not in VALID_STUDY_TYPES:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid study type '{study_type}'. Must be one of: {', '.join(VALID_STUDY_TYPES)}"
                )
            studies = conn.execute("""
                SELECT * FROM imaging_studies
                WHERE user_id = ? AND study_type = ?
                ORDER BY study_date DESC
            """, (user.user_id, study_type)).fetchall()
        else:
            studies = conn.execute("""
                SELECT * FROM imaging_studies
                WHERE user_id = ?
                ORDER BY study_date DESC
            """, (user.user_id,)).fetchall()

        return {
            "studies": [_with_file_state(dict(s)) for s in studies],
            "total": len(studies),
        }


@router.get("/studies/{study_id}")
def get_imaging_study(
    study_id: int,
    user: User = Depends(require_auth),
):
    """Get a single imaging study with all series."""
    with get_db_context() as conn:
        study = conn.execute("""
            SELECT * FROM imaging_studies
            WHERE id = ? AND user_id = ?
        """, (study_id, user.user_id)).fetchone()

        if not study:
            raise HTTPException(status_code=404, detail="Study not found")

        series = conn.execute("""
            SELECT * FROM imaging_series
            WHERE study_id = ?
            ORDER BY series_number
        """, (study_id,)).fetchall()

        return {
            "study": _with_file_state(dict(study)),
            "series": [dict(s) for s in series],
        }


@router.get("/summary")
def get_imaging_summary(
    user: User = Depends(require_auth),
):
    """Get summary stats for imaging studies."""
    with get_db_context() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM imaging_studies WHERE user_id = ?",
            (user.user_id,)
        ).scalar(0)

        ct_count = conn.execute(
            "SELECT COUNT(*) FROM imaging_studies WHERE user_id = ? AND study_type = 'ct'",
            (user.user_id,)
        ).scalar(0)

        mri_count = conn.execute(
            "SELECT COUNT(*) FROM imaging_studies WHERE user_id = ? AND study_type = 'mri'",
            (user.user_id,)
        ).scalar(0)

        xray_count = conn.execute(
            "SELECT COUNT(*) FROM imaging_studies WHERE user_id = ? AND study_type = 'xray'",
            (user.user_id,)
        ).scalar(0)

        total_size = conn.execute(
            "SELECT COALESCE(SUM(storage_size_bytes), 0) FROM imaging_studies WHERE user_id = ?",
            (user.user_id,)
        ).scalar(0)

        last_date = conn.execute(
            "SELECT MAX(study_date) FROM imaging_studies WHERE user_id = ?",
            (user.user_id,)
        ).scalar()

        return {
            "total_studies": total,
            "ct_count": ct_count,
            "mri_count": mri_count,
            "xray_count": xray_count,
            "total_size_bytes": total_size,
            "last_study_date": last_date,
        }


@router.delete("/studies/{study_id}")
def delete_imaging_study(
    study_id: int,
    user: User = Depends(require_auth),
):
    """Delete an imaging study and all associated files."""
    with get_db_context() as conn:
        study = conn.execute("""
            SELECT id, storage_path, pdf_report_path FROM imaging_studies
            WHERE id = ? AND user_id = ?
        """, (study_id, user.user_id)).fetchone()

        if not study:
            raise HTTPException(status_code=404, detail="Study not found")

        # Delete files from R2 and/or local storage
        from ..services import blob_store
        if study['storage_path']:
            blob_store.delete_upload_prefix(study['storage_path'])

        if study['pdf_report_path']:
            blob_store.delete_upload(study['pdf_report_path'])

        # Delete from database (series deleted via CASCADE)
        conn.execute("DELETE FROM imaging_studies WHERE id = ?", (study_id,))
        conn.commit()

        return {"success": True, "message": f"Study {study_id} deleted"}


@router.get("/studies/{study_id}/dicom/{series_id}/{instance:path}")
def get_dicom_file(
    study_id: int,
    series_id: int,
    instance: str,
    user: User = Depends(require_auth),
):
    """Stream a DICOM file for viewing."""
    if not instance or ".." in Path(instance).parts or "\\" in instance or instance.startswith("/"):
        raise HTTPException(status_code=403, detail="Access denied")
    with get_db_context() as conn:
        # Verify user owns this study
        study = conn.execute("""
            SELECT storage_path FROM imaging_studies
            WHERE id = ? AND user_id = ?
        """, (study_id, user.user_id)).fetchone()

        if not study or not study['storage_path']:
            raise HTTPException(status_code=404, detail="Study not found")

        series = conn.execute("""
            SELECT storage_path, series_number FROM imaging_series
            WHERE id = ? AND study_id = ?
        """, (series_id, study_id)).fetchone()

        if not series:
            raise HTTPException(status_code=404, detail="Series not found")

        from ..services import blob_store
        study_base = Path(study['storage_path'])
        study_rel = blob_store.upload_rel_for_path(study_base)
        if not study_rel:
            raise HTTPException(status_code=403, detail="Access denied")

        raw_candidates: list[Path] = []
        if series['storage_path']:
            raw_candidates.append(Path(series['storage_path']) / instance)
        if series['series_number'] is not None:
            raw_candidates.append(study_base / str(series['series_number']) / instance)
        raw_candidates.append(study_base / str(series_id) / instance)

        seen_rels: set[str] = set()
        for candidate in raw_candidates:
            cand_rel = blob_store.upload_rel_for_path(candidate)
            if not cand_rel or not cand_rel.startswith(study_rel.rstrip("/") + "/"):
                continue
            if cand_rel in seen_rels:
                continue
            seen_rels.add(cand_rel)
            resp = blob_store.upload_http_response(
                candidate,
                media_type="application/dicom",
                filename=Path(instance).name,
            )
            if resp is not None:
                return resp

        raise HTTPException(status_code=404, detail="DICOM file not found")


@router.get("/studies/{study_id}/series/{series_id}/instances")
def list_series_instances(
    study_id: int,
    series_id: int,
    user: User = Depends(require_auth),
):
    """List all DICOM instances in a series."""
    with get_db_context() as conn:
        # Verify user owns this study
        study = conn.execute("""
            SELECT storage_path FROM imaging_studies
            WHERE id = ? AND user_id = ?
        """, (study_id, user.user_id)).fetchone()

        if not study or not study['storage_path']:
            raise HTTPException(status_code=404, detail="Study not found")

        series = conn.execute("""
            SELECT storage_path, series_number FROM imaging_series
            WHERE id = ? AND study_id = ?
        """, (series_id, study_id)).fetchone()

        if not series:
            raise HTTPException(status_code=404, detail="Series not found")

        from ..services import blob_store
        study_base = Path(study['storage_path'])
        study_rel = blob_store.upload_rel_for_path(study_base)
        if not study_rel:
            raise HTTPException(status_code=403, detail="Access denied")

        raw_candidates: list[Path] = []
        if series['storage_path']:
            raw_candidates.append(Path(series['storage_path']))
        if series['series_number'] is not None:
            raw_candidates.append(study_base / str(series['series_number']))
        raw_candidates.append(study_base / str(series_id))

        instances: list[dict] = []
        seen_rels: set[str] = set()
        for candidate in raw_candidates:
            cand_rel = blob_store.upload_rel_for_path(candidate)
            if not cand_rel or (cand_rel != study_rel and not cand_rel.startswith(study_rel.rstrip("/") + "/")):
                continue
            if cand_rel in seen_rels:
                continue
            seen_rels.add(cand_rel)
            entries = blob_store.list_upload_dir_files(candidate, direct_only=True)
            matched = [
                {"filename": e["name"], "size_bytes": e["size_bytes"]}
                for e in entries
                if Path(e["name"]).suffix.lower() in ('.dcm', '')
            ]
            if matched:
                instances = matched
                break

        return {
            "instances": instances,
            "total": len(instances),
        }


@router.get("/studies/{study_id}/report")
def get_study_report(
    study_id: int,
    user: User = Depends(require_auth),
):
    """Get the PDF report for an imaging study."""
    with get_db_context() as conn:
        study = conn.execute("""
            SELECT pdf_report_path FROM imaging_studies
            WHERE id = ? AND user_id = ?
        """, (study_id, user.user_id)).fetchone()

        if not study:
            raise HTTPException(status_code=404, detail="Study not found")

        if not study['pdf_report_path']:
            raise HTTPException(status_code=404, detail="No report available for this study")

        from ..services import blob_store
        resp = blob_store.upload_http_response(
            study['pdf_report_path'],
            media_type="application/pdf",
            filename=f"imaging_report_{study_id}.pdf",
        )
        if resp is None:
            raise HTTPException(status_code=404, detail="Report file not found")
        return resp
