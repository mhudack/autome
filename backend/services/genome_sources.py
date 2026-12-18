"""Which genome a person has, and where it came from (spec §1).

`genome_sources` holds one row per import; exactly one is primary, and
`variants` holds only the primary genome's calls. Readers ask this module
rather than the table, so the rules live in one place:

  * `primary_source(conn, user_id)` — the primary row, or a synthesized
    legacy row for a genome loaded before m155 (variants but no source), or
    None when the person has no genome.
  * `is_array_primary(conn, user_id)` — whether absence means "not assayed"
    (array) rather than the depth rule (WGS); see site_calls.py.
  * `genome_field(conn, user_id)` — the `genome` object every genome API
    response and MCP tool carries (spec §5).

Readers take the app's ConnectionWrapper (`?` placeholders, dict rows).
"""

from __future__ import annotations

import json
from typing import Any, Optional

WGS_KINDS = ("wgs_vcf", "genome_bundle")
KINDS = WGS_KINDS + ("array",)

# Zygosities that carry the alternate allele. A `0/0` row (homozygous_ref) or
# a no-call (missing) is a genotype on record, never a variant.
NON_REF_ZYGOSITIES = ("heterozygous", "homozygous_alt", "hemizygous")

VENDOR_NAMES = {"23andme": "23andMe", "ancestry": "AncestryDNA"}
CHIP_NAMES = {"v3": "v3", "v4": "v4", "v5": "v5", "ancestry_v1": "v1", "ancestry_v2": "v2"}


def carries_alt_sql(alias: str = "") -> str:
    """SQL: the row carries the ALT allele."""
    col = f"{alias}.zygosity" if alias else "zygosity"
    return f"({col} IN ('heterozygous', 'homozygous_alt', 'hemizygous'))"


CARRIES_ALT_SQL = carries_alt_sql()


def _jsonish(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return {}
    return v or {}


def _row(r) -> dict[str, Any]:
    d = dict(r)
    for k in ("counts", "coverage"):
        if k in d:
            d[k] = _jsonish(d[k])
    if d.get("call_counts") is not None:
        d["call_counts"] = _jsonish(d["call_counts"]) or None
    if d.get("concordance") is not None:
        d["concordance"] = _jsonish(d["concordance"])
    for k in ("imported_at", "superseded_at"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    return d


def list_sources(conn, user_id) -> list[dict[str, Any]]:
    user_id = int(user_id)
    try:
        rows = conn.execute(
            "SELECT * FROM genome_sources WHERE user_id = ? ORDER BY imported_at DESC, id DESC",
            [user_id]).fetchall()
    except Exception:  # noqa: BLE001 — table absent before m155
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return []
    return [_row(r) for r in rows]


def primary_source(conn, user_id) -> Optional[dict[str, Any]]:
    """The person's primary genome source, or None if they have no genome."""
    user_id = int(user_id)
    try:
        r = conn.execute("SELECT * FROM genome_sources WHERE user_id = ? AND is_primary LIMIT 1",
                         [user_id]).fetchone()
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        r = None
    if r:
        return _row(r)
    # A genome loaded before genome_sources existed and never back-filled.
    try:
        has = conn.execute("SELECT 1 AS x FROM variants WHERE user_id = ? LIMIT 1",
                           [user_id]).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not has:
        return None
    return {"id": None, "user_id": user_id, "kind": "wgs_vcf", "vendor": None, "chip": None,
            "build_in": "GRCh38", "build_out": "GRCh38", "counts": {}, "coverage": {},
            "concordance": None, "is_primary": True, "legacy": True}


def is_array(source: Optional[dict[str, Any]]) -> bool:
    return bool(source) and source.get("kind") == "array"


def is_array_primary(conn, user_id) -> bool:
    return is_array(primary_source(conn, user_id))


def chip_label(source: Optional[dict[str, Any]]) -> Optional[str]:
    """"23andMe v5", "AncestryDNA v2", or None for a non-array source."""
    if not is_array(source):
        return None
    vendor = VENDOR_NAMES.get(source.get("vendor") or "", source.get("vendor") or "genotyping")
    chip = CHIP_NAMES.get(source.get("chip") or "")
    return f"{vendor} {chip}" if chip else vendor


def sites_assayed(source: Optional[dict[str, Any]]) -> Optional[int]:
    if not is_array(source):
        return None
    cov = source.get("coverage") or {}
    if cov.get("sites_assayed") is not None:
        return int(cov["sites_assayed"])
    counts = source.get("counts") or {}
    return int(counts["stored"]) if counts.get("stored") is not None else None


def genome_field(conn, user_id, source: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """`genome: {source, vendor, chip, build_original, sites_assayed, primary}`
    for an API response or an MCP tool (spec §5). Every key is always
    present; `source` is None when the person has no genome."""
    src = source if source is not None else primary_source(conn, user_id)
    if not src:
        return {"source": None, "vendor": None, "chip": None, "build_original": None,
                "sites_assayed": None, "primary": False, "label": None}
    return {
        "source": src.get("kind"),
        "vendor": src.get("vendor"),
        "chip": src.get("chip"),
        "build_original": src.get("build_in") or "GRCh38",
        "sites_assayed": sites_assayed(src),
        "primary": bool(src.get("is_primary", True)),
        "label": chip_label(src),
    }


def not_assayed_basis(source: Optional[dict[str, Any]]) -> str:
    return f"Not assayed: this position is not on the {chip_label(source) or 'genotyping'} chip."


NO_CALL_ARRAY_BASIS = "No call: on the chip, no genotype reported."


def assayed_basis(source: Optional[dict[str, Any]]) -> str:
    return f"genotype on record (assayed on {chip_label(source) or 'a genotyping chip'})"


def clinvar_coverage(conn, user_id, min_review_stars: int = 1) -> dict[str, Any]:
    """How many of ClinVar's P/LP alleles the person's genome assays. For
    an array: "N of M ClinVar P/LP sites assayed" (spec §4.9).

    A ClinVar allele counts only when a row matches its position AND its
    alleles, never position alone (review G7):
      * a row that carries an alt (a call) counts for the ClinVar allele
        with the same ref and alt — exactly, so an indel counts only
        through the curated indel map's normalized allele;
      * a row without an alt (`0/0`, a `./.` no-call) counts for a ClinVar
        SNV whose ref is the row's ref. The chip's probe alleles aren't
        in the file, so a reference call at a multiallelic SNV counts for
        each SNV there; an indel never counts from a reference row;
      * a position-only row (`no_call_reason` liftover_other_chrom: the
        chip assayed that probe on another chromosome) never counts
        (HUD-71 §3.2)."""
    where = ("(c.clinical_significance LIKE 'Pathogenic%' OR c.clinical_significance LIKE 'Likely pathogenic%') "
             "AND c.clinical_significance NOT LIKE '%Conflicting%' AND COALESCE(c.review_stars, 0) >= ?")
    try:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM clinvar_annotations c WHERE {where}",
                             (min_review_stars,)).fetchone()["n"]
        assayed = conn.execute(f"""
            SELECT COUNT(*) AS n
            FROM clinvar_annotations c
            WHERE EXISTS (
                SELECT 1 FROM variants v
                WHERE v.user_id = ? AND v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref
                  AND COALESCE(v.no_call_reason, '') <> 'liftover_other_chrom'
                  AND (v.alt = c.alt OR (',' || v.alt || ',') LIKE ('%,' || c.alt || ',%')
                       OR ((v.alt IS NULL OR v.alt IN ('.', ''))
                           AND LENGTH(c.ref) = 1 AND LENGTH(c.alt) = 1)))
              AND {where}
        """, (user_id, min_review_stars)).fetchone()["n"]
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {"assayed": None, "total": None, "label": None}
    total, assayed = int(total or 0), int(assayed or 0)
    return {"assayed": assayed, "total": total,
            "label": f"{assayed:,} of {total:,} ClinVar P/LP sites assayed"}
