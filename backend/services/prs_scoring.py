"""PRS Phase 3b + 4 — runtime user scoring + ancestry, calibrated to the
precomputed reference distributions (#56).

Loads the Phase 2/3 artifacts from backend/data/prs_reference/, scores the user
against each PGS, infers ancestry by projecting onto the stored PCA loadings,
and returns a percentile against the ancestry-matched distribution.

The gates, all enforced here and none of them silently:

  * Build. The reference is GRCh38. The build is read from the latest
    `genome_bundles` row when that row describes the current call set, else
    voted from a panel of sites whose position differs between builds. An
    undecidable build returns `build: "unknown"` with every score withheld
    and a reason — never an empty card and never a guess.
  * Ancestry. A percentile is calibrated to one superpopulation only when
    the placement is confident (margin to the second-nearest centroid of at
    least ANCESTRY_MARGIN). Otherwise the score's percentile against every
    population is returned as `percentiles_by_population` and there is no
    headline percentile.
  * Reference shape. A percentile is withheld when the reference
    distribution has fewer than MIN_REFERENCE_N samples or fewer than
    MIN_REFERENCE_DISTINCT distinct values — a ten-valued distribution
    (PGS000350) cannot place anyone to a tenth of a percentile.
  * Percentile. Mid-rank: ties count half, so the top bucket of a coarse
    distribution reads as the middle of its block rather than exactly 100.

Sites. The `variants` table stores non-reference calls (the bundle loader
also writes some `0/0` rows), so a score site absent for the user is
homozygous reference for the reference panel's own REF. A site that is
present but cannot be read — a no-call, a haploid token, a call whose
ref/alt do not match the panel's, a second ALT — is filled with the
panel's mean dosage (2 x effect-allele frequency) when the artifact has it
and skipped otherwise. The counts of each are returned per score.

Arrays (spec §2.5, §4.5). A genotyping chip reports every site it assays,
`0/0` included, so with an array as the primary genome an absent site is
*not assayed*, never homozygous reference: it is filled with the panel's
mean dosage when the artifact has it, else skipped, and counted as
`n_not_assayed`. Every score carries `absent_as_homref` (true for whole
genome, false for an array), `site_coverage` (score sites with a usable
call ÷ sites scored) and `weight_coverage` (Σ|β| over those ÷ Σ|β| over all).
For an array a percentile is published only when both are at least
ARRAY_COVERAGE_MIN; below it the percentile is withheld with a reason.
Ancestry inference likewise skips absent markers for an array (imputed at
the column mean and counted) instead of reading them as dose 0.

Results are cached per user, keyed on the latest genome import, so the
dense scores are walked once per genome rather than once per page view.
"""

from __future__ import annotations

import bisect
import copy
import gzip
import json
import logging
import math
import os
import threading
from functools import lru_cache
from typing import Optional

from .alleles import merge_site, preferred_frame
from .prs import effect_dosage, is_strand_ambiguous

logger = logging.getLogger(__name__)

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "prs_reference")

DISCLAIMER = ("Polygenic scores are probabilistic and population-level, not a "
              "diagnosis. Most weights are European-derived and lose accuracy "
              "off-population. Discuss anything actionable with a clinician.")

MIN_REFERENCE_N = 50          # samples in the reference distribution
MIN_REFERENCE_DISTINCT = 50   # distinct values in it
ANCESTRY_MARGIN = 0.15        # (d2 - d1) / d2 to the nearest two centroids
BUILD_QUORUM = 3              # marker votes needed to decide a build
BUILD_MAX_DISSENT = 0.2       # losing build may hold at most this share of votes
# A bundle row older than this relative to the newest variant describes a
# previous genome (a VCF import leaves the bundle row in place — audit H11).
BUNDLE_STALE_SECONDS = 24 * 3600
# An array score shows a percentile only when both site and weight coverage
# reach this (spec §4.5, §10: the stricter of the geneticist's proposals).
ARRAY_COVERAGE_MIN = 0.80
# An array ancestry placement also needs this share of the projection
# markers resolved from calls before it can be confident (review G6).
ANCESTRY_ARRAY_MIN_RESOLVED = 0.80

_COMPLEMENT = {"A": "T", "T": "A", "C": "G", "G": "C"}


@lru_cache(maxsize=1)
def _index():
    path = os.path.join(DATA_DIR, "index.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        scores = json.load(f).get("scores") or []
    return [
        s for s in scores
        if os.path.exists(os.path.join(DATA_DIR, f"{s['pgs_id']}.json"))
        or os.path.exists(os.path.join(DATA_DIR, f"{s['pgs_id']}.json.gz"))
    ]


@lru_cache(maxsize=32)
def _artifact(pgs_id: str) -> dict:
    """Plain .json, or .json.gz for the dense genome-wide scores.

    Dense artifacts are stored gzipped to keep local disk usage down; both
    forms are read here so sparse artifacts don't need rewriting.
    """
    gz = os.path.join(DATA_DIR, f"{pgs_id}.json.gz")
    if os.path.exists(gz):
        with gzip.open(gz, "rt") as f:
            return json.load(f)
    with open(os.path.join(DATA_DIR, f"{pgs_id}.json")) as f:
        return json.load(f)


@lru_cache(maxsize=32)
def _xapoe_artifact(pgs_id: str) -> Optional[dict]:
    """The score's APOE-excluded version (HUD-109 phase B1), or None:
    `PGSxxxxxx.xapoe.json`, written by pipeline/prs_xapoe.py."""
    path = os.path.join(DATA_DIR, f"{pgs_id}.xapoe.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


@lru_cache(maxsize=1)
def _ancestry_panel():
    path = os.path.join(DATA_DIR, "ancestry_panel.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


@lru_cache(maxsize=1)
def panel_config() -> dict:
    """backend/data/prs_reference/panel.json — the score panel with its
    metadata (publication, training ancestry, GWAS n, validation)."""
    path = os.path.join(DATA_DIR, "panel.json")
    if not os.path.exists(path):
        return {"version": None, "scores": []}
    with open(path) as f:
        return json.load(f)


def panel_entry(pgs_id: str) -> dict:
    for e in panel_config().get("scores") or []:
        if e.get("pgs_id") == pgs_id:
            return e
    return {}


PC_REGRESSION_K = 4   # PCs the score is regressed on; the rest is noise for this purpose


def _solve(a: list[list[float]], b: list[float]) -> Optional[list[float]]:
    """Gaussian elimination with partial pivoting; None when singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r == col:
                continue
            f = m[r][col] / m[col][col]
            if f:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def fit_pc_regression(sample_scores: dict, sample_pcs: dict, k: int = PC_REGRESSION_K) -> Optional[dict]:
    """Fit score ~ 1 + PC1..PCk and residual variance ~ 1 + PC1..PCk over
    the reference samples (the continuous method pgsc_calc uses, rather
    than a population label). Returns {"beta": [...], "gamma": [...], "n"}
    or None when there are too few paired samples."""
    xs, ys = [], []
    for sid, score in sample_scores.items():
        pcs = sample_pcs.get(sid)
        if pcs is None or len(pcs) < k:
            continue
        xs.append([1.0] + [float(v) for v in pcs[:k]])
        ys.append(float(score))
    n = len(ys)
    if n < 10 * (k + 1):
        return None
    p = k + 1
    xtx = [[sum(x[i] * x[j] for x in xs) for j in range(p)] for i in range(p)]
    xty = [sum(x[i] * y for x, y in zip(xs, ys)) for i in range(p)]
    beta = _solve(xtx, xty)
    if beta is None:
        return None
    resid2 = [(y - sum(b * xi for b, xi in zip(beta, x))) ** 2 for x, y in zip(xs, ys)]
    xtr = [sum(x[i] * r for x, r in zip(xs, resid2)) for i in range(p)]
    gamma = _solve(xtx, xtr)
    if gamma is None:
        gamma = [sum(resid2) / n] + [0.0] * k
    return {"beta": beta, "gamma": gamma, "n": n, "k": k}


def pc_regression_percentile(fit: dict, pcs: list, raw: float) -> dict:
    """Ancestry-adjusted z and percentile: the score's expected mean and
    variance at the person's own PC coordinates, then the normal tail."""
    x = [1.0] + [float(v) for v in pcs[:fit["k"]]]
    mean = sum(b * xi for b, xi in zip(fit["beta"], x))
    var = sum(g * xi for g, xi in zip(fit["gamma"], x))
    if var <= 0:
        var = max(fit["gamma"][0], 1e-12)
    sd = math.sqrt(var)
    z = (raw - mean) / sd
    pct = 50.0 * (1.0 + math.erf(z / math.sqrt(2.0)))
    return {"z": round(z, 2), "percentile": round(pct, 1), "expected_mean": mean, "expected_sd": sd}


def histogram(sorted_scores: list, raw: Optional[float], bins: int = 24) -> Optional[dict]:
    """A compact picture of the reference distribution with the person's
    bin: {"edges": [...], "counts": [...], "user_bin": i}. Percentages,
    so populations of different sizes read alike."""
    if not sorted_scores:
        return None
    lo, hi = sorted_scores[0], sorted_scores[-1]
    if hi <= lo:
        return None
    width = (hi - lo) / bins
    counts = [0] * bins
    for v in sorted_scores:
        i = min(bins - 1, int((v - lo) / width))
        counts[i] += 1
    n = len(sorted_scores)
    user_bin = None
    if raw is not None:
        user_bin = min(bins - 1, max(0, int((raw - lo) / width)))
    return {"edges": [round(lo + i * width, 4) for i in range(bins + 1)],
            "counts": [round(100 * c / n, 2) for c in counts], "user_bin": user_bin}


# ------------------------------------------------------------------ calls --

_NOCALL_TOKENS = {".", ""}
# cyvcf2 appends the phase flag to a haploid call and the VCF loader wrote it
# as a token: `1/False` on chrY and chrM (audit H7). It is not an allele.
_FLAG_TOKENS = {"False", "True"}


def _alt_count(genotype: Optional[str], hemizygous: bool = False) -> tuple[Optional[int], str]:
    """(copies of allele index 1, status) for a user genotype string.

    status is `ok` with a count of 0, 1 or 2; `nocall` for `./.`, `0/.` or
    an empty string; `haploid` for a single-allele call (including the
    loader's `1/False`); `other_alt` when the call references a second ALT
    allele, which is not this site's scored allele. Anything but `ok` is a
    site to substitute or skip — never to score as homozygous reference.

    `hemizygous` (a man's non-PAR chrX, HUD-138): the person has one copy,
    so the count is 0 or 1. A single allele (`1`, or the loader's
    `1/False`) and a homozygous diploid spelling (`1/1`, the filled `0/0`)
    each read as that one allele; a heterozygous call cannot be one copy
    and reads as `ambiguous_ploidy`, a site to substitute."""
    if not genotype:
        return None, "nocall"
    sep = "|" if "|" in genotype else "/"
    parts = [p.strip() for p in genotype.split(sep)]
    parts = [p for p in parts if p not in _FLAG_TOKENS]
    if not parts or any(p in _NOCALL_TOKENS for p in parts):
        return None, "nocall"
    if hemizygous:
        if any(p not in ("0", "1") for p in parts):
            return None, "other_alt"
        if len(set(parts)) > 1:
            return None, "ambiguous_ploidy"
        return int(parts[0]), "ok"
    if len(parts) == 1:
        return None, "haploid"
    if any(p not in ("0", "1") for p in parts):
        return None, "other_alt"
    return sum(1 for p in parts if p == "1"), "ok"


# GRCh38 pseudoautosomal regions on chrX (1-based, inclusive): diploid in a
# man. Everything else on chrX is one copy. The reference panel needs no such
# table because 1000 Genomes writes the man's non-PAR calls haploid
# (pipeline/prs_reference.py `_gt_alleles`); the user's calls carry no ploidy
# of their own, so it comes from the position. Same regions as
# genome_qc._PAR and pipeline/pgx_export.CHRX_PAR.
_CHRX_PAR = ((10_001, 2_781_479), (155_701_383, 156_030_895))


def is_hemizygous(chrom, pos, sex: Optional[str]) -> bool:
    """True for a man's non-PAR chrX position: one copy, the reference
    panel's dosage of 0 or 1. An unknown or female sex is never
    hemizygous, so unknown sex keeps the diploid reading."""
    if (sex or "").lower() != "male":
        return False
    if str(chrom) not in ("chrX", "X"):
        return False
    try:
        p = int(pos)
    except (TypeError, ValueError):
        return False
    return not any(lo <= p <= hi for lo, hi in _CHRX_PAR)


def user_sex(conn, user_id) -> Optional[str]:
    """`male`, `female` or None, from the latest QC report: the genome's own
    inference when it reads male or female, else the profile's sex (the
    same source absolute_risk uses). A profile value that is neither (e.g.
    `other`) never blocks a valid inferred one. When both are valid and
    disagree the sex is unknown: ploidy must not be guessed. A reader must
    not fail on it."""
    try:
        r = conn.execute(
            "SELECT sex_profile, sex_inferred FROM genome_qc_reports "
            "WHERE user_id = %s ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
        if not r:
            return None

        def valid(v):
            v = str(v).strip().lower() if v else None
            return v if v in ("male", "female") else None
        inferred, profile = valid(r["sex_inferred"]), valid(r["sex_profile"])
        if inferred and profile and inferred != profile:
            return None
        return inferred or profile
    except Exception as e:  # noqa: BLE001
        logger.warning("sex lookup failed: %s", e)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


def _is_postgres_conn(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def _fetch_user_calls_with_depths(conn, user_id: str, sites: list) -> tuple[dict, dict]:
    """Fetch both user calls `{ "chrom:pos": (ref, alt, genotype) }` and
    minimum called depth `{ "chrom:pos": min_depth }` in a single pass over
    `variants` (HUD-526), eliminating the duplicate query in `_unreliable_sites`.

    Uses `UNNEST(text[], bigint[])` on Postgres so the planner leverages
    `idx_variants_user_chrom_pos` without giant `(chrom, pos) IN (...)` parse
    trees; falls back to chunked `IN` on SQLite/fakes."""
    if not sites:
        return {}, {}
    unique_sites = list(dict.fromkeys((s[0], int(s[1])) for s in sites))
    out: dict = {}
    min_depths: dict = {}
    pg = _is_postgres_conn(conn)
    CHUNK = 5000 if pg else 2000
    for i in range(0, len(unique_sites), CHUNK):
        chunk = unique_sites[i:i + CHUNK]
        if pg:
            chroms = [c for c, _ in chunk]
            positions = [p for _, p in chunk]
            rows = conn.execute(
                "SELECT v.chrom, v.pos, v.ref, v.alt, v.genotype, v.depth "
                "FROM UNNEST(CAST(%s AS text[]), CAST(%s AS bigint[])) AS q(chrom, pos) "
                "JOIN variants v ON v.user_id = %s AND v.chrom = q.chrom AND v.pos = q.pos "
                "ORDER BY v.chrom, v.pos, v.id",
                (chroms, positions, user_id),
            ).fetchall()
        else:
            pairs = tuple(chunk)
            rows = conn.execute(
                "SELECT chrom, pos, ref, alt, genotype, depth FROM variants "
                "WHERE user_id = %s AND (chrom, pos) IN %s "
                "ORDER BY chrom, pos, id",
                (user_id, pairs),
            ).fetchall()
        by_site: dict = {}
        for r in rows:
            key = f"{r['chrom']}:{r['pos']}"
            by_site.setdefault(key, []).append((r['ref'], r['alt'], r['genotype']))
            d = r['depth'] if 'depth' in r.keys() else None
            if d is not None:
                prev = min_depths.get(key)
                if prev is None or d < prev:
                    min_depths[key] = d
        for key, site in by_site.items():
            if len(site) == 1:
                out[key] = site[0]
                continue
            frame = preferred_frame(site)
            out[key] = merge_site(site, frame) or (site[frame][0], site[frame][1], "./.")
    return out, min_depths


def _fetch_user_calls(conn, user_id: str, sites: list) -> dict:
    """{ "chrom:pos": (ref, alt, genotype) } for the user's rows at `sites`.

    A position with several rows is a multi-allelic record stored one row
    per ALT, where a row's `0` is the other ALT (HUD-323). Its call is
    read from all of them (`alleles.merge_site`, in the SNV row's frame):
    `1/0` + `0/1` is `1/2`, which `_alt_count` calls `other_alt`, so the
    site is mean-substituted rather than scored as carrying the reference.
    Rows that cannot be one call read as a no-call."""
    if not sites:
        return {}
    if _is_postgres_conn(conn):
        calls, _ = _fetch_user_calls_with_depths(conn, user_id, sites)
        return calls
    out: dict = {}
    CHUNK = 2000
    for i in range(0, len(sites), CHUNK):
        pairs = tuple((s[0], s[1]) for s in sites[i:i + CHUNK])
        rows = conn.execute(
            "SELECT chrom, pos, ref, alt, genotype FROM variants "
            "WHERE user_id = %s AND (chrom, pos) IN %s "
            "ORDER BY chrom, pos, id",
            (user_id, pairs),
        ).fetchall()
        by_site: dict = {}
        for r in rows:
            by_site.setdefault(f"{r['chrom']}:{r['pos']}", []).append((r['ref'], r['alt'], r['genotype']))
        for key, site in by_site.items():
            if len(site) == 1:
                out[key] = site[0]
                continue
            frame = preferred_frame(site)
            out[key] = merge_site(site, frame) or (site[frame][0], site[frame][1], "./.")
    return out


def _unreliable_from_depths(sites: list, calls: dict, min_depths: dict, absent_as_homref: bool) -> dict:
    """Pure variant of `_unreliable_sites` using pre-fetched `min_depths`."""
    from .call_quality import MIN_DRIVE_DEPTH, low_mappability
    out: dict = {}
    for c, p in sites:
        key = f"{c}:{p}"
        if key not in calls:
            if absent_as_homref and low_mappability(c, p):
                out[key] = "low_mappability"
        else:
            d = min_depths.get(key)
            if d is not None and d < MIN_DRIVE_DEPTH:
                out[key] = "low_depth"
    return out


def _unreliable_sites(conn, user_id: str, sites: list, calls: dict, absent_as_homref: bool) -> dict:
    """{ "chrom:pos": reason } for the score sites that must not feed a
    dosage (HUD-344): called sites with read depth under MIN_DRIVE_DEPTH
    (`variants.depth`; a missing depth never gates), and, for a sequenced
    genome, absent sites in a low-mappability region, where "no row" is not
    evidence of the reference allele. An array never reads absence as
    reference, so only its low-depth calls (none carry depth) could gate."""
    from .call_quality import MIN_DRIVE_DEPTH, low_mappability
    out: dict = {}
    if absent_as_homref:
        for c, p in sites:
            key = f"{c}:{p}"
            if key not in calls and low_mappability(c, p):
                out[key] = "low_mappability"
    called = [(c, p) for c, p in sites if f"{c}:{p}" in calls]
    CHUNK = 2000
    for i in range(0, len(called), CHUNK):
        pairs = tuple(called[i:i + CHUNK])
        for r in conn.execute(
                "SELECT chrom, pos, MIN(depth) AS depth FROM variants "
                "WHERE user_id = %s AND (chrom, pos) IN %s AND depth IS NOT NULL "
                "GROUP BY chrom, pos", (user_id, pairs)).fetchall():
            if r["depth"] < MIN_DRIVE_DEPTH:
                out[f"{r['chrom']}:{r['pos']}"] = "low_depth"
    return out


_ORIG_FETCH_USER_CALLS = _fetch_user_calls
_ORIG_UNRELIABLE_SITES = _unreliable_sites


def _site_alleles(ref: str, alt: str, alt_count: int) -> tuple[str, str]:
    return {0: (ref, ref), 1: (ref, alt), 2: (alt, alt)}[alt_count]


def _panel_alt(v: dict) -> Optional[str]:
    """The non-reference allele of an artifact site on the VCF's strand.

    `ref` is the 1000G REF as written; `effect`/`other` are the scoring
    file's letters, which the builder accepted on either strand — so when
    neither equals `ref`, they are complemented back."""
    ref = (v.get("ref") or "").upper()
    e = (v.get("effect") or "").upper()
    o = (v.get("other") or "").upper()
    if o == ref and e:
        return e
    if e == ref and o:
        return o
    ce = "".join(_COMPLEMENT.get(x, x) for x in e)
    co = "".join(_COMPLEMENT.get(x, x) for x in o)
    if co == ref and ce:
        return ce
    if ce == ref and co:
        return co
    return None


def _align_call(call: tuple, panel_ref: str, panel_alt: Optional[str],
                hemizygous: bool = False) -> Optional[tuple[str, str, int, str]]:
    """The user's (ref, alt, genotype) read against the panel's ref/alt.

    Returns (ref, alt, alt_count, status) with the user's letters as
    written, or None when the call's own ref/alt do not describe the
    panel's site — an indel spelled differently, or a different variant at
    the same position. The strand is checked here only for the ref: the
    dosage function does the allele-level strand work."""
    ref, alt, gt = call
    ref = (ref or "").upper()
    alt = (alt or "").split(",")[0].upper()
    ac, status = _alt_count(gt, hemizygous)
    if status != "ok":
        return ref, alt, -1, status
    pref = (panel_ref or "").upper()
    site = {pref}
    if panel_alt:
        site.add(panel_alt.upper())
    if ref == pref:
        pass
    elif len(ref) == 1 and _COMPLEMENT.get(ref) == pref and not is_strand_ambiguous(ref, alt or ref):
        pass
    else:
        return None
    if ac > 0 and panel_alt:
        alt_fits = alt in site or (len(alt) == 1 and _COMPLEMENT.get(alt) in site)
        if not alt_fits:
            return None
    return ref, alt, ac, "ok"


def absent_is_reference(conn, user_id) -> bool:
    """Whether an absent row may be read as homozygous reference: true for
    a whole genome (a variants-only call set), false when the primary
    genome is an array (absent = not on the chip)."""
    try:
        from .genome_sources import is_array_primary
        return not is_array_primary(conn, user_id)
    except Exception as e:  # noqa: BLE001 — a reader must not fail on provenance
        logger.warning("genome source lookup failed: %s", e)
        return True


# --------------------------------------------------------------- ancestry --

def infer_ancestry(conn, user_id: str, absent_as_homref: Optional[bool] = None) -> dict | None:
    """Project the user onto the PCA panel and assign the nearest 1000G
    superpopulation. Pure matrix-vector multiply — no numpy at runtime.

    A marker with no row is homozygous reference. A marker whose call
    cannot be read against the panel's ref/alt — a no-call, a haploid
    token, mismatched alleles — is imputed at the panel column mean, i.e.
    contributes nothing to any PC, and is counted in `markers_imputed`.

    `margin` is (d2 - d1) / d2 for the two nearest centroids; `confidence`
    is the same number under its old name.

    For an array primary genome (`absent_as_homref` false) a marker with no
    row is not assayed: imputed at the column mean like an unreadable call,
    and counted in `markers_not_assayed` as well as `markers_imputed`."""
    panel = _ancestry_panel()
    if not panel:
        return None
    if absent_as_homref is None:
        absent_as_homref = absent_is_reference(conn, user_id)
    markers = panel["markers"]
    calls = _fetch_user_calls(conn, user_id, [(m["chrom"], m["pos"]) for m in markers])

    k = panel["k"]
    pcs = [0.0] * k
    resolved = imputed = not_assayed = 0
    for i, m in enumerate(markers):
        call = calls.get(f"{m['chrom']}:{m['pos']}")
        if call is None and not absent_as_homref:
            imputed += 1                  # not on the chip: column mean, z = 0
            not_assayed += 1
            continue
        if call is None:
            dose = 0                      # absent → homozygous reference
            resolved += 1
        else:
            aligned = _align_call(call, m.get("ref", ""), m.get("alt"))
            if aligned is None or aligned[3] != "ok":
                imputed += 1
                continue                  # column mean: z = 0
            ref, alt, ac, _ = aligned
            dose = effect_dosage(_site_alleles(ref, alt, ac), m["alt"], m["ref"]) if m.get("alt") else ac
            if dose is None:
                imputed += 1
                continue
            resolved += 1
        z = (dose - m["mean"]) / (m["sd"] or 1.0)
        row = panel["loadings"][i]
        for j in range(k):
            pcs[j] += z * row[j]

    centroids = panel["centroids"]
    dists = {sp: math.dist(pcs, c) for sp, c in centroids.items()}
    ordered = sorted(dists.items(), key=lambda kv: kv[1])
    best, best_d = ordered[0]
    second_d = ordered[1][1] if len(ordered) > 1 else best_d
    result = _ancestry_result(best, best_d, second_d, pcs, resolved, imputed, len(markers))
    result["absent_as_homref"] = bool(absent_as_homref)
    result["markers_not_assayed"] = not_assayed
    if not absent_as_homref:
        result = _array_marker_gate(result)
    return result


def _array_marker_gate(result: dict) -> dict:
    """On an array, a placement is confident only when at least
    ANCESTRY_ARRAY_MIN_RESOLVED of the projection markers were resolved
    from real calls: a projection mostly made of column-mean imputations
    sits near the panel's center whatever the person's ancestry."""
    total = result.get("markers_total") or 0
    frac = (result.get("markers_resolved") or 0) / total if total else 0.0
    result["markers_resolved_fraction"] = round(frac, 4)
    if frac < ANCESTRY_ARRAY_MIN_RESOLVED:
        result["confident"] = False
    return result


def _ancestry_result(best: str, best_d: float, second_d: float, pcs: list,
                     resolved: int, imputed: int, total: int) -> dict:
    """The placement dict from the distances — split out so the gate is
    testable without a panel on disk."""
    margin = (second_d - best_d) / second_d if second_d else 0.0
    return {
        "superpopulation": best,
        "margin": round(margin, 3),
        "confidence": round(margin, 3),       # the old name for `margin`
        "confident": margin >= ANCESTRY_MARGIN,
        "pcs": [round(x, 3) for x in pcs[:4]],
        "pcs_full": [round(x, 4) for x in pcs],
        "markers_resolved": resolved,
        "markers_imputed": imputed,
        "markers_total": total,
    }


# ---------------------------------------------------------------- scoring --

def _score_one(conn_calls: dict, art: dict, depths: Optional[dict] = None,
               absent_as_homref: bool = True, sex: Optional[str] = None,
               unreliable: Optional[dict] = None) -> dict:
    """Raw score for one artifact plus the per-site accounting.

    n_resolved counts sites with a real dosage (a call that aligned, or an
    absent site scored as homozygous reference). n_mean_substituted counts
    the sites filled from the panel's effect-allele frequency; the two
    skipped counts are sites that could be neither scored nor filled.

    `depths` ({"chrom:pos": depth} from the reads, when on record) backs
    the absent-as-reference assumption: n_absent_depth_backed counts the
    absent sites the reads confirm (depth >= 20), so a score can say how
    much of it rests on confirmed reference rather than assumed.

    `absent_as_homref` false (an array): an absent site is not assayed —
    mean-substituted when the frequency is known, else skipped, and counted
    in n_not_assayed; never scored as reference.

    `sex` (HUD-138): for a man, a non-PAR chrX site is one copy, as the
    reference panel scores it (0 or 1): a single-allele call is read, an
    absent site is one reference copy, a `1/1` is one alt, and a
    mean-substituted site takes 1 x frequency, not 2. Unknown or female
    sex keeps the diploid reading.

    `unreliable` ({"chrom:pos": "low_depth" | "low_mappability"}, HUD-344):
    a called site whose read depth is under `call_quality.MIN_DRIVE_DEPTH`
    ("low_depth"), or an absent site inside a low-mappability region
    (MHC, KIR, segmental duplications: "low_mappability"), is never scored
    from the call or as reference. It is mean-substituted like a no-call
    (else skipped) and counted in `n_gated_low_depth` /
    `n_gated_low_mappability`, so it lowers coverage rather than feeding
    the dosage. Only an absent site is gated by region: a call at DP >= 10
    inside a low-mappability span is still trusted (call_quality demotes it
    elsewhere), and a DP 10-19 call is read while a DP 10-19 absent site is
    simply not depth-backed. On a sequenced genome this lowers `coverage`
    and sets `coverage_flag`; it does not withhold the percentile.

    Coverage: `n_called` / `weight_called` count the sites (and Σ|β|) whose
    dosage came from the person's own call; `weight_total` is Σ|β| over
    every site in the artifact."""
    raw = 0.0
    n_resolved = n_absent = n_mean = n_unalignable = n_nocall = 0
    n_absent_backed = 0
    n_not_assayed = n_called = 0
    n_gated = {"low_depth": 0, "low_mappability": 0}
    unreliable = unreliable or {}
    weight_called = 0.0
    weight_total = 0.0
    eaf = art.get("effect_allele_freq") or {}
    has_x = any(str(v["chrom"]) in ("chrX", "X") for v in art["variants"])
    chrx_ploidy = (None if not has_x else "male_haploid" if (sex or "").lower() == "male"
                   else "diploid" if (sex or "").lower() == "female" else "unknown_sex_diploid")

    def substitute(key: str, weight: float, copies: int = 2) -> bool:
        f = eaf.get(key)
        if f is None:
            return False
        nonlocal raw, n_mean
        raw += float(copies) * f * weight
        n_mean += 1
        return True

    for v in art["variants"]:
        key = f"{v['chrom']}:{v['pos']}"
        weight_total += abs(v["weight"])
        call = conn_calls.get(key)
        hemi = is_hemizygous(v["chrom"], v["pos"], sex)
        copies = 1 if hemi else 2
        if call is None and not absent_as_homref:
            n_not_assayed += 1
            substitute(key, v["weight"], copies)             # never reference
            continue
        gate = unreliable.get(key)
        if gate and ((call is None and gate == "low_mappability")
                     or (call is not None and gate == "low_depth")):
            n_gated[gate] += 1
            if not substitute(key, v["weight"], copies):
                n_nocall += 1
            continue
        if call is None:
            alleles = (v["ref"],) * copies                   # reference
            n_absent += 1
            if depths is not None and (depths.get(key) or 0) >= 20:
                n_absent_backed += 1
        else:
            aligned = _align_call(call, v["ref"], _panel_alt(v), hemi)
            if aligned is None:
                if not substitute(key, v["weight"], copies):
                    n_unalignable += 1
                continue
            ref, alt, ac, status = aligned
            if status != "ok":
                if not substitute(key, v["weight"], copies):
                    n_nocall += 1
                continue
            alleles = ((alt,) if ac else (ref,)) if hemi else _site_alleles(ref, alt, ac)
        dose = effect_dosage(alleles, v["effect"], v["other"])
        if dose is None:
            if call is None:
                n_absent -= 1
                if depths is not None and (depths.get(key) or 0) >= 20:
                    n_absent_backed -= 1
            if not substitute(key, v["weight"], copies):
                n_unalignable += 1
            continue
        raw += dose * v["weight"]
        n_resolved += 1
        if call is not None:
            n_called += 1
            weight_called += abs(v["weight"])
    return {
        "chrx_ploidy": chrx_ploidy,
        "n_not_assayed": n_not_assayed,
        "n_called": n_called,
        "weight_called": weight_called,
        "weight_total": weight_total,
        "raw": raw,
        "n_resolved": n_resolved,
        "n_absent_homref": n_absent,
        "n_absent_depth_backed": (n_absent_backed if depths is not None else None),
        "n_mean_substituted": n_mean,
        "n_skipped_unalignable": n_unalignable,
        "n_skipped_nocall": n_nocall,
        "n_gated_low_depth": n_gated["low_depth"],
        "n_gated_low_mappability": n_gated["low_mappability"],
    }


def _percentile(dist: dict, raw: float) -> dict:
    """Mid-rank percentile of `raw` in the reference, or a withheld one.

    Mid-rank: the rank is the average of bisect_left and bisect_right, so
    a tie block counts half. On a ten-valued distribution the old
    bisect_right read a 25% tie block as its top edge and the top bucket
    as exactly 100; mid-rank reads each block at its middle.

    Withheld (`percentile: None` with a `reason`) when the reference has
    fewer than MIN_REFERENCE_N samples or fewer than MIN_REFERENCE_DISTINCT
    distinct values. The z-score is still returned."""
    scores = dist["sorted_scores"]
    n = len(scores)
    sd = dist["sd"] or 1.0
    z = round((raw - dist["mean"]) / sd, 2)
    if n < MIN_REFERENCE_N:
        return {"percentile": None, "z": z,
                "reason": f"reference has {n} samples; {MIN_REFERENCE_N} needed"}
    distinct = dist.get("n_distinct")
    if distinct is None:
        distinct = len(set(scores))
    if distinct < MIN_REFERENCE_DISTINCT:
        return {"percentile": None, "z": z,
                "reason": f"reference has only {distinct} distinct values; "
                          f"{MIN_REFERENCE_DISTINCT} needed for a percentile"}
    lo = bisect.bisect_left(scores, raw)
    hi = bisect.bisect_right(scores, raw)
    pct = round(100 * (lo + hi) / 2 / n, 1)
    return {"percentile": pct, "z": z}


# ------------------------------------------------------------------ build --

# Build-discriminating sites: same rsID, different position in GRCh37 vs
# GRCh38. Common, well-known SNPs so that nearly every genome carries a
# non-reference call at several of them (a homozygous-reference site has no
# row and casts no vote). A wrong build silently corrupts every score, so
# the build is confirmed before scoring (#65) — by quorum, so one stale
# coordinate in this list cannot decide it. No APOE site: whether it casts a
# vote (has a row) is the person's genotype there (HUD-109 review).
_BUILD_MARKERS = [
    # (rsid, chrom, GRCh37 pos, GRCh38 pos)
    ("rs6265", "chr11", 27679916, 27658369),        # BDNF
    ("rs1006737", "chr12", 2345295, 2236129),       # CACNA1C
    ("rs1801133", "chr1", 11856378, 11796321),      # MTHFR C677T
    ("rs1801131", "chr1", 11854476, 11794419),      # MTHFR A1298C
    ("rs4680", "chr22", 19951271, 19963748),        # COMT
    ("rs1800497", "chr11", 113270828, 113400106),   # ANKK1 Taq1A
    ("rs762551", "chr15", 75041917, 74749576),      # CYP1A2
    ("rs4988235", "chr2", 136608646, 135851076),    # LCT
    ("rs1815739", "chr11", 66328095, 66560624),     # ACTN3
    ("rs12913832", "chr15", 28365618, 28120472),    # HERC2
    ("rs1800562", "chr6", 26093141, 26092913),      # HFE C282Y
    ("rs1799945", "chr6", 26091179, 26090951),      # HFE H63D
    ("rs671", "chr12", 112241766, 111803962),       # ALDH2
    ("rs4149056", "chr12", 21331549, 21178615),     # SLCO1B1
    ("rs9939609", "chr16", 53820527, 53786615),     # FTO
    ("rs334", "chr11", 5248232, 5227002),           # HBB
    ("rs1799971", "chr6", 154360797, 154039662),    # OPRM1
    ("rs16969968", "chr15", 78882925, 78590583),    # CHRNA5
    ("rs3892097", "chr22", 42524947, 42128945),     # CYP2D6*4
    ("rs1229984", "chr4", 100239319, 99318162),     # ADH1B
    ("rs4244285", "chr10", 96541616, 94781859),     # CYP2C19*2
    ("rs1057910", "chr10", 96741053, 94981296),     # CYP2C9*3
    ("rs1799853", "chr10", 96702047, 94942290),     # CYP2C9*2
    ("rs9923231", "chr16", 31107689, 31096368),     # VKORC1
    ("rs1800629", "chr6", 31543031, 31575254),      # TNF
    ("rs53576", "chr3", 8804371, 8762685),          # OXTR
    ("rs17822931", "chr16", 48258198, 48224359),    # ABCC11
    ("rs713598", "chr7", 141673345, 141972804),     # TAS2R38
    ("rs1426654", "chr15", 48426484, 48134287),     # SLC24A5
    ("rs16891982", "chr5", 33951693, 33951588),     # SLC45A2
    ("rs1042522", "chr17", 7579472, 7676154),       # TP53
    ("rs2032582", "chr7", 87160618, 87531302),      # ABCB1
    ("rs1045642", "chr7", 87138645, 87509329),      # ABCB1
    ("rs1695", "chr11", 67352689, 67585218),        # GSTP1
    ("rs1799983", "chr7", 150696111, 150999023),    # NOS3
    ("rs662", "chr7", 94937446, 95308134),          # PON1
    ("rs1544410", "chr12", 48239835, 47846052),     # VDR BsmI
    ("rs2228570", "chr12", 48272895, 47879112),     # VDR FokI
    ("rs601338", "chr19", 49206674, 48703417),      # FUT2
    ("rs13266634", "chr8", 118184783, 117172544),   # SLC30A8
    ("rs7903146", "chr10", 114758349, 112998590),   # TCF7L2
    ("rs2476601", "chr1", 114377568, 113834946),    # PTPN22
    ("rs1800795", "chr7", 22766645, 22727026),      # IL6
    ("rs6311", "chr13", 47471478, 46897343),        # HTR2A
    ("rs1801282", "chr3", 12393125, 12351626),      # PPARG
    ("rs5443", "chr12", 6954875, 6845711),          # GNB3
    ("rs1805007", "chr16", 89986117, 89919709),     # MC1R R151C
    ("rs1805008", "chr16", 89986144, 89919736),     # MC1R R160W
    ("rs1800566", "chr16", 69745145, 69711242),     # NQO1
]


def _vote_build(positions: dict) -> dict:
    """Decide a build from {rsid: pos} — pure, for the tests.

    Decided when the winning build has at least BUILD_QUORUM votes and the
    other holds no more than BUILD_MAX_DISSENT of the total; otherwise
    `unknown` with the votes and a reason."""
    votes = {"GRCh38": 0, "GRCh37": 0}
    for rsid, chrom, p37, p38 in _BUILD_MARKERS:
        pos = positions.get(rsid)
        if pos is None:
            continue
        if pos == p38:
            votes["GRCh38"] += 1
        elif pos == p37:
            votes["GRCh37"] += 1
    total = votes["GRCh38"] + votes["GRCh37"]
    winner = max(votes, key=votes.get)
    loser = "GRCh37" if winner == "GRCh38" else "GRCh38"
    if votes[winner] < BUILD_QUORUM:
        return {"build": "unknown", "method": "markers", "votes": votes,
                "reason": f"only {votes[winner]} of {len(_BUILD_MARKERS)} build markers "
                          f"carry a call; {BUILD_QUORUM} needed"}
    if votes[loser] > BUILD_MAX_DISSENT * total:
        return {"build": "unknown", "method": "markers", "votes": votes,
                "reason": f"build markers disagree (votes={votes})"}
    return {"build": winner, "method": "markers", "votes": votes, "reason": None}


def _primary_source_imported_at(conn, user_id):
    """Fast indexed lookup of the primary `genome_sources` row (1 row instead
    of scanning 5M `variants` rows). Returns `(id, imported_at)` or None."""
    try:
        conn.execute("SAVEPOINT prs_gs_ver")
        use_sp = True
    except Exception:  # noqa: BLE001 — non-transactional test fakes
        use_sp = False
    try:
        row = conn.execute(
            "SELECT id, imported_at FROM genome_sources "
            "WHERE user_id = %s AND is_primary ORDER BY imported_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if use_sp:
            conn.execute("RELEASE SAVEPOINT prs_gs_ver")
        if row and row["imported_at"] is not None:
            return row["id"], row["imported_at"]
    except Exception:  # noqa: BLE001 — table absent in minimal unit tests
        if use_sp:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT prs_gs_ver")
                conn.execute("RELEASE SAVEPOINT prs_gs_ver")
            except Exception:  # noqa: BLE001
                pass
    return None


def _bundle_build(conn, user_id: str) -> Optional[str]:
    """The build recorded by the latest .genome bundle import, when that
    bundle is the genome now in `variants`. None otherwise."""
    try:
        row = conn.execute(
            "SELECT genome_build, imported_at FROM genome_bundles "
            "WHERE user_id = %s ORDER BY imported_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not row or not row["genome_build"]:
            return None
        # Check primary genome_sources.imported_at first (O(1) indexed) before
        # falling back to scanning 5M `variants` rows (HUD-526).
        src = _primary_source_imported_at(conn, user_id)
        t_var = src[1] if src is not None else None
        if t_var is None:
            newest = conn.execute(
                "SELECT MAX(created_at) AS t FROM variants WHERE user_id = %s", (user_id,)
            ).fetchone()
            t_var = newest["t"] if newest else None
        if t_var and row["imported_at"]:
            t_bundle = row["imported_at"]
            # Postgres hands back tz-aware for the bundle and naive for the
            # variants column; compare what can be compared.
            if getattr(t_var, "tzinfo", None) is None and getattr(t_bundle, "tzinfo", None) is not None:
                t_bundle = t_bundle.replace(tzinfo=None)
            elif getattr(t_var, "tzinfo", None) is not None and getattr(t_bundle, "tzinfo", None) is None:
                t_var = t_var.replace(tzinfo=None)
            if (t_var - t_bundle).total_seconds() > BUNDLE_STALE_SECONDS:
                return None                      # a later import replaced the bundle's genome
        return str(row["genome_build"])
    except Exception as e:                       # table absent, or a rolled-back transaction
        logger.warning("bundle build lookup failed: %s", e)
        return None


def detect_build(conn, user_id: str) -> dict:
    """Confirm the call set's genome build.

    Returns {"build": "GRCh38" | "GRCh37" | "unknown", "method", "votes",
    "reason"}. The bundle's recorded build is used when the latest bundle
    is the current genome; otherwise the marker panel votes. Never raises
    and never guesses: an undecidable build is `unknown` with a reason."""
    recorded = _bundle_build(conn, user_id)
    if recorded:
        return {"build": recorded, "method": "bundle", "votes": None, "reason": None}
    rsids = tuple(m[0] for m in _BUILD_MARKERS)
    positions: dict = {}
    for r in conn.execute(
        "SELECT rsid, chrom, pos FROM variants WHERE user_id = %s AND rsid IN %s",
        (user_id, rsids),
    ).fetchall():
        expected_chrom = next((m[1] for m in _BUILD_MARKERS if m[0] == r["rsid"]), None)
        if expected_chrom == r["chrom"]:
            positions.setdefault(r["rsid"], r["pos"])
    return _vote_build(positions)


# -------------------------------------------------------------- compute --

_cache: dict = {}
_cache_lock = threading.Lock()


def _genome_version(conn, user_id: str) -> str:
    """A token that changes with every genome import: the latest bundle's
    imported_at, else the primary `genome_sources` row (O(1) indexed), else
    the newest variant row's created_at."""
    try:
        row = conn.execute(
            "SELECT MAX(imported_at) AS t FROM genome_bundles WHERE user_id = %s", (user_id,)
        ).fetchone()
        if row and row["t"]:
            return f"bundle:{row['t']}"
    except Exception as e:
        logger.warning("genome_bundles lookup failed: %s", e)
    src = _primary_source_imported_at(conn, user_id)
    if src is not None:
        return f"source:{src[0]}:{src[1]}"
    row = conn.execute(
        "SELECT MAX(created_at) AS t, COUNT(*) AS n FROM variants WHERE user_id = %s", (user_id,)
    ).fetchone()
    return f"variants:{row['t'] if row else None}:{row['n'] if row else 0}"


def invalidate_cache(user_id: Optional[str] = None) -> None:
    with _cache_lock:
        if user_id is None:
            _cache.clear()
        else:
            _cache.pop(str(user_id), None)


def compute_all(conn, user_id: str, gated: bool = True) -> dict:
    """Every score for the user, both versions where a score has an
    APOE-excluded one, cached per genome import. The cache holds every
    score; the APOE gate (HUD-66, HUD-109) is applied on each read, so a
    change of preference is never cached past. `gated=False` is for the
    stage that stores them, whatever the preference."""
    version = _genome_version(conn, user_id)
    # Sex changes the chrX dosage (HUD-138), so it is part of the token: a
    # late QC row or a corrected profile recomputes.
    token = f"{version}|sex:{user_sex(conn, user_id)}"
    key = str(user_id)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] == token:
            out = copy.deepcopy(hit[1])
            return _gate(conn, user_id, out) if gated else out
    result = _compute_all_uncached(conn, user_id)
    result["genome_version"] = version
    with _cache_lock:
        _cache[key] = (token, result)
    out = copy.deepcopy(result)
    return _gate(conn, user_id, out) if gated else out


def _gate(conn, user_id, result: dict) -> dict:
    """The versions the person is served: the full scores while APOE is
    shown; while hidden, the excluded versions where they exist, the rest
    withheld or as they are (disclosure.gate_scores)."""
    from .disclosure import apoe_hidden, gate_scores
    if isinstance(result, dict) and result.get("scores"):
        result["scores"] = gate_scores(result["scores"], hidden=apoe_hidden(conn, user_id))
    return result


def _withheld(build: dict, reason: str) -> dict:
    return {
        "build": build["build"],
        "build_detail": build,
        "error": reason,
        "reason": reason,
        "ancestry": None,
        "portability_caveat": None,
        "scores": [],
        "disclaimer": DISCLAIMER,
    }


def _compute_all_uncached(conn, user_id: str) -> dict:
    build = detect_build(conn, user_id)
    if build["build"] == "unknown":
        return _withheld(build, f"genome build could not be confirmed: {build['reason']}")
    if build["build"] != "GRCh38":
        return _withheld(build, f"call set is {build['build']}; scores require GRCh38")

    absent_ref = absent_is_reference(conn, user_id)
    sex = user_sex(conn, user_id)
    ancestry = infer_ancestry(conn, user_id, absent_as_homref=absent_ref)
    sp = ancestry["superpopulation"] if ancestry else None
    confident = bool(ancestry and ancestry["confident"])

    from .site_calls import fetch_depths, has_depth_data
    # Read depth backs absent-as-reference, which an array never claims.
    depth_on_record = absent_ref and has_depth_data(conn, user_id)

    # When unpatched, deduplicate all score sites across the panel and fetch
    # calls + called depths in a single pass instead of 2 queries x ~25 scores
    # (HUD-526). Monkeypatched unit tests keep the per-score hook path.
    batch_fast = (_fetch_user_calls is _ORIG_FETCH_USER_CALLS
                  and _unreliable_sites is _ORIG_UNRELIABLE_SITES)
    index_entries = _index()
    all_calls: Optional[dict] = None
    all_min_depths: Optional[dict] = None
    if batch_fast:
        union_sites = list(dict.fromkeys(
            (v["chrom"], v["pos"])
            for entry in index_entries
            for v in _artifact(entry["pgs_id"])["variants"]
        ))
        all_calls, all_min_depths = _fetch_user_calls_with_depths(conn, user_id, union_sites)

    out = []
    for entry in index_entries:
        art = _artifact(entry["pgs_id"])
        sites = [(v["chrom"], v["pos"]) for v in art["variants"]]
        if batch_fast:
            calls = all_calls
            unreliable = _unreliable_from_depths(sites, calls, all_min_depths, absent_ref)
        else:
            calls = _fetch_user_calls(conn, user_id, sites)
            unreliable = _unreliable_sites(conn, user_id, sites, calls, absent_ref)
        depths = None
        if depth_on_record:
            absent = [(c, p) for c, p in sites if f"{c}:{p}" not in calls]
            depths = {f"{c}:{p}": d for (c, p), d in fetch_depths(conn, user_id, absent).items()}
        sc = _score_one(calls, art, depths, absent_as_homref=absent_ref, sex=sex, unreliable=unreliable)
        full = _score_result(art, sc, sp, confident, ancestry, absent_as_homref=absent_ref)
        full["apoe_excluded"] = False
        out.append(full)
        # The APOE-excluded version, scored on its own reduced variant set
        # against its own recalibrated reference (HUD-109 phase B1).
        xart = _xapoe_artifact(entry["pgs_id"])
        if xart:
            xart = {**xart, "trait": xart.get("trait") or art["trait"], "category": art.get("category", "clinical")}
            xsites = [(v["chrom"], v["pos"]) for v in xart["variants"]]
            xdepths = ({k: d for k, d in (depths or {}).items()} if depths is not None else None)
            xsc = _score_one(calls, xart, xdepths, absent_as_homref=absent_ref, sex=sex,
                             unreliable=unreliable)
            x = _score_result(xart, xsc, sp, confident, ancestry, absent_as_homref=absent_ref)
            x["apoe_excluded"] = True
            x["score_id"] = f"{entry['pgs_id']}_xAPOE"
            x["score_version"] = (f"{entry['pgs_id']}_xAPOE n_used={xart['n_used']} coverage={xart.get('coverage')} "
                                  f"dropped={len(xart.get('dropped') or [])} (APOE region excluded)")
            out.append(x)
    # Versions travel with the result so a stored row can say what produced it.
    panel = _ancestry_panel() or {}
    reference_version = f"{panel.get('reference_panel') or 'unknown'}; panel k={panel.get('k')}; config {panel_config().get('version')}"

    return {
        "build": build["build"],
        "build_detail": build,
        "reference_version": reference_version,
        "config_version": panel_config().get("version"),
        "ancestry": ancestry,
        "portability_caveat": (
            None if (ancestry and ancestry["superpopulation"] == "EUR" and ancestry["confident"])
            else "Scores are calibrated to your inferred ancestry, but most PGS weights are "
                 "European-derived; treat off-European or low-confidence results with extra caution."
        ),
        "scores": out,
        "absent_as_homref": absent_ref,
        "coverage_min": None if absent_ref else ARRAY_COVERAGE_MIN,
        "disclaimer": DISCLAIMER,
    }


def coverage_label(result: dict) -> Optional[str]:
    """"Array · 41% of score sites, 63% of score weight assayed" for an
    array score (spec §5), with " · not computed below 80%" when it is
    below the gate; None for WGS."""
    if result.get("absent_as_homref", True):
        return None
    sc = result.get("site_coverage")
    if sc is None:
        return None
    wc = result.get("weight_coverage")
    if wc is None:
        text = f"Array · {sc:.0%} of score sites assayed"
    else:
        text = f"Array · {sc:.0%} of score sites, {wc:.0%} of score weight assayed"
    if result.get("coverage_gate_passed") is False:
        text += f" · not computed below {ARRAY_COVERAGE_MIN:.0%}"
    return text


def _apply_array_gate(result: dict) -> dict:
    """Withhold an array score's percentile below ARRAY_COVERAGE_MIN on
    either site or weight coverage. The raw score stays."""
    if result.get("absent_as_homref", True):
        return result
    site = result.get("site_coverage") or 0.0
    weight = result.get("weight_coverage") or 0.0
    passed = site >= ARRAY_COVERAGE_MIN and weight >= ARRAY_COVERAGE_MIN
    result["coverage_gate_passed"] = passed
    if not passed:
        result.update({
            "percentile": None, "z": None, "calibrated": False, "histogram": None,
            "reference_n": None,
            "reason": (f"{result.get('n_called') or 0:,} of {result['n_used']:,} score sites assayed "
                       f"({site:.0%}, {weight:.0%} of the weight); "
                       f"not computed below {ARRAY_COVERAGE_MIN:.0%}"),
        })
        result.pop("percentiles_by_population", None)
    result["coverage_label"] = coverage_label(result)
    return result


def _score_result(art: dict, sc: dict, sp: Optional[str], confident: bool,
                  ancestry: Optional[dict], absent_as_homref: bool = True) -> dict:
    result = _score_result_inner(art, sc, sp, confident, ancestry, absent_as_homref)
    return _apply_array_gate(result)


def _score_result_inner(art: dict, sc: dict, sp: Optional[str], confident: bool,
                        ancestry: Optional[dict], absent_as_homref: bool = True) -> dict:
    """One score's response row from its artifact and the person's
    accounting — pure, so the gates are testable without a database.

    Calibration prefers the continuous PC-regression method when the
    artifact carries per-sample reference scores and the ancestry panel
    per-sample PCs (`ancestry_method: pc-regression`); otherwise the
    percentile is read against the nearest superpopulation's distribution
    (`population-matched`). Either way the method and the reference
    version are on the row, and a score never shows a percentile without
    them."""
    dists = art.get("distributions") or {}
    n_used = art["n_used"]
    meta = panel_entry(art["pgs_id"])
    from .evidence_tiers import tier_prs
    tier, tier_rule = tier_prs(meta.get("n_gwas"), meta.get("external_validation"))
    training = meta.get("training_ancestry")
    user_sp = ancestry["superpopulation"] if ancestry else None
    if training in (None, "MAE", "NR"):
        portability_flag, portability_note = (training is None), (
            "training ancestry not recorded" if training is None else "trained on a multi-ancestry cohort")
    else:
        portability_flag = bool(user_sp and user_sp != training)
        portability_note = (f"trained in {training} cohorts; your inferred ancestry is {user_sp}"
                            if portability_flag else f"trained in {training} cohorts, matching your ancestry")
    coverage = round(sc["n_resolved"] / n_used, 4) if n_used else 0.0
    flag_below = panel_config().get("coverage_flag_below", 0.95)
    result = {
        "pgs_id": art["pgs_id"],
        "trait": art["trait"],
        "category": art.get("category", "clinical"),
        "publication": meta.get("publication"),
        "training_ancestry": training,
        "n_gwas": meta.get("n_gwas"),
        "external_validation": meta.get("external_validation"),
        "evidence_tier": tier,
        "tier_rule": tier_rule,
        "portability_flag": portability_flag,
        "portability_note": portability_note,
        "coverage_flag": coverage < flag_below,
        "ancestry_method": None,
        "reference_population": None,
        "reference_version": art.get("reference_panel"),
        "score_version": f"{art['pgs_id']} n_used={n_used} coverage={art.get('coverage')}",
        "raw": round(sc["raw"], 4),
        "histogram": None,
        "n_score_variants": art["n_score_variants"],
        "n_used": n_used,
        # The reference builder's coverage of the scoring file, and the
        # person's own coverage of the sites the reference used.
        "reference_coverage": art["coverage"],
        "coverage": round(sc["n_resolved"] / n_used, 4) if n_used else 0.0,
        # Coverage counting an absent site only when the reads confirm it
        # was covered; None until depth is on record for the person.
        "coverage_depth_backed": (
            round((sc["n_resolved"] - sc["n_absent_homref"] + sc["n_absent_depth_backed"]) / n_used, 4)
            if n_used and sc.get("n_absent_depth_backed") is not None else None),
        "n_resolved": sc["n_resolved"],
        "n_absent_homref": sc["n_absent_homref"],
        "n_absent_depth_backed": sc.get("n_absent_depth_backed"),
        "n_mean_substituted": sc["n_mean_substituted"],
        "n_skipped_unalignable": sc["n_skipped_unalignable"],
        "n_skipped_nocall": sc["n_skipped_nocall"],
        "n_gated_low_depth": sc.get("n_gated_low_depth", 0),
        "n_gated_low_mappability": sc.get("n_gated_low_mappability", 0),
        "skipped_chromosomes": art.get("skipped_chromosomes") or [],
        # Spec §4.5: what share of the score rests on the person's own calls.
        "absent_as_homref": bool(absent_as_homref),
        "n_called": sc.get("n_called"),
        "n_not_assayed": sc.get("n_not_assayed", 0),
        # How chrX was read (HUD-138): male_haploid, diploid or
        # unknown_sex_diploid; None when the score has no chrX site.
        "chrx_ploidy": sc.get("chrx_ploidy"),
        "site_coverage": (round(sc["n_called"] / n_used, 4)
                          if n_used and sc.get("n_called") is not None else None),
        "weight_coverage": (round(sc["weight_called"] / sc["weight_total"], 4)
                            if sc.get("weight_total") else None),
        "coverage_gate_passed": None,
        "coverage_label": None,
        "ancestry_used": None,
        "calibrated": False,
        "percentile": None,
        "z": None,
        "reference_n": None,
        "reason": None,
    }
    if not ancestry:
        result["reason"] = "ancestry panel unavailable; no reference population chosen"
        return result

    # Continuous method first: the score regressed on the reference
    # samples' PCs, evaluated at this person's PCs. Admixed and off-cluster
    # genomes are handled the same way as anyone else, and no population
    # label is assigned. Needs per-sample reference scores in the artifact
    # and per-sample PCs in the ancestry panel (both written by the
    # builders since Sep 26, 2026; older artifacts fall through).
    panel = _ancestry_panel() or {}
    sample_pcs = panel.get("sample_pcs")
    sample_scores = art.get("sample_scores")
    if sample_pcs and sample_scores and ancestry.get("pcs"):
        fit = fit_pc_regression(sample_scores, sample_pcs)
        if fit is not None:
            pct = pc_regression_percentile(fit, ancestry["pcs"], sc["raw"])
            all_dist = dists.get("ALL") or {}
            result.update({
                "z": pct["z"], "percentile": pct["percentile"], "calibrated": True,
                "ancestry_method": "pc-regression",
                "reference_population": "1000G all samples, PC-adjusted",
                "ancestry_used": "PC-adjusted",
                "reference_n": fit["n"],
                "histogram": histogram(all_dist.get("sorted_scores") or [], sc["raw"]),
            })
            return result

    if not confident:
        result["percentiles_by_population"] = {
            pop: {**_percentile(d, sc["raw"]), "reference_n": d["n"]}
            for pop, d in dists.items() if pop != "ALL"
        }
        result["reason"] = (f"ancestry placement not confident (margin {ancestry['margin']} "
                            f"< {ANCESTRY_MARGIN}); no single reference population")
        result["ancestry_method"] = "population-matched"
        return result
    # Use the ancestry-matched distribution; never silently fall back to a
    # different population — if it's missing, the score stays uncalibrated.
    dist = dists.get(sp)
    if not dist:
        result["reason"] = f"no {sp} reference distribution for this score"
        return result
    pct = _percentile(dist, sc["raw"])
    result.update(pct)
    result["ancestry_used"] = sp
    result["ancestry_method"] = "population-matched"
    result["reference_population"] = f"1000G {sp}"
    result["reference_n"] = dist["n"]
    result["calibrated"] = pct["percentile"] is not None
    result["histogram"] = histogram(dist.get("sorted_scores") or [], sc["raw"])
    return result
