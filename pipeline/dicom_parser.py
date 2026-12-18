"""DICOM file parser for extracting study/series metadata."""

import os
from pathlib import Path
from typing import Optional, Dict, Any, List
from datetime import datetime


def parse_dicom_file(file_path: str) -> Dict[str, Any]:
    """
    Parse a single DICOM file and extract metadata.

    Returns dict with:
        - study_date: str (YYYY-MM-DD)
        - study_description: str
        - body_part: str
        - modality: str (CT, MR, CR, DX)
        - series_uid: str
        - series_number: int
        - series_description: str
        - instance_number: int
        - patient_name: str (optional)
        - facility_name: str (optional)
    """
    try:
        import pydicom
    except ImportError:
        raise ImportError("pydicom is required for DICOM parsing. Install with: pip install pydicom")

    ds = pydicom.dcmread(file_path, stop_before_pixels=True)

    # Extract study date
    study_date = None
    if hasattr(ds, 'StudyDate') and ds.StudyDate:
        try:
            # DICOM dates are YYYYMMDD format
            dt = datetime.strptime(ds.StudyDate, '%Y%m%d')
            study_date = dt.strftime('%Y-%m-%d')
        except (ValueError, TypeError):
            study_date = ds.StudyDate

    # Map modality to our study types
    modality = getattr(ds, 'Modality', '').upper()
    study_type = _map_modality_to_type(modality)

    return {
        'study_date': study_date,
        'study_description': getattr(ds, 'StudyDescription', None),
        'body_part': getattr(ds, 'BodyPartExamined', None),
        'modality': modality,
        'study_type': study_type,
        'series_uid': getattr(ds, 'SeriesInstanceUID', None),
        'series_number': _safe_int_tag(getattr(ds, 'SeriesNumber', None)),
        'series_description': getattr(ds, 'SeriesDescription', None),
        'instance_number': _safe_int_tag(getattr(ds, 'InstanceNumber', None)),
        'study_uid': getattr(ds, 'StudyInstanceUID', None),
        'patient_name': str(getattr(ds, 'PatientName', '')) if hasattr(ds, 'PatientName') else None,
        'facility_name': getattr(ds, 'InstitutionName', None),
    }


def _safe_int_tag(val: Any) -> Optional[int]:
    """Coerce a DICOM numeric tag (SeriesNumber / InstanceNumber) strictly to int.

    A crafted Explicit VR file can encode tag (0020,0011) with VR LO and a path
    traversal string like '../../evil'; refusing non-integers prevents downstream
    directory construction from ever trusting raw DICOM metadata.
    """
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _map_modality_to_type(modality: str) -> str:
    """Map DICOM modality code to our study type."""
    modality = modality.upper()

    # CT modalities
    if modality in ('CT',):
        return 'ct'

    # MRI modalities
    if modality in ('MR', 'MRI'):
        return 'mri'

    # X-Ray modalities (CR = Computed Radiography, DX = Digital X-Ray, XA = Angiography)
    if modality in ('CR', 'DX', 'XA', 'RF', 'RG'):
        return 'xray'

    # Default to xray for unknown modalities
    return 'xray'


def parse_dicom_directory(dir_path: str) -> Dict[str, Any]:
    """
    Parse a directory of DICOM files and extract study metadata.

    Returns dict with:
        - study_type: str
        - study_date: str
        - body_part: str
        - facility_name: str
        - description: str
        - series: list of series metadata
        - instance_count: int
    """
    try:
        import pydicom
    except ImportError:
        raise ImportError("pydicom is required for DICOM parsing. Install with: pip install pydicom")

    dir_path = Path(dir_path)
    if not dir_path.exists():
        raise ValueError(f"Directory not found: {dir_path}")

    # Find all DICOM files
    dicom_files = []
    for root, _, files in os.walk(dir_path):
        for f in files:
            file_path = Path(root) / f
            # Check if it's a DICOM file (by trying to read it)
            if file_path.suffix.lower() in ('.dcm', '.dicom', ''):
                try:
                    ds = pydicom.dcmread(str(file_path), stop_before_pixels=True, force=True)
                    if hasattr(ds, 'SOPClassUID') or hasattr(ds, 'Modality'):
                        dicom_files.append((str(file_path), ds))
                except Exception:
                    continue

    if not dicom_files:
        raise ValueError("No valid DICOM files found in directory")

    # Extract study-level metadata from first file
    _, first_ds = dicom_files[0]

    study_date = None
    if hasattr(first_ds, 'StudyDate') and first_ds.StudyDate:
        try:
            dt = datetime.strptime(first_ds.StudyDate, '%Y%m%d')
            study_date = dt.strftime('%Y-%m-%d')
        except (ValueError, TypeError):
            study_date = first_ds.StudyDate

    modality = getattr(first_ds, 'Modality', '').upper()
    study_type = _map_modality_to_type(modality)

    # Group files by series
    series_map: Dict[str, Dict[str, Any]] = {}
    for file_path, ds in dicom_files:
        series_uid = getattr(ds, 'SeriesInstanceUID', 'unknown')

        if series_uid not in series_map:
            series_map[series_uid] = {
                'series_uid': series_uid,
                'series_number': _safe_int_tag(getattr(ds, 'SeriesNumber', None)),
                'series_description': getattr(ds, 'SeriesDescription', None),
                'modality': getattr(ds, 'Modality', None),
                'files': [],
            }

        series_map[series_uid]['files'].append(file_path)

    # Build series list
    series = []
    total_instances = 0
    for uid, data in series_map.items():
        series.append({
            'series_uid': data['series_uid'],
            'series_number': data['series_number'],
            'series_description': data['series_description'],
            'modality': data['modality'],
            'instance_count': len(data['files']),
            'files': data['files'],
        })
        total_instances += len(data['files'])

    # Sort series by series number
    series.sort(key=lambda s: s['series_number'] or 0)

    return {
        'study_type': study_type,
        'study_date': study_date,
        'body_part': getattr(first_ds, 'BodyPartExamined', None),
        'facility_name': getattr(first_ds, 'InstitutionName', None),
        'description': getattr(first_ds, 'StudyDescription', None),
        'study_uid': getattr(first_ds, 'StudyInstanceUID', None),
        'series': series,
        'series_count': len(series),
        'instance_count': total_instances,
    }


MAX_DICOM_ZIP_MEMBERS = 10_000
MAX_DICOM_UNCOMPRESSED_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB streamed cap


def _safe_extract_zip(zip_path: Path, extract_to: Path) -> None:
    """Safely extract a DICOM ZIP archive with path-traversal, symlink, member-count,
    and streamed uncompressed-byte caps (HUD-515 security hardening)."""
    import os
    import stat
    import zipfile

    root = extract_to.resolve()
    total_written = 0
    member_count = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member_count += 1
            if member_count > MAX_DICOM_ZIP_MEMBERS:
                raise ValueError("DICOM archive contains too many entries")

            # Refuse Unix symlinks or special device/FIFO entries encoded in external_attr.
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode and unix_mode not in (stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("DICOM archive contains unsupported special entry")

            name = info.filename
            if not name or name.startswith(("/", "\\")):
                raise ValueError("DICOM archive contains absolute path")
            parts = Path(name.replace("\\", "/")).parts
            if any(p in ("..", "") for p in parts):
                raise ValueError("DICOM archive contains unsafe path traversal")

            dest = (root / Path(*parts)).resolve()
            if dest != root and root not in dest.parents:
                raise ValueError("DICOM archive entry escapes target directory")

            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                try:
                    os.chmod(dest, 0o700)
                except OSError:
                    pass
                continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(dest, "wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > MAX_DICOM_UNCOMPRESSED_BYTES:
                        raise ValueError("DICOM archive uncompressed size exceeds limit")
                    dst.write(chunk)
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass


def extract_dicom_from_zip(zip_path: str, extract_to: str) -> Dict[str, Any]:
    """
    Extract a ZIP file containing DICOM files and parse the contents.

    Returns the same structure as parse_dicom_directory plus:
        - extracted_path: str (path to extracted files)
    """
    zip_path = Path(zip_path)
    extract_to = Path(extract_to)

    if not zip_path.exists():
        raise ValueError(f"ZIP file not found: {zip_path}")

    # Create extraction directory with owner-only permissions
    extract_to.mkdir(parents=True, exist_ok=True)
    _safe_extract_zip(zip_path, extract_to)

    # Find the root directory containing DICOM files
    # Sometimes ZIPs have a single parent folder
    contents = list(extract_to.iterdir())
    if len(contents) == 1 and contents[0].is_dir():
        dicom_root = contents[0]
    else:
        dicom_root = extract_to

    # Parse the extracted files
    result = parse_dicom_directory(str(dicom_root))
    result['extracted_path'] = str(extract_to)

    return result


def get_dicom_thumbnail(file_path: str, output_path: str = None) -> Optional[bytes]:
    """
    Extract a thumbnail image from a DICOM file.

    If output_path is provided, saves PNG to that path.
    Otherwise returns PNG bytes.
    """
    try:
        import pydicom
        from PIL import Image
        import numpy as np
    except ImportError:
        return None

    try:
        ds = pydicom.dcmread(file_path)

        if not hasattr(ds, 'pixel_array'):
            return None

        # Get pixel data
        arr = ds.pixel_array

        # Handle different bit depths
        if arr.dtype != np.uint8:
            # Normalize to 0-255
            arr = arr.astype(float)
            arr = (arr - arr.min()) / (arr.max() - arr.min() + 1e-10) * 255
            arr = arr.astype(np.uint8)

        # Handle multi-frame images (take first frame)
        if len(arr.shape) == 3:
            arr = arr[0] if arr.shape[0] < arr.shape[2] else arr[:, :, 0]

        # Create PIL image
        img = Image.fromarray(arr)

        # Resize to thumbnail
        img.thumbnail((256, 256))

        if output_path:
            img.save(output_path, 'PNG')
            return None
        else:
            import io
            buf = io.BytesIO()
            img.save(buf, 'PNG')
            return buf.getvalue()

    except Exception:
        return None
