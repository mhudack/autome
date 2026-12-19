"""Unified InBody & DEXA body composition scan validation, extraction prompt,
and owner-scoped database helpers (HUD-577).

All mass values are stored in canonical kilograms (`kg`); visceral fat mass is
stored in grams (`g`); area in `cm2`. When a scanned sheet reports pounds (`lb`),
`clean_scan_payload(..., convert_from_lb=True)` converts masses deterministically
in Python rather than asking the LLM to perform unit arithmetic.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import math
import re
from typing import Any, Optional

SCAN_TYPES = ("inbody", "dexa")
SEGMENTS = ("left_arm", "right_arm", "trunk", "left_leg", "right_leg")
LB_TO_KG = 0.45359237

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")

# Canonical numeric columns and their plausible physiological bounds.
NUMERIC_BOUNDS: dict[str, tuple[float, float]] = {
    "weight_kg": (20.0, 350.0),
    "body_fat_pct": (2.0, 75.0),
    "fat_mass_kg": (1.0, 250.0),
    "lean_mass_kg": (15.0, 200.0),
    "skeletal_muscle_mass_kg": (5.0, 120.0),
    "bone_mineral_content_kg": (0.5, 10.0),
    "total_body_water_kg": (10.0, 120.0),
    "visceral_fat_level": (1.0, 30.0),
    "visceral_fat_area_cm2": (1.0, 600.0),
    "visceral_fat_mass_g": (1.0, 15000.0),
    "bmr_kcal": (500.0, 6000.0),
    "ecw_tbw_ratio": (0.25, 0.55),
    "phase_angle_deg": (1.0, 15.0),
    "inbody_score": (1.0, 150.0),
    "bmd_total_g_cm2": (0.3, 2.5),
    "bmd_t_score": (-8.0, 8.0),
    "bmd_z_score": (-8.0, 8.0),
    "almi_kg_m2": (2.0, 20.0),
    "ag_ratio": (0.2, 3.0),
}

MASS_FIELDS = frozenset({
    "weight_kg",
    "fat_mass_kg",
    "lean_mass_kg",
    "skeletal_muscle_mass_kg",
    "bone_mineral_content_kg",
    "total_body_water_kg",
})

SEGMENT_BOUNDS: dict[str, tuple[float, float]] = {
    "lean_kg": (0.3, 90.0),
    "lean_pct_ideal": (30.0, 250.0),
    "fat_kg": (0.05, 90.0),
    "fat_pct": (1.0, 80.0),
    "fat_pct_ideal": (10.0, 500.0),
    "ecw_tbw": (0.25, 0.55),
}

SEGMENT_MASS_FIELDS = frozenset({"lean_kg", "fat_kg"})

TEXT_LIMITS: dict[str, int] = {
    "device_model": 100,
    "facility_name": 160,
    "notes": 500,
}

EXTRACTION_PROMPT = """Extract body composition measurements from this clinical scan report (either an InBody Result Sheet or a DEXA / DXA Body Composition report).

Rules:
1. Detect `scan_type`: `"inbody"` for InBody sheets (e.g. InBody 270, 370S, 570, 770, 970, H20, H30) or `"dexa"` for DEXA / DXA reports (e.g. GE Lunar, Hologic, DexaFit, BodySpec, clinical DXA).
2. Read the exact printed numbers. Do NOT convert pounds to kilograms yourself — set `"mass_unit": "lb"` if the sheet prints weights/masses in pounds (lbs) or `"mass_unit": "kg"` if in kilograms.
3. For any metric not printed on the report, set it to `null`. Never guess or fabricate numbers.
4. For `scan_date`, use ISO `YYYY-MM-DD` (the test/scan date, NOT birth date or print date). For `scan_time`, use `HH:MM` (24-hour) if printed, else `null`.
5. For InBody:
   - `lean_mass_kg` = Fat Free Mass (FFM) or Soft Lean Mass if FFM is absent.
   - `skeletal_muscle_mass_kg` = Skeletal Muscle Mass (SMM).
   - `bone_mineral_content_kg` = Minerals (or Osseous/Bone Mineral Content).
   - `visceral_fat_level` = Visceral Fat Level (1-20 scale); `visceral_fat_area_cm2` = Visceral Fat Area (cm²).
   - `ecw_tbw_ratio` = ECW/TBW (Extracellular Water Ratio, e.g. 0.378).
   - `phase_angle_deg` = Whole Body Phase Angle at 50 kHz (degrees).
   - `segmental` = Segmental Lean Analysis and Segmental Fat Analysis for `left_arm`, `right_arm`, `trunk`, `left_leg`, `right_leg` (top number = mass in sheet's `mass_unit`, bottom percentage = `%` of ideal as `lean_pct_ideal` / `fat_pct_ideal`; segmental ECW/TBW if printed).
6. For DEXA / DXA:
   - `lean_mass_kg` = Total Lean Tissue Mass (or Lean + BMC if only FFM is reported; prefer Lean Soft Tissue).
   - `skeletal_muscle_mass_kg` = Appendicular Lean Mass (ALM = arms + legs lean) if printed, else `null`.
   - `bone_mineral_content_kg` = Total BMC as printed (do NOT convert grams to kg yourself; output the exact printed number, e.g. `3120` if printed in grams, `6.9` if in lb, or `3.12` if in kg).
   - `visceral_fat_mass_g` = VAT mass in grams (if printed in lbs/kg, convert to grams).
   - `visceral_fat_area_cm2` = VAT area in cm².
   - `bmd_total_g_cm2` = Total Body BMD (g/cm²), `bmd_t_score`, `bmd_z_score`, `almi_kg_m2` (ALMI / RSMI kg/m²), `ag_ratio` (Android/Gynoid ratio).
   - `segmental` = Regional table for `left_arm`, `right_arm`, `trunk`, `left_leg`, `right_leg` (`lean_kg`, `fat_kg`, `fat_pct`).

Reply with ONLY one JSON object, no prose and no code fences:
{
  "scan_type": "inbody" | "dexa",
  "mass_unit": "kg" | "lb",
  "scan_date": "YYYY-MM-DD" | null,
  "scan_time": "HH:MM" | null,
  "device_model": "string" | null,
  "facility_name": "string" | null,
  "weight_kg": number | null,
  "body_fat_pct": number | null,
  "fat_mass_kg": number | null,
  "lean_mass_kg": number | null,
  "skeletal_muscle_mass_kg": number | null,
  "bone_mineral_content_kg": number | null,
  "total_body_water_kg": number | null,
  "visceral_fat_level": number | null,
  "visceral_fat_area_cm2": number | null,
  "visceral_fat_mass_g": number | null,
  "bmr_kcal": number | null,
  "ecw_tbw_ratio": number | null,
  "phase_angle_deg": number | null,
  "inbody_score": number | null,
  "bmd_total_g_cm2": number | null,
  "bmd_t_score": number | null,
  "bmd_z_score": number | null,
  "almi_kg_m2": number | null,
  "ag_ratio": number | null,
  "segmental": {
    "left_arm": {"lean_kg": number | null, "lean_pct_ideal": number | null, "fat_kg": number | null, "fat_pct": number | null, "fat_pct_ideal": number | null, "ecw_tbw": number | null},
    "right_arm": {},
    "trunk": {},
    "left_leg": {},
    "right_leg": {}
  },
  "notes": "one brief factual line of any extra printed context (no advice)" | null
}"""


class ScanValidationError(ValueError):
    """Raised when user-submitted scan payload fails validation."""


def _clean_float(
    value: Any,
    bounds: tuple[float, float],
    *,
    factor: float = 1.0,
    decimals: int = 2,
) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    v = v * factor
    lo, hi = bounds
    if not (lo <= v <= hi):
        return None
    return round(v, decimals)


def _clean_text(value: Any, limit: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    s = value.replace("\x00", "").strip()
    return s[:limit] or None


def _clean_segmental(raw_seg: Any, *, mass_factor: float) -> Optional[dict[str, dict[str, float]]]:
    if not isinstance(raw_seg, dict):
        return None
    out: dict[str, dict[str, float]] = {}
    for seg in SEGMENTS:
        entry = raw_seg.get(seg)
        if not isinstance(entry, dict):
            continue
        cleaned: dict[str, float] = {}
        for field, bounds in SEGMENT_BOUNDS.items():
            factor = mass_factor if field in SEGMENT_MASS_FIELDS else 1.0
            dec = 3 if field == "ecw_tbw" else 2
            val = _clean_float(entry.get(field), bounds, factor=factor, decimals=dec)
            if val is not None:
                cleaned[field] = val
        if cleaned:
            out[seg] = cleaned
    return out or None


def clean_scan_payload(
    raw: Any,
    *,
    require_date: bool = True,
    apply_mass_unit: bool = False,
) -> dict[str, Any]:
    """Sanitize and validate a body_comp_scans payload (from extraction or user POST/PATCH).

    When `apply_mass_unit=True` (extraction output), respects `raw["mass_unit"] == "lb"`
    and converts all mass fields deterministically to kg. When `require_date=True`
    (save/update), rejects missing or out-of-range `scan_date`.
    """
    if not isinstance(raw, dict):
        raise ScanValidationError("Scan payload must be an object.")

    st_raw = raw.get("scan_type")
    scan_type = str(st_raw).strip().lower() if isinstance(st_raw, str) else ""
    if scan_type not in SCAN_TYPES:
        if require_date:
            raise ScanValidationError("scan_type must be 'inbody' or 'dexa'.")
        scan_type = "inbody"

    scan_date: Optional[str] = None
    sd_raw = raw.get("scan_date")
    if isinstance(sd_raw, str) and _ISO_DATE_RE.fullmatch(sd_raw.strip()):
        try:
            d = date.fromisoformat(sd_raw.strip())
            if date(1900, 1, 1) <= d <= date.today() + timedelta(days=2):
                scan_date = d.isoformat()
        except ValueError:
            scan_date = None
    if require_date and not scan_date:
        raise ScanValidationError("Valid scan_date (YYYY-MM-DD) is required.")

    scan_time: Optional[str] = None
    st_time = raw.get("scan_time")
    if isinstance(st_time, str) and _TIME_RE.fullmatch(st_time.strip()):
        hh, mm = int(st_time.strip()[:2]), int(st_time.strip()[3:5])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            scan_time = f"{hh:02d}:{mm:02d}"

    mass_unit = str(raw.get("mass_unit") or "kg").strip().lower()
    mass_factor = LB_TO_KG if (apply_mass_unit and mass_unit in ("lb", "lbs", "pound", "pounds")) else 1.0

    out: dict[str, Any] = {
        "scan_type": scan_type,
        "scan_date": scan_date,
        "scan_time": scan_time,
    }
    for field, limit in TEXT_LIMITS.items():
        out[field] = _clean_text(raw.get(field), limit)

    for field, bounds in NUMERIC_BOUNDS.items():
        val = raw.get(field)
        # DEXA reports sometimes print bone_mineral_content in grams (e.g. 3120 g)
        if field == "bone_mineral_content_kg" and apply_mass_unit and val is not None and not isinstance(val, bool):
            try:
                fv = float(val)
                if math.isfinite(fv) and 500.0 <= fv <= 10000.0:
                    val = fv / 1000.0
                    factor = 1.0
                else:
                    factor = mass_factor
            except (TypeError, ValueError):
                factor = mass_factor
        else:
            factor = mass_factor if field in MASS_FIELDS else 1.0
        dec = 3 if field in ("ecw_tbw_ratio", "bmd_total_g_cm2") else (0 if field in ("bmr_kcal", "visceral_fat_mass_g") else 2)
        out[field] = _clean_float(val, bounds, factor=factor, decimals=dec)

    out["segmental"] = _clean_segmental(raw.get("segmental"), mass_factor=mass_factor)
    return out


def parse_extraction_reply(reply_text: str) -> dict[str, Any]:
    """Parse tool-less Claude JSON reply into a clean, bounded draft scan dict."""
    text = (reply_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ScanValidationError("Could not read structured scan values from this document.")
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise ScanValidationError("Could not read structured scan values from this document.") from e
    cleaned = clean_scan_payload(parsed, require_date=False, apply_mass_unit=True)
    # Require at least one core body composition metric so blank/unrelated docs fail cleanly
    has_metric = any(
        cleaned.get(k) is not None
        for k in ("body_fat_pct", "weight_kg", "lean_mass_kg", "skeletal_muscle_mass_kg", "fat_mass_kg", "bmd_total_g_cm2")
    )
    if not has_metric:
        raise ScanValidationError("No InBody or DEXA body composition metrics were found in this file.")
    return cleaned


_ALL_COLS = (
    "id", "scan_type", "scan_date", "scan_time", "device_model", "facility_name",
    "weight_kg", "body_fat_pct", "fat_mass_kg", "lean_mass_kg",
    "skeletal_muscle_mass_kg", "bone_mineral_content_kg", "total_body_water_kg",
    "visceral_fat_level", "visceral_fat_area_cm2", "visceral_fat_mass_g",
    "bmr_kcal", "ecw_tbw_ratio", "phase_angle_deg", "inbody_score",
    "bmd_total_g_cm2", "bmd_t_score", "bmd_z_score", "almi_kg_m2", "ag_ratio",
    "segmental_json", "file_path", "notes", "created_at",
)

_WRITABLE_COLS = (
    "scan_type", "scan_date", "scan_time", "device_model", "facility_name",
    "weight_kg", "body_fat_pct", "fat_mass_kg", "lean_mass_kg",
    "skeletal_muscle_mass_kg", "bone_mineral_content_kg", "total_body_water_kg",
    "visceral_fat_level", "visceral_fat_area_cm2", "visceral_fat_mass_g",
    "bmr_kcal", "ecw_tbw_ratio", "phase_angle_deg", "inbody_score",
    "bmd_total_g_cm2", "bmd_t_score", "bmd_z_score", "almi_kg_m2", "ag_ratio",
    "segmental_json", "notes",
)


def serialize_scan(row) -> dict[str, Any]:
    d = dict(row)
    seg = None
    if d.get("segmental_json"):
        try:
            seg = json.loads(d["segmental_json"])
        except Exception:
            seg = None
    out = {k: d.get(k) for k in _ALL_COLS if k not in ("segmental_json", "file_path")}
    out["scan_date"] = str(out["scan_date"])[:10] if out.get("scan_date") else None
    out["created_at"] = str(out["created_at"]) if out.get("created_at") is not None else None
    out["segmental"] = seg
    out["has_file"] = bool(d.get("file_path"))
    return out


def list_scans(conn, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"""
        SELECT {', '.join(_ALL_COLS)}
        FROM body_comp_scans
        WHERE user_id = ?
        ORDER BY scan_date DESC, id DESC
        """,
        (user_id,),
    ).fetchall()
    return [serialize_scan(r) for r in rows]


def create_scan(conn, user_id: int, cleaned: dict[str, Any], *, file_path: Optional[str] = None) -> dict[str, Any]:
    seg_json = json.dumps(cleaned["segmental"]) if cleaned.get("segmental") else None
    cols = ("user_id",) + _WRITABLE_COLS + ("file_path",)
    vals = [user_id] + [
        seg_json if c == "segmental_json" else cleaned.get(c)
        for c in _WRITABLE_COLS
    ] + [file_path]
    placeholders = ", ".join(["?"] * len(cols))
    cursor = conn.execute(
        f"""
        INSERT INTO body_comp_scans ({', '.join(cols)})
        VALUES ({placeholders})
        RETURNING {', '.join(_ALL_COLS)}
        """,
        tuple(vals),
    )
    row = cursor.fetchone()
    conn.commit()
    return serialize_scan(row)


def update_scan(conn, user_id: int, scan_id: int, cleaned: dict[str, Any]) -> Optional[dict[str, Any]]:
    seg_json = json.dumps(cleaned["segmental"]) if cleaned.get("segmental") else None
    sets = ", ".join(f"{c} = ?" for c in _WRITABLE_COLS)
    vals = [
        seg_json if c == "segmental_json" else cleaned.get(c)
        for c in _WRITABLE_COLS
    ] + [scan_id, user_id]
    cursor = conn.execute(
        f"""
        UPDATE body_comp_scans
        SET {sets}
        WHERE id = ? AND user_id = ?
        RETURNING {', '.join(_ALL_COLS)}
        """,
        tuple(vals),
    )
    row = cursor.fetchone()
    conn.commit()
    return serialize_scan(row) if row else None


def get_scan_file_path(conn, user_id: int, scan_id: int) -> Optional[str]:
    row = conn.execute(
        "SELECT file_path FROM body_comp_scans WHERE id = ? AND user_id = ?",
        (scan_id, user_id),
    ).fetchone()
    return row["file_path"] if row and row["file_path"] else None


def delete_scan(conn, user_id: int, scan_id: int) -> tuple[bool, Optional[str]]:
    row = conn.execute(
        "SELECT file_path FROM body_comp_scans WHERE id = ? AND user_id = ?",
        (scan_id, user_id),
    ).fetchone()
    if not row:
        return False, None
    fp = row["file_path"]
    conn.execute(
        "DELETE FROM body_comp_scans WHERE id = ? AND user_id = ?",
        (scan_id, user_id),
    )
    conn.commit()
    return True, fp
