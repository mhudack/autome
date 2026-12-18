"""Deterministic cross-record statistical correlations & genetics/lab synthesis.

Computes verifiable, zero-token findings across every tracked stream for a
single account:

  1. Fast-moving daily & lagged correlations (`fast_moving`):
     Alcohol, caffeine, protein, calorie balance, strength workouts, evening
     workouts (local timezone), steps, daytime stress, weather, mood, active
     habits (when habits are enabled), and GLP-1 post-dose windows (when
     GLP-1 tracking is enabled) paired against same-night/next-day HRV,
     resting HR, sleep score, sleep duration, deep/REM sleep, sleep latency,
     readiness, next-day mood, blood pressure, stress, and calorie intake.
  2. Labs & longitudinal interventions (`labs_longitudinal`):
     Before-vs-on supplement/medication deltas (reusing `supplement_insights`
     over canonical `blood_tests.load_trends` with user lab units applied)
     plus 45-day pre-draw exposure blocks correlated against longitudinal
     blood biomarkers and PhenoAge deltas.
  3. Genetics × labs & behavior (`genetics_clinical`):
     Curated clinically grounded gene/variant/PharmCAT × measured lab or
     behavior reconciliations (`UGT1A1`, `HFE`, `LPA`, `MTHFR`, `GC`,
     `CYP1A2`) evaluated via GRCh38 `site_calls` (with depth, GQ, call
     quality, strand-ambiguity, and recessive/compound-het inheritance rules)
     plus calibrated polygenic risk scores gated via `disclosure.gate_scores`.

Guardrails:
  * Strictly owner-scoped (`user_id = ?`) on every query; works under `hh_app`
    strict RLS and MCP `readonly()` transactions.
  * APOE-gated via `services.disclosure`: `gate_scores` on PRS, `drop_apoe` on
    PharmCAT, `is_apoe_site`/`row_is_apoe` on variants, and fail-closed
    `mentions_apoe` across every output category.
  * Curated plausible hypothesis graph + Benjamini-Hochberg FDR correction
    computed over ALL evaluated hypotheses (never pre-filtered on |r|) +
    minimum paired sample sizes + chronological split-half stability check.
  * Silence is never treated as zero: food exposures use only days with logged
    food intake; habit comparisons use only days where at least one habit was
    tracked; sleep sessions pick one main sleep row per night.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import statistics
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import disclosure as DISC
from . import pgx_display
from . import supplement_insights as SI
from .call_quality import assess as assess_call_quality
from .clinvar_rules import ARRAY_ROW_LABEL
from .habits_pref import habits_off

logger = logging.getLogger(__name__)

# ─── Constants & Bounded Per-User Cache ──────────────────────────────────────

ALLOWED_WINDOWS = (90, 180, 365)
DEFAULT_WINDOW_DAYS = 180
CACHE_TTL_SECONDS = 900  # 15 minutes
CACHE_MAX_ENTRIES = 256
MIN_CONTINUOUS_N = 14
MIN_GROUP_N = 6
MIN_TOTAL_BINARY_N = 14
MIN_LAB_DRAWS = 4
FDR_ALPHA_FAST = 0.15
FDR_ALPHA_LABS = 0.25
MAX_HABITS_EVALUATED = 12
MAX_BASELINE_ENTRIES = 60

_CACHE_LOCK = threading.Lock()
# Keyed by (str(user_id), window_days, is_apoe_hidden, is_habits_off, is_glp1_on, lab_unit)
_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}

# Per-key single-flight coordination (HUD-536): prevents concurrent cold requests
# for the same user/window/flags from duplicating the ~20-query stats run.
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[tuple, threading.Event] = {}

# One-time per-process Postgres schema capability probe (HUD-536): once confirmed
# that all optional columns/tables exist on Postgres, _safe_query_status skips
# per-query SAVEPOINT / RELEASE SAVEPOINT round-trips (~40-50 RTTs saved per run).
_PG_SCHEMA_LOCK = threading.Lock()
_PG_SCHEMA_CACHE: dict[str, bool] = {}

_PG_REQUIRED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("oura_sleep_sessions", "day"),
    ("oura_daily_sleep", "day"),
    ("oura_daily_readiness", "day"),
    ("oura_daily_activity", "day"),
    ("oura_daily_stress", "day"),
    ("food_log", "log_date"),
    ("manual_workouts", "timezone"),
    ("manual_workouts", "activity_type"),
    ("withings_measurements", "date"),
    ("withings_blood_pressure", "date"),
    ("weather_daily", "date"),
    ("mood_state_of_mind", "recorded_at"),
    ("habits", "archived_at"),
    ("habit_completions", "completion_date"),
    ("glp1_doses", "local_date"),
    ("supplement_definitions", "category"),
    ("supplement_periods", "definition_id"),
    ("phenoage_results", "as_of_date"),
    ("pharmcat_diplotypes", "status"),
    ("prs_scores", "pgs_id"),
    ("genome_sources", "is_primary"),
    ("user_locus_depth", "depth"),
    ("user_preferences", "key"),
    ("user_addresses", "timezone"),
)

# Single-flight bounded background cache warm-up for universal search.
# Never blocks search; at most 2 concurrent warm-ups process-wide and at most
# one attempt per user every 60 seconds.
_WARM_LOCK = threading.Lock()
_WARM_INFLIGHT: set[str] = set()
_WARM_LAST_ATTEMPT: dict[str, float] = {}
_WARM_MAX_CONCURRENT = 2
_WARM_COOLDOWN_SECONDS = 60.0


def _is_postgres_conn(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def warm_correlations_async(conn, user_id: Any, *, window_days: int = DEFAULT_WINDOW_DAYS) -> bool:
    """Trigger a single-flight, read-only background correlation cache warm-up
    when the cache is cold on Postgres. Returns True if a warm-up was spawned.
    Never blocks the caller and never runs in SQLite/unit-test environments."""
    if not _is_postgres_conn(conn):
        return False
    try:
        uid_int = int(user_id)
    except (TypeError, ValueError):
        return False

    uid_str = str(uid_int)
    now = time.monotonic()
    with _WARM_LOCK:
        if uid_str in _WARM_INFLIGHT:
            return False
        if len(_WARM_INFLIGHT) >= _WARM_MAX_CONCURRENT:
            return False
        last = _WARM_LAST_ATTEMPT.get(uid_str)
        if last is not None and (now - last) < _WARM_COOLDOWN_SECONDS:
            return False
        _WARM_INFLIGHT.add(uid_str)
        _WARM_LAST_ATTEMPT[uid_str] = now
        # Keep timestamp map bounded
        if len(_WARM_LAST_ATTEMPT) > CACHE_MAX_ENTRIES * 2:
            cutoff = now - _WARM_COOLDOWN_SECONDS
            stale = [k for k, ts in _WARM_LAST_ATTEMPT.items() if ts < cutoff and k not in _WARM_INFLIGHT]
            for k in stale:
                _WARM_LAST_ATTEMPT.pop(k, None)

    def _run_warm() -> None:
        try:
            from ..database import get_db_context
            with get_db_context() as warm_conn:
                compute_correlations(
                    warm_conn,
                    uid_int,
                    window_days=window_days,
                    refresh=False,
                    persist_baseline=False,
                )
        except Exception as e:  # noqa: BLE001
            logger.debug("correlations: background warm skipped for user %s (%s)", uid_int, type(e).__name__)
        finally:
            with _WARM_LOCK:
                _WARM_INFLIGHT.discard(uid_str)

    try:
        from . import db_context
        db_context.spawn(_run_warm, as_user_id=uid_int, name=f"corr-warm-{uid_int}")
        return True
    except Exception:  # noqa: BLE001
        with _WARM_LOCK:
            _WARM_INFLIGHT.discard(uid_str)
        return False


def invalidate_cache(user_id: Any) -> None:
    """Drop cached correlation payloads for one user."""
    uid = str(user_id)
    with _CACHE_LOCK:
        stale = [k for k in _CACHE if str(k[0]) == uid]
        for k in stale:
            _CACHE.pop(k, None)


def _cache_put(key: tuple, payload: dict[str, Any]) -> None:
    now = time.monotonic()
    with _CACHE_LOCK:
        expired = [k for k, (ts, _) in _CACHE.items() if (now - ts) >= CACHE_TTL_SECONDS]
        for k in expired:
            _CACHE.pop(k, None)
        if len(_CACHE) >= CACHE_MAX_ENTRIES and key not in _CACHE:
            oldest = min(_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _CACHE.pop(oldest, None)
        _CACHE[key] = (now, payload)


def finding_key(finding_id: str) -> str:
    """Opaque 16-hex key for storing dismiss/pin/baseline state without health text."""
    return hashlib.sha256(finding_id.encode("utf-8")).hexdigest()[:16]


# ─── Pure Statistical Primitives (stdlib math only) ──────────────────────────


def _rankdata(xs: list[float]) -> list[float]:
    """Average-tie ranks (1-based), equivalent to scipy.stats.rankdata."""
    n = len(xs)
    order = sorted(range(n), key=lambda i: xs[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        val = xs[order[i]]
        while j + 1 < n and xs[order[j + 1]] == val:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    return ranks


def _normal_sf(z: float) -> float:
    """Upper tail probability P(Z > z) for standard normal."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for regularized incomplete beta (Lentz's method)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _t_two_sided_p(t_stat: float, df: int) -> float:
    """Two-sided p-value for Student's t distribution."""
    if df <= 0 or not math.isfinite(t_stat):
        return 1.0
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, _betainc(0.5 * df, 0.5, x)))


def _all_finite(xs: list[float]) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in xs)


def spearman_corr(xs: list[float], ys: list[float]) -> Optional[dict[str, float]]:
    """Compute Spearman rank correlation and two-sided p-value."""
    n = len(xs)
    if n < 4 or n != len(ys):
        return None
    if not (_all_finite(xs) and _all_finite(ys)):
        return None
    rx = _rankdata(xs)
    ry = _rankdata(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0.0 or dy == 0.0:
        return None
    r = max(-1.0, min(1.0, num / (dx * dy)))
    if abs(r) >= 1.0 - 1e-12:
        # Exact two-sided permutation probability for monotonic ordering of n distinct points
        p = min(1.0, 2.0 / math.factorial(n)) if n <= 12 else 0.0
    else:
        t_stat = r * math.sqrt((n - 2) / max(1e-12, 1.0 - r * r))
        p = _t_two_sided_p(abs(t_stat), n - 2)
    return {"r": r, "p": p, "n": float(n)}


def mann_whitney_u(group_a: list[float], group_b: list[float]) -> Optional[dict[str, float]]:
    """Two-sided Mann-Whitney U test comparing group_b (exposed) vs group_a (baseline).

    Returns median_a, median_b, delta (median_b - median_a), rank-biserial r, and p-value.
    """
    n1, n2 = len(group_a), len(group_b)
    if n1 < 3 or n2 < 3:
        return None
    if not (_all_finite(group_a) and _all_finite(group_b)):
        return None
    combined = list(group_a) + list(group_b)
    if len(set(combined)) < 2:
        return None
    ranks = _rankdata(combined)
    r2 = sum(ranks[n1:])
    u2 = r2 - n2 * (n2 + 1) / 2.0
    mean_u = n1 * n2 / 2.0
    counts: dict[float, int] = defaultdict(int)
    for v in combined:
        counts[v] += 1
    n_tot = n1 + n2
    tie_term = sum(c * (c * c - 1) for c in counts.values() if c > 1)
    var_u = (n1 * n2 / 12.0) * ((n_tot + 1.0) - tie_term / max(1.0, n_tot * (n_tot - 1.0)))
    if var_u <= 0.0:
        return None
    z = (abs(u2 - mean_u) - 0.5) / math.sqrt(var_u)
    z = max(0.0, z)
    p = max(0.0, min(1.0, 2.0 * _normal_sf(z)))
    med_a = float(statistics.median(group_a))
    med_b = float(statistics.median(group_b))
    r_rb = (2.0 * u2) / (n1 * n2) - 1.0
    return {
        "median_a": med_a,
        "median_b": med_b,
        "delta": med_b - med_a,
        "r": r_rb,
        "p": p,
        "n_a": float(n1),
        "n_b": float(n2),
    }


def benjamini_hochberg(p_values: list[float]) -> list[float]:
    """Benjamini-Hochberg FDR-adjusted q-values, preserving input order."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda kv: kv[1])
    q_sorted = [1.0] * m
    prev = 1.0
    for rank_idx in range(m - 1, -1, -1):
        _orig_idx, p = indexed[rank_idx]
        rank = rank_idx + 1
        q = min(prev, p * m / rank)
        q = max(0.0, min(1.0, q))
        q_sorted[rank_idx] = q
        prev = q
    out = [1.0] * m
    for rank_idx, (orig_idx, _) in enumerate(indexed):
        out[orig_idx] = q_sorted[rank_idx]
    return out


def split_half_stability_continuous(
    paired: list[tuple[str, float, float]],
    overall_r: float,
) -> str:
    """Check whether first and second chronological halves share the same sign."""
    if len(paired) < 20:
        return "insufficient_split"
    ordered = sorted(paired, key=lambda t: t[0])
    mid = len(ordered) // 2
    h1 = spearman_corr([p[1] for p in ordered[:mid]], [p[2] for p in ordered[:mid]])
    h2 = spearman_corr([p[1] for p in ordered[mid:]], [p[2] for p in ordered[mid:]])
    if not h1 or not h2:
        return "insufficient_split"
    same_sign = (h1["r"] * overall_r > 0) and (h2["r"] * overall_r > 0)
    if same_sign and abs(h1["r"]) >= 0.1 and abs(h2["r"]) >= 0.1:
        return "consistent"
    return "shifting"


def split_half_stability_binary(
    dated_rows: list[tuple[str, bool, float]],
    overall_delta: float,
) -> str:
    """Check whether first and second halves agree on group median delta sign."""
    if len(dated_rows) < 20 or overall_delta == 0:
        return "insufficient_split"
    ordered = sorted(dated_rows, key=lambda t: t[0])
    mid = len(ordered) // 2
    for half in (ordered[:mid], ordered[mid:]):
        a = [y for _, flag, y in half if not flag]
        b = [y for _, flag, y in half if flag]
        if len(a) < 3 or len(b) < 3:
            return "insufficient_split"
        d = statistics.median(b) - statistics.median(a)
        if d * overall_delta <= 0:
            return "shifting"
    return "consistent"


_US_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _fmt_us_date(iso_str: Optional[str]) -> str:
    """Format an ISO date string in American English (e.g. 'Aug 1, 2026')."""
    if not iso_str:
        return ""
    s = str(iso_str).strip()
    if len(s) < 10:
        return s
    try:
        d = date.fromisoformat(s[:10])
        return f"{_US_MONTHS[d.month - 1]} {d.day}, {d.year}"
    except ValueError:
        return s


def _fmt_us_short_date(iso_str: Optional[str], today_iso: Optional[str] = None) -> str:
    """Format an ISO date compactly in American English ('Nov 18' if same year, else 'Nov 18, 2025')."""
    if not iso_str:
        return ""
    s = str(iso_str).strip()
    if len(s) < 10:
        return s
    try:
        d = date.fromisoformat(s[:10])
        ref_year = date.fromisoformat(today_iso[:10]).year if today_iso else date.today().year
        if d.year == ref_year:
            return f"{_US_MONTHS[d.month - 1]} {d.day}"
        return f"{_US_MONTHS[d.month - 1]} {d.day}, {d.year}"
    except ValueError:
        return s


def _ordinal(n: float) -> str:
    """Return an English ordinal string (1st, 2nd, 3rd, 5th, 92nd)."""
    i = int(round(n))
    if 11 <= (abs(i) % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(abs(i) % 10, "th")
    return f"{i}{suffix}"


def _fmt_num(v: float, decimals: int = 1) -> str:
    if abs(v) >= 100 or decimals == 0:
        return f"{v:,.0f}"
    text = f"{v:,.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _signed_fmt(v: float, unit: str, decimals: int = 1) -> str:
    sign = "+" if v > 0 else ("−" if v < 0 else "")
    num = _fmt_num(abs(v), decimals)
    return f"{sign}{num}{(' ' + unit) if unit else ''}"


def _tone_for_outcome(outcome_polarity: int, direction: int) -> str:
    if outcome_polarity == 0 or direction == 0:
        return "neutral"
    return "good" if (outcome_polarity * direction > 0) else "bad"


def _confidence_for_stats(n: int, q: float, abs_r: float, stability: str) -> str:
    if n >= 40 and q <= 0.02 and abs_r >= 0.25 and stability == "consistent":
        return "established"
    if n >= 20 and q <= 0.08 and abs_r >= 0.20 and stability != "shifting":
        return "likely"
    return "preliminary"


def _shift_day(day_iso: str, delta_days: int) -> str:
    return (date.fromisoformat(day_iso) + timedelta(days=delta_days)).isoformat()


def _safe_float(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _biomarker_url(name: str) -> str:
    return f"/blood?biomarker={quote(name, safe='')}"


def _word_boundary_match(needle: str, haystack: str) -> bool:
    """Match a biomarker alias on word/hyphen boundaries so 'ast' never matches
    'Fasting Glucose' and 'hdl cholesterol' never matches 'Non-HDL Cholesterol'."""
    if not needle or not haystack:
        return False
    return bool(re.search(rf"(?<![a-z0-9-]){re.escape(needle)}(?![a-z0-9-])", haystack, re.IGNORECASE))


def _is_autocommit(conn) -> bool:
    if getattr(conn, "autocommit", False) is True:
        return True
    inner = getattr(conn, "_conn", None)
    return inner is not None and getattr(inner, "autocommit", False) is True


def _raw_pg_conn(conn):
    """Return the underlying psycopg2 connection if `conn` is Postgres, else None."""
    for candidate in (conn, getattr(conn, "_conn", None)):
        if candidate is None:
            continue
        if any(cls.__module__.startswith("psycopg2") for cls in type(candidate).__mro__):
            return candidate
    return None


def _pg_db_key(raw_pg) -> str:
    """Stable per-database cache key (host/port/dbname) so temp test DBs probe cleanly."""
    dsn = getattr(raw_pg, "dsn", "") or ""
    if not dsn:
        return "pg:default"
    parts: list[str] = []
    for token in dsn.split():
        if token.startswith(("host=", "port=", "dbname=")):
            parts.append(token)
    return " ".join(sorted(parts)) or "pg:default"


def _pg_schema_ready(conn) -> bool:
    """True on Postgres once a single per-DB catalog probe confirms every optional
    column/table used by correlations exists — eliminating per-query SAVEPOINT RTTs."""
    raw_pg = _raw_pg_conn(conn)
    if raw_pg is None:
        return False
    db_key = _pg_db_key(raw_pg)
    with _PG_SCHEMA_LOCK:
        cached = _PG_SCHEMA_CACHE.get(db_key)
    if cached is not None:
        return cached

    tables = sorted({t for t, _ in _PG_REQUIRED_COLUMNS})
    placeholders = ", ".join(["?"] * len(tables))
    probe_sql = (
        "SELECT table_name, column_name FROM information_schema.columns "
        f"WHERE table_schema = 'public' AND table_name IN ({placeholders})"
    )
    ok = False
    if _is_autocommit(conn):
        try:
            present = {(r["table_name"], r["column_name"]) for r in conn.execute(probe_sql, tables).fetchall()}
            ok = all(pair in present for pair in _PG_REQUIRED_COLUMNS)
        except Exception:
            ok = False
    else:
        sp = "corr_schema_probe"
        try:
            conn.execute(f"SAVEPOINT {sp}")
            present = {(r["table_name"], r["column_name"]) for r in conn.execute(probe_sql, tables).fetchall()}
            conn.execute(f"RELEASE SAVEPOINT {sp}")
            ok = all(pair in present for pair in _PG_REQUIRED_COLUMNS)
        except Exception:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                conn.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception:
                pass
            ok = False

    with _PG_SCHEMA_LOCK:
        _PG_SCHEMA_CACHE[db_key] = ok
    return ok


def _safe_query_status(conn, sql: str, params: list[Any], label: str) -> tuple[list[Any], bool]:
    """Run a read query safely, returning (rows, succeeded) so callers distinguish
    a legitimate empty result from a SQL error.

    Skips per-query SAVEPOINT / RELEASE SAVEPOINT round-trips on:
      - autocommit connections,
      - SQLite (failed SELECTs never abort SQLite transactions), and
      - verified Postgres schemas (probed once per process via `_pg_schema_ready`).
    """
    raw_pg = _raw_pg_conn(conn)
    if _is_autocommit(conn) or raw_pg is None or _pg_schema_ready(conn):
        try:
            return conn.execute(sql, params).fetchall(), True
        except Exception as e:
            logger.debug("correlations: query %s failed (%s)", label, type(e).__name__)
            return [], False

    sp = f"corr_{abs(hash(label)) % 100000}"
    try:
        conn.execute(f"SAVEPOINT {sp}")
        rows = conn.execute(sql, params).fetchall()
        conn.execute(f"RELEASE SAVEPOINT {sp}")
        return rows, True
    except Exception as e:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            conn.execute(f"RELEASE SAVEPOINT {sp}")
        except Exception:
            pass
        logger.debug("correlations: query %s failed (%s)", label, type(e).__name__)
        return [], False


def _safe_query(conn, sql: str, params: list[Any], label: str) -> list[Any]:
    rows, _ok = _safe_query_status(conn, sql, params, label)
    return rows


def _parse_local_workout_dt(raw_ts: Any, tz_name: Optional[str]) -> Optional[tuple[str, int]]:
    """Convert workout start_time to (local ISO date, local hour 0-23)."""
    if raw_ts is None:
        return None
    dt: Optional[datetime] = None
    if isinstance(raw_ts, datetime):
        dt = raw_ts
    else:
        s = str(raw_ts).strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    if tz_name:
        try:
            zone = ZoneInfo(str(tz_name).strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo("UTC"))
            dt = dt.astimezone(zone)
        except Exception:
            pass
    return dt.date().isoformat(), dt.hour


# ─── Data Loading: Daily Streams ─────────────────────────────────────────────


def _load_daily_streams(
    conn,
    user_id: Any,
    window_days: int,
    *,
    habits_disabled: bool,
    glp1_enabled: bool,
    hist_cutoff: Optional[str] = None,
    hist_out: Optional[dict[str, dict[str, float]]] = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, int], list[dict[str, Any]], str]:
    """Load daily series keyed by ISO date for the requested lookback window.

    Returns (daily_by_date, stream_counts, habit_series_meta, exposure_start_iso).
    Loads a 2-day padding past the start for lag lookup, while exposures only
    evaluate on dates >= exposure_start_iso.

    When `hist_cutoff` and `hist_out` are provided, the 5 streams shared with
    longitudinal lab exposure blocks (`oura_sleep_sessions`, `oura_daily_activity`,
    `food_log`, `manual_workouts`, `withings_measurements`) are scanned ONCE from
    `min(fetch_cutoff, hist_cutoff)` and populated into `hist_out` in-pass so
    `_compute_labs_longitudinal` does not re-scan those tables.
    """
    today = date.today()
    exposure_start = (today - timedelta(days=window_days)).isoformat()
    fetch_cutoff = (today - timedelta(days=window_days + 2)).isoformat()
    shared_cutoff = min(fetch_cutoff, hist_cutoff) if hist_cutoff else fetch_cutoff
    daily: dict[str, dict[str, Any]] = defaultdict(dict)
    counts: dict[str, int] = {}

    # 1. Oura sleep sessions — one main sleep per night (long_sleep preferred).
    # `day` is ISO YYYY-MM-DD TEXT; comparing `day >= ?` uses idx_oura_sleep_sessions_user_day.
    sleep_rows = _safe_query(
        conn,
        """
        SELECT day::text AS d, type, total_sleep_duration, deep_sleep_duration,
               rem_sleep_duration, average_hrv, lowest_heart_rate, latency
        FROM oura_sleep_sessions
        WHERE user_id = ? AND day >= ?
        ORDER BY day ASC
        """,
        [user_id, shared_cutoff],
        "oura_sleep_sessions",
    )
    best_sleep: dict[str, tuple[tuple[int, float], dict[str, Any]]] = {}
    for r in sleep_rows:
        d = str(r["d"])[:10]
        dur = _safe_float(r["total_sleep_duration"])
        if hist_out is not None and hist_cutoff and d >= hist_cutoff and r["type"] == "long_sleep" and dur is not None and dur > 0:
            hrs = dur / 3600.0
            prev_h = hist_out["sleep"].get(d)
            if prev_h is None or hrs > prev_h:
                hist_out["sleep"][d] = hrs
        if d < fetch_cutoff:
            continue
        rank = (1 if r["type"] == "long_sleep" else 0, dur or 0.0)
        if d not in best_sleep or rank > best_sleep[d][0]:
            best_sleep[d] = (rank, dict(r))
    for d, (_, r) in best_sleep.items():
        slot = daily[d]
        if (v := _safe_float(r.get("average_hrv"))) is not None and v > 0:
            slot["hrv"] = v
        if (v := _safe_float(r.get("lowest_heart_rate"))) is not None and v > 0:
            slot["rhr"] = v
        if (v := _safe_float(r.get("total_sleep_duration"))) is not None and v > 0:
            slot["sleep_hours"] = round(v / 3600.0, 2)
        if (v := _safe_float(r.get("deep_sleep_duration"))) is not None and v >= 0:
            slot["deep_sleep_min"] = round(v / 60.0, 1)
        if (v := _safe_float(r.get("rem_sleep_duration"))) is not None and v >= 0:
            slot["rem_sleep_min"] = round(v / 60.0, 1)
        if (v := _safe_float(r.get("latency"))) is not None and v >= 0:
            slot["sleep_latency_min"] = round(v / 60.0, 1)
    if best_sleep:
        counts["oura_sleep"] = len(best_sleep)

    # 2. Oura daily sleep / readiness / activity / stress (`day` is ISO TEXT -> sargable)
    for table, col_map, count_key in (
        ("oura_daily_sleep", {"score": "sleep_score"}, None),
        ("oura_daily_readiness", {"score": "readiness_score"}, "oura_readiness"),
        ("oura_daily_activity", {"steps": "steps", "total_calories": "total_burn_kcal"}, "oura_activity"),
        ("oura_daily_stress", {"stress_high": "stress_high_sec"}, "oura_stress"),
    ):
        cols = ", ".join(col_map.keys())
        cutoff_for_table = shared_cutoff if table == "oura_daily_activity" else fetch_cutoff
        rows = _safe_query(
            conn,
            f"SELECT day::text AS d, {cols} FROM {table} WHERE user_id = ? AND day >= ?",
            [user_id, cutoff_for_table],
            table,
        )
        steps_sums: dict[str, tuple[float, int]] = {}
        n_valid = 0
        for r in rows:
            d = str(r["d"])[:10]
            if table == "oura_daily_activity" and hist_out is not None and hist_cutoff and d >= hist_cutoff:
                sv = _safe_float(r["steps"])
                if sv is not None:
                    s_tot, s_cnt = steps_sums.get(d, (0.0, 0))
                    steps_sums[d] = (s_tot + sv, s_cnt + 1)
            if d < fetch_cutoff:
                continue
            wrote = False
            for src_col, dst_key in col_map.items():
                v = _safe_float(r[src_col])
                if v is not None:
                    if dst_key == "stress_high_sec":
                        daily[d]["stress_high_min"] = round(v / 60.0, 1)
                    else:
                        daily[d][dst_key] = v
                    wrote = True
            if wrote:
                n_valid += 1
        if table == "oura_daily_activity" and hist_out is not None and steps_sums:
            for d, (s_tot, s_cnt) in steps_sums.items():
                hist_out["steps"][d] = s_tot / s_cnt
        if count_key and n_valid:
            counts[count_key] = n_valid

    # 3. Food log — multiply per-serving values by COALESCE(servings, 1); only days
    # with actual food calories (>= 100 kcal) count as full logged days.
    food_rows = _safe_query(
        conn,
        """
        SELECT log_date::text AS d,
               SUM(COALESCE(calories, 0) * COALESCE(servings, 1)) AS calories,
               SUM(COALESCE(protein, 0) * COALESCE(servings, 1)) AS protein,
               SUM(COALESCE(alcohol_drinks, 0) * COALESCE(servings, 1)) AS alcohol_drinks,
               SUM(COALESCE(caffeine, 0) * COALESCE(servings, 1)) AS caffeine_mg
        FROM food_log
        WHERE user_id = ? AND log_date >= ?::date
        GROUP BY log_date
        """,
        [user_id, shared_cutoff],
        "food_log",
    )
    food_days_valid = 0
    for r in food_rows:
        d = str(r["d"])[:10]
        cals = _safe_float(r["calories"]) or 0.0
        alc = _safe_float(r["alcohol_drinks"])
        caff = _safe_float(r["caffeine_mg"])
        if hist_out is not None and hist_cutoff and d >= hist_cutoff and cals >= 100.0 and alc is not None:
            hist_out["alcohol"][d] = alc
        if d < fetch_cutoff:
            continue
        slot = daily[d]
        if cals >= 100.0:
            slot["food_logged"] = True
            slot["calories"] = cals
            if (v := _safe_float(r["protein"])) is not None:
                slot["protein_g"] = v
            if alc is not None:
                slot["alcohol_drinks"] = alc
            if caff is not None:
                slot["caffeine_mg"] = caff
            food_days_valid += 1
        elif caff is not None and caff > 0:
            slot["caffeine_logged_day"] = True
            slot["caffeine_mg"] = caff
    if food_days_valid:
        counts["food_log"] = food_days_valid

    for d, slot in daily.items():
        if "calories" in slot and "total_burn_kcal" in slot and slot["total_burn_kcal"] > 0:
            slot["calorie_balance"] = round(slot["calories"] - slot["total_burn_kcal"], 1)

    # 4. Strength workouts (filtered to strength_training, using workout's local timezone).
    # Comparing `mw.start_time >= ?::date` (casting the parameter, not the column)
    # preserves idx_manual_workouts_user_start (user_id, start_time DESC).
    mw_rows, mw_ok = _safe_query_status(
        conn,
        """
        SELECT mw.start_time, mw.timezone, COALESCE(mw.activity_type, 'strength_training') AS activity_type
        FROM manual_workouts mw
        WHERE mw.user_id = ? AND COALESCE(mw.status, '') <> 'planned'
          AND mw.start_time >= ?::date
        """,
        [user_id, shared_cutoff],
        "manual_workouts_tz",
    )
    if not mw_ok:
        # Fallback ONLY when timezone / activity_type columns don't exist in a minimal test schema
        mw_rows = _safe_query(
            conn,
            """
            SELECT mw.start_time, NULL AS timezone, 'strength_training' AS activity_type
            FROM manual_workouts mw
            WHERE mw.user_id = ? AND COALESCE(mw.status, '') <> 'planned'
              AND mw.start_time >= ?::date
            """,
            [user_id, shared_cutoff],
            "manual_workouts_basic",
        )
    strength_days: set[str] = set()
    for r in mw_rows:
        act = str(r["activity_type"] or "strength_training").strip().lower()
        if act != "strength_training":
            continue
        raw_st = r["start_time"]
        if hist_out is not None and hist_cutoff and raw_st is not None:
            utc_day = raw_st.date().isoformat() if isinstance(raw_st, datetime) else str(raw_st)[:10]
            if utc_day >= hist_cutoff:
                hist_out["strength"][utc_day] = hist_out["strength"].get(utc_day, 0.0) + 1.0
        parsed = _parse_local_workout_dt(raw_st, r["timezone"])
        if not parsed:
            continue
        local_day, local_hr = parsed
        if local_day < fetch_cutoff:
            continue
        strength_days.add(local_day)
        daily[local_day]["strength_workout"] = True
        prev_ev = daily[local_day].get("evening_workout")
        daily[local_day]["evening_workout"] = bool(prev_ev) or (local_hr >= 18)
    if strength_days:
        counts["workouts"] = len(strength_days)

    # 5. Withings weight & blood pressure (`date` is ISO YYYY-MM-DD TEXT -> sargable)
    w_rows = _safe_query(
        conn,
        """
        SELECT substr(date, 1, 10) AS d, AVG(weight) AS weight
        FROM withings_measurements
        WHERE user_id = ? AND date >= ? AND weight IS NOT NULL AND weight > 20
          AND COALESCE(is_outlier, FALSE) = FALSE
        GROUP BY substr(date, 1, 10)
        """,
        [user_id, shared_cutoff],
        "withings_measurements",
    )
    w_in_window = 0
    for r in w_rows:
        d = str(r["d"])[:10]
        v = _safe_float(r["weight"])
        if v is None:
            continue
        if hist_out is not None and hist_cutoff and d >= hist_cutoff:
            hist_out["weight"][d] = v
        if d >= fetch_cutoff:
            daily[d]["weight_kg"] = round(v, 2)
            w_in_window += 1
    if w_in_window:
        counts["body_comp"] = w_in_window

    bp_rows = _safe_query(
        conn,
        """
        SELECT substr(date, 1, 10) AS d, AVG(systolic) AS sys, AVG(diastolic) AS dia
        FROM withings_blood_pressure
        WHERE user_id = ? AND date >= ? AND systolic IS NOT NULL
        GROUP BY substr(date, 1, 10)
        """,
        [user_id, fetch_cutoff],
        "withings_blood_pressure",
    )
    for r in bp_rows:
        d = str(r["d"])[:10]
        if (v := _safe_float(r["sys"])) is not None:
            daily[d]["bp_systolic"] = round(v, 1)
        if (v := _safe_float(r["dia"])) is not None:
            daily[d]["bp_diastolic"] = round(v, 1)
    if bp_rows:
        counts["blood_pressure"] = len(bp_rows)

    # 6. Weather
    wx_rows = _safe_query(
        conn,
        """
        SELECT date::text AS d, AVG(sunshine_duration) / 3600.0 AS sunshine_hrs
        FROM weather_daily
        WHERE user_id = ? AND date >= ?::date AND sunshine_duration IS NOT NULL
        GROUP BY date
        """,
        [user_id, fetch_cutoff],
        "weather_daily",
    )
    for r in wx_rows:
        d = str(r["d"])[:10]
        if (v := _safe_float(r["sunshine_hrs"])) is not None:
            daily[d]["sunshine_hrs"] = round(v, 2)
    if wx_rows:
        counts["weather"] = len(wx_rows)

    # 7. Mood (Apple Health State of Mind valence, -1 to +1).
    # Comparing `recorded_at >= ?::date` preserves idx_state_of_mind_user_date.
    mood_rows = _safe_query(
        conn,
        """
        SELECT recorded_at::date::text AS d, AVG(valence) AS valence
        FROM mood_state_of_mind
        WHERE user_id = ? AND recorded_at >= ?::date AND valence IS NOT NULL
        GROUP BY recorded_at::date
        """,
        [user_id, fetch_cutoff],
        "mood_state_of_mind",
    )
    for r in mood_rows:
        d = str(r["d"])[:10]
        if (v := _safe_float(r["valence"])) is not None:
            daily[d]["mood_valence"] = round(v, 3)
    if mood_rows:
        counts["mood"] = len(mood_rows)

    # 8. Habits (only when habits are enabled; compare only across active habit-tracking days)
    habit_meta: list[dict[str, Any]] = []
    if not habits_disabled:
        h_rows = _safe_query(
            conn,
            """
            SELECT h.id, h.name, hc.completion_date::text AS d
            FROM habits h
            JOIN habit_completions hc ON hc.habit_id = h.id
            WHERE h.user_id = ? AND h.archived_at IS NULL
              AND hc.completion_date >= ?::date
            """,
            [user_id, fetch_cutoff],
            "habits_completions",
        )
        by_habit: dict[int, set[str]] = defaultdict(set)
        habit_names: dict[int, str] = {}
        tracked_days: set[str] = set()
        for r in h_rows:
            hid = int(r["id"])
            d = str(r["d"])[:10]
            habit_names[hid] = str(r["name"] or "").strip()
            by_habit[hid].add(d)
            tracked_days.add(d)
        if tracked_days:
            counts["habits"] = len(tracked_days)
            for d in tracked_days:
                daily[d]["habit_tracked_day"] = True
            scored_habits = []
            for hid, days in by_habit.items():
                name = habit_names[hid]
                if not name:
                    continue
                if name.lower().startswith(("no ", "zero ", "avoid ")):
                    continue
                n_on = len(days)
                n_off = len(tracked_days - days)
                if n_on >= MIN_GROUP_N and n_off >= MIN_GROUP_N:
                    scored_habits.append((min(n_on, n_off), hid, name, days))
            scored_habits.sort(reverse=True)
            for _, hid, name, days in scored_habits[:MAX_HABITS_EVALUATED]:
                key = f"habit_{hid}"
                for d in tracked_days:
                    daily[d][key] = d in days
                habit_meta.append({"id": hid, "key": key, "name": name})

    # 9. GLP-1 doses (only when GLP-1 feature is enabled for this person)
    if glp1_enabled:
        g_rows = _safe_query(
            conn,
            """
            SELECT local_date::text AS d, dose_mg
            FROM glp1_doses
            WHERE user_id = ? AND status IN ('taken', 'late')
              AND local_date >= ?::date
            ORDER BY local_date ASC
            """,
            [user_id, fetch_cutoff],
            "glp1_doses",
        )
        dose_dates = sorted({str(r["d"])[:10] for r in g_rows})
        if len(dose_dates) >= 3:
            counts["glp1"] = len(dose_dates)
            parsed_doses = [date.fromisoformat(d) for d in dose_dates]
            first_dose = parsed_doses[0]
            last_dose = parsed_doses[-1] + timedelta(days=7)
            for d_str in list(daily.keys()):
                d_obj = date.fromisoformat(d_str)
                if d_obj < first_dose or d_obj > last_dose:
                    continue
                prior = [dd for dd in parsed_doses if dd <= d_obj]
                if not prior:
                    continue
                since = (d_obj - prior[-1]).days
                if 0 <= since <= 2:
                    daily[d_str]["glp1_post_dose"] = True
                elif 4 <= since <= 7:
                    daily[d_str]["glp1_post_dose"] = False

    return dict(daily), counts, habit_meta, exposure_start


# ─── Fast-Moving Curated Hypothesis Graph ────────────────────────────────────

_OUTCOME_PROSE: dict[str, str] = {
    "HRV": "HRV",
    "Resting HR": "resting heart rate",
    "Sleep score": "sleep score",
    "Sleep duration": "sleep duration",
    "Deep sleep": "deep sleep",
    "REM sleep": "REM sleep",
    "Sleep latency": "sleep latency",
    "Readiness": "readiness",
    "Mood": "mood",
    "Systolic BP": "systolic blood pressure",
    "Daytime stress": "daytime stress",
    "Calorie intake": "calorie intake",
}

# Composite wearable scores and the direct physiological outcomes that feed into them.
# When the same exposure correlates with a direct physiological signal (e.g. HRV or
# resting HR) AND a composite score incorporating it (e.g. Oura Readiness), keep the
# direct physiological signal(s) and suppress the redundant composite echo. A composite
# score survives whenever no underlying component correlates for that exposure & lag.
_COMPOSITE_OUTCOME_COMPONENTS: dict[str, frozenset[str]] = {
    "sleep_score": frozenset({"sleep_hours", "deep_sleep_min", "rem_sleep_min", "sleep_latency_min"}),
    "readiness_score": frozenset({
        "hrv",
        "rhr",
        "sleep_score",
        "sleep_hours",
        "deep_sleep_min",
        "rem_sleep_min",
        "sleep_latency_min",
    }),
}


def _outcome_prose(out_label: str) -> str:
    return _OUTCOME_PROSE.get(out_label, out_label.lower())


def _canonical_fast_exp_group(fid: str) -> str:
    exp_raw = fid.split("->", 1)[0]
    if exp_raw in ("fast:alcohol_any", "fast:alcohol_dose"):
        return "fast:alcohol"
    if exp_raw in ("fast:high_steps", "fast:steps_cont"):
        return "fast:steps"
    return exp_raw


def _dedupe_composite_outcomes(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Suppress composite wearable scores (Readiness, Sleep score) when a direct
    physiological component (HRV, resting HR, deep/REM sleep, etc.) already surfaced
    for the same normalized exposure and lag window."""
    outcomes_by_exp_lag: dict[tuple[str, str], set[str]] = defaultdict(set)
    parsed: list[tuple[dict[str, Any], str, str, str]] = []
    for item in items:
        fid = str(item.get("id") or "")
        if "->" not in fid:
            parsed.append((item, "", "", ""))
            continue
        exp_group = _canonical_fast_exp_group(fid)
        out_lag = fid.split("->", 1)[1]
        out_key, _, lag_part = out_lag.partition(":")
        outcomes_by_exp_lag[(exp_group, lag_part)].add(out_key)
        parsed.append((item, exp_group, out_key, lag_part))

    kept: list[dict[str, Any]] = []
    for item, exp_group, out_key, lag_part in parsed:
        components = _COMPOSITE_OUTCOME_COMPONENTS.get(out_key)
        if components and (outcomes_by_exp_lag.get((exp_group, lag_part), set()) & components):
            continue
        kept.append(item)
    return kept


_DAILY_OUTCOMES: dict[str, tuple[str, str, int, str, int]] = {
    "hrv": ("HRV", "ms", +1, "/oura", 1),
    "rhr": ("Resting HR", "bpm", -1, "/oura", 1),
    "sleep_score": ("Sleep score", "pts", +1, "/oura", 0),
    "sleep_hours": ("Sleep duration", "hrs", +1, "/oura", 2),
    "deep_sleep_min": ("Deep sleep", "min", +1, "/oura", 0),
    "rem_sleep_min": ("REM sleep", "min", +1, "/oura", 0),
    "sleep_latency_min": ("Sleep latency", "min", -1, "/oura", 0),
    "readiness_score": ("Readiness", "pts", +1, "/oura", 0),
    "mood_valence": ("Mood", "", +1, "/mood", 2),
    "bp_systolic": ("Systolic BP", "mmHg", -1, "/oura", 0),
    "stress_high_min": ("Daytime stress", "min", -1, "/oura", 0),
    "calories": ("Calorie intake", "kcal", 0, "/food", 0),
}

_BINARY_EXPOSURES: list[dict[str, Any]] = [
    {
        "slug": "alcohol_any",
        "label": "Alcohol",
        "group_a": "Alcohol-free days",
        "group_b": "Drinking days",
        "source_label": "Food log",
        "source_path": "/food",
        "selector": lambda slot: (
            (slot["alcohol_drinks"] > 0)
            if slot.get("food_logged") and "alcohol_drinks" in slot
            else None
        ),
        "outcomes": [
            ("hrv", 1, "that night"),
            ("rhr", 1, "that night"),
            ("sleep_score", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("rem_sleep_min", 1, "that night"),
            ("readiness_score", 1, "next morning"),
            ("mood_valence", 1, "next day"),
            ("bp_systolic", 1, "next day"),
        ],
    },
    {
        "slug": "strength_day",
        "label": "Strength training",
        "group_a": "Rest days",
        "group_b": "Strength days",
        "source_label": "Workouts",
        "source_path": "/workouts",
        "selector": lambda slot: (
            True if slot.get("strength_workout")
            else (False if ("sleep_score" in slot or "steps" in slot) else None)
        ),
        "outcomes": [
            ("hrv", 1, "that night"),
            ("rhr", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("sleep_score", 1, "that night"),
            ("readiness_score", 1, "next morning"),
            ("mood_valence", 0, "same day"),
            ("stress_high_min", 0, "same day"),
        ],
    },
    {
        "slug": "evening_workout",
        "label": "Evening workouts (after 6 PM)",
        "group_a": "Daytime workouts",
        "group_b": "After 6 PM",
        "source_label": "Workouts",
        "source_path": "/workouts",
        "selector": lambda slot: (
            bool(slot["evening_workout"]) if "evening_workout" in slot else None
        ),
        "outcomes": [
            ("sleep_latency_min", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("hrv", 1, "that night"),
            ("sleep_score", 1, "that night"),
        ],
    },
    {
        "slug": "high_steps",
        "label": "10,000+ step days",
        "group_a": "<10k steps",
        "group_b": "10k+ steps",
        "source_label": "Biometrics",
        "source_path": "/oura",
        "selector": lambda slot: (
            (slot["steps"] >= 10000) if "steps" in slot else None
        ),
        "outcomes": [
            ("sleep_score", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("hrv", 1, "that night"),
            ("readiness_score", 1, "next morning"),
            ("bp_systolic", 1, "next day"),
            ("mood_valence", 0, "same day"),
        ],
    },
    {
        "slug": "glp1_post_dose",
        "label": "GLP-1 post-dose window (days 0–2)",
        "group_a": "Trough (days 4–7)",
        "group_b": "Post-dose (days 0–2)",
        "source_label": "GLP-1",
        "source_path": "/glp1",
        "selector": lambda slot: (
            bool(slot["glp1_post_dose"]) if "glp1_post_dose" in slot else None
        ),
        "outcomes": [
            ("calories", 0, "same day"),
            ("hrv", 1, "that night"),
            ("rhr", 1, "that night"),
            ("sleep_score", 1, "that night"),
            ("readiness_score", 1, "next morning"),
        ],
    },
]

_CONTINUOUS_EXPOSURES: list[dict[str, Any]] = [
    {
        "slug": "alcohol_dose",
        "field": "alcohol_drinks",
        "require_logged_food": True,
        "label": "Alcohol drinks",
        "unit": "drinks",
        "source_label": "Food log",
        "source_path": "/food",
        "outcomes": [
            ("hrv", 1, "that night"),
            ("rhr", 1, "that night"),
            ("sleep_score", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("readiness_score", 1, "next morning"),
        ],
    },
    {
        "slug": "caffeine_mg",
        "field": "caffeine_mg",
        "require_logged_food": True,
        "require_positive_variance_days": 10,
        "label": "Caffeine intake",
        "unit": "mg",
        "source_label": "Food log",
        "source_path": "/food",
        "outcomes": [
            ("sleep_latency_min", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("sleep_hours", 1, "that night"),
            ("hrv", 1, "that night"),
            ("stress_high_min", 0, "same day"),
        ],
    },
    {
        "slug": "protein_g",
        "field": "protein_g",
        "require_logged_food": True,
        "label": "Daily protein",
        "unit": "g",
        "source_label": "Food log",
        "source_path": "/food",
        "outcomes": [
            ("readiness_score", 1, "next morning"),
            ("hrv", 1, "that night"),
            ("sleep_score", 1, "that night"),
        ],
    },
    {
        "slug": "calorie_balance",
        "field": "calorie_balance",
        "require_logged_food": True,
        "label": "Daily calorie balance",
        "unit": "kcal",
        "source_label": "Food log",
        "source_path": "/food",
        "outcomes": [
            ("sleep_score", 1, "that night"),
            ("hrv", 1, "that night"),
            ("readiness_score", 1, "next morning"),
        ],
    },
    {
        "slug": "steps_cont",
        "field": "steps",
        "label": "Daily steps",
        "unit": "steps",
        "source_label": "Biometrics",
        "source_path": "/oura",
        "outcomes": [
            ("sleep_score", 1, "that night"),
            ("deep_sleep_min", 1, "that night"),
            ("hrv", 1, "that night"),
            ("bp_systolic", 1, "next day"),
            ("mood_valence", 0, "same day"),
        ],
    },
    {
        "slug": "stress_high_min",
        "field": "stress_high_min",
        "label": "Daytime stress",
        "unit": "min",
        "source_label": "Biometrics",
        "source_path": "/oura",
        "outcomes": [
            ("hrv", 1, "that night"),
            ("sleep_score", 1, "that night"),
            ("readiness_score", 1, "next morning"),
            ("mood_valence", 0, "same day"),
        ],
    },
    {
        "slug": "sleep_hours_exp",
        "field": "sleep_hours",
        "label": "Sleep duration",
        "unit": "hrs",
        "source_label": "Biometrics",
        "source_path": "/oura",
        "outcomes": [
            ("readiness_score", 0, "same morning"),
            ("mood_valence", 0, "same day"),
            ("stress_high_min", 0, "same day"),
            ("calories", 0, "same day"),
        ],
    },
    {
        "slug": "sunshine_hrs",
        "field": "sunshine_hrs",
        "label": "Daily sunshine",
        "unit": "hrs",
        "source_label": "Weather",
        "source_path": "/oura",
        "outcomes": [
            ("mood_valence", 0, "same day"),
            ("sleep_score", 1, "that night"),
            ("readiness_score", 1, "next morning"),
        ],
    },
]


def _compute_fast_moving(
    daily: dict[str, dict[str, Any]],
    habit_meta: list[dict[str, Any]],
    window_days: int,
    exposure_start: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Evaluate all eligible curated binary, continuous, and habit pairs.

    Benjamini-Hochberg FDR runs over ALL evaluated pairs (passing data-independent
    sample-size/variance checks), BEFORE applying effect-size or q-value cutoffs.
    """
    evaluated: list[tuple[dict[str, Any], float, bool]] = []  # (item, min_abs_r, has_nonzero_delta)
    lookup: dict[str, dict[str, Any]] = {}
    dates = [d for d in sorted(daily.keys()) if d >= exposure_start]

    # 1. Binary exposures
    for exp in _BINARY_EXPOSURES:
        selector: Callable[[dict[str, Any]], Optional[bool]] = exp["selector"]
        for out_key, lag, lag_label in exp["outcomes"]:
            out_label, out_unit, polarity, out_path, dec = _DAILY_OUTCOMES[out_key]
            group_a: list[float] = []
            group_b: list[float] = []
            dated: list[tuple[str, bool, float]] = []
            for d in dates:
                flag = selector(daily[d])
                if flag is None:
                    continue
                target_day = _shift_day(d, lag) if lag else d
                val = daily.get(target_day, {}).get(out_key)
                if val is None:
                    continue
                dated.append((d, flag, float(val)))
                if flag:
                    group_b.append(float(val))
                else:
                    group_a.append(float(val))
            if len(group_a) < MIN_GROUP_N or len(group_b) < MIN_GROUP_N or len(dated) < MIN_TOTAL_BINARY_N:
                continue
            mw = mann_whitney_u(group_a, group_b)
            if not mw:
                continue
            delta = mw["delta"]
            abs_r = abs(mw["r"])
            fid = f"fast:{exp['slug']}->{out_key}:lag{lag}"
            stability = split_half_stability_binary(dated, delta)
            direction = 1 if delta > 0 else (-1 if delta < 0 else 0)
            tone = _tone_for_outcome(polarity, direction)
            pct = (delta / abs(mw["median_a"]) * 100.0) if abs(mw["median_a"]) > 1e-6 else None
            eff_label = f"{_signed_fmt(delta, out_unit, dec)} {out_label}"
            dir_word = "higher" if delta > 0 else "lower"
            headline = f"{exp['group_b']} → {_signed_fmt(delta, out_unit, dec)} {out_label} ({lag_label})"
            pct_str = f" ({'+' if pct > 0 else '−'}{abs(pct):.0f}%)" if pct is not None and abs(pct) >= 2 else ""
            out_prose = _outcome_prose(out_label)
            summary = (
                f"Over the last {window_days} days, {out_prose} averaged a median of "
                f"{_fmt_num(mw['median_b'], dec)}{(' ' + out_unit) if out_unit else ''} on "
                f"{exp['group_b'].lower()} (n={len(group_b)}) versus "
                f"{_fmt_num(mw['median_a'], dec)}{(' ' + out_unit) if out_unit else ''} on "
                f"{exp['group_a'].lower()} (n={len(group_a)}) — "
                f"{_fmt_num(abs(delta), dec)}{(' ' + out_unit) if out_unit else ''} {dir_word}{pct_str}."
            )
            item = {
                "id": fid,
                "key": finding_key(fid),
                "category": "fast_moving",
                "headline": headline,
                "summary": summary,
                "exposure": exp["label"],
                "outcome": out_label,
                "effect_label": eff_label,
                "effect_value": round(delta, 3),
                "effect_unit": out_unit,
                "effect_strength": round(abs_r, 3),
                "direction": "positive" if direction > 0 else ("negative" if direction < 0 else "mixed"),
                "direction_sign": direction,
                "tone": tone,
                "method": "mann_whitney",
                "sample_size": len(dated),
                "p_value": round(mw["p"], 6),
                "stability": stability,
                "window_label": f"Last {window_days} days",
                "lag_label": lag_label,
                "qualifiers": [],
                "comparison": {
                    "kind": "groups",
                    "group_a_label": exp["group_a"],
                    "group_a_value": round(mw["median_a"], dec),
                    "group_a_n": len(group_a),
                    "group_b_label": exp["group_b"],
                    "group_b_value": round(mw["median_b"], dec),
                    "group_b_n": len(group_b),
                    "unit": out_unit,
                },
                "links": _dedupe_links([
                    {"label": exp["source_label"], "path": exp["source_path"]},
                    {"label": out_label, "path": out_path},
                ]),
                "caveat": (
                    "Direction shifted between the first and second halves of the window."
                    if stability == "shifting" else None
                ),
            }
            lookup[fid] = item
            evaluated.append((item, 0.14, abs(delta) > 0))

    # 2. Continuous exposures (Spearman)
    for exp in _CONTINUOUS_EXPOSURES:
        field = exp["field"]
        for out_key, lag, lag_label in exp["outcomes"]:
            out_label, out_unit, polarity, out_path, dec = _DAILY_OUTCOMES[out_key]
            paired: list[tuple[str, float, float]] = []
            for d in dates:
                slot = daily[d]
                if exp.get("require_logged_food") and not slot.get("food_logged"):
                    continue
                x = slot.get(field)
                if x is None:
                    continue
                target_day = _shift_day(d, lag) if lag else d
                y = daily.get(target_day, {}).get(out_key)
                if y is None:
                    continue
                paired.append((d, float(x), float(y)))
            if len(paired) < MIN_CONTINUOUS_N:
                continue
            min_pos = exp.get("require_positive_variance_days")
            if min_pos and sum(1 for _, x, _ in paired if x > 0) < min_pos:
                continue
            sp = spearman_corr([p[1] for p in paired], [p[2] for p in paired])
            if not sp:
                continue
            r = sp["r"]
            abs_r = abs(r)
            fid = f"fast:{exp['slug']}->{out_key}:lag{lag}"
            stability = split_half_stability_continuous(paired, r)
            direction = 1 if r > 0 else -1
            tone = _tone_for_outcome(polarity, direction)
            sorted_by_x = sorted(paired, key=lambda t: t[1])
            q_n = max(4, len(sorted_by_x) // 4)
            low_med = statistics.median(p[2] for p in sorted_by_x[:q_n])
            high_med = statistics.median(p[2] for p in sorted_by_x[-q_n:])
            q_delta = high_med - low_med
            low_x = statistics.median(p[1] for p in sorted_by_x[:q_n])
            high_x = statistics.median(p[1] for p in sorted_by_x[-q_n:])
            verb = "higher" if r > 0 else "lower"
            out_prose = _outcome_prose(out_label)
            headline = f"Higher {exp['label'].lower()} tracks {verb} {out_prose} ({lag_label})"
            eff_label = (
                f"{_signed_fmt(q_delta, out_unit, dec)} (top vs. bottom quartile)"
                if abs(q_delta) > 0
                else f"r = {'+' if r > 0 else '−'}{abs_r:.2f}"
            )
            summary = (
                f"Across {len(paired)} paired days over the last {window_days} days, higher {exp['label'].lower()} "
                f"correlated with {verb} {out_prose} (Spearman r = {r:+.2f}). "
                f"Top-quartile days (median {_fmt_num(high_x, 0)} {exp['unit']}) averaged "
                f"{_fmt_num(high_med, dec)}{(' ' + out_unit) if out_unit else ''} versus "
                f"{_fmt_num(low_med, dec)}{(' ' + out_unit) if out_unit else ''} on bottom-quartile days "
                f"(median {_fmt_num(low_x, 0)} {exp['unit']})."
            )
            step = max(1, len(paired) // 60)
            pts = [{"date": d, "x": round(x, 2), "y": round(y, 2)} for d, x, y in paired[::step][:60]]
            item = {
                "id": fid,
                "key": finding_key(fid),
                "category": "fast_moving",
                "headline": headline,
                "summary": summary,
                "exposure": exp["label"],
                "outcome": out_label,
                "effect_label": eff_label,
                "effect_value": round(r, 3),
                "effect_unit": "r",
                "effect_strength": round(abs_r, 3),
                "direction": "positive" if r > 0 else "negative",
                "direction_sign": direction,
                "tone": tone,
                "method": "spearman",
                "sample_size": len(paired),
                "p_value": round(sp["p"], 6),
                "stability": stability,
                "window_label": f"Last {window_days} days",
                "lag_label": lag_label,
                "qualifiers": [],
                "comparison": {
                    "kind": "scatter",
                    "x_label": exp["label"],
                    "x_unit": exp["unit"],
                    "y_label": out_label,
                    "y_unit": out_unit,
                    "r": round(r, 2),
                    "low_q_label": f"Low ({_fmt_num(low_x, 0)} {exp['unit']})",
                    "low_q_value": round(low_med, dec),
                    "high_q_label": f"High ({_fmt_num(high_x, 0)} {exp['unit']})",
                    "high_q_value": round(high_med, dec),
                    "points": pts,
                },
                "links": _dedupe_links([
                    {"label": exp["source_label"], "path": exp["source_path"]},
                    {"label": out_label, "path": out_path},
                ]),
                "caveat": (
                    "Direction shifted between the first and second halves of the window."
                    if stability == "shifting" else None
                ),
            }
            lookup[fid] = item
            evaluated.append((item, 0.18, True))

    # 3. Dynamic active habits -> key sleep/readiness/mood outcomes
    for hm in habit_meta:
        hkey = hm["key"]
        hname = hm["name"]
        for out_key, lag, lag_label in (
            ("hrv", 1, "that night"),
            ("sleep_score", 1, "that night"),
            ("readiness_score", 1, "next morning"),
            ("mood_valence", 0, "same day"),
        ):
            out_label, out_unit, polarity, out_path, dec = _DAILY_OUTCOMES[out_key]
            group_a, group_b = [], []
            dated = []
            for d in dates:
                slot = daily[d]
                if not slot.get("habit_tracked_day") or hkey not in slot:
                    continue
                target_day = _shift_day(d, lag) if lag else d
                val = daily.get(target_day, {}).get(out_key)
                if val is None:
                    continue
                flag = bool(slot[hkey])
                dated.append((d, flag, float(val)))
                (group_b if flag else group_a).append(float(val))
            if len(group_a) < MIN_GROUP_N or len(group_b) < MIN_GROUP_N or len(dated) < MIN_TOTAL_BINARY_N:
                continue
            mw = mann_whitney_u(group_a, group_b)
            if not mw:
                continue
            delta = mw["delta"]
            abs_r = abs(mw["r"])
            fid = f"fast:habit:{hm['id']}->{out_key}:lag{lag}"
            stability = split_half_stability_binary(dated, delta)
            direction = 1 if delta > 0 else (-1 if delta < 0 else 0)
            tone = _tone_for_outcome(polarity, direction)
            headline = f"{hname} → {_signed_fmt(delta, out_unit, dec)} {out_label} ({lag_label})"
            out_prose = _outcome_prose(out_label)
            summary = (
                f"On tracked habit days over the last {window_days} days, completing {hname} (n={len(group_b)}) "
                f"paired with a median {out_prose} of {_fmt_num(mw['median_b'], dec)}"
                f"{(' ' + out_unit) if out_unit else ''} versus {_fmt_num(mw['median_a'], dec)}"
                f"{(' ' + out_unit) if out_unit else ''} on uncompleted tracked days (n={len(group_a)})."
            )
            item = {
                "id": fid,
                "key": finding_key(fid),
                "category": "fast_moving",
                "headline": headline,
                "summary": summary,
                "exposure": hname,
                "outcome": out_label,
                "effect_label": f"{_signed_fmt(delta, out_unit, dec)} {out_label}",
                "effect_value": round(delta, 3),
                "effect_unit": out_unit,
                "effect_strength": round(abs_r, 3),
                "direction": "positive" if direction > 0 else ("negative" if direction < 0 else "mixed"),
                "direction_sign": direction,
                "tone": tone,
                "method": "mann_whitney",
                "sample_size": len(dated),
                "p_value": round(mw["p"], 6),
                "stability": stability,
                "window_label": f"Last {window_days} days",
                "lag_label": lag_label,
                "qualifiers": [],
                "comparison": {
                    "kind": "groups",
                    "group_a_label": f"Without {hname}",
                    "group_a_value": round(mw["median_a"], dec),
                    "group_a_n": len(group_a),
                    "group_b_label": f"With {hname}",
                    "group_b_value": round(mw["median_b"], dec),
                    "group_b_n": len(group_b),
                    "unit": out_unit,
                },
                "links": _dedupe_links([
                    {"label": "Habits", "path": f"/habits/{hm['id']}"},
                    {"label": out_label, "path": out_path},
                ]),
                "caveat": "Compared only against days with at least one logged habit; correlation is not causation.",
            }
            evaluated.append((item, 0.18, abs(delta) > 0))

    if not evaluated:
        return [], lookup

    # Benjamini-Hochberg over ALL evaluated hypotheses before filtering on |r| or q
    q_vals = benjamini_hochberg([item["p_value"] for item, _, _ in evaluated])
    kept: list[dict[str, Any]] = []
    for (item, min_abs_r, has_delta), q in zip(evaluated, q_vals):
        item["p_adjusted"] = round(q, 5)
        item["confidence"] = _confidence_for_stats(
            item["sample_size"], q, item["effect_strength"], item["stability"]
        )
        if has_delta and item["effect_strength"] >= min_abs_r and q <= FDR_ALPHA_FAST and item["p_value"] <= 0.05:
            kept.append(item)

    best_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    for item in kept:
        exp_group = _canonical_fast_exp_group(item["id"])
        out_part = item["id"].split("->")[1]
        pair = (exp_group, out_part)
        prev = best_by_pair.get(pair)
        if prev is None or (item["p_adjusted"], -item["effect_strength"]) < (prev["p_adjusted"], -prev["effect_strength"]):
            best_by_pair[pair] = item

    deduped = _dedupe_composite_outcomes(list(best_by_pair.values()))
    return deduped, lookup


# ─── Labs & Longitudinal Interventions ───────────────────────────────────────

_BIOMARKER_POLARITY: tuple[tuple[str, int], ...] = (
    ("non-hdl cholesterol", -1),
    ("apolipoprotein b", -1),
    ("apob", -1),
    ("ldl cholesterol", -1),
    ("triglycerides", -1),
    ("hba1c", -1),
    ("fasting glucose", -1),
    ("glucose", -1),
    ("insulin", -1),
    ("hs-crp", -1),
    ("crp", -1),
    ("alt", -1),
    ("ast", -1),
    ("ggt", -1),
    ("uric acid", -1),
    ("homocysteine", -1),
    ("lipoprotein(a)", -1),
    ("hdl cholesterol", +1),
    ("25-oh vitamin d", +1),
    ("vitamin d", +1),
    ("vitamin b12", +1),
    ("omega-3 index", +1),
    ("egfr", +1),
    ("testosterone", 0),
    ("ferritin", 0),
    ("total bilirubin", 0),
    ("bilirubin", 0),
    ("creatinine", 0),
)

_LAB_EXPOSURE_HYPOTHESES: list[dict[str, Any]] = [
    {
        "slug": "weight_to_labs",
        "exposure": "Body weight (45-day pre-draw avg)",
        "unit": "kg",
        "source_label": "Body comp",
        "source_path": "/scales",
        "stream": "weight",
        "biomarkers": ("apolipoprotein b", "apob", "ldl cholesterol", "triglycerides", "hba1c",
                       "glucose", "fasting glucose", "alt", "hs-crp", "uric acid"),
    },
    {
        "slug": "alcohol_to_labs",
        "exposure": "Alcohol intake (45-day pre-draw avg)",
        "unit": "drinks/day",
        "source_label": "Food log",
        "source_path": "/food",
        "stream": "alcohol",
        "biomarkers": ("ggt", "alt", "ast", "triglycerides", "hdl cholesterol", "uric acid", "mcv"),
    },
    {
        "slug": "strength_to_labs",
        "exposure": "Strength sessions (45-day pre-draw)",
        "unit": "sessions",
        "source_label": "Workouts",
        "source_path": "/workouts",
        "stream": "strength",
        "biomarkers": ("hba1c", "glucose", "fasting glucose", "triglycerides", "hdl cholesterol", "alt"),
    },
    {
        "slug": "sleep_to_labs",
        "exposure": "Sleep duration (45-day pre-draw avg)",
        "unit": "hrs",
        "source_label": "Biometrics",
        "source_path": "/oura",
        "stream": "sleep",
        "biomarkers": ("hba1c", "glucose", "fasting glucose", "hs-crp", "triglycerides"),
    },
    {
        "slug": "steps_to_labs",
        "exposure": "Daily steps (45-day pre-draw avg)",
        "unit": "steps",
        "source_label": "Biometrics",
        "source_path": "/oura",
        "stream": "steps",
        "biomarkers": ("triglycerides", "hdl cholesterol", "hba1c", "apolipoprotein b", "ldl cholesterol"),
    },
]


def _biomarker_polarity(name: str) -> int:
    nl = (name or "").strip().lower()
    for k, pol in _BIOMARKER_POLARITY:
        if nl == k or _word_boundary_match(k, nl):
            return pol
    return 0


def _trend_points(t: dict[str, Any]) -> list[dict[str, Any]]:
    return t.get("data_points") or t.get("points") or []


# ─── Active-Ingredient Continuity & Plain-English Lab Explainers ─────────────

WASHOUT_DAYS_DEFAULT = 28
STINT_BRIDGE_GAP_DAYS = 14

_INGREDIENT_WASHOUT_DAYS: dict[str, int] = {
    "omega_3": 35,
    "vitamin_d3": 42,
    "iron": 35,
    "statin": 28,
}

# Canonical display names for active ingredient groups
_CANONICAL_INGREDIENT_DISPLAY: dict[str, str] = {
    "vitamin_d3": "Vitamin D3",
    "vitamin_b12": "Vitamin B12",
    "methylfolate": "Folate / Methylfolate",
    "iron": "Iron",
    "magnesium": "Magnesium",
    "zinc": "Zinc",
    "copper": "Copper",
    "selenium": "Selenium",
    "calcium": "Calcium",
    "potassium": "Potassium",
    "iodine": "Iodine",
    "vitamin_a": "Vitamin A",
    "vitamin_c": "Vitamin C",
    "vitamin_e": "Vitamin E",
    "vitamin_k2": "Vitamin K2",
    "boron": "Boron",
    "omega_3": "Omega-3 (EPA/DHA)",
    "statin": "Statin therapy",
    "ezetimibe": "Ezetimibe",
    "bempedoic_acid": "Bempedoic Acid",
    "pcsk9": "PCSK9 Inhibitor",
    "bergamot": "Citrus Bergamot",
    "berberine": "Berberine",
    "metformin": "Metformin",
    "glp1": "GLP-1 Therapy",
    "psyllium": "Soluble Fiber (Psyllium)",
    "niacin": "Niacin (Vitamin B3)",
    "chromium": "Chromium",
    "coq10": "CoQ10",
    "nac": "NAC",
    "milk_thistle": "Milk Thistle (Silymarin)",
    "tudca": "TUDCA",
    "curcumin": "Curcumin / Turmeric",
    "tmg": "TMG (Betaine)",
    "creatine": "Creatine",
    "taurine": "Taurine",
    "glycine": "Glycine",
    "ashwagandha": "Ashwagandha",
    "tongkat_ali": "Tongkat Ali",
    "levothyroxine": "Thyroid Hormone",
    "testosterone_rx": "Testosterone / TRT",
    "allopurinol": "Urate-Lowering Therapy",
    "sglt2": "SGLT2 Inhibitor",
    "rapamycin": "Rapamycin",
}

# Additional brand/form aliases layered on top of SI.SUPPLEMENT_BIOMARKER_RULES
_EXTRA_INGREDIENT_PATTERNS: dict[str, tuple[str, ...]] = {
    "omega_3": ("omega3", "cod liver oil", "epa/dha", "super epa", "ultimate omega", "ethyl eicosapentaenoic"),
    "nac": ("n-acetyl-l-cysteine", "n acetyl cysteine", "n-acetyl l-cysteine"),
    "vitamin_d3": ("vitamin d2", "calcifediol", "d-5000", "d-1000"),
    "magnesium": ("magnesium glycinate", "magnesium bisglycinate", "magnesium oxide", "magnesium chloride"),
    "creatine": ("creatine monohydrate", "creapure", "creatine hcl"),
    "berberine": ("dihydroberberine", "glucovantage"),
    "statin": ("monacolin k",),
}

# Ordered most-specific first so "non-hdl cholesterol" matches before "hdl cholesterol"
_BIOMARKER_EXPLAINERS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        ("ggt", "gamma-glutamyl transferase", "gamma glutamyl"),
        "GGT (gamma-glutamyl transferase) is a liver and bile-duct enzyme that also sits on cell surfaces to help recycle glutathione, one of the body's main antioxidants.",
        "Alcohol intake, fatty liver or bile-duct stress, certain medications, and normal lab-to-lab variation commonly move GGT.",
    ),
    (
        ("alt", "alanine aminotransferase"),
        "ALT (alanine aminotransferase) is an enzyme concentrated inside liver cells; blood levels rise when liver cells are irritated or under metabolic strain.",
        "Alcohol, recent intense exercise, body weight changes, fatty liver, and medications can all affect ALT.",
    ),
    (
        ("ast", "aspartate aminotransferase"),
        "AST (aspartate aminotransferase) is an enzyme found in both liver and skeletal muscle tissue.",
        "Heavy strength workouts, alcohol, liver stress, and medications frequently move AST.",
    ),
    (
        ("alkaline phosphatase", "alp"),
        "Alkaline phosphatase is an enzyme produced primarily by bile ducts and bone tissue.",
        "Bone turnover, bile-duct health, and liver inflammation can all influence alkaline phosphatase.",
    ),
    (
        ("total bilirubin", "bilirubin"),
        "Bilirubin is a yellow pigment created when the body breaks down older red blood cells and cleared by the liver.",
        "Fasting, dehydration, hard exercise, inherited UGT1A1 variation (Gilbert's pattern), and liver or bile-duct conditions can raise bilirubin.",
    ),
    (
        ("non-hdl cholesterol",),
        "Non-HDL cholesterol captures the cholesterol carried in all potentially plaque-forming lipoproteins (total cholesterol minus protective HDL).",
        "Saturated fat intake, refined carbohydrates, weight changes, and lipid-lowering therapies commonly shift non-HDL cholesterol.",
    ),
    (
        ("apolipoprotein b", "apob"),
        "Apolipoprotein B (ApoB) directly counts the total number of cholesterol-carrying particles (including LDL and VLDL) that can enter artery walls and contribute to plaque over time.",
        "Saturated fat and soluble fiber intake, body weight shifts, thyroid status, and lipid-lowering medications all influence ApoB.",
    ),
    (
        ("ldl cholesterol",),
        "LDL cholesterol estimates the cholesterol carried inside low-density lipoprotein particles, a primary driver of arterial plaque.",
        "Diet composition (especially saturated fat and soluble fiber), body weight changes, and lipid medications strongly influence LDL.",
    ),
    (
        ("hdl cholesterol",),
        "HDL cholesterol reflects cholesterol carried in high-density lipoproteins, which help clear excess cholesterol from tissues.",
        "Aerobic exercise, body composition, alcohol intake, and triglyceride levels influence HDL.",
    ),
    (
        ("total cholesterol",),
        "Total cholesterol sums cholesterol across both protective HDL particles and atherogenic particles like LDL and VLDL.",
        "Diet shifts, body weight changes, thyroid function, and lipid medications affect total cholesterol.",
    ),
    (
        ("triglycerides",),
        "Triglycerides are the main circulating form of fat in your bloodstream, closely tied to energy balance, insulin sensitivity, and liver fat processing.",
        "Fasting length before the draw, carbohydrate and alcohol intake, body weight, and omega-3 intake strongly move triglycerides.",
    ),
    (
        ("lipoprotein(a)", "lp(a)"),
        "Lipoprotein(a) is a sticky, largely inherited cholesterol particle that independently raises cardiovascular risk.",
        "Lp(a) is mostly set by genetics, though kidney function, thyroid status, and acute inflammation can nudge it slightly.",
    ),
    (
        ("25-oh vitamin d", "25-hydroxyvitamin d", "vitamin d"),
        "25-OH Vitamin D is the main circulating storage form of vitamin D, supporting bone mineralization, calcium absorption, and immune signaling.",
        "Season and sun exposure, supplement consistency, and body composition strongly affect vitamin D levels.",
    ),
    (
        ("transferrin saturation", "tsat"),
        "Transferrin saturation shows what percentage of your blood's iron-transport capacity is currently carrying iron.",
        "Fasting vs. non-fasting timing, iron supplements, time of day, and inherited iron regulation (such as HFE) influence transferrin saturation.",
    ),
    (
        ("ferritin",),
        "Ferritin is the protein that stores iron inside your cells, though blood levels also rise temporarily during inflammation or illness.",
        "Iron intake, blood donation or loss, inflammation, alcohol, and liver stress can all move ferritin.",
    ),
    (
        ("hemoglobin", "haemoglobin"),
        "Hemoglobin is the iron-rich protein inside red blood cells that carries oxygen from your lungs to the rest of your body.",
        "Hydration, iron and B-vitamin status, altitude, and androgen therapy influence hemoglobin.",
    ),
    (
        ("hematocrit", "haematocrit"),
        "Hematocrit measures the percentage of your blood volume made up of red blood cells.",
        "Hydration at the blood draw, altitude, iron stores, and testosterone therapy commonly shift hematocrit.",
    ),
    (
        ("hba1c",),
        "HbA1c reflects your average blood sugar over roughly the past 2 to 3 months by measuring glucose attached to red blood cells.",
        "Nutrition, body weight, exercise, sleep quality, and red blood cell lifespan all influence HbA1c.",
    ),
    (
        ("fasting glucose", "glucose"),
        "Fasting blood glucose is a single-point snapshot of blood sugar after an overnight fast.",
        "Fasting duration, previous-night sleep, acute stress, recent workouts, and carbohydrate intake can shift any single reading.",
    ),
    (
        ("insulin",),
        "Fasting insulin indicates how much insulin your pancreas is releasing to keep blood sugar steady.",
        "Carbohydrate intake, body composition, sleep, stress, and fasting duration strongly influence fasting insulin.",
    ),
    (
        ("hs-crp", "crp"),
        "hs-CRP (high-sensitivity C-reactive protein) is a sensitive blood marker of systemic inflammation.",
        "Recent colds, minor infections, intense training, poor sleep, or dental irritation can temporarily spike hs-CRP.",
    ),
    (
        ("homocysteine",),
        "Homocysteine is an amino acid intermediate in cellular methylation; elevated levels often point to low folate, vitamin B12, or vitamin B6.",
        "Folate, B12, and B6 status, kidney function, and MTHFR genetics all influence homocysteine.",
    ),
    (
        ("vitamin b12", "active b12", "holotranscobalamin"),
        "Vitamin B12 is essential for red blood cell formation, nerve function, and recycling homocysteine.",
        "Dietary intake, stomach acid and gut absorption, and medications like metformin or acid reducers influence B12.",
    ),
    (
        ("folate", "folic acid"),
        "Folate (vitamin B9) supports DNA synthesis, red blood cell maturation, and homocysteine metabolism.",
        "Leafy-green intake, fortified foods, supplements, and alcohol intake influence blood folate.",
    ),
    (
        ("creatinine",),
        "Creatinine is a normal breakdown product of muscle creatine that the kidneys filter out of the bloodstream.",
        "Muscle mass, heavy workouts before a draw, hydration, and creatine supplementation can raise creatinine without reflecting kidney injury.",
    ),
    (
        ("egfr",),
        "eGFR estimates how quickly your kidneys filter blood, usually calculated from blood creatinine (or cystatin C).",
        "Creatine supplementation, high muscle mass, dehydration, or heavy exercise can lower creatinine-based eGFR even when kidney health is normal.",
    ),
    (
        ("cystatin c",),
        "Cystatin C estimates kidney filtration independently of muscle mass and creatine intake.",
        "Thyroid status, inflammation, and corticosteroids can modestly affect cystatin C.",
    ),
    (
        ("uric acid", "urate"),
        "Uric acid is a breakdown product of purines; persistently elevated levels can crystallize in joints (gout) and track with metabolic strain.",
        "Alcohol, fructose, high-purine foods, dehydration, rapid weight loss, and kidney clearance all move uric acid.",
    ),
    (
        ("omega-3 index",),
        "The Omega-3 Index measures the percentage of EPA and DHA omega-3 fatty acids embedded in your red blood cell membranes.",
        "Fatty fish intake and consistent marine omega-3 supplementation drive most changes over 8 to 16 weeks.",
    ),
    (
        ("tsh",),
        "TSH (thyroid-stimulating hormone) is the pituitary signal that regulates how much thyroid hormone your thyroid releases.",
        "Time of day, biotin supplements (which can interfere with lab assays), illness, and thyroid medication timing affect TSH.",
    ),
    (
        ("free testosterone", "testosterone"),
        "Testosterone is an anabolic and reproductive hormone that supports muscle mass, bone density, energy, and mood.",
        "Time of day (highest in the morning), sleep duration, energy deficit, illness, and SHBG levels strongly affect testosterone.",
    ),
    (
        ("magnesium",),
        "Serum magnesium reflects the small circulating fraction of body magnesium, supporting nerve signaling, muscle function, and glucose metabolism.",
        "Hydration, kidney handling, and supplement timing affect serum magnesium, which the body buffers tightly.",
    ),
    (
        ("calcium",),
        "Blood calcium supports nerve conduction, muscle contraction, and bone turnover.",
        "Vitamin D status, parathyroid hormone, hydration, and albumin levels influence blood calcium.",
    ),
    (
        ("mcv", "mean corpuscular volume"),
        "MCV (mean corpuscular volume) measures the average size of your red blood cells.",
        "Vitamin B12, folate, iron status, and alcohol intake influence MCV.",
    ),
    (
        ("biological age delta",),
        "Biological age delta compares your blood-biomarker-estimated PhenoAge against your chronological age.",
        "Shifts in inflammation (hs-CRP), glucose, kidney, liver, or white-cell markers move PhenoAge from draw to draw.",
    ),
)

# Clinically grounded, non-overclaiming biological plausibility notes for (canon_key, biomarker_alias)
_SUPPLEMENT_PLAUSIBILITY: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "nac",
        ("ggt", "gamma-glutamyl"),
        "NAC (N-acetyl cysteine) supplies cysteine to build glutathione, and GGT sits directly on the cell-surface glutathione recycling cycle. Because NAC is generally studied for supporting glutathione status rather than raising GGT, an upward GGT shift while taking NAC is more often driven by normal biological variation, alcohol, or other liver stressors than by NAC itself.",
    ),
    (
        "nac",
        ("alt", "ast"),
        "NAC supports hepatic glutathione synthesis and is commonly used for oxidative liver support; shifts in liver transaminases during NAC use are frequently driven by concurrent alcohol intake, training load, or body weight changes.",
    ),
    (
        "nac",
        ("homocysteine",),
        "NAC can modestly lower blood homocysteine by forming mixed disulfides that clear more readily in urine, though folate and vitamin B12 status usually have a larger effect.",
    ),
    (
        "omega_3",
        ("triglycerides",),
        "EPA and DHA omega-3 fatty acids reduce liver triglyceride production and speed up clearance of triglyceride-rich particles, making triglyceride lowering their best-established blood lipid effect.",
    ),
    (
        "omega_3",
        ("apolipoprotein b", "apob", "ldl cholesterol"),
        "Marine omega-3s primarily lower triglycerides and usually have a modest or neutral effect on ApoB and LDL cholesterol (higher-DHA formulas can occasionally nudge LDL slightly upward), so larger shifts often reflect concurrent diet, weight, or medication changes.",
    ),
    (
        "omega_3",
        ("hs-crp", "crp"),
        "EPA and DHA serve as precursors to inflammation-resolving mediators and may modestly dampen chronic low-grade inflammation, though everyday illness or training load swings hs-CRP much more.",
    ),
    (
        "omega_3",
        ("omega-3 index",),
        "Consistent EPA and DHA intake directly increases the proportion of omega-3 fatty acids built into red blood cell membranes over 8 to 16 weeks.",
    ),
    (
        "statin",
        ("apolipoprotein b", "apob", "ldl cholesterol", "non-hdl cholesterol", "total cholesterol"),
        "Statins inhibit cholesterol synthesis in the liver and upregulate LDL receptors, directly clearing ApoB-containing cholesterol particles from the bloodstream.",
    ),
    (
        "statin",
        ("alt", "ast"),
        "Statins can occasionally cause mild, asymptomatic liver enzyme elevations, especially soon after starting or raising a dose; persistent elevations above range should be reviewed with a clinician.",
    ),
    (
        "ezetimibe",
        ("apolipoprotein b", "apob", "ldl cholesterol", "non-hdl cholesterol", "total cholesterol"),
        "Ezetimibe blocks intestinal cholesterol absorption (via NPC1L1), lowering ApoB and LDL cholesterol especially when combined with a statin.",
    ),
    (
        "vitamin_d3",
        ("25-oh vitamin d", "25-hydroxyvitamin d", "vitamin d"),
        "Oral vitamin D supplements (such as D3, D2, or calcifediol) raise circulating 25-OH Vitamin D over 6 to 12 weeks depending on dose, absorption, and season.",
    ),
    (
        "vitamin_b12",
        ("vitamin b12", "active b12", "homocysteine"),
        "Vitamin B12 supplementation directly replenishes serum B12 and provides an essential cofactor for converting homocysteine back into methionine.",
    ),
    (
        "methylfolate",
        ("folate", "homocysteine"),
        "Active folate (5-MTHF) supplies methyl groups needed to lower homocysteine and support healthy red blood cell maturation.",
    ),
    (
        "iron",
        ("ferritin", "iron", "transferrin saturation", "hemoglobin", "haemoglobin"),
        "Supplemental iron replenishes ferritin stores and supports hemoglobin production over several weeks when intake or absorption was previously limiting.",
    ),
    (
        "creatine",
        ("creatinine", "egfr"),
        "Supplemental creatine naturally breaks down into creatinine at a steady rate, so it frequently nudges blood creatinine up (and creatinine-based eGFR down) without indicating true kidney impairment — a cystatin C test can confirm kidney filtration if needed.",
    ),
    (
        "berberine",
        ("hba1c", "glucose", "fasting glucose", "insulin", "apolipoprotein b", "ldl cholesterol", "triglycerides"),
        "Berberine activates AMPK and can modestly improve insulin sensitivity, fasting glucose, and LDL receptor expression, though real-world responses vary with dose and diet.",
    ),
    (
        "metformin",
        ("hba1c", "glucose", "fasting glucose", "insulin"),
        "Metformin lowers liver glucose output and improves insulin sensitivity, typically improving HbA1c and fasting glucose over several weeks to months.",
    ),
    (
        "metformin",
        ("vitamin b12",),
        "Long-term metformin use can reduce intestinal vitamin B12 absorption, which is why clinicians periodically monitor B12 levels on metformin.",
    ),
    (
        "glp1",
        ("hba1c", "glucose", "fasting glucose", "insulin", "triglycerides", "alt", "hs-crp"),
        "GLP-1 therapies improve glycemic control and support weight reduction, which frequently improves HbA1c, triglycerides, liver enzymes, and hs-CRP together.",
    ),
    (
        "psyllium",
        ("ldl cholesterol", "apolipoprotein b", "apob", "hba1c"),
        "Soluble fiber binds bile acids in the gut so the liver pulls more LDL and ApoB particles from the bloodstream to replace them, and slows post-meal glucose absorption.",
    ),
    (
        "curcumin",
        ("hs-crp", "crp"),
        "Curcumin has anti-inflammatory effects in clinical studies, though hs-CRP fluctuates widely with everyday infections, recovery, and lifestyle factors.",
    ),
    (
        "tmg",
        ("homocysteine",),
        "TMG (trimethylglycine / betaine) supports an alternate methyl-donor pathway in the liver to convert homocysteine back to methionine.",
    ),
    (
        "magnesium",
        ("magnesium", "hba1c", "glucose"),
        "Magnesium acts as a cofactor in insulin signaling and glucose metabolism, though blood serum magnesium stays tightly regulated and typically shifts modestly.",
    ),
    (
        "milk_thistle",
        ("alt", "ast", "ggt", "bilirubin"),
        "Milk thistle (silymarin) is commonly taken for liver support, though liver enzyme changes over time are heavily influenced by alcohol, body weight, and concurrent medications.",
    ),
    (
        "tudca",
        ("alt", "ast", "ggt", "alkaline phosphatase"),
        "TUDCA is a bile acid sometimes used for bile-flow and liver support, though liver enzyme changes are often driven by concurrent alcohol, weight, or medication shifts.",
    ),
)


def _biomarker_explainer(marker_name: str) -> tuple[Optional[str], Optional[str]]:
    nl = (marker_name or "").strip().lower()
    if not nl:
        return None, None
    for aliases, what_it_is, drivers in _BIOMARKER_EXPLAINERS:
        if any(nl == a or _word_boundary_match(a, nl) for a in aliases):
            return what_it_is, drivers
    return None, None


def _supplement_plausibility(canon_key: str, marker_name: str, direction: int = 0) -> Optional[str]:
    nl = (marker_name or "").strip().lower()
    if not canon_key or not nl:
        return None
    if canon_key == "nac" and any(nl == a or _word_boundary_match(a, nl) for a in ("ggt", "gamma-glutamyl")):
        if direction < 0:
            return (
                "NAC (N-acetyl cysteine) supplies cysteine to build glutathione, and GGT sits directly on the "
                "cell-surface glutathione recycling cycle. A lower GGT reading can reflect reduced oxidative or "
                "liver stress, though alcohol habits, body weight, and normal lab variability often play a larger "
                "role than any single supplement."
            )
        return (
            "NAC (N-acetyl cysteine) supplies cysteine to build glutathione, and GGT sits directly on the "
            "cell-surface glutathione recycling cycle. Because NAC is generally studied for supporting glutathione "
            "status rather than raising GGT, an upward GGT shift while taking NAC is more often driven by normal "
            "biological variation, alcohol, or other liver stressors than by NAC itself."
        )
    for key, aliases, note in _SUPPLEMENT_PLAUSIBILITY:
        if key == canon_key and any(nl == a or _word_boundary_match(a, nl) for a in aliases):
            return note
    return None


def _assess_lab_range(
    value: float,
    flag: Optional[str],
    ref_low: Optional[float],
    ref_high: Optional[float],
    comparator: Optional[str],
    unit: str,
) -> tuple[str, str, str]:
    """Classify a lab value against its reference range.

    Returns (range_status, range_label, range_prose_short) where range_status is
    one of 'in_range', 'high', 'low', or 'unknown'.
    """
    u = f" {unit}" if unit else ""
    val_str = f"{_fmt_num(value, 1)}{u}"
    fl = str(flag or "").strip().upper()
    comp = str(comparator or "").strip()

    ref_str = ""
    if ref_low is not None and ref_high is not None:
        ref_str = f"{_fmt_num(ref_low, 1)}–{_fmt_num(ref_high, 1)}{u}"
    elif ref_high is not None:
        op = comp if comp in ("<", "<=", "≤") else "≤"
        ref_str = f"{op} {_fmt_num(ref_high, 1)}{u}"
    elif ref_low is not None:
        op = comp if comp in (">", ">=", "≥") else "≥"
        ref_str = f"{op} {_fmt_num(ref_low, 1)}{u}"

    if fl in ("H", "HIGH", "HH") or (ref_high is not None and value > ref_high):
        label = f"Above reference range (ref {ref_str})" if ref_str else "Flagged above reference range"
        prose = (
            f"above the reference range ({ref_str})"
            if ref_str
            else "flagged above the lab's reference range"
        )
        return "high", label, prose

    if fl in ("L", "LOW", "LL") or (ref_low is not None and value < ref_low):
        label = f"Below reference range (ref {ref_str})" if ref_str else "Flagged below reference range"
        prose = (
            f"below the reference range ({ref_str})"
            if ref_str
            else "flagged below the lab's reference range"
        )
        return "low", label, prose

    if fl in ("N", "NORMAL") or ref_low is not None or ref_high is not None:
        label = f"Within normal range (ref {ref_str})" if ref_str else "Within normal range"
        if ref_high is not None and value <= ref_high * 0.75 and (ref_low is None or value >= ref_low * 1.15):
            prose = f"comfortably within the normal reference range ({ref_str})"
        elif ref_high is not None and value > ref_high * 0.85:
            prose = f"within the normal reference range ({ref_str}), near the upper end"
        elif ref_str:
            prose = f"within the normal reference range ({ref_str})"
        else:
            prose = f"marked within the normal range on your lab report ({val_str})"
        return "in_range", label, prose

    return "unknown", "No reference range on file", "with no reference range stored on file"


def _iso_day_str(v: Any) -> Optional[str]:
    if not v:
        return None
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    if len(s) < 10:
        return None
    try:
        date.fromisoformat(s[:10])
        return s[:10]
    except ValueError:
        return None


def _infer_canonical_ingredients(
    name: str,
    active_ingredients: Optional[list[dict]] = None,
    category: Optional[str] = None,
) -> list[str]:
    """Map a supplement/medication onto canonical active-ingredient keys."""
    texts = [name or ""]
    if category:
        texts.append(str(category))
    for ing in active_ingredients or []:
        if isinstance(ing, dict) and isinstance(ing.get("name"), str):
            texts.append(ing["name"])
    haystack = " | ".join(t for t in texts if t)
    keys: list[str] = []
    for key, patterns, _markers in SI.SUPPLEMENT_BIOMARKER_RULES:
        all_patterns = patterns + _EXTRA_INGREDIENT_PATTERNS.get(key, ())
        if any(SI._word_match(p, haystack) for p in all_patterns):
            if key not in keys:
                keys.append(key)
    return keys


def _merge_ingredient_stints(
    periods: list[dict[str, Any]],
    bridge_gap_days: int = STINT_BRIDGE_GAP_DAYS,
) -> tuple[list[tuple[str, Optional[str]]], bool]:
    """Merge overlapping, touching, or closely bridged periods across sibling products
    sharing the same active ingredient.

    Returns (merged_stints, has_undated_open) where each stint is (start_iso, end_iso|None).
    """
    has_undated_open = False
    dated: list[tuple[str, Optional[str]]] = []
    for p in periods:
        sd = _iso_day_str(p.get("start_date"))
        ed = _iso_day_str(p.get("end_date"))
        if sd is None:
            if ed is None:
                has_undated_open = True
            continue
        if ed is not None and ed < sd:
            ed = sd
        dated.append((sd, ed))

    if not dated:
        return [], has_undated_open

    dated.sort(key=lambda iv: (iv[0], iv[1] or "9999-12-31"))
    merged: list[tuple[str, Optional[str]]] = [dated[0]]
    for sd, ed in dated[1:]:
        prev_s, prev_e = merged[-1]
        if prev_e is None:
            # Already open-ended; everything later is covered
            continue
        gap = (date.fromisoformat(sd) - date.fromisoformat(prev_e)).days
        if gap <= bridge_gap_days:
            new_e = None if ed is None else max(prev_e, ed)
            merged[-1] = (prev_s, new_e)
        else:
            merged.append((sd, ed))
    return merged, has_undated_open


def _is_genuine_baseline_draw(
    draw_iso: str,
    stint_start: str,
    all_periods: list[dict[str, Any]],
    washout_days: int,
) -> bool:
    """Return True only if `draw_iso` is strictly before `stint_start` AND not during
    or within `washout_days` after ANY period of this canonical active ingredient."""
    if draw_iso >= stint_start:
        return False
    draw_dt = date.fromisoformat(draw_iso)
    for p in all_periods:
        sd = _iso_day_str(p.get("start_date"))
        ed = _iso_day_str(p.get("end_date"))
        if sd is None:
            if ed is None:
                return False
            if draw_dt <= date.fromisoformat(ed) + timedelta(days=washout_days):
                return False
            continue
        sd_dt = date.fromisoformat(sd)
        if draw_dt >= sd_dt:
            if ed is None:
                return False
            ed_dt = date.fromisoformat(ed)
            if draw_dt <= ed_dt + timedelta(days=washout_days):
                return False
    return True


def _compute_ingredient_lab_impacts(
    *,
    canon_key: str,
    all_periods: list[dict[str, Any]],
    trends: list[dict[str, Any]],
    pinned_biomarkers: list[str],
    apoe_hidden: bool = True,
) -> list[dict[str, Any]]:
    """Compute before-vs-on lab deltas over a unified active-ingredient exposure timeline."""
    merged_stints, has_undated_open = _merge_ingredient_stints(all_periods)
    if has_undated_open or not merged_stints:
        return []

    open_stints = [st for st in merged_stints if st[1] is None]
    if open_stints:
        stint_start, stint_end = open_stints[-1]
    else:
        stint_start, stint_end = merged_stints[-1]

    washout_days = _INGREDIENT_WASHOUT_DAYS.get(canon_key, WASHOUT_DAYS_DEFAULT)
    auto_aliases: tuple[str, ...] = ()
    for k, _patterns, markers in SI.SUPPLEMENT_BIOMARKER_RULES:
        if k == canon_key:
            auto_aliases = markers
            break
    pinned_set = {p.strip().lower() for p in pinned_biomarkers if isinstance(p, str) and p.strip()}
    if not auto_aliases and not pinned_set:
        return []

    matched: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for trend in trends:
        bname = str(trend.get("biomarker_name") or trend.get("name") or "").strip()
        if not bname:
            continue
        if apoe_hidden and DISC.mentions_apoe(bname):
            continue
        bn_lower = bname.lower()
        is_pinned = bn_lower in pinned_set
        is_auto = bool(auto_aliases) and SI._biomarker_matches_aliases(bname, auto_aliases)
        if not is_pinned and not is_auto:
            continue
        if bn_lower in seen_names:
            continue
        seen_names.add(bn_lower)

        pts = []
        for pt in _trend_points(trend):
            d_iso = _iso_day_str(pt.get("date"))
            val = _safe_float(pt.get("value"))
            if not d_iso or val is None:
                continue
            rl = _safe_float(pt.get("range_low"))
            if rl is None:
                rl = _safe_float(pt.get("ref_low"))
            if rl is None:
                rl = _safe_float(trend.get("range_low"))
            if rl is None:
                rl = _safe_float(trend.get("ref_low"))
            rh = _safe_float(pt.get("range_high"))
            if rh is None:
                rh = _safe_float(pt.get("ref_high"))
            if rh is None:
                rh = _safe_float(trend.get("range_high"))
            if rh is None:
                rh = _safe_float(trend.get("ref_high"))
            pts.append({
                "date": d_iso,
                "value": val,
                "flag": pt.get("flag"),
                "range_low": rl,
                "range_high": rh,
                "range_comparator": pt.get("range_comparator") or trend.get("range_comparator"),
            })
        if not pts:
            continue
        pts.sort(key=lambda x: x["date"])

        before_candidates = [
            pt for pt in pts
            if _is_genuine_baseline_draw(pt["date"], stint_start, all_periods, washout_days)
        ]
        on_candidates = [
            pt for pt in pts
            if pt["date"] >= stint_start and (not stint_end or pt["date"] <= stint_end)
        ]
        if not before_candidates or not on_candidates:
            continue

        before_pt = before_candidates[-1]
        on_pt = on_candidates[-1]
        delta = round(on_pt["value"] - before_pt["value"], 3)
        pct_change = round((delta / abs(before_pt["value"])) * 100.0, 1) if before_pt["value"] != 0 else None
        if pct_change is None:
            continue

        matched.append({
            "biomarker_name": bname,
            "unit": str(trend.get("unit") or ""),
            "pinned": is_pinned,
            "before": before_pt,
            "on_supplement": on_pt,
            "delta": delta,
            "pct_change": pct_change,
            "stint_start": stint_start,
            "stint_end": stint_end,
            "data_points": pts,
        })

    matched.sort(
        key=lambda m: (
            0 if m["pinned"] else 1,
            -len(m["data_points"]),
            m["biomarker_name"].lower(),
        )
    )
    return matched[:12]


def _compute_labs_longitudinal(
    conn,
    user_id: Any,
    trends: list[dict[str, Any]],
    *,
    is_apoe_hidden: bool = True,
    preloaded_hist: Optional[dict[str, dict[str, float]]] = None,
    preloaded_pheno_rows: Optional[list[Any]] = None,
) -> list[dict[str, Any]]:
    """Supplement/medication before-vs-on lab deltas (merged by canonical active ingredient)
    + pre-draw exposure block correlations."""
    findings: list[dict[str, Any]] = []
    resolved_trends = [t for t in trends if not t.get("unresolved")]

    # 1. Supplement & medication periods -> target biomarkers with active-ingredient continuity
    supp_rows, supp_ok = _safe_query_status(
        conn,
        """
        SELECT id, name, kind, category, active_ingredients, target_biomarkers
        FROM supplement_definitions
        WHERE user_id = ? AND archived_at IS NULL
        ORDER BY position ASC, id ASC
        """,
        [user_id],
        "corr_supplements_cat",
    )
    if not supp_ok:
        supp_rows = _safe_query(
            conn,
            """
            SELECT id, name, kind, NULL AS category, active_ingredients, target_biomarkers
            FROM supplement_definitions
            WHERE user_id = ? AND archived_at IS NULL
            ORDER BY position ASC, id ASC
            """,
            [user_id],
            "corr_supplements",
        )
    if supp_rows and resolved_trends:
        supp_ids = [int(r["id"]) for r in supp_rows]
        placeholders = ", ".join(["?"] * len(supp_ids))
        period_rows = _safe_query(
            conn,
            f"""
            SELECT definition_id, start_date::text AS start_date, end_date::text AS end_date,
                   morning_dose, evening_dose
            FROM supplement_periods
            WHERE definition_id IN ({placeholders})
            ORDER BY start_date ASC
            """,
            supp_ids,
            "corr_supplement_periods",
        )
        periods_by_def: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for pr in period_rows:
            periods_by_def[int(pr["definition_id"])].append(dict(pr))

        # Group definitions by canonical active ingredient so sibling brands & dose changes
        # share one unified exposure timeline (e.g. "Super EPA Pro" + "Super EPA" -> omega_3).
        buckets: dict[str, dict[str, Any]] = {}
        bucket_order: list[str] = []

        for sr in supp_rows:
            srd = dict(sr)
            sid = int(srd["id"])
            periods = periods_by_def.get(sid, [])
            if not periods:
                continue
            active_ings = SI.parse_json_list(srd.get("active_ingredients"))
            pinned_targets = SI.parse_json_list(srd.get("target_biomarkers"))
            canon_keys = _infer_canonical_ingredients(
                str(srd.get("name") or ""),
                active_ings,
                srd.get("category"),
            )
            if not canon_keys:
                if not pinned_targets:
                    continue
                norm_name = re.sub(r"[^a-z0-9]+", "_", str(srd.get("name") or "").strip().lower()).strip("_")
                canon_keys = [f"custom:{norm_name or sid}"]

            for idx, ck in enumerate(canon_keys):
                if ck not in buckets:
                    buckets[ck] = {"defs": [], "periods": [], "pinned": []}
                    bucket_order.append(ck)
                buckets[ck]["defs"].append(srd)
                buckets[ck]["periods"].extend(periods)
                # Attach user-pinned target biomarkers to the first inferred ingredient key
                if idx == 0 and pinned_targets:
                    buckets[ck]["pinned"].extend(pinned_targets)

        seen_def_marker: set[tuple[frozenset[int], str]] = set()
        for ck in bucket_order:
            bucket = buckets[ck]
            defs_in_bucket: list[dict[str, Any]] = bucket["defs"]
            all_periods: list[dict[str, Any]] = bucket["periods"]
            pinned_targets: list[str] = bucket["pinned"]

            impacts = _compute_ingredient_lab_impacts(
                canon_key=ck,
                all_periods=all_periods,
                trends=resolved_trends,
                pinned_biomarkers=pinned_targets,
                apoe_hidden=is_apoe_hidden,
            )
            if not impacts:
                continue

            # Order contributing products chronologically by earliest period start
            def _earliest_start(d: dict[str, Any]) -> tuple[str, int]:
                pstarts = [
                    _iso_day_str(p.get("start_date")) or "9999-12-31"
                    for p in periods_by_def.get(int(d["id"]), [])
                ]
                return (min(pstarts) if pstarts else "9999-12-31", int(d["id"]))

            ordered_defs = sorted(defs_in_bucket, key=_earliest_start)
            product_names: list[str] = []
            for d in ordered_defs:
                nm = str(d.get("name") or "").strip()
                if nm and nm not in product_names:
                    product_names.append(nm)

            is_merged = len(ordered_defs) > 1
            primary_def = ordered_defs[-1]  # most recently started product for single-def link/name
            primary_sid = int(primary_def["id"])
            primary_name = str(primary_def["name"]).strip()
            all_rx = all(d.get("kind") == "prescription" for d in ordered_defs)
            kind_label = "Medication" if all_rx else "Supplement"

            canon_display = _CANONICAL_INGREDIENT_DISPLAY.get(ck)
            if is_merged:
                display_name = canon_display or primary_name
                technical_label = display_name
                merged_products: Optional[list[str]] = product_names
            elif all_rx:
                display_name = primary_name
                technical_label = f"{canon_display} · Medication" if (canon_display and canon_display.lower() != primary_name.lower()) else "Medication"
                merged_products = None
            else:
                display_name = canon_display or primary_name
                if ck == "nac":
                    technical_label = "NAC (N-acetyl cysteine)"
                elif canon_display and primary_name.lower() != canon_display.lower():
                    technical_label = f"{primary_name} · {canon_display}"
                else:
                    technical_label = canon_display or None
                merged_products = None

            def_id_set = frozenset(int(d["id"]) for d in ordered_defs)

            for imp in impacts:
                pct = _safe_float(imp.get("pct_change"))
                delta = _safe_float(imp.get("delta"))
                before_pt = imp.get("before") or {}
                on_pt = imp.get("on_supplement") or {}
                before_v = _safe_float(before_pt.get("value"))
                on_v = _safe_float(on_pt.get("value"))
                if pct is None or delta is None or before_v is None or on_v is None:
                    continue
                if abs(pct) < 8.0:
                    continue
                marker = str(imp.get("biomarker_name") or "").strip()
                if not marker:
                    continue
                dedupe_k = (def_id_set, marker.lower())
                if dedupe_k in seen_def_marker:
                    continue
                seen_def_marker.add(dedupe_k)

                unit = str(imp.get("unit") or "")
                u_sp = f" {unit}" if unit else ""
                pol = _biomarker_polarity(marker)
                direction = 1 if delta > 0 else -1
                raw_tone = _tone_for_outcome(pol, direction)

                range_status, range_label, range_prose = _assess_lab_range(
                    on_v,
                    on_pt.get("flag"),
                    _safe_float(on_pt.get("range_low")),
                    _safe_float(on_pt.get("range_high")),
                    on_pt.get("range_comparator"),
                    unit,
                )
                # Avoid alarming red tone when an adverse-direction % shift stays comfortably
                # inside the lab's normal reference range (e.g. GGT 15 -> 21 U/L, ref <= 60).
                if raw_tone == "bad" and range_status == "in_range":
                    tone = "neutral"
                else:
                    tone = raw_tone

                fid = f"labs:ing:{ck}->{marker.lower()}" if is_merged else f"labs:supp:{primary_sid}->{marker.lower()}"
                n_pts = len(imp.get("data_points") or [])
                conf = "likely" if (n_pts >= 4 and abs(pct) >= 15.0) else "preliminary"
                sign = "+" if pct > 0 else "−"
                abs_pct_round = f"{abs(pct):.0f}%"
                verb_past = "rose" if delta > 0 else "dropped"
                before_date_iso = before_pt.get("date") or ""
                on_date_iso = on_pt.get("date") or ""
                before_date_us = _fmt_us_date(before_date_iso) or "baseline"
                on_date_us = _fmt_us_date(on_date_iso) or "on regimen"

                # Clear, plain-English headline incorporating range reassurance/alert when relevant
                if raw_tone == "bad" and range_status == "in_range":
                    headline = f"{marker} {verb_past} {abs_pct_round} while taking {display_name}, though it remains within the normal range"
                elif direction > 0 and range_status == "high":
                    headline = f"{marker} {verb_past} {abs_pct_round} to an elevated level while taking {display_name}"
                elif direction < 0 and range_status == "high":
                    headline = f"{marker} {verb_past} {abs_pct_round} while taking {display_name}, though it remains above range"
                elif direction < 0 and range_status == "low":
                    headline = f"{marker} {verb_past} {abs_pct_round} below the normal range while taking {display_name}"
                elif direction > 0 and range_status == "low":
                    headline = f"{marker} {verb_past} {abs_pct_round} while taking {display_name}, though it remains below range"
                else:
                    headline = f"{marker} {verb_past} {abs_pct_round} while taking {display_name}"

                # Crisp 1-2 sentence summary (for dashboard/compact views)
                if range_status == "in_range" and raw_tone == "bad":
                    range_tail = f" Even after this shift, {_fmt_num(on_v, 1)}{u_sp} sits {range_prose}."
                elif range_status in ("high", "low"):
                    range_tail = f" Your latest reading of {_fmt_num(on_v, 1)}{u_sp} is {range_prose}."
                elif range_status == "in_range":
                    range_tail = f" Your latest reading sits {range_prose}."
                else:
                    range_tail = ""

                summary = (
                    f"{marker} {verb_past} from {_fmt_num(before_v, 1)}{u_sp} ({before_date_us}) "
                    f"before starting {display_name} to {_fmt_num(on_v, 1)}{u_sp} ({on_date_us}) "
                    f"while taking it ({_signed_fmt(delta, unit, 1)}, {sign}{abs(pct):.1f}%).{range_tail}"
                )

                # Multi-paragraph plain-English detail
                change_noun = "increase" if direction > 0 else "drop"
                p1_parts = [
                    f"Your {marker} {verb_past} from {_fmt_num(before_v, 1)}{u_sp} on {before_date_us} "
                    f"(before starting {display_name}) to {_fmt_num(on_v, 1)}{u_sp} on {on_date_us} while taking it — "
                    f"a shift of {_signed_fmt(delta, unit, 1)} ({sign}{abs(pct):.1f}%) across {n_pts} blood draws."
                ]
                if range_status == "in_range" and raw_tone == "bad":
                    p1_parts.append(
                        f"Even after this {change_noun}, {_fmt_num(on_v, 1)}{u_sp} remains {range_prose}, "
                        "so the percentage move alone is not necessarily a sign of trouble."
                    )
                elif range_status == "high" and direction > 0:
                    p1_parts.append(
                        f"Because {_fmt_num(on_v, 1)}{u_sp} is {range_prose}, this upward trend is worth "
                        "reviewing with your clinician alongside the rest of your panel."
                    )
                elif range_status == "high" and direction < 0:
                    p1_parts.append(
                        f"Although moving in the right direction, {_fmt_num(on_v, 1)}{u_sp} remains {range_prose}, "
                        "so reviewing targets with your clinician is still worthwhile."
                    )
                elif range_status == "low" and direction < 0:
                    p1_parts.append(
                        f"Because {_fmt_num(on_v, 1)}{u_sp} is {range_prose}, this drop is worth reviewing "
                        "with your clinician."
                    )
                elif range_status == "low" and direction > 0:
                    p1_parts.append(
                        f"Even with this improvement, {_fmt_num(on_v, 1)}{u_sp} remains {range_prose}, "
                        "so it is worth reviewing dosing and follow-up testing with your clinician."
                    )
                elif range_status == "in_range":
                    p1_parts.append(f"Your latest reading of {_fmt_num(on_v, 1)}{u_sp} sits {range_prose}.")
                else:
                    p1_parts.append(
                        f"No reference range is stored on file for this draw, so check your lab report to see "
                        f"where {_fmt_num(on_v, 1)}{u_sp} sits relative to the lab's normal limits."
                    )
                if merged_products:
                    p1_parts.append(
                        f"This timeline combines continuous use across {', '.join(merged_products)} "
                        f"as one {display_name} regimen."
                    )
                paragraphs = [" ".join(p1_parts)]

                what_it_is, typical_drivers = _biomarker_explainer(marker)
                if what_it_is:
                    paragraphs.append(what_it_is)

                plausibility = _supplement_plausibility(ck, marker, direction)
                p3_parts: list[str] = []
                if plausibility:
                    p3_parts.append(plausibility)
                if typical_drivers:
                    p3_parts.append(typical_drivers)
                if not p3_parts:
                    p3_parts.append(
                        "Before-and-after lab shifts for one person are observational and can reflect the "
                        "supplement, normal biological variation, or concurrent diet, training, alcohol, or medication changes."
                    )
                paragraphs.append(" ".join(p3_parts))
                detail = "\n\n".join(paragraphs)

                links_list = [
                    {"label": str(d["name"]), "path": f"/supplements/{int(d['id'])}"}
                    for d in ordered_defs[:3]
                ]
                links_list.append({"label": marker, "path": _biomarker_url(marker)})

                findings.append({
                    "id": fid,
                    "key": finding_key(fid),
                    "category": "labs_longitudinal",
                    "headline": headline,
                    "summary": summary,
                    "detail": detail,
                    "technical_label": technical_label,
                    "range_status": range_status,
                    "range_label": range_label,
                    "merged_products": merged_products,
                    "exposure": f"{display_name} ({kind_label})",
                    "outcome": marker,
                    "effect_label": f"{sign}{abs(pct):.0f}% ({_signed_fmt(delta, unit, 1)})",
                    "effect_value": round(pct, 1),
                    "effect_unit": "%",
                    "effect_strength": round(min(1.0, abs(pct) / 50.0), 3),
                    "direction": "positive" if direction > 0 else "negative",
                    "direction_sign": direction,
                    "tone": tone,
                    "confidence": conf,
                    "method": "period_delta",
                    "sample_size": n_pts,
                    "p_value": None,
                    "p_adjusted": None,
                    "stability": "consistent" if n_pts >= 4 else "insufficient_split",
                    "window_label": "Before vs. on regimen",
                    "lag_label": "Longitudinal labs",
                    "qualifiers": [],
                    "comparison": {
                        "kind": "groups",
                        "group_a_label": f"Before ({before_date_us})",
                        "group_a_value": round(before_v, 2),
                        "group_a_n": 1,
                        "group_b_label": f"On {display_name} ({on_date_us})",
                        "group_b_value": round(on_v, 2),
                        "group_b_n": 1,
                        "unit": unit,
                    },
                    "links": _dedupe_links(links_list),
                    "caveat": "Observational N=1 before-and-after comparison; concurrent diet, alcohol, training, or medication changes can also move labs.",
                    "_event_date": on_date_iso or None,
                })

    # 2. 45-day pre-draw exposure blocks vs. longitudinal biomarker series & PhenoAge
    draw_dates: set[str] = set()
    for t in resolved_trends:
        for pt in _trend_points(t):
            if pt.get("date") and pt.get("value") is not None:
                draw_dates.add(str(pt["date"])[:10])
    if preloaded_pheno_rows is not None:
        pheno_rows = preloaded_pheno_rows
    else:
        pheno_rows = _safe_query(
            conn,
            """
            SELECT as_of_date::text AS d, phenoage, delta
            FROM phenoage_results
            WHERE user_id = ?
            ORDER BY as_of_date ASC
            """,
            [user_id],
            "corr_phenoage",
        )
    for r in pheno_rows:
        draw_dates.add(str(r["d"])[:10])

    if len(draw_dates) < MIN_LAB_DRAWS:
        return findings

    if preloaded_hist is not None:
        hist = preloaded_hist
    else:
        min_draw = min(draw_dates)
        hist_cutoff = _shift_day(min_draw, -50)

        hist = defaultdict(dict)
        for r in _safe_query(
            conn,
            "SELECT substr(date, 1, 10) AS d, AVG(weight) AS v FROM withings_measurements "
            "WHERE user_id = ? AND date >= ? AND weight IS NOT NULL AND weight > 20 "
            "AND COALESCE(is_outlier, FALSE) = FALSE GROUP BY substr(date, 1, 10)",
            [user_id, hist_cutoff], "hist_weight",
        ):
            if (v := _safe_float(r["v"])) is not None:
                hist["weight"][str(r["d"])[:10]] = v

        for r in _safe_query(
            conn,
            "SELECT log_date::text AS d, SUM(COALESCE(alcohol_drinks, 0) * COALESCE(servings, 1)) AS v FROM food_log "
            "WHERE user_id = ? AND log_date >= ?::date GROUP BY log_date "
            "HAVING SUM(COALESCE(calories, 0) * COALESCE(servings, 1)) >= 100",
            [user_id, hist_cutoff], "hist_alcohol",
        ):
            if (v := _safe_float(r["v"])) is not None:
                hist["alcohol"][str(r["d"])[:10]] = v

        hist_mw, hist_mw_ok = _safe_query_status(
            conn,
            "SELECT start_time::date::text AS d, COUNT(*) AS v FROM manual_workouts "
            "WHERE user_id = ? AND COALESCE(status, '') <> 'planned' "
            "AND COALESCE(activity_type, 'strength_training') = 'strength_training' "
            "AND start_time >= ?::date GROUP BY start_time::date",
            [user_id, hist_cutoff], "hist_strength_typed",
        )
        if not hist_mw_ok:
            hist_mw = _safe_query(
                conn,
                "SELECT start_time::date::text AS d, COUNT(*) AS v FROM manual_workouts "
                "WHERE user_id = ? AND COALESCE(status, '') <> 'planned' AND start_time >= ?::date "
                "GROUP BY start_time::date",
                [user_id, hist_cutoff], "hist_strength_basic",
            )
        for r in hist_mw:
            if (v := _safe_float(r["v"])) is not None:
                hist["strength"][str(r["d"])[:10]] = v

        for r in _safe_query(
            conn,
            "SELECT day::text AS d, MAX(total_sleep_duration) / 3600.0 AS v FROM oura_sleep_sessions "
            "WHERE user_id = ? AND type = 'long_sleep' AND day >= ? AND total_sleep_duration > 0 GROUP BY day",
            [user_id, hist_cutoff], "hist_sleep",
        ):
            if (v := _safe_float(r["v"])) is not None:
                hist["sleep"][str(r["d"])[:10]] = v

        for r in _safe_query(
            conn,
            "SELECT day::text AS d, AVG(steps) AS v FROM oura_daily_activity "
            "WHERE user_id = ? AND day >= ? AND steps IS NOT NULL GROUP BY day",
            [user_id, hist_cutoff], "hist_steps",
        ):
            if (v := _safe_float(r["v"])) is not None:
                hist["steps"][str(r["d"])[:10]] = v

    def _window_agg(stream_name: str, draw_day: str) -> Optional[float]:
        series = hist.get(stream_name)
        if not series:
            return None
        start_d = _shift_day(draw_day, -45)
        vals = [v for d, v in series.items() if start_d <= d < draw_day]
        if stream_name == "strength":
            earliest = min(series.keys())
            if draw_day < _shift_day(earliest, 30):
                return None
            return float(sum(vals))
        if len(vals) < 5:
            return None
        return sum(vals) / len(vals)

    block_evaluated: list[dict[str, Any]] = []
    trend_list = [
        t for t in resolved_trends
        if len([p for p in _trend_points(t) if p.get("value") is not None]) >= MIN_LAB_DRAWS
    ]

    for hyp in _LAB_EXPOSURE_HYPOTHESES:
        stream = hyp["stream"]
        if not hist.get(stream):
            continue
        matched_series: list[tuple[str, str, int, list[tuple[str, float]], str]] = []
        for t in trend_list:
            bname = str(t.get("biomarker_name") or t.get("name") or "").strip()
            bl = bname.lower()
            if any(bl == m or _word_boundary_match(m, bl) for m in hyp["biomarkers"]):
                pts = [
                    (str(p["date"])[:10], float(p["value"]))
                    for p in _trend_points(t)
                    if p.get("date") and _safe_float(p.get("value")) is not None
                ]
                matched_series.append((bname, str(t.get("unit") or ""), _biomarker_polarity(bname), pts, _biomarker_url(bname)))

        if stream in ("weight", "sleep", "strength", "steps") and len(pheno_rows) >= MIN_LAB_DRAWS:
            p_pts = [
                (str(r["d"])[:10], float(r["delta"]))
                for r in pheno_rows
                if _safe_float(r["delta"]) is not None
            ]
            matched_series.append(("Biological age delta", "yrs", -1, p_pts, "/biological-age"))

        for outcome_name, unit, pol, pts, out_path in matched_series:
            paired: list[tuple[str, float, float]] = []
            for d, y in pts:
                x = _window_agg(stream, d)
                if x is not None:
                    paired.append((d, x, y))
            if len(paired) < MIN_LAB_DRAWS:
                continue
            sp = spearman_corr([p[1] for p in paired], [p[2] for p in paired])
            if not sp:
                continue
            r = sp["r"]
            fid = f"labs:{hyp['slug']}->{outcome_name.lower()}"
            direction = 1 if r > 0 else -1
            tone = _tone_for_outcome(pol, direction)
            verb = "higher" if r > 0 else "lower"
            exp_short = hyp["exposure"].split(" (")[0].lower()
            headline = f"Higher {exp_short} tracks {verb} {outcome_name}"
            summary = (
                f"Across {len(paired)} blood draws, your 45-day pre-draw {exp_short} "
                f"tracked {verb} {outcome_name} (Spearman r = {r:+.2f}, n={len(paired)} draws)."
            )
            what_it_is, typical_drivers = _biomarker_explainer(outcome_name)
            detail_parts = [summary]
            if what_it_is:
                detail_parts.append(what_it_is)
            if typical_drivers:
                detail_parts.append(typical_drivers)
            block_evaluated.append({
                "id": fid,
                "key": finding_key(fid),
                "category": "labs_longitudinal",
                "headline": headline,
                "summary": summary,
                "detail": "\n\n".join(detail_parts) if len(detail_parts) > 1 else None,
                "exposure": hyp["exposure"],
                "outcome": outcome_name,
                "effect_label": f"r = {r:+.2f} ({len(paired)} draws)",
                "effect_value": round(r, 3),
                "effect_unit": "r",
                "effect_strength": round(abs(r), 3),
                "direction": "positive" if r > 0 else "negative",
                "direction_sign": direction,
                "tone": tone,
                "method": "spearman",
                "sample_size": len(paired),
                "p_value": round(sp["p"], 6),
                "stability": "insufficient_split",
                "window_label": "45-day pre-draw windows",
                "lag_label": "Across blood draws",
                "qualifiers": [],
                "comparison": {
                    "kind": "scatter",
                    "x_label": hyp["exposure"].split(" (")[0],
                    "x_unit": hyp["unit"],
                    "y_label": outcome_name,
                    "y_unit": unit,
                    "r": round(r, 2),
                    "points": [{"date": d, "x": round(x, 2), "y": round(y, 2)} for d, x, y in paired],
                },
                "links": _dedupe_links([
                    {"label": hyp["source_label"], "path": hyp["source_path"]},
                    {"label": outcome_name, "path": out_path},
                ]),
                "caveat": f"Based on {len(paired)} blood draws; small longitudinal series can be confounded by concurrent changes.",
                "_event_date": max((d for d, _, _ in paired), default=None),
            })

    if block_evaluated:
        # BH-FDR across ALL evaluated longitudinal lab pairs before filtering on |r| or q
        q_vals = benjamini_hochberg([c["p_value"] for c in block_evaluated])
        for item, q in zip(block_evaluated, q_vals):
            item["p_adjusted"] = round(q, 5)
            item["confidence"] = (
                "likely" if (item["sample_size"] >= 6 and q <= 0.10 and item["effect_strength"] >= 0.75)
                else "preliminary"
            )
            if item["effect_strength"] >= 0.65 and q <= FDR_ALPHA_LABS and item["p_value"] <= 0.10:
                findings.append(item)

    return findings


# ─── Genetics × Labs & Behavior (strictly APOE-gated & clinically verified) ──

# GRCh38 coordinates and forward-strand alleles verified against dbSNP, PharmVar,
# and backend/data/prior_phenotype_map.json.
_LOCI_CATALOG: dict[str, tuple[str, int, str, str]] = {
    # rsid -> (chrom, pos, grch38_ref, grch38_alt)
    "rs887829": ("chr2", 233759924, "C", "T"),   # UGT1A1*28/*80 tag (recessive T/T)
    "rs6742078": ("chr2", 233763993, "G", "T"),  # UGT1A1 tag (recessive T/T)
    "rs1800562": ("chr6", 26092913, "G", "A"),   # HFE C282Y (recessive A/A or C282Y/H63D)
    "rs1799945": ("chr6", 26090951, "C", "G"),   # HFE H63D (palindromic C/G; compound het with C282Y only)
    "rs10455872": ("chr6", 160589086, "A", "G"), # LPA (additive/dominant G)
    "rs3798220": ("chr6", 160540105, "T", "C"),  # LPA (additive/dominant C)
    "rs1801133": ("chr1", 11796321, "G", "A"),   # MTHFR C677T (minus-strand gene; GRCh38 G>A; recessive A/A)
    "rs2282679": ("chr4", 71742666, "T", "G"),   # GC vitamin D binding protein (recessive G/G)
    "rs762551": ("chr15", 74749576, "C", "A"),   # CYP1A2*1F (GRCh38 REF=C slower-inducible, ALT=A faster-inducible)
}

_NON_DIAGNOSTIC_CAVEAT = "Genetic findings are not clinical diagnoses; confirm actionable results with a clinician."

# Curated non-APOE rules aligned with backend/data/prior_phenotype_map.json
_CURATED_GENE_RULES: list[dict[str, Any]] = [
    {
        "id": "gen:ugt1a1->bilirubin",
        "gene": "UGT1A1",
        "rsids": ("rs887829", "rs6742078"),
        "risk_alleles": {"rs887829": "T", "rs6742078": "T"},
        # Autosomal recessive Gilbert's pattern: 2 copies OR PharmCAT Poor Metabolizer
        "combos": ({"rs887829": 2}, {"rs6742078": 2}),
        "pharmcat_gene": "UGT1A1",
        "pharmcat_match": ("poor metabolizer",),
        "biomarkers": ("total bilirubin", "bilirubin"),
        "title_metric": "Total Bilirubin",
        "path": "/dna/gene/UGT1A1",
        "mode": "explains_high_gilbert",
        "explains_copy": (
            "Biallelic reduced UGT1A1 activity (Gilbert's pattern) commonly explains mild, benign "
            "unconjugated bilirubin elevation when liver transaminases (ALT/AST/GGT) are normal."
        ),
        "in_range_label": "In range",
        "in_range_tone": "neutral",
        "in_range_copy": "Biallelic UGT1A1 variant is present, while recent total bilirubin sits within the reference range.",
        "extra_caveat": "Consistent with Gilbert's only when elevation is mild, predominantly unconjugated, and ALT/AST/GGT are normal; confirm with a clinician.",
    },
    {
        "id": "gen:hfe->ferritin",
        "gene": "HFE",
        "rsids": ("rs1800562", "rs1799945"),
        "risk_alleles": {"rs1800562": "A", "rs1799945": "G"},
        # Autosomal recessive: C282Y/C282Y OR C282Y/H63D compound heterozygote ONLY
        "combos": ({"rs1800562": 2}, {"rs1800562": 1, "rs1799945": 1}),
        "biomarkers": ("ferritin", "transferrin saturation"),
        "check_all_biomarkers": True,
        "title_metric": "Ferritin & Transferrin Saturation",
        "path": "/dna/gene/HFE",
        "mode": "risk_high",
        "explains_copy": (
            "This HFE genotype increases risk of progressive iron loading alongside elevated iron markers "
            "(alcohol can amplify iron accumulation); discuss monitoring with a clinician."
        ),
        "in_range_label": "In range so far · monitor",
        "in_range_tone": "neutral",
        "in_range_copy": (
            "This HFE genotype is present while current iron markers sit in range. Because iron loading "
            "can develop gradually with age, periodic ferritin and transferrin saturation checks remain useful."
        ),
    },
    {
        "id": "gen:lpa->lpa",
        "gene": "LPA",
        "rsids": ("rs10455872", "rs3798220"),
        "risk_alleles": {"rs10455872": "G", "rs3798220": "C"},
        "combos": ({"rs10455872": 1}, {"rs3798220": 1}),
        "biomarkers": ("lipoprotein(a)", "lp(a)"),
        "title_metric": "Lipoprotein(a)",
        "path": "/dna/gene/LPA",
        "mode": "risk_high",
        "explains_copy": (
            "LPA variants directly drive genetically elevated Lipoprotein(a), which is largely independent "
            "of diet and lifestyle."
        ),
        "in_range_label": "In range",
        "in_range_tone": "good",
        "in_range_copy": "LPA risk allele is present, while measured Lipoprotein(a) is currently within the reference range.",
    },
    {
        "id": "gen:mthfr->homocysteine",
        "gene": "MTHFR",
        "rsids": ("rs1801133",),
        "risk_alleles": {"rs1801133": "A"},
        # Homozygous C677T (A/A on GRCh38 + strand) ONLY
        "combos": ({"rs1801133": 2},),
        "biomarkers": ("homocysteine",),
        "title_metric": "Homocysteine",
        "path": "/dna/gene/MTHFR",
        "mode": "risk_high",
        "explains_copy": (
            "Homozygous MTHFR C677T reduces enzyme activity and can raise homocysteine when folate or B12 "
            "status is marginal."
        ),
        "in_range_label": "In range",
        "in_range_tone": "good",
        "in_range_copy": (
            "Homozygous MTHFR C677T is present, while measured homocysteine sits within the reference range — "
            "consistent with adequate folate and B12 status."
        ),
    },
    {
        "id": "gen:gc->vitamin_d",
        "gene": "GC",
        "rsids": ("rs2282679",),
        "risk_alleles": {"rs2282679": "G"},
        # Homozygous G/G ONLY (aligned with prior_phenotype_map.json)
        "combos": ({"rs2282679": 2},),
        "biomarkers": ("25-oh vitamin d", "25-hydroxyvitamin d", "vitamin d"),
        "title_metric": "25-OH Vitamin D",
        "path": "/dna/gene/GC",
        "mode": "risk_low",
        "explains_copy": (
            "Homozygous GC rs2282679 G/G is associated with lower circulating 25-OH Vitamin D binding "
            "capacity and often requires higher intake or sun exposure to stay in range."
        ),
        "in_range_label": "In range",
        "in_range_tone": "good",
        "in_range_copy": "Homozygous GC rs2282679 G/G is present, while measured 25-OH Vitamin D is currently in range.",
    },
    {
        "id": "gen:cyp1a2->caffeine_sleep",
        "gene": "CYP1A2",
        "rsids": ("rs762551",),
        "risk_alleles": {"rs762551": "C"},
        "biomarkers": (),
        "title_metric": "Caffeine & Sleep",
        "path": "/dna/gene/CYP1A2",
        "mode": "caffeine_behavior",
        "explains_copy": (
            "Carrying the C allele at CYP1A2 rs762551 is associated with lower enzyme inducibility and slower "
            "caffeine clearance, which can prolong evening adenosine blockade and affect sleep or nocturnal HRV."
        ),
        "silent_copy": (
            "CYP1A2 rs762551 A/A is associated with faster-inducible caffeine metabolism; check your measured "
            "caffeine-to-sleep data to verify personal tolerance."
        ),
        "extra_caveat": "rs762551 reflects CYP1A2 inducibility and does not capture all CYP1A2 alleles.",
    },
]

# Calibrated PRS trait keywords -> phenotype reconciliation.
# `direction_mode`:
#   - "risk_high": high PRS (>=90th) predicts elevated/adverse biomarker or BP
#   - "quant_higher_is_better": high PRS (>=90th) predicts HIGHER serum level (e.g. 25-OH Vitamin D);
#                               low PRS (<=10th) predicts lower serum level
#   - "context_only": show as neutral context without implying expressed disease
_PRS_TO_PHENOTYPE: list[dict[str, Any]] = [
    {
        "keywords": ("coronary artery", "coronary heart", "myocardial infarction"),
        "label": "ApoB / LDL",
        "biomarkers": ("apolipoprotein b", "apob", "ldl cholesterol"),
        "path": "/blood",
        "direction_mode": "risk_high",
        "non_reassuring_in_range": True,  # CAD risk acts beyond ApoB/LDL alone
    },
    {
        "keywords": ("ldl cholesterol", "apolipoprotein b"),
        "label": "ApoB / LDL",
        "biomarkers": ("apolipoprotein b", "apob", "ldl cholesterol"),
        "path": "/blood",
        "direction_mode": "risk_high",
        "non_reassuring_in_range": False,
    },
    {
        "keywords": ("triglyceride",),
        "label": "Triglycerides",
        "biomarkers": ("triglycerides",),
        "path": "/blood",
        "direction_mode": "risk_high",
        "non_reassuring_in_range": False,
    },
    {
        "keywords": ("type 2 diabetes", "glycated hemoglobin", "hba1c", "fasting glucose"),
        "label": "HbA1c / Glucose",
        "biomarkers": ("hba1c", "fasting glucose", "glucose"),
        "path": "/blood",
        "direction_mode": "risk_high",
        "non_reassuring_in_range": False,
    },
    {
        "keywords": ("hypertension", "systolic blood pressure", "diastolic blood pressure"),
        "label": "Blood Pressure",
        "biomarkers": (),
        "path": "/oura",
        "direction_mode": "risk_high",
        "non_reassuring_in_range": False,
    },
    {
        "keywords": ("uric acid", "urate", "gout"),
        "label": "Uric Acid",
        "biomarkers": ("uric acid", "urate"),
        "path": "/blood",
        "direction_mode": "risk_high",
        "non_reassuring_in_range": False,
    },
    {
        "keywords": ("vitamin d", "25-hydroxyvitamin d"),
        "label": "25-OH Vitamin D",
        "biomarkers": ("25-oh vitamin d", "25-hydroxyvitamin d", "vitamin d"),
        "path": "/blood",
        "direction_mode": "quant_higher_is_better",
        "non_reassuring_in_range": False,
    },
    {
        "keywords": ("body mass index", "obesity"),
        "label": "Body Weight",
        "biomarkers": (),
        "path": "/scales",
        "direction_mode": "context_only",
        "non_reassuring_in_range": False,
    },
]


def _decode_alleles(ref: Optional[str], alt: Optional[str], gt: Optional[str]) -> Optional[tuple[str, str]]:
    """Decode a valid diploid call into uppercase allele letters (a1, a2), or None for no-calls."""
    if not gt:
        return None
    s = str(gt).strip()
    if not s or "." in s:
        return None
    sep = "/" if "/" in s else ("|" if "|" in s else None)
    if not sep:
        return None
    parts = [p.strip() for p in s.split(sep)]
    if len(parts) != 2:
        return None
    if all(p.isdigit() for p in parts):
        if not ref:
            return None
        alts = [a.strip().upper() for a in str(alt or "").split(",") if a.strip() and a.strip() != "."]
        alleles: list[str] = []
        for p in parts:
            idx = int(p)
            if idx == 0:
                alleles.append(ref.strip().upper())
            elif 1 <= idx <= len(alts):
                alleles.append(alts[idx - 1])
            else:
                return None
        return alleles[0], alleles[1]
    if all(re.fullmatch(r"[ACGT]+", p.upper()) for p in parts):
        return parts[0].upper(), parts[1].upper()
    return None


def _allele_dosage(alleles: Optional[tuple[str, str]], target_allele: str) -> int:
    if not alleles:
        return 0
    t = target_allele.upper()
    return sum(1 for a in alleles if a == t)


def _load_curated_site_calls(
    conn,
    user_id: Any,
    *,
    is_apoe_hidden: bool,
) -> dict[str, dict[str, Any]]:
    """Load validated GRCh38 site calls for curated loci using `site_calls.site_calls`
    with safe fallback for minimal SQLite schemas, applying call-quality and strand checks."""
    rsids_to_check = [
        rs for rs in _LOCI_CATALOG
        if not (is_apoe_hidden and DISC.is_apoe_site(rsid=rs, chrom=_LOCI_CATALOG[rs][0], pos=_LOCI_CATALOG[rs][1]))
    ]
    loci = [(_LOCI_CATALOG[rs][0], _LOCI_CATALOG[rs][1]) for rs in rsids_to_check]
    locus_to_rsid = {(_LOCI_CATALOG[rs][0], _LOCI_CATALOG[rs][1]): rs for rs in rsids_to_check}

    raw_by_locus: dict[tuple[str, int], dict[str, Any]] = {}

    # Try canonical site_calls first (handles array vs WGS, user_locus_depth hom_ref, call_quality, strand_ambiguous)
    used_site_calls = False
    raw_pg = _raw_pg_conn(conn)
    if not _is_autocommit(conn) and raw_pg is not None and not _pg_schema_ready(conn):
        sp = "corr_site_calls"
        try:
            from .site_calls import site_calls as fetch_site_calls
            conn.execute(f"SAVEPOINT {sp}")
            sc = fetch_site_calls(conn, user_id, loci)
            conn.execute(f"RELEASE SAVEPOINT {sp}")
            raw_by_locus = sc
            used_site_calls = True
        except Exception:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                conn.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception:
                pass
    else:
        try:
            from .site_calls import site_calls as fetch_site_calls
            raw_by_locus = fetch_site_calls(conn, user_id, loci)
            used_site_calls = True
        except Exception:
            pass

    # Fallback for minimal schemas (e.g., unit tests without genome_sources / user_locus_depth)
    if not used_site_calls:
        placeholders = ", ".join(["?"] * len(rsids_to_check))
        rows, var_ok = _safe_query_status(
            conn,
            f"""
            SELECT rsid, chrom, pos, ref, alt, genotype, depth,
                   genotype_quality, call_confidence, call_origin, allele_balance, strand_ambiguous
            FROM variants
            WHERE user_id = ? AND rsid IN ({placeholders})
            """,
            [user_id, *rsids_to_check],
            "corr_variants_full",
        )
        if not var_ok:
            rows = _safe_query(
                conn,
                f"""
                SELECT rsid, chrom, pos, ref, alt, genotype, depth
                FROM variants
                WHERE user_id = ? AND rsid IN ({placeholders})
                """,
                [user_id, *rsids_to_check],
                "corr_variants_min",
            )
        by_rsid_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            rd = dict(r)
            if is_apoe_hidden and DISC.row_is_apoe(rd):
                continue
            rs = str(rd.get("rsid") or "").lower()
            if rs in _LOCI_CATALOG:
                by_rsid_rows[rs].append(rd)
        for rs, rlist in by_rsid_rows.items():
            # Pick best row (preferring non-nocall, higher depth)
            rlist.sort(key=lambda x: (0 if "." in str(x.get("genotype") or ".") else 1, x.get("depth") or 0), reverse=True)
            rd = rlist[0]
            chrom, pos, exp_ref, exp_alt = _LOCI_CATALOG[rs]
            gt = rd.get("genotype")
            if not gt or "." in str(gt):
                raw_by_locus[(chrom, pos)] = {"status": "no_call", "genotype": gt}
                continue
            status = "hom_ref" if str(gt) in ("0/0", "0|0") else "variant"
            cq = assess_call_quality(rd)
            raw_by_locus[(chrom, pos)] = {
                "status": status,
                "genotype": gt,
                "ref": rd.get("ref") or exp_ref,
                "alt": rd.get("alt") or exp_alt,
                "depth": rd.get("depth"),
                "strand_ambiguous": bool(rd.get("strand_ambiguous")),
                "call_quality": cq,
                "assay": "wgs",
            }

    resolved: dict[str, dict[str, Any]] = {}
    for locus, call in raw_by_locus.items():
        rs = locus_to_rsid.get(locus)
        if not rs or not isinstance(call, dict):
            continue
        status = call.get("status")
        if status not in ("variant", "hom_ref"):
            continue  # Never promote no_call, not_determined, not_assayed, or withheld
        if call.get("strand_ambiguous"):
            continue  # Never promote strand-ambiguous palindromic chip calls (e.g. HFE H63D C/G)
        if call.get("withheld"):
            continue
        cq = call.get("call_quality") or {}
        grade = str(cq.get("grade") or "").lower()
        if grade == "excluded" or cq.get("excluded"):
            continue  # DP < 10, GQ < 20, low confidence, or imputed

        _chrom, _pos, exp_ref, exp_alt = _LOCI_CATALOG[rs]
        if status == "hom_ref":
            alleles: Optional[tuple[str, str]] = (exp_ref, exp_ref)
        else:
            alleles = _decode_alleles(call.get("ref") or exp_ref, call.get("alt") or exp_alt, call.get("genotype"))
            if not alleles:
                continue

        resolved[rs] = {
            "rsid": rs,
            "status": status,
            "alleles": alleles,
            "letters": f"{alleles[0]}/{alleles[1]}",
            "assay": call.get("assay") or "wgs",
            "demoted": bool(grade == "demoted" or cq.get("demoted")),
            "quality_reasons": list(cq.get("flags") or cq.get("reasons") or []),
            "depth": call.get("depth"),
        }
    return resolved


def _latest_biomarker(trends: list[dict[str, Any]], aliases: tuple[str, ...]) -> Optional[dict[str, Any]]:
    """Return latest reading for the highest-priority matching alias (skips unresolved series)."""
    for alias in aliases:
        for t in trends:
            if t.get("unresolved"):
                continue
            bname = str(t.get("biomarker_name") or t.get("name") or "").strip()
            if not (bname.lower() == alias.lower() or _word_boundary_match(alias, bname)):
                continue
            pts = [p for p in _trend_points(t) if _safe_float(p.get("value")) is not None]
            if not pts:
                continue
            pts.sort(key=lambda p: str(p.get("date") or ""))
            latest = pts[-1]
            rl = _safe_float(latest.get("range_low"))
            if rl is None:
                rl = _safe_float(latest.get("ref_low"))
            if rl is None:
                rl = _safe_float(t.get("range_low"))
            if rl is None:
                rl = _safe_float(t.get("ref_low"))
            rh = _safe_float(latest.get("range_high"))
            if rh is None:
                rh = _safe_float(latest.get("ref_high"))
            if rh is None:
                rh = _safe_float(t.get("range_high"))
            if rh is None:
                rh = _safe_float(t.get("ref_high"))
            return {
                "name": bname,
                "value": float(latest["value"]),
                "unit": str(t.get("unit") or ""),
                "date": str(latest.get("date") or "")[:10],
                "flag": str(latest.get("flag") or "").upper(),
                "ref_low": rl,
                "ref_high": rh,
                "range_comparator": latest.get("range_comparator") or t.get("range_comparator"),
                "n_draws": len(pts),
            }
    return None


def _all_matching_biomarkers(trends: list[dict[str, Any]], aliases: tuple[str, ...]) -> list[dict[str, Any]]:
    """Return latest reading for each distinct matching alias (for multi-analyte rules like HFE)."""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for alias in aliases:
        lab = _latest_biomarker(trends, (alias,))
        if lab and lab["name"].lower() not in seen:
            seen.add(lab["name"].lower())
            found.append(lab)
    return found


def _lab_status(lab: dict[str, Any], check_high: bool) -> Optional[bool]:
    """Return True if abnormal in checked direction, False if verified in-range, None if no range/flag."""
    flag = lab["flag"]
    if check_high:
        if flag in ("H", "HIGH", "HH"):
            return True
        if lab["ref_high"] is not None:
            return lab["value"] > lab["ref_high"]
        if flag in ("N", "NORMAL"):
            return False
        return None
    if flag in ("L", "LOW", "LL"):
        return True
    if lab["ref_low"] is not None:
        return lab["value"] < lab["ref_low"]
    if flag in ("N", "NORMAL"):
        return False
    return None


def _join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return names[0] if names else ""
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _build_gene_lab_copy(
    *,
    gene: str,
    call_desc: str,
    primary_lab: dict[str, Any],
    val_str: str,
    us_date: str,
    range_status: str,
    range_prose: str,
    state: str,  # "abnormal" | "gilbert_liver_warn" | "gilbert_marked_warn" | "gilbert_explains" | "in_range" | "no_range"
    elevated_liver_names: Optional[list[str]] = None,
    verified_normal_livers: Optional[list[str]] = None,
    elevated_direct_bili: bool = False,
) -> tuple[str, str, str]:
    """Return (headline, summary, detail) in warm, clinically accurate plain English."""
    lab_name = primary_lab["name"]
    what_it_is, _drivers = _biomarker_explainer(lab_name)

    if gene == "UGT1A1":
        if state == "gilbert_liver_warn":
            elev_enzymes = list(elevated_liver_names or [])
            if elev_enzymes and elevated_direct_bili:
                elev_str = _join_names(elev_enzymes + ["direct bilirubin"])
                headline = "UGT1A1 & bilirubin: check alongside your elevated liver markers"
            elif elevated_direct_bili:
                elev_str = "direct (conjugated) bilirubin"
                headline = "UGT1A1 & bilirubin: elevated direct bilirubin needs clinician review"
            else:
                elev_list = elev_enzymes or ["a liver enzyme"]
                elev_str = _join_names(elev_list)
                plural = "enzymes" if len(elev_list) > 1 else "enzyme"
                headline = f"UGT1A1 & bilirubin: check alongside your elevated liver {plural}"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}). While your UGT1A1 genotype can cause mild "
                f"unconjugated bilirubin elevation, {elev_str} is also elevated — discuss the full liver panel with a clinician."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). You carry a "
                    f"reduced-activity UGT1A1 genotype ({call_desc}), which is commonly linked to Gilbert's pattern — "
                    "a benign, inherited tendency toward mild unconjugated (indirect) bilirubin elevation."
                ),
                (
                    f"However, Gilbert's only accounts for isolated unconjugated bilirubin elevation when the rest of "
                    f"your liver panel is normal. Your record also shows elevated {elev_str}, which UGT1A1 does not explain."
                ),
                (
                    "Review your full liver panel (including fractionated direct/indirect bilirubin alongside ALT, AST, "
                    "GGT, and ALP) with a clinician rather than assuming Gilbert's syndrome."
                ),
            ])
            return headline, summary, detail

        if state == "gilbert_marked_warn":
            headline = "UGT1A1 & bilirubin: markedly elevated bilirubin needs clinician review"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}, {range_prose}) — higher than the mild "
                "elevation typical of Gilbert's pattern. Review promptly with a clinician."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). Although you carry a "
                    f"reduced-activity UGT1A1 genotype ({call_desc}), Gilbert's pattern typically causes only mild "
                    "unconjugated bilirubin elevation."
                ),
                (
                    "A bilirubin reading more than 2.5 times the upper reference limit should not be attributed to "
                    "UGT1A1 alone, as other liver, bile-duct, or red-blood-cell causes can push bilirubin higher."
                ),
                (
                    "Discuss this result promptly with a clinician alongside a complete liver panel (ALT, AST, GGT, "
                    "ALP, and fractionated direct vs. indirect bilirubin)."
                ),
            ])
            return headline, summary, detail

        if state == "gilbert_explains":
            norm_livers = list(verified_normal_livers or [])
            headline = "UGT1A1 variant may explain your elevated bilirubin"
            if norm_livers:
                norm_str = _join_names(norm_livers)
                verb_be = "are" if len(norm_livers) > 1 else "is"
                summary = (
                    f"Your latest {lab_name} was {val_str} ({us_date}), while {norm_str} on file {verb_be} within "
                    "range. Your reduced-activity UGT1A1 genotype (Gilbert's pattern) is a plausible benign explanation."
                )
                p3 = (
                    f"Your {norm_str} on record {verb_be} within the reference range, which is consistent with "
                    "Gilbert's pattern. Still, confirm with a clinician — verifying the full liver panel (ALT, AST, "
                    "GGT, ALP) and direct vs. indirect bilirubin fractions — and keep UGT1A1 status in mind for "
                    "certain prescription medications."
                )
            else:
                summary = (
                    f"Your latest {lab_name} was {val_str} ({us_date}). Your reduced-activity UGT1A1 genotype "
                    "(Gilbert's pattern) can explain mild unconjugated bilirubin elevation when the rest of the liver "
                    "panel is normal, though liver enzymes are not on file to confirm."
                )
                p3 = (
                    "Liver enzymes (ALT, AST, GGT, and ALP) with reference ranges are not currently on file to verify "
                    "that the rest of your liver panel is normal. Confirm with a clinician — including ALT, AST, GGT, "
                    "ALP, and fractionated direct vs. indirect bilirubin — rather than assuming Gilbert's from total "
                    "bilirubin alone, and keep UGT1A1 status in mind for certain prescription medications."
                )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). You carry a biallelic "
                    f"reduced-activity UGT1A1 genotype ({call_desc}), commonly known as the Gilbert's pattern."
                ),
                (
                    "UGT1A1 is the liver enzyme that packages bilirubin so your body can clear it. Carrying two "
                    "reduced-function copies slows that clearance modestly, often leading to mild, harmless bumps in "
                    "unconjugated bilirubin — especially after fasting, dehydration, illness, or hard workouts."
                ),
                p3,
            ])
            return headline, summary, detail

        if state == "in_range":
            headline = "UGT1A1 variant on file, while bilirubin sits in the normal range"
            summary = (
                f"You carry a reduced-activity UGT1A1 genotype ({call_desc}), and your latest {lab_name} "
                f"measured {val_str} on {us_date} ({range_prose})."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}), even though your "
                    f"UGT1A1 genotype ({call_desc}) is linked to reduced bilirubin clearance (Gilbert's pattern)."
                ),
                (
                    "Many people with this genotype have normal bilirubin on routine draws and only see mild, temporary "
                    "bumps during fasting, dehydration, illness, or heavy exercise."
                ),
            ])
            return headline, summary, detail

        headline = "UGT1A1 & bilirubin: lab result on file without a reference range"
        summary = f"Latest {lab_name} was {val_str} on {us_date}, with no reference range stored to classify it alongside your UGT1A1 genotype."
        detail = "\n\n".join([
            f"Your latest {lab_name} measured {val_str} on {us_date}, without a reference range stored on file. You carry a reduced-activity UGT1A1 genotype ({call_desc}).",
            "UGT1A1 packages bilirubin for clearance; reduced activity can cause mild, benign unconjugated bilirubin elevation when ALT, AST, and GGT are normal. Check your lab report's reference range and confirm with a clinician.",
        ])
        return headline, summary, detail

    if gene == "HFE":
        if state == "abnormal":
            headline = f"HFE iron-loading variant aligns with elevated {lab_name.lower()}"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}, {range_prose}) alongside an HFE genotype "
                "linked to increased iron absorption — discuss monitoring with a clinician."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}), alongside an HFE "
                    f"genotype ({call_desc}) that increases intestinal iron absorption."
                ),
                (
                    "The HFE gene helps regulate hepcidin, the hormone that signals your gut to slow iron absorption "
                    "once stores are full. With C282Y/C282Y or C282Y/H63D genotypes, excess iron can accumulate slowly "
                    "over years — often appearing first as elevated transferrin saturation before ferritin climbs."
                ),
                (
                    "Discuss a fasting iron panel (ferritin and transferrin saturation) and periodic monitoring with a "
                    "clinician. Avoiding unprescribed iron or high-dose vitamin C supplements and moderating alcohol "
                    "intake are commonly recommended when iron markers run high."
                ),
            ])
            return headline, summary, detail

        if state == "in_range":
            headline = "HFE iron variant on file; iron markers are in range so far"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}, {range_prose}), while you carry an HFE genotype "
                "associated with gradual iron accumulation — periodic monitoring remains useful."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). Your HFE genotype "
                    f"({call_desc}) increases lifetime risk of iron loading, even though current markers are in range."
                ),
                (
                    "Because HFE-related iron accumulation develops gradually over years (and not every carrier develops "
                    "overload), checking fasting ferritin and transferrin saturation periodically with your clinician "
                    "is a practical safeguard."
                ),
            ])
            return headline, summary, detail

        headline = f"HFE iron variant & {lab_name}: lab lacks a reference range"
        summary = f"Latest {lab_name} was {val_str} on {us_date}, with no reference range on file to classify it alongside your HFE genotype."
        detail = "\n\n".join([
            f"Your latest {lab_name} measured {val_str} on {us_date}, without a reference range stored on file, alongside an HFE genotype ({call_desc}) linked to increased iron absorption.",
            "Check your lab report's reference range for both ferritin and transferrin saturation and review periodic iron monitoring with a clinician.",
        ])
        return headline, summary, detail

    if gene == "LPA":
        if state == "abnormal":
            headline = "LPA variant aligns with elevated Lipoprotein(a)"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}, {range_prose}), matching an inherited LPA variant "
                "that directly raises Lipoprotein(a) largely independent of diet."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). You carry an LPA risk "
                    f"allele ({call_desc}) that directly increases hepatic Lipoprotein(a) production."
                ),
                (
                    what_it_is or "Lipoprotein(a) is a sticky, largely inherited cholesterol particle that independently raises cardiovascular risk."
                ),
                (
                    "Because diet and exercise barely move Lp(a), clinicians generally focus on keeping overall "
                    "atherogenic particles (ApoB/LDL), blood pressure, and metabolic health tightly controlled. "
                    "Review your Lp(a) level and cardiovascular risk targets with a clinician."
                ),
            ])
            return headline, summary, detail

        if state == "in_range":
            headline = "LPA variant on file, while measured Lipoprotein(a) is in range"
            summary = (
                f"Even though you carry an LPA risk allele ({call_desc}), your measured {lab_name} of {val_str} "
                f"on {us_date} sits {range_prose}."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). Although your LPA variant "
                    f"({call_desc}) is linked to higher average Lp(a) across populations, your measured blood concentration "
                    "is what governs actual cardiovascular risk."
                ),
                (
                    "Because adult Lp(a) levels stay fairly stable over time, an in-range measurement is reassuring "
                    "context — confirm with your clinician whether any repeat testing is ever needed."
                ),
            ])
            return headline, summary, detail

        headline = "LPA variant & Lipoprotein(a): lab value needs a reference range"
        summary = (
            f"Your latest {lab_name} measured {val_str} on {us_date} alongside an LPA risk allele ({call_desc}), "
            "with no lab reference range stored on file."
        )
        detail = "\n\n".join([
            (
                f"Your latest {lab_name} measured {val_str} on {us_date}, without a reference range stored on file. "
                f"You carry an LPA variant ({call_desc}) associated with higher inherited Lipoprotein(a)."
            ),
            (
                "Lipoprotein(a) is a sticky, largely inherited cholesterol particle that independently contributes to "
                "cardiovascular risk. Check your lab report's threshold (clinicians often evaluate nmol/L vs. mg/dL "
                "cutoffs separately) and review the value with a clinician."
            ),
        ])
        return headline, summary, detail

    if gene == "MTHFR":
        if state == "abnormal":
            headline = "MTHFR C677T variant aligns with elevated homocysteine"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}, {range_prose}) alongside homozygous MTHFR C677T, "
                "which can raise homocysteine when folate or vitamin B12 is marginal."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). You carry two copies "
                    f"of the MTHFR C677T variant ({call_desc}), which reduces enzyme activity in the folate cycle."
                ),
                (
                    what_it_is or "Homocysteine is an amino acid intermediate in cellular methylation that rises when folate or B12 is low."
                ),
                (
                    "In homozygous C677T carriers, homocysteine tends to climb mainly when dietary folate or vitamin B12 "
                    "is running low. Reviewing folate, vitamin B12, and kidney function with a clinician is a practical next step."
                ),
            ])
            return headline, summary, detail

        if state == "in_range":
            headline = "MTHFR C677T variant on file, while homocysteine is in range"
            summary = (
                f"Although you carry homozygous MTHFR C677T ({call_desc}), your latest {lab_name} of {val_str} "
                f"on {us_date} sits {range_prose} — consistent with adequate folate and B12."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). Homozygous MTHFR C677T "
                    f"({call_desc}) lowers enzyme efficiency, which can raise homocysteine if folate or B12 is marginal."
                ),
                (
                    "Having an in-range homocysteine level shows that your current nutrition and B-vitamin status are "
                    "compensating well — the blood measurement matters far more than the genotype label alone."
                ),
            ])
            return headline, summary, detail

        headline = "MTHFR C677T & homocysteine: lab lacks a reference range"
        summary = f"Latest {lab_name} was {val_str} on {us_date}, with no reference range on file alongside homozygous MTHFR C677T."
        detail = "\n\n".join([
            f"Your latest {lab_name} measured {val_str} on {us_date}, without a stored reference range, alongside homozygous MTHFR C677T ({call_desc}).",
            "Check your lab report's reference range for homocysteine (and folate/B12 if available) with a clinician.",
        ])
        return headline, summary, detail

    # GC (Vitamin D binding protein) & generic fallback
    if gene == "GC":
        if state == "abnormal":
            headline = "GC vitamin D variant aligns with low 25-OH Vitamin D"
            summary = (
                f"Your latest {lab_name} was {val_str} ({us_date}, {range_prose}), matching homozygous GC "
                "rs2282679 G/G, which is linked to lower circulating vitamin D levels."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}). You carry two copies "
                    f"of the GC rs2282679 G allele ({call_desc})."
                ),
                (
                    "The GC gene encodes vitamin D binding protein, which transports vitamin D through your bloodstream. "
                    "Carrying G/G is associated with lower baseline 25-OH Vitamin D levels across populations."
                ),
                (
                    "People with this genotype often need steadier sun exposure or supplementation to stay in range — "
                    "confirm an appropriate vitamin D3 dose and retest timing with your clinician."
                ),
            ])
            return headline, summary, detail

        if state == "in_range":
            headline = "GC vitamin D variant on file, while 25-OH Vitamin D is in range"
            summary = (
                f"Despite carrying a GC genotype ({call_desc}) associated with lower vitamin D levels, your latest "
                f"{lab_name} of {val_str} ({us_date}) sits {range_prose}."
            )
            detail = "\n\n".join([
                (
                    f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}), even though homozygous "
                    f"GC rs2282679 G/G ({call_desc}) is linked to lower baseline circulating vitamin D."
                ),
                (
                    "Your current sun exposure or supplementation appears to be maintaining healthy levels — periodic "
                    "seasonal rechecks (especially in late winter) help make sure it stays there."
                ),
            ])
            return headline, summary, detail

    headline = f"{gene} & {lab_name}: lab result on file"
    summary = f"Latest {lab_name} was {val_str} on {us_date} ({range_prose})."
    detail = f"Your latest {lab_name} measured {val_str} on {us_date} ({range_prose}) alongside {gene} ({call_desc})."
    return headline, summary, detail


def _friendly_prs_trait(trait: str, pheno_label: str) -> str:
    tl = (trait or "").strip().lower()
    if "myocardial infarction" in tl:
        return "heart-attack"
    if "coronary" in tl:
        return "coronary artery disease"
    if "apolipoprotein b" in tl or "apob" in tl:
        return "ApoB"
    if "ldl" in tl:
        return "LDL cholesterol"
    if "triglyceride" in tl:
        return "triglycerides"
    if "type 2 diabetes" in tl:
        return "type 2 diabetes"
    if "hba1c" in tl or "glycated hemoglobin" in tl:
        return "HbA1c"
    if "glucose" in tl:
        return "blood glucose"
    if "hypertension" in tl or "blood pressure" in tl:
        return "blood pressure"
    if "uric" in tl or "urate" in tl or "gout" in tl:
        return "uric acid"
    if "vitamin d" in tl or "25-hydroxyvitamin" in tl:
        return "vitamin D"
    if "body mass index" in tl or "obesity" in tl:
        return "body weight"
    return pheno_label.lower()


def _build_prs_copy(
    *,
    trait: str,
    display_id: str,
    pct: float,
    ord_band: str,
    pheno_label: str,
    dmode: str,
    status_tag: str,
    lab: Optional[dict[str, Any]],
    measured_val_str: str,
    measured_date_us: str,
    range_prose: str,
    non_reassuring_in_range: bool,
) -> tuple[str, str, str]:
    """Return warm, scientifically accurate (headline, summary, detail) for a PRS × record finding."""
    friendly = _friendly_prs_trait(trait, pheno_label)
    friendly_cap = friendly[0].upper() + friendly[1:] if friendly else pheno_label
    high_tail = pct >= 90.0
    low_tail = pct <= 10.0
    pct_int = max(1, min(99, int(round(pct))))
    below_pct = max(1, min(99, 100 - pct_int))

    lab_name = lab["name"] if lab else pheno_label
    what_it_is, _drivers = _biomarker_explainer(lab_name)

    # 1. Quantitative Vitamin D PRS (higher percentile = genetically higher 25(OH)D)
    if dmode == "quant_higher_is_better" and lab:
        if status_tag == "Context (no reference range)":
            headline = f"{friendly_cap} genetic score & {lab_name}: lab lacks a reference range"
            summary = (
                f"Your {friendly} polygenic score sits at the {ord_band} percentile, and your latest {lab_name} "
                f"measured {measured_val_str} on {measured_date_us} without a reference range on file."
            )
            detail = "\n\n".join([
                (
                    f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}). "
                    "Unlike disease-risk scores, this quantitative score tracks inherited baseline vitamin D levels — "
                    "a lower percentile reflects a common-variant tendency toward lower blood 25-OH Vitamin D, while a "
                    "higher percentile reflects higher baseline levels."
                ),
                (
                    f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us}, with no reference range "
                    f"stored on file. {what_it_is or ''}"
                ).strip(),
                "Check your lab report's reference range and discuss testing or dosing with a clinician.",
            ])
            return headline, summary, detail

        if status_tag == "Concordant (low)":
            headline = f"Lower {friendly} genetic score aligns with low {lab_name}"
            summary = (
                f"Your {friendly} polygenic score sits at the {ord_band} percentile (predicting lower baseline levels), "
                f"and your latest {lab_name} of {measured_val_str} ({measured_date_us}) is {range_prose}."
            )
            detail = "\n\n".join([
                (
                    f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}). "
                    "Because this is a quantitative trait score, a low percentile reflects a common-variant tendency "
                    "toward lower circulating vitamin D levels rather than a disease diagnosis."
                ),
                (
                    f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                    f"{what_it_is or ''}"
                ).strip(),
                (
                    "Both genetics and your blood test point in the same direction. Sun exposure and vitamin D3 "
                    "supplementation typically outweigh genetic background — discuss an appropriate dose and follow-up "
                    "test with your clinician."
                ),
            ])
            return headline, summary, detail

        if status_tag == "Discordant (low lab despite high PRS)":
            headline = f"{lab_name} is low despite a favorable {friendly} genetic score"
            summary = (
                f"Your {friendly} polygenic score is high ({ord_band} percentile), yet your latest {lab_name} of "
                f"{measured_val_str} ({measured_date_us}) is {range_prose} — pointing to sun, season, or intake."
            )
            detail = "\n\n".join([
                (
                    f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
                    "which normally predicts higher baseline vitamin D levels."
                ),
                (
                    f"Even so, your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                    f"{what_it_is or ''}"
                ).strip(),
                (
                    "This mismatch suggests environmental factors — such as limited winter sun, indoor time, or low "
                    "dietary/supplement intake — are driving the low reading. Review supplementation and retesting with a clinician."
                ),
            ])
            return headline, summary, detail

        if low_tail:
            headline = f"Lower {friendly} genetic score, yet {lab_name} is in range"
            summary = (
                f"Your {friendly} polygenic score sits at the {ord_band} percentile (linked to lower baseline levels), "
                f"while your latest {lab_name} of {measured_val_str} ({measured_date_us}) sits {range_prose}."
            )
        else:
            headline = f"Higher {friendly} genetic score aligns with in-range {lab_name}"
            summary = (
                f"Your {friendly} polygenic score sits at the {ord_band} percentile, and your latest {lab_name} "
                f"of {measured_val_str} ({measured_date_us}) sits {range_prose}."
            )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
                f"reflecting common genetic variants associated with {'lower' if low_tail else 'higher'} baseline vitamin D levels."
            ),
            (
                f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                f"{what_it_is or ''}"
            ).strip(),
            (
                "Measured blood levels are what matter clinically; seasonal rechecks help verify that your sun "
                "exposure and intake continue keeping vitamin D in a healthy range."
            ),
        ])
        return headline, summary, detail

    # 2. Blood Pressure PRS
    if pheno_label == "Blood Pressure":
        if status_tag == "Expressed":
            headline = f"Higher {friendly} genetic score aligns with elevated systolic blood pressure"
        elif status_tag == "In range so far · monitor":
            headline = f"Higher {friendly} genetic score; systolic blood pressure is normal so far"
        elif status_tag == "Aligned (low risk)":
            headline = f"Lower {friendly} genetic score aligns with normal systolic blood pressure"
        elif low_tail:
            headline = f"Lower {friendly} genetic score, yet systolic blood pressure is elevated"
        else:
            headline = f"{friendly_cap} genetic score alongside your recent blood pressure"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile ({display_id}), compared with your "
            f"{measured_val_str}."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}). "
                + (
                    f"That places your common-variant inherited risk above roughly {pct_int}% of the reference group — "
                    "a probabilistic signal, never a diagnosis."
                    if high_tail
                    else f"That reflects lower-than-average common-variant inherited risk (lower than roughly {below_pct}% "
                    "of the reference group), though it never confers immunity."
                )
            ),
            f"Across your recent home readings, your {measured_val_str}. Standard adult targets generally place normal systolic blood pressure below 120 mmHg and hypertension starting at 130 mmHg.",
            "Measured blood pressure is what drives vascular risk over time. Aerobic fitness, sodium and potassium balance, alcohol moderation, sleep quality, and clinical follow-up when readings trend above 120–130 mmHg have far more day-to-day leverage than genetics alone.",
        ])
        return headline, summary, detail

    # 3. Body Weight / BMI PRS
    if pheno_label == "Body Weight":
        headline = f"{friendly_cap} genetic score alongside your recent weight"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile ({display_id}), shown as context "
            f"alongside your {measured_val_str}."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}). "
                "Body-weight polygenic scores aggregate thousands of common variants tied to appetite signaling and "
                "energy regulation, explaining only a slice of real-world weight."
            ),
            f"Your recent scale log shows a {measured_val_str}. Nutrition, protein and fiber intake, strength training, sleep, and metabolic health remain the primary levers you control.",
        ])
        return headline, summary, detail

    # 4. Lab-backed risk_high PRS (CAD/MI × ApoB, LDL × ApoB, Triglycerides, T2D × HbA1c, Uric Acid)
    if status_tag == "Context (no reference range)":
        headline = f"{friendly_cap} genetic score & {lab_name}: lab lacks a reference range"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile, while your latest {lab_name} "
            f"measured {measured_val_str} on {measured_date_us} with no reference range stored."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}). "
                "Polygenic scores estimate relative inherited tendency from common variants — they are probabilistic "
                "context, not a diagnosis or guarantee."
            ),
            (
                f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us}, without a reference range "
                f"stored on file. {what_it_is or ''}"
            ).strip(),
            "Check your lab report's reference range and review personal targets with a clinician.",
        ])
        return headline, summary, detail

    if high_tail and status_tag == "Expressed":
        headline = f"Higher {friendly} genetic score aligns with elevated {lab_name}"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile, and your latest {lab_name} of "
            f"{measured_val_str} ({measured_date_us}) is {range_prose}."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
                f"meaning your common-variant inherited predisposition is higher than roughly {pct_int}% of the "
                "reference population. A high polygenic score is not destiny, but it raises the payoff of proactive management."
            ),
            (
                f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                f"{what_it_is or ''}"
            ).strip(),
            (
                f"Because both your genetic score and your measured {lab_name} point upward, reviewing personalized "
                "targets and nutrition, exercise, or medical options with a clinician is especially worthwhile."
            ),
        ])
        return headline, summary, detail

    if high_tail and status_tag == "In range so far · monitor":
        headline = f"High {friendly} genetic score; {lab_name} is in range so far"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile, while your latest {lab_name} of "
            f"{measured_val_str} ({measured_date_us}) sits {range_prose} — ongoing monitoring still matters."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
                f"indicating higher-than-average inherited risk from common variants compared with roughly {pct_int}% "
                "of the reference group."
            ),
            (
                f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                f"{what_it_is or ''}"
            ).strip(),
            (
                "An in-range standard lab reading is a good foundation, but coronary risk acts through multiple "
                "pathways beyond a single cholesterol cutoff (including blood pressure, Lp(a), insulin sensitivity, "
                "and stricter ApoB targets for higher-risk individuals). Discuss preventive targets and periodic "
                "monitoring with your clinician."
            ),
        ])
        return headline, summary, detail

    if high_tail and status_tag == "In range":
        headline = f"Higher {friendly} genetic score, while {lab_name} is in range"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile, yet your latest {lab_name} of "
            f"{measured_val_str} ({measured_date_us}) sits {range_prose}."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
                "reflecting higher-than-average inherited tendency from common variants."
            ),
            (
                f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                f"{what_it_is or ''}"
            ).strip(),
            (
                "Keeping your measured biomarker in range despite genetic predisposition is encouraging — your actual "
                "blood level reflects how your habits and any therapies are working in real time."
            ),
        ])
        return headline, summary, detail

    if low_tail and status_tag == "Aligned (low risk)":
        headline = f"Lower {friendly} genetic score aligns with in-range {lab_name}"
        summary = (
            f"Your {friendly} polygenic score sits at the {ord_band} percentile (lower-than-average inherited risk, "
            f"not immunity), while your latest {lab_name} of {measured_val_str} ({measured_date_us}) sits {range_prose}."
        )
        detail = "\n\n".join([
            (
                f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
                f"meaning your common-variant inherited risk is lower than roughly {below_pct}% of the reference group. "
                "A low polygenic score is encouraging background context, though it never confers immunity — lifestyle, "
                "blood pressure, metabolic health, and measured blood markers still drive most real-world risk."
            ),
            (
                f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
                f"{what_it_is or ''}"
            ).strip(),
            (
                f"Together, your lower genetic score and in-range {lab_name} sit in a favorable place. "
                + (
                    f"Even with a low {friendly} genetic score, keeping {lab_name} well controlled (many preventive "
                    "clinicians aim well below standard upper cutoffs) alongside healthy blood pressure and metabolic "
                    "markers remains the most reliable long-term protection."
                    if non_reassuring_in_range
                    else f"Continuing the habits that keep {lab_name} in range remains the best way to maintain that trajectory."
                )
            ),
        ])
        return headline, summary, detail

    # Low tail PRS + elevated lab (important discordance: low PRS never makes an elevated lab safe!)
    headline = f"Lower {friendly} genetic score, yet {lab_name} is elevated"
    summary = (
        f"Your {friendly} polygenic score is low ({ord_band} percentile), but your latest {lab_name} of "
        f"{measured_val_str} ({measured_date_us}) is {range_prose} — a low genetic score does not make an elevated lab safe."
    )
    detail = "\n\n".join([
        (
            f"Your calibrated polygenic score for {trait} sits at the {ord_band} percentile ({display_id}), "
            f"reflecting lower-than-average common-variant inherited risk (lower than roughly {below_pct}% of the "
            "reference group). However, a low polygenic score does not confer immunity or offset an elevated biomarker."
        ),
        (
            f"Your latest {lab_name} measured {measured_val_str} on {measured_date_us} ({range_prose}). "
            f"{what_it_is or ''}"
        ).strip(),
        (
            f"When {lab_name} runs high despite a favorable polygenic score, modifiable drivers (diet, body weight, "
            "alcohol, sleep, medications) or unmeasured factors are usually at play. Review this elevation and your "
            "personal targets with a clinician."
        ),
    ])
    return headline, summary, detail


def _compute_genetics_clinical(
    conn,
    user_id: Any,
    trends: list[dict[str, Any]],
    daily: dict[str, dict[str, Any]],
    fast_lookup: dict[str, dict[str, Any]],
    *,
    is_apoe_hidden: bool,
) -> list[dict[str, Any]]:
    """Deterministic Genetics × Labs / Behavior reconciliation with clinical genetics guardrails."""
    findings: list[dict[str, Any]] = []
    resolved_trends = [t for t in trends if not t.get("unresolved")]

    # 1. Validated GRCh38 site calls
    calls_by_rsid = _load_curated_site_calls(conn, user_id, is_apoe_hidden=is_apoe_hidden)

    # 2. PharmCAT diplotypes (respecting status, reference_positions_backed, and APOE drop)
    pgx_by_gene: dict[str, dict[str, Any]] = {}
    pgx_rows, pgx_ok = _safe_query_status(
        conn,
        """
        SELECT gene, diplotype, phenotype, status, n_positions_missing, missing_depth_ok
        FROM pharmcat_diplotypes
        WHERE user_id = ?
        """,
        [user_id],
        "corr_pharmcat_full",
    )
    if not pgx_ok:
        pgx_rows = _safe_query(
            conn,
            "SELECT gene, diplotype, phenotype FROM pharmcat_diplotypes WHERE user_id = ?",
            [user_id],
            "corr_pharmcat_min",
        )
    pgx_dicts = [dict(r) for r in pgx_rows]
    if is_apoe_hidden:
        pgx_dicts = DISC.drop_apoe(pgx_dicts)
    for r in pgx_dicts:
        if r.get("status") and str(r["status"]).lower() != "called":
            continue
        g = str(r.get("gene") or "").strip().upper()
        if g:
            pgx_by_gene[g] = r

    # 3. Evaluate curated gene rules
    for rule in _CURATED_GENE_RULES:
        if rule["mode"] == "caffeine_behavior":
            call = calls_by_rsid.get("rs762551")
            if not call:
                continue
            alleles = call["alleles"]
            c_dosage = _allele_dosage(alleles, "C")
            a_dosage = _allele_dosage(alleles, "A")
            # Only report if unambiguously C-carrier (C/C or C/A) OR explicit A/A
            if c_dosage == 0 and a_dosage != 2:
                continue
            slow_carrier = c_dosage >= 1
            caff_days = [
                s["caffeine_mg"]
                for s in daily.values()
                if (s.get("food_logged") or s.get("caffeine_logged_day")) and (s.get("caffeine_mg") or 0) > 0
            ]
            if len(caff_days) < 10:
                continue
            avg_caff = sum(caff_days) / len(caff_days)
            caff_sleep = (
                fast_lookup.get("fast:caffeine_mg->deep_sleep_min:lag1")
                or fast_lookup.get("fast:caffeine_mg->sleep_latency_min:lag1")
                or fast_lookup.get("fast:caffeine_mg->hrv:lag1")
            )
            metabolizer = (
                "Slower-inducible caffeine metabolism"
                if slow_carrier
                else "Faster-inducible caffeine metabolism"
            )
            corr_note = ""
            tone = "neutral"
            if caff_sleep:
                r_val = caff_sleep.get("effect_value", 0.0)
                corr_note = (
                    f" In your own data, daily caffeine vs. {caff_sleep['outcome'].lower()} shows "
                    f"r = {r_val:+.2f} (n={caff_sleep['sample_size']} days)."
                )
                if slow_carrier and caff_sleep.get("tone") == "bad" and (caff_sleep.get("p_value") or 1.0) <= 0.10:
                    tone = "bad"
            qualifiers: list[str] = []
            caveat_parts = [rule["extra_caveat"], _NON_DIAGNOSTIC_CAVEAT]
            if call["assay"] == "array":
                qualifiers.append(ARRAY_ROW_LABEL)
                caveat_parts.insert(0, ARRAY_ROW_LABEL + ".")
            if call["demoted"]:
                qualifiers.append("Lower call confidence")
            conf = "preliminary" if (call["demoted"] or call["assay"] == "array") else "likely"
            tech_label = f"rs762551 {call['letters']} · {metabolizer}"
            headline = (
                f"CYP1A2 suggests {'slower' if slow_carrier else 'faster'} caffeine clearance alongside "
                f"{_fmt_num(avg_caff, 0)} mg/day intake"
            )
            summary = (
                f"Your CYP1A2 genotype (rs762551 {call['letters']}) is linked to {metabolizer.lower()}, "
                f"alongside an average logged intake of {_fmt_num(avg_caff, 0)} mg/day across {len(caff_days)} days.{corr_note}"
            )
            detail = "\n\n".join([
                (
                    f"You logged an average of {_fmt_num(avg_caff, 0)} mg of caffeine per day across {len(caff_days)} "
                    f"tracked days, alongside CYP1A2 genotype rs762551 {call['letters']} ({metabolizer.lower()})."
                ),
                (
                    f"CYP1A2 is the primary liver enzyme that breaks down caffeine. "
                    f"{rule['explains_copy'] if slow_carrier else rule['silent_copy']}{corr_note}"
                ),
                (
                    "Personal sensitivity and timing still matter most — moving caffeine earlier in the day is the "
                    "simplest way to test whether afternoon intake affects your sleep latency, deep sleep, or HRV."
                ),
            ])
            findings.append({
                "id": rule["id"],
                "key": finding_key(rule["id"]),
                "category": "genetics_clinical",
                "headline": headline,
                "summary": summary,
                "detail": detail,
                "technical_label": tech_label,
                "range_status": None,
                "range_label": None,
                "exposure": f"CYP1A2 {call['letters']}",
                "outcome": "Caffeine & Sleep",
                "effect_label": metabolizer,
                "effect_value": round(avg_caff, 1),
                "effect_unit": "mg/day",
                "effect_strength": 0.65 if slow_carrier else 0.45,
                "direction": "mixed",
                "direction_sign": -1 if slow_carrier else 1,
                "tone": tone,
                "confidence": conf,
                "method": "gene_reconcile",
                "sample_size": len(caff_days),
                "p_value": caff_sleep.get("p_value") if caff_sleep else None,
                "p_adjusted": None,
                "stability": "consistent",
                "window_label": "Genome × recent intake",
                "lag_label": "Genes × behavior",
                "qualifiers": qualifiers,
                "gene_context": {
                    "gene": "CYP1A2",
                    "call": f"rs762551 {call['letters']}",
                    "reconcile_status": "interacting" if slow_carrier else "context",
                },
                "links": _dedupe_links([
                    {"label": "CYP1A2", "path": rule["path"]},
                    {"label": "Food log", "path": "/food"},
                    {"label": "Biometrics", "path": "/oura"},
                ]),
                "caveat": " ".join(caveat_parts),
            })
            continue

        # Evaluate ALL sites for recessive / compound-het inheritance rules
        dosages: dict[str, int] = {}
        matched_calls: list[dict[str, Any]] = []
        for rs in rule["rsids"]:
            c = calls_by_rsid.get(rs)
            if c:
                dosages[rs] = _allele_dosage(c["alleles"], rule["risk_alleles"][rs])
            else:
                dosages[rs] = 0

        combo_hit: Optional[dict[str, int]] = None
        for combo in rule.get("combos", ()):
            if all(dosages.get(rs, 0) >= req for rs, req in combo.items()):
                combo_hit = combo
                matched_calls = [calls_by_rsid[rs] for rs in combo if rs in calls_by_rsid]
                break

        pgx_gene = rule.get("pharmcat_gene")
        pgx_row = pgx_by_gene.get(pgx_gene) if pgx_gene else None
        pgx_match_terms = rule.get("pharmcat_match") or ()
        pgx_hit = bool(
            pgx_row and pgx_row.get("phenotype")
            and any(term in str(pgx_row["phenotype"]).lower() for term in pgx_match_terms)
        )
        pgx_backed = pgx_display.reference_positions_backed(pgx_row) if pgx_row else False

        if not combo_hit and not pgx_hit:
            continue

        if pgx_hit and pgx_row:
            call_desc = f"{pgx_row['diplotype']} ({pgx_row['phenotype']})"
            tech_label = f"{pgx_row['diplotype']} · {pgx_row['phenotype']}"
        else:
            call_desc = " + ".join(f"{c['rsid']} {c['letters']}" for c in matched_calls)
            tech_label = call_desc

        any_array = any(c["assay"] == "array" for c in matched_calls) and not pgx_hit
        any_demoted = any(c["demoted"] for c in matched_calls)
        qualifiers = []
        caveat_parts: list[str] = []
        if any_array:
            qualifiers.append(ARRAY_ROW_LABEL)
            caveat_parts.append(ARRAY_ROW_LABEL + ".")
        if pgx_hit and not pgx_backed:
            qualifiers.append("Provisional PGx call")
            caveat_parts.append("Some PharmCAT reference positions were not depth-backed.")
        if any_demoted:
            qualifiers.append("Lower call confidence")
            caveat_parts.append("Variant call had moderate sequencing depth or allele balance.")
        if rule.get("extra_caveat"):
            caveat_parts.append(rule["extra_caveat"])
        caveat_parts.append(_NON_DIAGNOSTIC_CAVEAT)

        base_conf = "established" if (
            (pgx_hit and pgx_backed)
            or (combo_hit and not any_array and not any_demoted and rule["gene"] in ("UGT1A1", "HFE", "LPA"))
        ) else "likely"
        if any_demoted or any_array or (pgx_hit and not pgx_backed):
            base_conf = "preliminary"

        # Match lab(s)
        if rule.get("check_all_biomarkers"):
            labs = _all_matching_biomarkers(resolved_trends, rule["biomarkers"])
        else:
            one = _latest_biomarker(resolved_trends, rule["biomarkers"])
            labs = [one] if one else []

        if not labs:
            headline = f"{rule['gene']} variant on file — add a {rule['title_metric']} lab to compare"
            summary = f"{rule['explains_copy']} Uploading a {rule['title_metric']} result lets you check whether this genotype shows up in your labs."
            detail = "\n\n".join([
                f"Your genome includes {rule['gene']} ({tech_label}), but there is no {rule['title_metric']} lab result on file yet.",
                f"{rule['explains_copy']} Adding a {rule['title_metric']} blood test will let you compare this genetic finding against your actual measured level.",
            ])
            findings.append({
                "id": rule["id"],
                "key": finding_key(rule["id"]),
                "category": "genetics_clinical",
                "headline": headline,
                "summary": summary,
                "detail": detail,
                "technical_label": tech_label,
                "range_status": None,
                "range_label": None,
                "exposure": f"{rule['gene']} ({call_desc})",
                "outcome": rule["title_metric"],
                "effect_label": "Needs lab check",
                "effect_value": 0.0,
                "effect_unit": "",
                "effect_strength": 0.55,
                "direction": "mixed",
                "direction_sign": 0,
                "tone": "neutral",
                "confidence": base_conf,
                "method": "gene_reconcile",
                "sample_size": 0,
                "p_value": None,
                "p_adjusted": None,
                "stability": "consistent",
                "window_label": "Genome × labs",
                "lag_label": "Genes vs. Reality",
                "qualifiers": qualifiers,
                "gene_context": {"gene": rule["gene"], "call": call_desc, "reconcile_status": "needs_lab"},
                "links": _dedupe_links([
                    {"label": rule["gene"], "path": rule["path"]},
                    {"label": "Labs", "path": "/blood"},
                ]),
                "caveat": " ".join(caveat_parts),
            })
            continue

        check_high = rule["mode"] in ("explains_high_gilbert", "risk_high")
        statuses = [(lab, _lab_status(lab, check_high=check_high)) for lab in labs]
        abnormal = [lab for lab, st in statuses if st is True]
        known_normal = [lab for lab, st in statuses if st is False]

        primary_lab = abnormal[0] if abnormal else labs[0]
        val_str = f"{_fmt_num(primary_lab['value'], 1)}{(' ' + primary_lab['unit']) if primary_lab['unit'] else ''}"
        us_date = _fmt_us_date(primary_lab["date"]) or primary_lab["date"]
        range_status, range_label, range_prose = _assess_lab_range(
            primary_lab["value"],
            primary_lab.get("flag"),
            primary_lab.get("ref_low"),
            primary_lab.get("ref_high"),
            primary_lab.get("range_comparator"),
            primary_lab["unit"],
        )
        elevated_liver_names: list[str] = []
        verified_normal_livers: list[str] = []
        elevated_direct_bili = False

        if abnormal:
            if rule["mode"] == "explains_high_gilbert":
                # Verify ALT / AST / GGT / ALP and direct bilirubin before saying "Explains lab"
                liver_panel = _all_matching_biomarkers(
                    resolved_trends, ("alt", "ast", "ggt", "alkaline phosphatase", "alp")
                )
                elevated_livers = [tlab for tlab in liver_panel if _lab_status(tlab, check_high=True) is True]
                verified_normal_livers = [
                    tlab["name"] for tlab in liver_panel if _lab_status(tlab, check_high=True) is False
                ]
                direct_bili = _latest_biomarker(resolved_trends, ("direct bilirubin", "conjugated bilirubin"))
                elevated_direct_bili = bool(direct_bili and _lab_status(direct_bili, check_high=True) is True)
                is_marked_bili = bool(
                    primary_lab.get("ref_high") is not None
                    and primary_lab["value"] > primary_lab["ref_high"] * 2.5
                )
                if elevated_livers or elevated_direct_bili:
                    status_tag = "Context (check liver enzymes)" if elevated_livers else "Context (check liver panel)"
                    tone = "bad"
                    copy_state = "gilbert_liver_warn"
                    elevated_liver_names = [tlab["name"] for tlab in elevated_livers]
                    strength = 0.88
                elif is_marked_bili:
                    status_tag, tone = "Context (markedly elevated)", "bad"
                    copy_state = "gilbert_marked_warn"
                    strength = 0.88
                else:
                    status_tag, tone = "Explains lab", "neutral"
                    copy_state = "gilbert_explains"
                    strength = 0.88
            else:
                status_tag, tone = "Expressed", "bad"
                copy_state = "abnormal"
                strength = 0.90
        elif known_normal:
            status_tag = rule["in_range_label"]
            tone = rule["in_range_tone"]
            copy_state = "in_range"
            strength = 0.62
        else:
            # Missing reference range & flag -> NEVER falsely claim "in range" or "not expressed"
            status_tag = "Context (no reference range)"
            tone = "neutral"
            copy_state = "no_range"
            strength = 0.50

        headline, summary, detail = _build_gene_lab_copy(
            gene=rule["gene"],
            call_desc=tech_label,
            primary_lab=primary_lab,
            val_str=val_str,
            us_date=us_date,
            range_status=range_status,
            range_prose=range_prose,
            state=copy_state,
            elevated_liver_names=elevated_liver_names,
            verified_normal_livers=verified_normal_livers,
            elevated_direct_bili=elevated_direct_bili,
        )
        findings.append({
            "id": rule["id"],
            "key": finding_key(rule["id"]),
            "category": "genetics_clinical",
            "headline": headline,
            "summary": summary,
            "detail": detail,
            "technical_label": tech_label,
            "range_status": range_status,
            "range_label": range_label,
            "exposure": f"{rule['gene']} ({call_desc})",
            "outcome": primary_lab["name"],
            "effect_label": f"{status_tag} · {val_str}",
            "effect_value": round(primary_lab["value"], 2),
            "effect_unit": primary_lab["unit"],
            "effect_strength": strength,
            "direction": "mixed",
            "direction_sign": 1 if (not abnormal and known_normal) else -1,
            "tone": tone,
            "confidence": base_conf,
            "method": "gene_reconcile",
            "sample_size": primary_lab["n_draws"],
            "p_value": None,
            "p_adjusted": None,
            "stability": "consistent",
            "window_label": f"Latest lab {us_date}",
            "lag_label": "Genes vs. Reality",
            "qualifiers": qualifiers,
            "gene_context": {
                "gene": rule["gene"],
                "call": call_desc,
                "reconcile_status": status_tag.lower().replace(" ", "_"),
            },
            "links": _dedupe_links([
                {"label": rule["gene"], "path": rule["path"]},
                {"label": primary_lab["name"], "path": _biomarker_url(primary_lab["name"])},
            ]),
            "caveat": " ".join(caveat_parts),
            "_event_date": primary_lab["date"] or None,
        })

    # 4. Calibrated Polygenic Risk Scores — strictly routed through disclosure.gate_scores()
    # Fail closed: never fall back to a schema query that omits superseded_by / source / apoe_excluded.
    prs_rows = _safe_query(
        conn,
        """
        SELECT pgs_id, trait, category, percentile, coverage, coverage_flag,
               coverage_gate_passed, portability_flag, portability_note,
               calibrated, source, apoe_excluded, reference_population
        FROM prs_scores
        WHERE user_id = ? AND superseded_by IS NULL
        """,
        [user_id],
        "corr_prs_scores_full",
    )

    gated_prs = DISC.gate_scores([dict(r) for r in prs_rows], hidden=is_apoe_hidden)
    usable_prs = [
        rd for rd in gated_prs
        if not rd.get("withheld")
        and rd.get("calibrated")
        and rd.get("percentile") is not None
        and not rd.get("coverage_flag")
        and (rd.get("coverage_gate_passed") is None or bool(rd.get("coverage_gate_passed")))
        and (rd.get("category") or "").lower() != "fun"
    ]

    for bucket in _PRS_TO_PHENOTYPE:
        keywords = bucket["keywords"]
        pheno_label = bucket["label"]
        bio_aliases = bucket["biomarkers"]
        pheno_path = bucket["path"]
        dmode = bucket["direction_mode"]

        # Only surface true tail PRS scores (>= 90th or <= 10th percentile)
        matching = [
            s for s in usable_prs
            if any(kw in (s.get("trait") or "").lower() for kw in keywords)
            and (float(s["percentile"]) >= 90.0 or float(s["percentile"]) <= 10.0)
        ]
        if not matching:
            continue
        matching.sort(
            key=lambda s: (
                bool(s.get("portability_flag")),
                -(float(s.get("coverage") or 0.0)),
                -abs(float(s["percentile"]) - 50.0),
                str(s.get("score_id") or s["pgs_id"]),
            )
        )
        top = matching[0]
        pct = float(top["percentile"])
        high_tail = pct >= 90.0
        low_tail = pct <= 10.0
        trait = str(top.get("trait") or top["pgs_id"]).strip()
        display_id = str(top.get("score_id") or top["pgs_id"])
        is_xapoe = bool(top.get("apoe_excluded"))
        is_apoe_sensitive = (
            str(top["pgs_id"]) in DISC.APOE_PGS_IDS
            or str(top.get("source") or "") in DISC.WITHHELD_SOURCES
            or is_xapoe
        )

        measured_str = None
        measured_val_str = ""
        measured_date_us = ""
        event_date_iso: Optional[str] = None
        matched_lab: Optional[dict[str, Any]] = None
        range_status: Optional[str] = None
        range_label: Optional[str] = None
        range_prose = ""
        target_path = pheno_path
        sample_n = 1
        status_tag = "Context"
        tone = "neutral"

        if bio_aliases:
            lab = _latest_biomarker(resolved_trends, bio_aliases)
            if not lab:
                continue
            matched_lab = lab
            measured_val_str = f"{_fmt_num(lab['value'], 1)}{(' ' + lab['unit']) if lab['unit'] else ''}"
            measured_date_us = _fmt_us_date(lab["date"]) or lab["date"]
            event_date_iso = lab["date"] or None
            measured_str = f"{lab['name']} {measured_val_str} ({measured_date_us})"
            target_path = _biomarker_url(lab["name"])
            sample_n = lab["n_draws"]
            range_status, range_label, range_prose = _assess_lab_range(
                lab["value"],
                lab.get("flag"),
                lab.get("ref_low"),
                lab.get("ref_high"),
                lab.get("range_comparator"),
                lab["unit"],
            )
            if dmode == "risk_high":
                st_high = _lab_status(lab, check_high=True)
                if st_high is None:
                    status_tag, tone = "Context (no reference range)", "neutral"
                elif high_tail and st_high is True:
                    status_tag, tone = "Expressed", "bad"
                elif high_tail and st_high is False:
                    if bucket["non_reassuring_in_range"]:
                        status_tag, tone = "In range so far · monitor", "neutral"
                    else:
                        status_tag, tone = "In range", "good"
                elif low_tail and st_high is False:
                    status_tag, tone = "Aligned (low risk)", "good"
                elif low_tail and st_high is True:
                    status_tag, tone = "Discordant (elevated lab)", "bad"
                else:
                    status_tag, tone = "Context", "neutral"
            elif dmode == "quant_higher_is_better":
                # Higher 25-OH Vitamin D PRS predicts HIGHER serum 25(OH)D; lower PRS predicts lower 25(OH)D
                st_low = _lab_status(lab, check_high=False)
                if st_low is None:
                    status_tag, tone = "Context (no reference range)", "neutral"
                elif low_tail and st_low is True:
                    status_tag, tone = "Concordant (low)", "bad"
                elif low_tail and st_low is False:
                    status_tag, tone = "In range", "good"
                elif high_tail and st_low is True:
                    status_tag, tone = "Discordant (low lab despite high PRS)", "bad"
                else:
                    status_tag, tone = "Aligned", "good"
        elif pheno_label == "Blood Pressure":
            bps = [s["bp_systolic"] for s in daily.values() if "bp_systolic" in s]
            if len(bps) < 3:
                continue
            med_sys = statistics.median(bps)
            measured_val_str = f"median systolic BP of {_fmt_num(med_sys, 0)} mmHg ({len(bps)} readings)"
            measured_str = f"median systolic BP {_fmt_num(med_sys, 0)} mmHg ({len(bps)} readings)"
            sample_n = len(bps)
            if med_sys >= 130.0:
                range_status, range_label = "high", "Hypertensive range (≥ 130 mmHg)"
            elif med_sys < 120.0:
                range_status, range_label = "in_range", "Normal (< 120 mmHg)"
            else:
                range_status, range_label = None, "Elevated range (120–129 mmHg)"
            if high_tail and med_sys >= 130.0:
                status_tag, tone = "Expressed", "bad"
            elif high_tail and med_sys < 120.0:
                status_tag, tone = "In range so far · monitor", "neutral"
            elif low_tail and med_sys < 120.0:
                status_tag, tone = "Aligned (low risk)", "good"
            elif low_tail and med_sys >= 130.0:
                status_tag, tone = "Discordant (elevated BP)", "bad"
        elif pheno_label == "Body Weight":
            wts = [s["weight_kg"] for s in daily.values() if "weight_kg" in s]
            if len(wts) < 5:
                continue
            med_w = statistics.median(wts)
            measured_val_str = f"median weight of {_fmt_num(med_w, 1)} kg ({len(wts)} weigh-ins)"
            measured_str = f"median weight {_fmt_num(med_w, 1)} kg ({len(wts)} weigh-ins)"
            sample_n = len(wts)
            status_tag, tone = "Context", "neutral"

        if not measured_str:
            continue

        ord_band = _ordinal(max(1, min(99, int(round(pct)))))
        band = f"{ord_band} percentile"
        qualifiers = []
        caveat_parts = []
        if is_xapoe:
            x_label = str(top.get("label") or "Calculated without the APOE region")
            qualifiers.append(x_label)
            caveat_parts.append(x_label + ".")
        if top.get("portability_flag"):
            qualifiers.append("Ancestry portability caveat")
            pnote = str(top.get("portability_note") or "").strip()
            caveat_parts.append(pnote or "Polygenic score portability varies by ancestry.")
        if top.get("coverage") is not None:
            cov_pct = round(float(top["coverage"]) * 100)
            if cov_pct < 90:
                qualifiers.append(f"{cov_pct}% site coverage")
        caveat_parts.append("Polygenic scores are probabilistic common-variant estimates, not clinical diagnoses.")

        fid = f"gen:prs:{display_id}->{pheno_label.lower()}"
        headline, summary, detail = _build_prs_copy(
            trait=trait,
            display_id=display_id,
            pct=pct,
            ord_band=ord_band,
            pheno_label=pheno_label,
            dmode=dmode,
            status_tag=status_tag,
            lab=matched_lab,
            measured_val_str=measured_val_str,
            measured_date_us=measured_date_us,
            range_prose=range_prose,
            non_reassuring_in_range=bool(bucket.get("non_reassuring_in_range")),
        )
        tech_label = f"{display_id} · {band}"
        findings.append({
            "id": fid,
            "key": finding_key(fid),
            "category": "genetics_clinical",
            "headline": headline,
            "summary": summary,
            "detail": detail,
            "technical_label": tech_label,
            "range_status": range_status,
            "range_label": range_label,
            "exposure": f"{trait} PRS ({band})",
            "outcome": pheno_label,
            "effect_label": f"{status_tag} · {band}",
            "effect_value": round(pct, 1),
            "effect_unit": "percentile",
            "effect_strength": round(abs(pct - 50.0) / 50.0, 3),
            "direction": "positive" if pct >= 50 else "negative",
            "direction_sign": 1 if pct >= 50 else -1,
            "tone": tone,
            "confidence": "preliminary",
            "method": "gene_reconcile",
            "sample_size": sample_n,
            "p_value": None,
            "p_adjusted": None,
            "stability": "consistent",
            "window_label": "Genome × measured record",
            "lag_label": "Genes vs. Reality",
            "qualifiers": qualifiers,
            "gene_context": {
                "gene": display_id,
                "call": band,
                "reconcile_status": status_tag.lower().replace(" ", "_"),
            },
            "links": _dedupe_links([
                {"label": "Polygenic scores", "path": "/dna?tab=scores"},
                {"label": pheno_label, "path": target_path},
            ]),
            "caveat": " ".join(caveat_parts),
            "_apoe_sensitive": is_apoe_sensitive,
            "_event_date": event_date_iso,
        })

    return findings


def _dedupe_links(links: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for l in links:
        p = l.get("path") or ""
        if p and p.startswith("/") and not p.startswith("//") and p not in seen:
            seen.add(p)
            out.append(l)
    return out


def _finding_mentions_apoe(f: dict[str, Any]) -> bool:
    texts: list[Any] = [
        f.get("headline"),
        f.get("summary"),
        f.get("detail"),
        f.get("technical_label"),
        f.get("range_label"),
        f.get("freshness_label"),
        f.get("exposure"),
        f.get("outcome"),
        f.get("effect_label"),
        f.get("caveat"),
    ]
    for q in (f.get("qualifiers") or []):
        texts.append(q)
    for mp in (f.get("merged_products") or []):
        texts.append(mp)
    gc = f.get("gene_context")
    if isinstance(gc, dict):
        # Allow explicit verified PGS _xAPOE score ids (which are designed to be shown when APOE is hidden)
        g_id = str(gc.get("gene") or "")
        if not re.fullmatch(r"PGS\d+_xAPOE", g_id):
            texts.append(g_id)
        texts.append(gc.get("call"))
    comp = f.get("comparison")
    if isinstance(comp, dict):
        texts.extend([
            comp.get("group_a_label"),
            comp.get("group_b_label"),
            comp.get("x_label"),
            comp.get("y_label"),
            comp.get("low_q_label"),
            comp.get("high_q_label"),
        ])
    for link in (f.get("links") or []):
        if isinstance(link, dict):
            texts.extend([link.get("label"), link.get("path")])
    # Strip safe _xAPOE tokens and their standard label (only produced by gate_scores for
    # verified APOE-excluded rows) so legitimate _xAPOE scores aren't dropped by mentions_apoe.
    xapoe_re = re.compile(r"\bPGS\d+_xAPOE\b")
    cleaned_texts = []
    for t in texts:
        if isinstance(t, str):
            s = xapoe_re.sub("", t).replace("Calculated without the APOE region", "")
            cleaned_texts.append(s)
    return DISC.mentions_apoe(*cleaned_texts)


# ─── Importance + Novelty Ranking (deterministic, diversity-aware top 4) ─────

_WELL_KNOWN_TRUISM_PREFIXES: tuple[str, ...] = (
    "fast:alcohol_any->hrv",
    "fast:alcohol_any->rhr",
    "fast:alcohol_any->sleep_score",
    "fast:alcohol_any->readiness_score",
    "fast:alcohol_any->deep_sleep_min",
    "fast:alcohol_any->rem_sleep_min",
    "fast:alcohol_dose->hrv",
    "fast:alcohol_dose->rhr",
    "fast:alcohol_dose->sleep_score",
    "fast:alcohol_dose->readiness_score",
    "fast:alcohol_dose->deep_sleep_min",
    "fast:alcohol_dose->rem_sleep_min",
    "fast:sleep_hours_exp->readiness_score",
)


def _exposure_diversity_key(f: dict[str, Any]) -> str:
    """Group findings that share the same exposure so top-N slots stay diverse."""
    fid = str(f.get("id") or "")
    if fid.startswith("fast:"):
        return _canonical_fast_exp_group(fid)
    if "->" in fid:
        return fid.split("->", 1)[0]
    return str(f.get("exposure") or fid)


def _score_finding_importance(
    f: dict[str, Any],
    *,
    event_date_iso: Optional[str],
    today_iso: str,
) -> tuple[int, int, Optional[str]]:
    """Compute deterministic (importance_score 1–100, novelty_score 5–100, freshness_label)."""
    cat = str(f.get("category") or "")
    method = str(f.get("method") or "")
    tone = str(f.get("tone") or "neutral")
    eff_label_l = str(f.get("effect_label") or "").lower()
    range_status = str(f.get("range_status") or "").lower()
    status = str(f.get("status") or "steady")
    fid = str(f.get("id") or "")
    strength = max(0.0, min(1.0, float(f.get("effect_strength") or 0.0)))
    conf = str(f.get("confidence") or "preliminary")
    sample_n = int(f.get("sample_size") or 0)
    stability = str(f.get("stability") or "")
    p_adj = f.get("p_adjusted")

    # 1. Clinical priority & actionability (0–42 pts)
    if "check liver" in eff_label_l or "markedly elevated" in eff_label_l:
        clinical_pts = 42.0
    elif cat == "genetics_clinical" and tone == "bad":
        clinical_pts = 36.0
    elif cat == "labs_longitudinal" and range_status in ("high", "low") and tone == "bad":
        clinical_pts = 35.0
    elif cat == "labs_longitudinal" and tone == "good" and (abs(float(f.get("effect_value") or 0.0)) >= 20.0 or strength >= 0.75):
        clinical_pts = 28.0
    elif cat == "fast_moving" and tone == "bad":
        clinical_pts = 24.0
    elif cat == "genetics_clinical" and "monitor" in eff_label_l:
        clinical_pts = 22.0
    elif cat == "fast_moving" and tone == "good":
        clinical_pts = 20.0
    elif cat == "genetics_clinical" and "explains lab" in eff_label_l:
        clinical_pts = 20.0
    elif cat == "labs_longitudinal" and tone == "good":
        clinical_pts = 21.0
    elif cat == "genetics_clinical" and "needs lab check" in eff_label_l:
        clinical_pts = 18.0
    elif cat == "labs_longitudinal" and range_status == "in_range" and tone == "neutral":
        clinical_pts = 15.0
    elif cat == "genetics_clinical" and ("aligned" in eff_label_l or "in range" in eff_label_l or "context" in eff_label_l):
        clinical_pts = 12.0
    else:
        clinical_pts = 14.0

    # 2. Effect strength & statistical rigor (0–30 pts)
    rigor_pts = strength * 14.0
    rigor_pts += {"established": 10.0, "likely": 6.0, "preliminary": 3.0}.get(conf, 3.0)
    if method in ("mann_whitney", "spearman"):
        if p_adj is not None:
            if p_adj <= 0.01:
                rigor_pts += 4.0
            elif p_adj <= 0.05:
                rigor_pts += 2.5
            elif p_adj <= 0.15:
                rigor_pts += 1.0
        if stability == "consistent":
            rigor_pts += 2.0
        elif stability == "shifting":
            rigor_pts -= 2.0
    elif method == "period_delta":
        if sample_n >= 4:
            rigor_pts += 3.0
        elif sample_n >= 2:
            rigor_pts += 1.5
        if abs(float(f.get("effect_value") or 0.0)) >= 25.0:
            rigor_pts += 2.0
        elif abs(float(f.get("effect_value") or 0.0)) >= 15.0:
            rigor_pts += 1.0
    elif method == "gene_reconcile":
        if sample_n >= 2:
            rigor_pts += 2.0
        elif sample_n == 1:
            rigor_pts += 1.0
        if not (f.get("qualifiers") or []):
            rigor_pts += 2.0
    rigor_pts = max(0.0, min(30.0, rigor_pts))

    # 3. Novelty & freshness weighting (novelty_score 5–100 -> 0–28 pts)
    novelty = 50.0
    if status == "reversed":
        novelty += 32.0
    elif status == "new":
        novelty += 22.0
    elif status == "strengthened":
        novelty += 15.0

    age_days: Optional[int] = None
    if event_date_iso:
        try:
            age_days = (date.fromisoformat(today_iso[:10]) - date.fromisoformat(event_date_iso[:10])).days
        except ValueError:
            age_days = None
    if age_days is not None:
        if age_days <= 30:
            novelty += 18.0
        elif age_days <= 90:
            novelty += 10.0
        elif age_days <= 180:
            novelty += 4.0
        elif age_days > 365:
            novelty -= 8.0

    if any(fid.startswith(p) for p in _WELL_KNOWN_TRUISM_PREFIXES):
        novelty -= 18.0
    elif "check liver" in eff_label_l or "markedly elevated" in eff_label_l or "discordant" in eff_label_l:
        novelty += 18.0
    elif cat == "labs_longitudinal":
        novelty += 12.0
    elif cat == "fast_moving":
        novelty += 10.0
    elif cat == "genetics_clinical" and tone in ("good", "neutral") and "monitor" not in eff_label_l:
        novelty -= 15.0

    novelty_score = max(5, min(100, int(round(novelty))))
    novelty_pts = novelty_score * 0.28
    importance_score = max(1, min(100, int(round(clinical_pts + rigor_pts + novelty_pts))))

    # 4. Factual, non-editorializing freshness_label (US English dates)
    freshness_label: Optional[str] = None
    short_date = _fmt_us_short_date(event_date_iso, today_iso) if event_date_iso else ""
    if status == "reversed":
        freshness_label = "Direction reversed"
    elif status == "new":
        freshness_label = f"New · {short_date}" if short_date else "New signal"
    elif status == "strengthened":
        freshness_label = "Stronger signal"
    elif short_date:
        if age_days is not None and age_days <= 90:
            freshness_label = f"Updated {short_date}"
        else:
            freshness_label = f"Lab {short_date}"

    return importance_score, novelty_score, freshness_label


def _order_findings_with_diversity(findings: list[dict[str, Any]], top_k: int = 4) -> list[dict[str, Any]]:
    """Order findings pinned-first, dismissed-last, with diversity-aware top-K selection
    among active findings so one exposure or category doesn't monopolize the top slots."""
    base_key = lambda f: (
        -int(f.get("importance_score") or 0),
        -int(f.get("novelty_score") or 0),
        -float(f.get("effect_strength") or 0.0),
        str(f.get("id") or ""),
    )
    pinned_list = sorted([f for f in findings if f.get("pinned") and not f.get("dismissed")], key=base_key)
    dismissed_list = sorted([f for f in findings if f.get("dismissed")], key=base_key)
    active_pool = sorted([f for f in findings if not f.get("pinned") and not f.get("dismissed")], key=base_key)

    if len(active_pool) <= 1:
        return pinned_list + active_pool + dismissed_list

    chosen: list[dict[str, Any]] = []
    remaining = list(active_pool)
    exp_counts: dict[str, int] = defaultdict(int)
    cat_counts: dict[str, int] = defaultdict(int)

    # Seed diversity counters with any pinned items already occupying top slots
    for pf in pinned_list:
        exp_counts[_exposure_diversity_key(pf)] += 1
        cat_counts[str(pf.get("category") or "")] += 1

    slots = min(top_k, len(remaining))
    for _ in range(slots):
        best_idx = 0
        best_tuple: Optional[tuple] = None
        for idx, cand in enumerate(remaining):
            exp_k = _exposure_diversity_key(cand)
            cat_k = str(cand.get("category") or "")
            imp = int(cand.get("importance_score") or 0)
            nov = int(cand.get("novelty_score") or 0)
            eff = imp - (14 * exp_counts[exp_k]) - (8 * cat_counts[cat_k])
            score_tuple = (eff, imp, nov, -idx)
            if best_tuple is None or score_tuple > best_tuple:
                best_tuple = score_tuple
                best_idx = idx
        picked = remaining.pop(best_idx)
        chosen.append(picked)
        exp_counts[_exposure_diversity_key(picked)] += 1
        cat_counts[str(picked.get("category") or "")] += 1

    return pinned_list + chosen + remaining + dismissed_list


# ─── User State (Dismissed, Pinned, Baseline Diffing via user_preferences) ───


def _load_pref_state(conn, user_id: Any) -> tuple[set[str], set[str], dict[str, dict[str, Any]]]:
    rows = _safe_query(
        conn,
        "SELECT key, value FROM user_preferences WHERE user_id = ? "
        "AND key IN ('correlations.dismissed', 'correlations.pinned', 'correlations.baseline')",
        [user_id],
        "corr_prefs",
    )
    dismissed: set[str] = set()
    pinned: set[str] = set()
    baseline: dict[str, dict[str, Any]] = {}
    for r in rows:
        k = r["key"]
        val = r["value"]
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except Exception:
                continue
        if k == "correlations.dismissed" and isinstance(val, list):
            dismissed = {str(x) for x in val if isinstance(x, str)}
        elif k == "correlations.pinned" and isinstance(val, list):
            pinned = {str(x) for x in val if isinstance(x, str)}
        elif k == "correlations.baseline" and isinstance(val, dict):
            baseline = {str(hk): hv for hk, hv in val.items() if isinstance(hv, dict)}
    return dismissed, pinned, baseline


def _save_baseline(conn, user_id: Any, baseline: dict[str, dict[str, Any]]) -> None:
    """Persist compact opaque hash baseline to user_preferences (never stores health or APOE text)."""
    # Sort by recency DESC before trimming so newest entries are never dropped at the cap
    ordered = sorted(
        baseline.items(),
        key=lambda kv: (str(kv[1].get("s") or ""), str(kv[1].get("f") or "")),
        reverse=True,
    )
    trimmed = dict(ordered[:MAX_BASELINE_ENTRIES])
    payload = json.dumps(trimmed, separators=(",", ":"))
    if len(payload.encode("utf-8")) > 3800:
        trimmed = dict(ordered[:40])
        payload = json.dumps(trimmed, separators=(",", ":"))

    if _is_autocommit(conn):
        return  # Read-only / autocommit contexts (e.g. MCP) never persist baseline

    sp = "corr_save_baseline"
    try:
        conn.execute(f"SAVEPOINT {sp}")
        conn.execute(
            """
            INSERT INTO user_preferences (user_id, key, value, updated_at)
            VALUES (?, 'correlations.baseline', ?::jsonb, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id, key) DO UPDATE
              SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
            """,
            [user_id, payload],
        )
        conn.execute(f"RELEASE SAVEPOINT {sp}")
        conn.commit()
    except Exception:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            conn.execute(f"RELEASE SAVEPOINT {sp}")
        except Exception:
            pass
        # SQLite fallback for unit tests only (guarded by savepoint so Postgres never aborts)
        sp_sq = "corr_save_baseline_sq"
        try:
            conn.execute(f"SAVEPOINT {sp_sq}")
            conn.execute(
                """
                INSERT INTO user_preferences (user_id, key, value, updated_at)
                VALUES (?, 'correlations.baseline', ?, CURRENT_TIMESTAMP)
                ON CONFLICT (user_id, key) DO UPDATE
                  SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
                """,
                [user_id, payload],
            )
            conn.execute(f"RELEASE SAVEPOINT {sp_sq}")
            conn.commit()
        except Exception as e:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_sq}")
                conn.execute(f"RELEASE SAVEPOINT {sp_sq}")
            except Exception:
                pass
            logger.debug("correlations: baseline save skipped (%s)", type(e).__name__)


def _apply_status_and_baseline(
    findings: list[dict[str, Any]],
    dismissed: set[str],
    pinned: set[str],
    baseline: dict[str, dict[str, Any]],
    today_iso: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], bool]:
    """Attach `status` (new/strengthened/reversed/steady), `pinned`, `dismissed` and update baseline."""
    has_prior = bool(baseline)
    prior_dates = {str(v.get("f") or "") for v in baseline.values()}
    is_same_first_day = has_prior and prior_dates == {today_iso}

    next_baseline = dict(baseline)
    changed = False

    for f in findings:
        hk = f["key"]
        apoe_sensitive = bool(f.pop("_apoe_sensitive", False))
        event_date_iso = f.pop("_event_date", None)
        f["dismissed"] = hk in dismissed
        f["pinned"] = hk in pinned
        d_sign = int(f.get("direction_sign") or 0)
        strength = round(float(f.get("effect_strength") or 0.0), 3)

        if apoe_sensitive:
            # Never store APOE-sensitive PRS entries in user_preferences baseline
            f["status"] = "steady"
            f["first_seen"] = today_iso
            imp, nov, fresh = _score_finding_importance(
                f, event_date_iso=event_date_iso, today_iso=today_iso
            )
            f["importance_score"] = imp
            f["novelty_score"] = nov
            f["freshness_label"] = fresh
            continue

        prev = baseline.get(hk)
        if not has_prior or is_same_first_day:
            status = "steady"
            if hk not in next_baseline:
                next_baseline[hk] = {"d": d_sign, "e": strength, "f": today_iso, "s": today_iso}
                changed = True
        elif prev is None:
            status = "new"
            next_baseline[hk] = {"d": d_sign, "e": strength, "f": today_iso, "s": today_iso}
            changed = True
        else:
            prev_d = int(prev.get("d") or 0)
            prev_e = float(prev.get("e") or 0.0)
            if prev_d != 0 and d_sign != 0 and prev_d != d_sign:
                status = "reversed"
            elif prev_e > 0 and strength >= prev_e * 1.25 and (strength - prev_e) >= 0.08:
                status = "strengthened"
            else:
                status = "steady"
            # Preserve today's Reversed/Stronger signal on same-day refreshes; only roll
            # baseline forward on steady findings or when a new calendar day starts.
            if status == "steady" and prev.get("s") != today_iso:
                next_baseline[hk] = {
                    "d": d_sign,
                    "e": strength,
                    "f": str(prev.get("f") or today_iso),
                    "s": today_iso,
                }
                changed = True

        f["status"] = status
        f["first_seen"] = str(next_baseline.get(hk, {}).get("f") or today_iso)
        imp, nov, fresh = _score_finding_importance(
            f, event_date_iso=event_date_iso, today_iso=today_iso
        )
        f["importance_score"] = imp
        f["novelty_score"] = nov
        f["freshness_label"] = fresh

    ordered = _order_findings_with_diversity(findings)
    return ordered, next_baseline, changed


# ─── Public Entry Point ──────────────────────────────────────────────────────


def _glp1_enabled(conn, user_id: Any) -> bool:
    try:
        from .glp1 import store as glp1_store
        return bool(glp1_store.enabled(conn, user_id))
    except Exception:
        return False


def _user_lab_unit(conn, user_id: Any) -> str:
    rows = _safe_query(
        conn,
        "SELECT value FROM user_preferences WHERE user_id = ? AND key = 'units.labs'",
        [user_id],
        "corr_lab_unit_pref",
    )
    if rows and rows[0]["value"] is not None:
        val = rows[0]["value"]
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except Exception:
                pass
        if val in ("si", "us"):
            return str(val)
    try:
        from .units import resolve
        addr_rows = _safe_query(
            conn,
            "SELECT address, postcode, timezone FROM user_addresses WHERE user_id = ? ORDER BY is_primary DESC, id ASC LIMIT 1",
            [user_id],
            "corr_lab_unit_addr",
        )
        addr = dict(addr_rows[0]) if addr_rows else None
        return resolve({}, addr).get("units.labs") or "si"
    except Exception:
        return "si"


def _load_blood_trends(conn, user_id: Any, lab_unit: str = "si") -> list[dict[str, Any]]:
    try:
        from ..routers.blood_tests import load_trends
        from . import lab_units
        trends = load_trends(conn, user_id) or []
        return lab_units.apply_to_trends(trends, lab_unit)
    except Exception as e:
        logger.debug("correlations: blood trends unavailable (%s)", type(e).__name__)
        return []


def get_cached_correlations(
    conn,
    user_id: Any,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    include_dismissed: bool = False,
    apoe_hidden_override: Optional[bool] = None,
    habits_off_override: Optional[bool] = None,
    glp1_on_override: Optional[bool] = None,
) -> Optional[dict[str, Any]]:
    """Return cached correlations for one user without ever triggering a cold
    recomputation. Checks the requested window first, then falls back to any
    non-expired cached window for the same user and disclosure/feature flags."""
    uid_str = str(user_id)
    now = time.monotonic()
    # Fast-exit before touching the DB when this user has no fresh cached entry.
    with _CACHE_LOCK:
        if not any(k[0] == uid_str and (now - ts) < CACHE_TTL_SECONDS for k, (ts, _) in _CACHE.items()):
            return None

    is_apoe_hidden = (
        bool(apoe_hidden_override)
        if apoe_hidden_override is not None
        else DISC.apoe_hidden(conn, user_id)
    )
    is_habits_off = bool(habits_off_override) if habits_off_override is not None else habits_off(conn, user_id)
    is_glp1_on = bool(glp1_on_override) if glp1_on_override is not None else _glp1_enabled(conn, user_id)
    lab_unit = _user_lab_unit(conn, user_id)
    preferred_key = (uid_str, window_days, is_apoe_hidden, is_habits_off, is_glp1_on, lab_unit)

    hit_payload: Optional[dict[str, Any]] = None
    with _CACHE_LOCK:
        hit = _CACHE.get(preferred_key)
        if hit and (now - hit[0]) < CACHE_TTL_SECONDS:
            hit_payload = dict(hit[1])
        else:
            # Fall back to any fresh cached window for the same user and exact
            # disclosure/feature flags so search still finds correlations if
            # the user most recently viewed 90d or 365d.
            best_ts = -1.0
            for k, (ts, payload) in _CACHE.items():
                if (
                    k[0] == uid_str
                    and k[2] == is_apoe_hidden
                    and k[3] == is_habits_off
                    and k[4] == is_glp1_on
                    and k[5] == lab_unit
                    and (now - ts) < CACHE_TTL_SECONDS
                    and ts > best_ts
                ):
                    best_ts = ts
                    hit_payload = dict(payload)

    if hit_payload is None:
        return None

    hit_payload["cached"] = True
    findings = list(hit_payload.get("findings") or [])
    if is_apoe_hidden:
        findings = [f for f in findings if not _finding_mentions_apoe(f)]
    if not include_dismissed:
        findings = [f for f in findings if not f.get("dismissed")]
    hit_payload["findings"] = findings
    return hit_payload


def _format_cached_payload(payload: dict[str, Any], include_dismissed: bool) -> dict[str, Any]:
    cached_payload = dict(payload)
    cached_payload["cached"] = True
    if not include_dismissed:
        cached_payload["findings"] = [
            f for f in cached_payload["findings"] if not f.get("dismissed")
        ]
    return cached_payload


def compute_correlations(
    conn,
    user_id: Any,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    refresh: bool = False,
    include_dismissed: bool = False,
    persist_baseline: bool = True,
    apoe_hidden_override: Optional[bool] = None,
) -> dict[str, Any]:
    """Compute (or return cached) cross-record statistical correlations for one user."""
    if window_days not in ALLOWED_WINDOWS:
        window_days = DEFAULT_WINDOW_DAYS

    is_apoe_hidden = (
        bool(apoe_hidden_override)
        if apoe_hidden_override is not None
        else DISC.apoe_hidden(conn, user_id)
    )
    is_habits_off = habits_off(conn, user_id)
    is_glp1_on = _glp1_enabled(conn, user_id)
    lab_unit = _user_lab_unit(conn, user_id)
    cache_key = (str(user_id), window_days, is_apoe_hidden, is_habits_off, is_glp1_on, lab_unit)

    my_event: Optional[threading.Event] = None
    if not refresh:
        while True:
            with _CACHE_LOCK:
                hit = _CACHE.get(cache_key)
                if hit and (time.monotonic() - hit[0]) < CACHE_TTL_SECONDS:
                    return _format_cached_payload(hit[1], include_dismissed)
            with _INFLIGHT_LOCK:
                with _CACHE_LOCK:
                    hit = _CACHE.get(cache_key)
                    if hit and (time.monotonic() - hit[0]) < CACHE_TTL_SECONDS:
                        return _format_cached_payload(hit[1], include_dismissed)
                existing = _INFLIGHT.get(cache_key)
                if existing is None:
                    my_event = threading.Event()
                    _INFLIGHT[cache_key] = my_event
                    break
            # Another thread is already computing this exact key — wait for it
            # instead of duplicating the ~20-query stats run.
            existing.wait(timeout=30.0)
            with _CACHE_LOCK:
                hit = _CACHE.get(cache_key)
                if hit and (time.monotonic() - hit[0]) < CACHE_TTL_SECONDS:
                    return _format_cached_payload(hit[1], include_dismissed)
            # Leader failed or timed out; loop once to take ownership.

    try:
        # Load trends & PhenoAge dates first so `_load_daily_streams` can scan the
        # 5 shared exposure tables ONCE covering both the fast-moving window and
        # the 45-day pre-draw longitudinal history (eliminates 5 duplicate scans).
        trends = _load_blood_trends(conn, user_id, lab_unit)
        pheno_rows = _safe_query(
            conn,
            """
            SELECT as_of_date::text AS d, phenoage, delta
            FROM phenoage_results
            WHERE user_id = ?
            ORDER BY as_of_date ASC
            """,
            [user_id],
            "corr_phenoage",
        )
        draw_dates: set[str] = set()
        for t in trends:
            if t.get("unresolved"):
                continue
            for pt in _trend_points(t):
                if pt.get("date") and pt.get("value") is not None:
                    draw_dates.add(str(pt["date"])[:10])
        for r in pheno_rows:
            draw_dates.add(str(r["d"])[:10])
        hist_cutoff = _shift_day(min(draw_dates), -50) if len(draw_dates) >= MIN_LAB_DRAWS else None
        hist_out: Optional[dict[str, dict[str, float]]] = defaultdict(dict) if hist_cutoff else None

        daily, stream_counts, habit_meta, exposure_start = _load_daily_streams(
            conn,
            user_id,
            window_days,
            habits_disabled=is_habits_off,
            glp1_enabled=is_glp1_on,
            hist_cutoff=hist_cutoff,
            hist_out=hist_out,
        )
        if trends:
            stream_counts["labs"] = len(trends)

        fast_findings, fast_lookup = _compute_fast_moving(daily, habit_meta, window_days, exposure_start)
        lab_findings = _compute_labs_longitudinal(
            conn,
            user_id,
            trends,
            is_apoe_hidden=is_apoe_hidden,
            preloaded_hist=hist_out,
            preloaded_pheno_rows=pheno_rows,
        )
        gen_findings = _compute_genetics_clinical(
            conn, user_id, trends, daily, fast_lookup, is_apoe_hidden=is_apoe_hidden
        )

        all_findings = fast_findings + lab_findings + gen_findings

        # Global fail-closed APOE safety net across ALL categories (habits, supplements, labs, genetics)
        if is_apoe_hidden:
            all_findings = [f for f in all_findings if not _finding_mentions_apoe(f)]

        surviving_gen = sum(1 for f in all_findings if f["category"] == "genetics_clinical")
        if surviving_gen:
            stream_counts["genetics"] = surviving_gen

        dismissed, pinned, baseline = _load_pref_state(conn, user_id)
        today_iso = date.today().isoformat()
        all_findings, next_baseline, baseline_changed = _apply_status_and_baseline(
            all_findings, dismissed, pinned, baseline, today_iso
        )
        # Persist baseline only for the canonical 180d window so window switching never corrupts it
        if persist_baseline and window_days == DEFAULT_WINDOW_DAYS and baseline_changed and all_findings:
            _save_baseline(conn, user_id, next_baseline)

        active = [f for f in all_findings if not f.get("dismissed")]
        by_category = {
            "fast_moving": sum(1 for f in active if f["category"] == "fast_moving"),
            "labs_longitudinal": sum(1 for f in active if f["category"] == "labs_longitudinal"),
            "genetics_clinical": sum(1 for f in active if f["category"] == "genetics_clinical"),
        }
        new_count = sum(1 for f in active if f.get("status") in ("new", "reversed", "strengthened"))
        now_iso = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"

        full_payload = {
            "generated_at": now_iso,
            "window_days": window_days,
            "cached": False,
            "summary": {
                "total": len(active),
                "dismissed_count": len(all_findings) - len(active),
                "new_count": new_count,
                "by_category": by_category,
                "streams_analyzed": sorted(stream_counts.keys()),
            },
            "data_coverage": stream_counts,
            "findings": all_findings,
        }

        _cache_put(cache_key, full_payload)

        if not include_dismissed:
            return {**full_payload, "findings": active}
        return full_payload
    finally:
        if my_event is not None:
            with _INFLIGHT_LOCK:
                if _INFLIGHT.get(cache_key) is my_event:
                    _INFLIGHT.pop(cache_key, None)
            my_event.set()
