"""AlphaGenome Variant Impact (AVI) cache-through scoring service (HUD-510).

Modeled directly on `backend/services/gnomad.py`:
  - Every lookup lands in `alphagenome_avi_scores` (m254) — including misses
    as `found = FALSE` — so a given variant costs the AlphaGenome Atlas API
    at most one request ever.
  - Transient errors (network, auth, missing API key, SDK not installed) are
    never cached as `found = FALSE`.
  - gRPC `NOT_FOUND` (e.g. unindexed contigs like `chrM`) returns `None` and
    is negative-cached as `found = FALSE`.
  - Writes are insert-only (`ON CONFLICT (chrom, pos, ref, alt) DO NOTHING`),
    matching `app_rls.APP_WRITES_SHARED` (`SELECT` + `INSERT` only, no UPDATE
    or DELETE).
  - Supports both in-process `alphagenome` SDK (with reusable client) and
    automatic batch execution via the installed genomics plugin runner
    (`uv run .../alphagenome_atlas_avi.py`), reading `ALPHAGENOME_API_KEY`
    strictly from the environment (never on CLI args).
  - Never logs genomic coordinates, alleles, or secrets.
  - Every returned payload carries a clickable AlphaGenome Atlas deep-link
    and explicit research-only molecular impact framing (never a clinical
    diagnosis).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger(__name__)

BASE_ATLAS_URL = "https://deepmind.google.com/science/alphagenome/atlas"
DEFAULT_MODEL_VERSION = "alphagenome-atlas-v1"
AVI_HIGH_IMPACT_PHRED = 15.0

RESEARCH_DISCLAIMER = (
    "Predicted molecular/functional impact from AlphaGenome "
    "(Google DeepMind research tool — not a clinical diagnosis)."
)

VALID_CHROMS: frozenset[str] = frozenset(
    {*(f"chr{i}" for i in range(1, 23)), "chrX", "chrY", "chrM"}
)
MAX_GENOMIC_POS = 250_000_000
_ALLELE_RE = re.compile(r"^[ACGT]{1,100}$")

# Canonical display names matching `AviFeature` in alphagenome_atlas_avi.py.
AVI_FEATURE_DISPLAY: dict[str, str] = {
    "MERGED_SPLICING": "Splicing",
    "MAX_ABS_RNA_SEQ": "RNA-seq",
    "MAX_ABS_ATAC": "ATAC-seq",
    "MAX_ABS_DNASE": "DNASE-seq",
    "MAX_ABS_CHIP_TF": "ChIP-TF",
    "MAX_ABS_CHIP_HISTONE": "ChIP-Histone",
    "MAX_ABS_CAGE": "CAGE",
    "MAX_ABS_PROCAP": "PRO-cap",
    "MAX_ABS_POLYADENYLATION": "Polyadenylation",
    "MAX_ABS_CONTACT_MAPS": "3D Genome Contacts",
    "ALPHAMISSENSE": "AlphaMissense",
    "CACTUS_241_WAY": "Cactus",
    "PROTEIN_TERMINATION": "Protein Termination",
    "START_LOST": "Start Lost",
    "STOP_LOST": "Stop Lost",
    "PHASTCONS_470_WAY": "PhastCons 470",
    "IS_INSERTION": "Insertion",
    "IS_DELETION": "Deletion",
}

_REQUESTED_SCORERS = ("AVI_SCORE", "AVI_SCORE_FEATURE_IMPORTANCE")

_DEFAULT_AVI_RUNNER_PATHS = (
    "/usr/local/share/agy-plugins/genomics/skills/alphagenome_variant_impact_score/scripts/alphagenome_atlas_avi.py",
    "~/.gemini/config/plugins/genomics/skills/alphagenome_variant_impact_score/scripts/alphagenome_atlas_avi.py",
)

Fetcher = Callable[[str, int, str, str], Optional[dict[str, Any]]]


class InvalidVariantError(ValueError):
    """Raised when a variant coordinate or allele fails strict validation."""


class MissingApiKeyError(RuntimeError):
    """Raised when ALPHAGENOME_API_KEY is not configured."""


class SdkUnavailableError(RuntimeError):
    """Raised when neither the `alphagenome` Python SDK nor the `uv` runner is available."""


def normalize_chrom(chrom: Any) -> str:
    """Normalize chromosome name to GRCh38 `chr`-prefixed form."""
    c = str(chrom or "").strip()
    if not c:
        return ""
    suffix = c[3:] if c[:3].lower() == "chr" else c
    if suffix.upper() in ("MT", "M"):
        return "chrM"
    if suffix.upper() in ("X", "Y"):
        return f"chr{suffix.upper()}"
    return f"chr{suffix}"


def validate_variant(chrom: Any, pos: Any, ref: Any, alt: Any) -> tuple[str, int, str, str]:
    """Strictly validate GRCh38 chromosome, 1-based position, and DNA alleles.

    Returns normalized `(chrom, pos, ref, alt)` or raises `InvalidVariantError`.
    """
    norm_chrom = normalize_chrom(chrom)
    if norm_chrom not in VALID_CHROMS:
        raise InvalidVariantError(f"unsupported chromosome {chrom!r}")
    if isinstance(pos, bool) or pos is None:
        raise InvalidVariantError("position must be an integer")
    try:
        pos_i = int(pos)
    except (TypeError, ValueError) as exc:
        raise InvalidVariantError("position must be an integer") from exc
    if not (1 <= pos_i <= MAX_GENOMIC_POS):
        raise InvalidVariantError(f"position out of range [1, {MAX_GENOMIC_POS}]")
    ref_u = str(ref or "").strip().upper()
    alt_u = str(alt or "").strip().upper()
    if not _ALLELE_RE.fullmatch(ref_u):
        raise InvalidVariantError("reference allele must match ^[ACGT]{1,100}$")
    if not _ALLELE_RE.fullmatch(alt_u):
        raise InvalidVariantError("alternate allele must match ^[ACGT]{1,100}$")
    if ref_u == alt_u:
        raise InvalidVariantError("reference and alternate alleles must differ")
    return norm_chrom, pos_i, ref_u, alt_u


def _finite_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def format_feature_name(name: Optional[str]) -> str:
    """Map raw AVI modality feature key to website display name."""
    if not name:
        return ""
    return AVI_FEATURE_DISPLAY.get(str(name), str(name))


def cdf_to_phred(cdf_quantile: float) -> tuple[Optional[float], Optional[float]]:
    """Convert a finite CDF quantile to `(tail_quantile, phred_score)`.

    Exact formula from `alphagenome_atlas_avi.py`:
      tail  = max(1e-7, 1.0 - cdf_quantile)
      phred = -10.0 * log10(tail)

    Returns `(None, None)` for non-finite inputs (`NaN`, `Inf`) or values
    outside `[0.0, 1.0]`.
    """
    q = _finite_float(cdf_quantile)
    if q is None or q < 0.0 or q > 1.0:
        return None, None
    tail = max(1e-7, 1.0 - q)
    return tail, -10.0 * math.log10(tail)


def compute_top_percentile(
    avi_phred: Optional[float] = None,
    avi_quantile: Optional[float] = None,
) -> Optional[float]:
    """Top genome-wide impact percentile (e.g. 1.0 means top 1.0% impact)."""
    q = _finite_float(avi_quantile)
    if q is not None and 0.0 <= q <= 1.0:
        return q * 100.0
    p = _finite_float(avi_phred)
    if p is not None:
        return (10.0 ** (-p / 10.0)) * 100.0
    return None


def build_atlas_url(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    top_modality: Optional[str] = None,
) -> str:
    """Construct the canonical AlphaGenome Atlas single-variant deep-link.

    Matches `alphagenome_atlas_links.py` (`build_variant_url`):
      https://deepmind.google.com/science/alphagenome/atlas?q=chr9:128225994:G%3EA&m=variant&lItems=...

    When `top_modality` is splicing-related, includes splicing sections paired
    with RNA_SEQ per the Atlas co-plotting rule.
    """
    norm_chrom, pos_i, ref_u, alt_u = validate_variant(chrom, pos, ref, alt)
    variant_str = f"{norm_chrom}:{pos_i}:{ref_u}>{alt_u}"
    mod_lower = str(top_modality or "").strip().lower()
    if "splic" in mod_lower:
        modalities = (
            "RNA_SEQ",
            "SPLICE_JUNCTIONS",
            "SPLICE_SITE_USAGE",
            "SPLICE_SITES",
        )
    else:
        modalities = ("RNA_SEQ", "DNASE", "CHIP_TF")
    l_items = ",".join(["avi", *(f"section:{m}" for m in modalities)])
    query = {
        "q": variant_str,
        "m": "variant",
        "lItems": l_items,
    }
    return f"{BASE_ATLAS_URL}?" + urllib.parse.urlencode(
        query, quote_via=urllib.parse.quote, safe=":,-"
    )


def api_key_configured() -> bool:
    """True when `ALPHAGENOME_API_KEY` is present and non-empty."""
    return bool((os.environ.get("ALPHAGENOME_API_KEY") or "").strip())


def create_atlas_client(api_key: Optional[str] = None):
    """Create one reusable in-process `alphagenome.atlas` client (one gRPC channel)."""
    key = (api_key or os.environ.get("ALPHAGENOME_API_KEY") or "").strip()
    if not key:
        raise MissingApiKeyError("ALPHAGENOME_API_KEY is not set")
    try:
        from alphagenome.atlas import atlas  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SdkUnavailableError(
            "The optional `alphagenome` Python SDK is not installed in this environment"
        ) from exc
    return atlas.create(key)


def find_avi_runner_script() -> Optional[Path]:
    """Locate the installed `alphagenome_atlas_avi.py` plugin runner, if present."""
    candidates: list[str] = []
    env_path = (os.environ.get("ALPHAGENOME_AVI_SCRIPT") or "").strip()
    if env_path:
        candidates.append(env_path)
    candidates.extend(_DEFAULT_AVI_RUNNER_PATHS)
    for raw in candidates:
        p = Path(os.path.expanduser(raw))
        if p.is_file() and p.name == "alphagenome_atlas_avi.py":
            return p
    return None


_VARIANT_INVALID_MARKERS = (
    "reference base does not match",
    "invalid variant",
    "unsupported chromosome",
    "out of range",
)
_NON_VARIANT_AUTH_MARKERS = (
    "api key",
    "api_key",
    "credential",
    "permission",
    "unauthenticated",
)


def _is_variant_invalid_message(text: str) -> bool:
    """True only when an INVALID_ARGUMENT message explicitly indicates a
    variant-level rejection (e.g. GRCh38 ref mismatch) rather than an auth,
    API-key, or request-schema failure that must never poison the cache."""
    if not text:
        return False
    low = text.lower()
    if any(bad in low for bad in _NON_VARIANT_AUTH_MARKERS):
        return False
    return any(m in low for m in _VARIANT_INVALID_MARKERS)


def _is_not_found_error(exc: BaseException) -> bool:
    """True when an SDK / gRPC exception indicates the variant is not in the Atlas
    or is permanently unscorable (e.g. unindexed contig or reference-base mismatch).

    Never matches auth / API-key / transient INVALID_ARGUMENT failures so shared
    insert-only cache rows are never poisoned as `found = FALSE`."""
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code_fn = getattr(cur, "code", None)
        if callable(code_fn):
            try:
                status = code_fn()
                name = getattr(status, "name", None)
                sval = str(status)
                if name == "NOT_FOUND" or sval == "StatusCode.NOT_FOUND":
                    return True
                if name == "INVALID_ARGUMENT" or sval == "StatusCode.INVALID_ARGUMENT":
                    details_fn = getattr(cur, "details", None)
                    details = str(details_fn() if callable(details_fn) else cur)
                    if _is_variant_invalid_message(details):
                        return True
            except Exception:  # noqa: BLE001
                pass
        if isinstance(cur, ValueError):
            msg = str(cur)
            msg_l = msg.lower()
            if "NOT_FOUND" in msg or "not found" in msg_l:
                return True
            if _is_variant_invalid_message(msg):
                return True
        cur = cur.__cause__ or cur.__context__
    return False


def _is_bisectable_uv_stderr(stderr: str) -> bool:
    """True when the uv runner failed on a single unindexed or invalid variant
    (NOT_FOUND or variant-specific INVALID_ARGUMENT such as a GRCh38 ref mismatch)
    so bisecting the batch can still score every valid variant without negative-caching
    auth or request-level errors."""
    if not stderr:
        return False
    low = stderr.lower()
    if any(bad in low for bad in _NON_VARIANT_AUTH_MARKERS):
        return False
    if "NOT_FOUND" in stderr or "not found." in low:
        return True
    if "INVALID_ARGUMENT" in stderr and _is_variant_invalid_message(stderr):
        return True
    return _is_variant_invalid_message(stderr)


def _extract_feature_attributions(fi_adata: Any) -> tuple[dict[str, float], Optional[str], Optional[float]]:
    """Extract finite feature importances dict + dominant modality from AnnData."""
    x = getattr(fi_adata, "X", None)
    if x is None or getattr(x, "size", 0) == 0:
        return {}, None, None
    raw_values = list(x.ravel())
    var = getattr(fi_adata, "var", None)
    if var is not None and hasattr(var, "columns") and "name" in var.columns:
        names = [str(n) for n in list(var["name"])]
    elif hasattr(fi_adata, "var_names"):
        names = [str(n) for n in list(fi_adata.var_names)]
    else:
        names = []
    if not names or len(names) != len(raw_values):
        return {}, None, None

    importances: dict[str, float] = {}
    for n, raw_v in zip(names, raw_values):
        v = _finite_float(raw_v)
        if v is not None:
            importances[n] = v

    if not importances:
        return {}, None, None
    best_name = max(importances, key=lambda k: abs(importances[k]))
    return importances, format_feature_name(best_name), importances[best_name]


def _parse_uv_row(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Parse one JSON record produced by `alphagenome_atlas_avi.py query --format json`."""
    avi_phred = _finite_float(row.get("avi_phred"))
    avi_raw = _finite_float(row.get("avi_raw"))
    avi_quantile = _finite_float(row.get("avi_quantile"))
    if avi_phred is None and avi_quantile is not None:
        _, avi_phred = cdf_to_phred(avi_quantile)
    if avi_phred is None and avi_raw is None:
        return None
    top_pct = _finite_float(row.get("top_percentile"))
    if top_pct is None:
        top_pct = compute_top_percentile(avi_phred=avi_phred, avi_quantile=avi_quantile)
    feature_importances: dict[str, float] = {}
    for k, v in row.items():
        if k.startswith("fi_"):
            fv = _finite_float(v)
            if fv is not None:
                feature_importances[k[3:]] = fv
    top_modality = format_feature_name(row.get("top_modality")) if row.get("top_modality") else None
    top_fi = _finite_float(row.get("top_feature_importance"))
    chrom, pos, ref, alt = validate_variant(
        row.get("chromosome") or row.get("chrom"),
        row.get("position") if "position" in row else row.get("pos"),
        row.get("ref"),
        row.get("alt"),
    )
    return {
        "avi_phred": avi_phred,
        "avi_raw": avi_raw,
        "avi_quantile": avi_quantile,
        "top_percentile": top_pct,
        "top_modality": top_modality,
        "top_feature_importance": top_fi,
        "feature_importances": feature_importances,
        "track_info": None,
        "atlas_url": build_atlas_url(chrom, pos, ref, alt, top_modality=top_modality),
        "model_version": DEFAULT_MODEL_VERSION,
    }


_UV_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "TMPDIR",
    "XDG_CACHE_HOME",
    "UV_CACHE_DIR",
    "ALPHAGENOME_API_KEY",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "LANG",
    "LC_ALL",
)


def _uv_child_env() -> dict[str, str]:
    """Minimal allowlisted environment for the `uv run` AlphaGenome child
    process so database URLs, JWT keys, R2 credentials, and OAuth secrets are
    never inherited."""
    return {k: os.environ[k] for k in _UV_ENV_ALLOWLIST if k in os.environ}


def fetch_batch_via_uv(
    variants: Sequence[tuple[str, int, str, str]],
    *,
    script_path: Optional[Path] = None,
    timeout: float = 180.0,
) -> dict[tuple[str, int, str, str], Optional[dict[str, Any]]]:
    """Score a batch of validated variants in one `uv run` invocation (one gRPC
    channel) using the installed `alphagenome_atlas_avi.py` runner.

    Reads `ALPHAGENOME_API_KEY` solely from an allowlisted subprocess
    environment (never on CLI arguments). When the upstream script exits with
    `NOT_FOUND` on a multi-variant batch (e.g. a `chrM` or unindexed allele
    poisoning the batch), recursively bisects the batch so every valid variant
    still scores while only the missing allele negative-caches as `None`.
    Raises `MissingApiKeyError` or `SdkUnavailableError` if prerequisites are
    absent.
    """
    if not api_key_configured():
        raise MissingApiKeyError("ALPHAGENOME_API_KEY is not set")
    uv_bin = shutil.which("uv")
    script = script_path or find_avi_runner_script()
    if not uv_bin or script is None:
        raise SdkUnavailableError(
            "Neither the in-process `alphagenome` SDK nor `uv` + `alphagenome_atlas_avi.py` is available"
        )

    validated = list(dict.fromkeys(validate_variant(c, p, r, a) for c, p, r, a in variants))
    if not validated:
        return {}

    plugin_root = script.parent.parent
    cmd = [uv_bin, "run", "--python", "3.14"]
    if (plugin_root / ".venv").is_dir() and not os.access(plugin_root, os.W_OK):
        cmd.append("--no-sync")
    if (plugin_root / "pyproject.toml").is_file():
        cmd.extend(["--project", str(plugin_root)])

    with tempfile.TemporaryDirectory(prefix="ag_avi_") as tmp_dir:
        in_path = Path(tmp_dir) / "variants.txt"
        out_path = Path(tmp_dir) / "scores.json"
        in_path.write_text(
            "\n".join(f"{c}:{p}:{r}>{a}" for c, p, r, a in validated) + "\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [
                *cmd,
                str(script), "query",
                "--input_file", str(in_path),
                "--format", "json",
                "--output", str(out_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_uv_child_env(),
        )
        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            if _is_bisectable_uv_stderr(stderr):
                if len(validated) == 1:
                    return {validated[0]: None}
                mid = len(validated) // 2
                left = fetch_batch_via_uv(validated[:mid], script_path=script, timeout=timeout)
                right = fetch_batch_via_uv(validated[mid:], script_path=script, timeout=timeout)
                return {**left, **right}
            raise RuntimeError(f"AlphaGenome uv runner exited with status {proc.returncode}")
        if not out_path.is_file():
            return {k: None for k in validated}
        raw_rows = json.loads(out_path.read_text(encoding="utf-8"))

    out: dict[tuple[str, int, str, str], Optional[dict[str, Any]]] = {k: None for k in validated}
    for row in raw_rows or []:
        if not isinstance(row, dict):
            continue
        try:
            key = validate_variant(
                row.get("chromosome") or row.get("chrom"),
                row.get("position") if "position" in row else row.get("pos"),
                row.get("ref"),
                row.get("alt"),
            )
            out[key] = _parse_uv_row(row)
        except InvalidVariantError:
            continue
    return out


def fetch_from_api(
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    api_key: Optional[str] = None,
    client: Any = None,
) -> Optional[dict[str, Any]]:
    """One live AlphaGenome Atlas AVI lookup.

    Tries the in-process `alphagenome` SDK first (reusing `client` when given);
    if the SDK is not installed in this venv, falls back to `fetch_batch_via_uv`
    using the installed genomics plugin runner.

    Returns a normalized score dict when the variant has an AVI score, or
    `None` when the Atlas reports no score / `NOT_FOUND` (cached as
    `found = FALSE`). Raises on missing API key, missing SDK+runner, or
    transient transport errors so callers never negative-cache transient
    failures.
    """
    norm_chrom, pos_i, ref_u, alt_u = validate_variant(chrom, pos, ref, alt)

    if client is None:
        try:
            client = create_atlas_client(api_key)
        except SdkUnavailableError:
            # Fallback to `uv run .../alphagenome_atlas_avi.py` if present.
            if api_key is not None and not api_key_configured():
                raise
            batch = fetch_batch_via_uv([(norm_chrom, pos_i, ref_u, alt_u)])
            return batch.get((norm_chrom, pos_i, ref_u, alt_u))

    try:
        from alphagenome.data import genome  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SdkUnavailableError(
            "The optional `alphagenome` Python SDK is not installed in this environment"
        ) from exc

    variant_obj = genome.Variant(
        chromosome=norm_chrom,
        position=pos_i,
        reference_bases=ref_u,
        alternate_bases=alt_u,
    )
    try:
        scores = client.query_variant(variant_obj, requested_scorers=_REQUESTED_SCORERS)
    except Exception as exc:
        if _is_not_found_error(exc):
            return None
        raise

    if not scores or "AVI_SCORE" not in scores:
        return None

    avi_adata = scores["AVI_SCORE"]
    raw_score: Optional[float] = None
    avi_quantile: Optional[float] = None
    avi_phred: Optional[float] = None

    x = getattr(avi_adata, "X", None)
    if x is not None and getattr(x, "size", 0) > 0:
        raw_score = _finite_float(x.ravel()[0])
    layers = getattr(avi_adata, "layers", None) or {}
    if "quantiles" in layers:
        cdf_q = _finite_float(layers["quantiles"].ravel()[0])
        if cdf_q is not None:
            avi_quantile, avi_phred = cdf_to_phred(cdf_q)

    if raw_score is None and avi_phred is None:
        return None

    feature_importances: dict[str, float] = {}
    top_modality: Optional[str] = None
    top_fi: Optional[float] = None
    if "AVI_SCORE_FEATURE_IMPORTANCE" in scores:
        feature_importances, top_modality, top_fi = _extract_feature_attributions(
            scores["AVI_SCORE_FEATURE_IMPORTANCE"]
        )

    top_pct = compute_top_percentile(avi_phred=avi_phred, avi_quantile=avi_quantile)
    return {
        "avi_phred": avi_phred,
        "avi_raw": raw_score,
        "avi_quantile": avi_quantile,
        "top_percentile": top_pct,
        "top_modality": top_modality,
        "top_feature_importance": top_fi,
        "feature_importances": feature_importances,
        "track_info": None,
        "atlas_url": build_atlas_url(norm_chrom, pos_i, ref_u, alt_u, top_modality=top_modality),
        "model_version": DEFAULT_MODEL_VERSION,
    }


def _parse_json_field(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        return val
    try:
        return json.loads(val)
    except (TypeError, ValueError):
        return None


def _format_row(row: dict[str, Any]) -> dict[str, Any]:
    chrom = normalize_chrom(row["chrom"])
    pos = int(row["pos"])
    ref = str(row["ref"]).upper()
    alt = str(row["alt"]).upper()
    found = bool(row.get("found"))
    top_modality = row.get("top_modality")
    atlas_url = row.get("atlas_url")
    if not atlas_url:
        try:
            atlas_url = build_atlas_url(chrom, pos, ref, alt, top_modality=top_modality)
        except InvalidVariantError:
            atlas_url = BASE_ATLAS_URL
    avi_phred = _finite_float(row.get("avi_phred"))
    avi_raw = _finite_float(row.get("avi_raw"))
    avi_quantile = _finite_float(row.get("avi_quantile"))
    top_percentile = _finite_float(row.get("top_percentile"))
    if top_percentile is None and found:
        top_percentile = compute_top_percentile(avi_phred=avi_phred, avi_quantile=avi_quantile)

    return {
        "chrom": chrom,
        "pos": pos,
        "ref": ref,
        "alt": alt,
        "found": found,
        "avi_phred": avi_phred,
        "avi_raw": avi_raw,
        "avi_quantile": avi_quantile,
        "top_percentile": top_percentile,
        "top_modality": top_modality,
        "top_feature_importance": _finite_float(row.get("top_feature_importance")),
        "feature_importances": _parse_json_field(row.get("feature_importances_json")),
        "track_info": _parse_json_field(row.get("track_info_json")),
        "atlas_url": atlas_url,
        "model_version": row.get("model_version") or DEFAULT_MODEL_VERSION,
        "fetched_at": row.get("fetched_at"),
        "research_only": True,
        "disclaimer": RESEARCH_DISCLAIMER,
    }


def format_compact_avi(score: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Compact summary block embedded in `lookup_variants` / MCP responses."""
    if not score or not score.get("found"):
        return None
    return {
        "avi_phred": score.get("avi_phred"),
        "avi_raw": score.get("avi_raw"),
        "top_percentile": score.get("top_percentile"),
        "top_modality": score.get("top_modality"),
        "top_feature_importance": score.get("top_feature_importance"),
        "atlas_url": score.get("atlas_url"),
        "model_version": score.get("model_version") or DEFAULT_MODEL_VERSION,
        "research_only": True,
        "disclaimer": RESEARCH_DISCLAIMER,
    }


def store_avi_score(
    conn,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    result: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Insert a fetched AVI score (or negative `found=FALSE` record) insert-only."""
    norm_chrom, pos_i, ref_u, alt_u = validate_variant(chrom, pos, ref, alt)
    now_iso = datetime.now(timezone.utc).isoformat()
    found = result is not None
    data = dict(result) if isinstance(result, dict) else {}

    avi_phred = _finite_float(data.get("avi_phred"))
    avi_raw = _finite_float(data.get("avi_raw"))
    avi_quantile = _finite_float(data.get("avi_quantile"))
    top_percentile = _finite_float(data.get("top_percentile"))
    if found and top_percentile is None:
        top_percentile = compute_top_percentile(avi_phred=avi_phred, avi_quantile=avi_quantile)
    top_modality = data.get("top_modality")
    if top_modality:
        top_modality = format_feature_name(top_modality)
    top_fi = _finite_float(data.get("top_feature_importance"))
    fi_obj = data.get("feature_importances")
    fi_json = (
        data.get("feature_importances_json")
        if "feature_importances_json" in data
        else (json.dumps(fi_obj) if fi_obj is not None else None)
    )
    track_obj = data.get("track_info")
    track_json = (
        data.get("track_info_json")
        if "track_info_json" in data
        else (json.dumps(track_obj) if track_obj is not None else None)
    )
    atlas_url = data.get("atlas_url") or build_atlas_url(
        norm_chrom, pos_i, ref_u, alt_u, top_modality=top_modality
    )
    model_version = data.get("model_version") or DEFAULT_MODEL_VERSION

    conn.execute(
        """
        INSERT INTO alphagenome_avi_scores (
            chrom, pos, ref, alt, found, avi_phred, avi_raw, avi_quantile,
            top_percentile, top_modality, top_feature_importance,
            feature_importances_json, track_info_json, atlas_url,
            model_version, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (chrom, pos, ref, alt) DO NOTHING
        """,
        [
            norm_chrom, pos_i, ref_u, alt_u, found, avi_phred, avi_raw,
            avi_quantile, top_percentile, top_modality, top_fi,
            fi_json, track_json, atlas_url, model_version, now_iso,
        ],
    )
    conn.commit()
    return _format_row({
        "chrom": norm_chrom,
        "pos": pos_i,
        "ref": ref_u,
        "alt": alt_u,
        "found": found,
        "avi_phred": avi_phred,
        "avi_raw": avi_raw,
        "avi_quantile": avi_quantile,
        "top_percentile": top_percentile,
        "top_modality": top_modality,
        "top_feature_importance": top_fi,
        "feature_importances_json": fi_json,
        "track_info_json": track_json,
        "atlas_url": atlas_url,
        "model_version": model_version,
        "fetched_at": now_iso,
    })


def get_avi_score(
    conn,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    allow_fetch: bool = True,
    fetcher: Optional[Fetcher] = None,
    client: Any = None,
) -> Optional[dict[str, Any]]:
    """Cache-through AlphaGenome AVI lookup.

    Returns a normalized dict with `found` (True/False), `atlas_url`, and
    `research_only: True`. Returns `None` when:
      - `allow_fetch` is False and the cache is cold;
      - `ALPHAGENOME_API_KEY` is unset (when using the default fetcher);
      - the live fetch encounters a transient error (not cached).
    Raises `InvalidVariantError` on invalid coordinates/alleles.
    """
    norm_chrom, pos_i, ref_u, alt_u = validate_variant(chrom, pos, ref, alt)

    def _select():
        return conn.execute(
            """
            SELECT chrom, pos, ref, alt, found, avi_phred, avi_raw,
                   avi_quantile, top_percentile, top_modality,
                   top_feature_importance, feature_importances_json,
                   track_info_json, atlas_url, model_version, fetched_at
            FROM alphagenome_avi_scores
            WHERE chrom = ? AND pos = ? AND ref = ? AND alt = ?
            """,
            [norm_chrom, pos_i, ref_u, alt_u],
        ).fetchone()

    if not allow_fetch:
        from .site_calls import _query_with_savepoint
        row = _query_with_savepoint(conn, "sp_avi_cache", _select)
    else:
        row = _select()

    if row:
        return _format_row(dict(row))
    if not allow_fetch:
        return None

    if fetcher is None and client is None and not api_key_configured():
        logger.info("AlphaGenome AVI lookup skipped: ALPHAGENOME_API_KEY is not set")
        return None

    # End the cache-lookup read transaction before the external API fetch so
    # the connection never sits idle in transaction across network I/O.
    if hasattr(conn, "rollback"):
        conn.rollback()

    try:
        if fetcher is not None:
            result = fetcher(norm_chrom, pos_i, ref_u, alt_u)
        else:
            result = fetch_from_api(norm_chrom, pos_i, ref_u, alt_u, client=client)
    except (MissingApiKeyError, SdkUnavailableError) as exc:
        logger.info("AlphaGenome AVI live fetch unavailable (%s)", type(exc).__name__)
        return None
    except Exception as exc:  # noqa: BLE001 — transient error; do not negative-cache
        logger.warning("AlphaGenome AVI fetch failed (%s)", type(exc).__name__)
        return None

    return store_avi_score(conn, norm_chrom, pos_i, ref_u, alt_u, result)
