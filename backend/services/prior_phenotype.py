"""Genetic prior versus observed phenotype, entry by entry.

backend/data/prior_phenotype_map.json pairs each genetic prior — a
polygenic score from the prs stage, a single-variant site read through
site_calls (depth-backed), or both — with the observed measures it
predicts and the direction of the effect. This stage evaluates every
entry for a person and stores one prior_phenotype_status row per entry:

  concordant        the observations sit where the prior says
  discordant-high   a high prior (>= 90th percentile, or a risk genotype)
                    with the last N observations in the normal range —
                    framing: monitor
  discordant-low    a low prior (<= 10th percentile, or no risk allele)
                    with the last N observations out of range in the
                    predicted direction — framing: this is not the genes;
                    look at environment, lifestyle, secondary causes
  insufficient-data no prior on record, or fewer than N observations

The status, the observed values and the rule are what the insight
generator receives; it cannot cross-reference anything else. The stage
runs whenever either side changes: a genome load, a PRS re-score, a lab
import, a wearable sync (call `run_stage` from those paths) — and from
`pipeline.cli prior-phenotype`.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from typing import Any, Callable, Optional

from . import db_context

logger = logging.getLogger(__name__)
Log = Callable[[str], None]

MAP_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "prior_phenotype_map.json")


def load_map() -> dict[str, Any]:
    with open(MAP_PATH) as f:
        return json.load(f)


# ------------------------------------------------------------- pure rules --

def in_range(value: float, low: Optional[float], high: Optional[float]) -> Optional[bool]:
    """True/False against the bounds that exist; None when there are none."""
    if low is None and high is None:
        return None
    if low is not None and value < low:
        return False
    if high is not None and value > high:
        return False
    return True


def out_in_direction(value: float, low: Optional[float], high: Optional[float], direction: str) -> bool:
    """Out of range on the side the prior predicts."""
    if direction == "higher":
        return high is not None and value > high
    return low is not None and value < low


def trend_of(values: list[float]) -> str:
    if len(values) < 2:
        return "single reading" if values else "none"
    first, last = values[0], values[-1]
    if first == 0:
        return "flat"
    change = (last - first) / abs(first)
    if change > 0.1:
        return "rising"
    if change < -0.1:
        return "falling"
    return "flat"


def _group_by_date(judged: list[dict]) -> list[list[dict]]:
    """Group judged observations by test date in chronological order so a
    single multi-analyte blood draw counts as one observation date and an
    elevated analyte is never masked by normal siblings on the same draw."""
    groups: list[list[dict]] = []
    by_date: dict[str, list[dict]] = {}
    for o in judged:
        d = str(o.get("date") or "").strip()
        if not d:
            groups.append([o])
            continue
        if d not in by_date:
            bucket: list[dict] = []
            by_date[d] = bucket
            groups.append(bucket)
        by_date[d].append(o)
    return groups


def classify(prior_level: Optional[str], observations: list[dict], direction: str,
             consecutive: int = 3) -> tuple[str, str]:
    """(status, rule) from the prior's level ('high' | 'low' | 'mid' | None)
    and the observations (each {value, low, high, date}, oldest first).

    Observations on the same date are grouped together so multi-analyte panels
    count as one draw. The last `consecutive` observation dates decide. An
    observation with no reference range cannot be judged and counts as
    insufficient."""
    if prior_level is None:
        return "insufficient-data", "no genetic prior on record for this entry"
    judged = [o for o in observations if in_range(o["value"], o.get("low"), o.get("high")) is not None]
    groups = _group_by_date(judged)
    if len(groups) < consecutive:
        return "insufficient-data", (f"{len(groups)} observation(s) with a reference range; "
                                     f"{consecutive} needed")
    recent = groups[-consecutive:]
    all_normal = all(
        all(in_range(o["value"], o.get("low"), o.get("high")) for o in g)
        for g in recent
    )
    all_out_dir = all(
        any(out_in_direction(o["value"], o.get("low"), o.get("high"), direction) for o in g)
        for g in recent
    )
    if prior_level == "high" and all_normal:
        return "discordant-high", f"prior high; last {consecutive} observations in range"
    if prior_level == "low" and all_out_dir:
        return "discordant-low", f"prior low; last {consecutive} observations out of range ({direction})"
    if prior_level == "high" and all_out_dir:
        return "concordant", f"prior high; last {consecutive} observations out of range ({direction})"
    if prior_level == "low" and all_normal:
        return "concordant", f"prior low; last {consecutive} observations in range"
    if prior_level == "mid":
        return "concordant", "prior mid-range; observations neither confirm nor contradict it"
    return "concordant", f"prior {prior_level}; mixed recent observations"


FRAMING = {
    "discordant-high": "monitor: the genetic prior is high but the measurements are normal so far",
    "discordant-low": "this is not the genes: the genetic prior is low and the measurements are abnormal; "
                      "look at environment, lifestyle and secondary causes",
    "concordant": "the measurements sit where the genetic prior says",
    "insufficient-data": "not evaluable yet",
}


def prior_level_from_percentile(pct: Optional[float], high: float = 90, low: float = 10) -> Optional[str]:
    if pct is None:
        return None
    return "high" if pct >= high else "low" if pct <= low else "mid"


# ----------------------------------------------------------- observations --

def _blood(conn, user_id, canonical_id: str, limit: int = 12) -> list[dict]:
    from . import biomarker_registry as breg
    rows = conn.execute("""
        SELECT b.biomarker_name, b.value, b.unit, b.reference_low, b.reference_high, r.test_date, b.canonical_id
        FROM blood_test_results b JOIN blood_test_reports r ON r.id = b.report_id
        WHERE r.user_id = ? AND b.value IS NOT NULL AND b.unresolved IS NULL
        ORDER BY r.test_date ASC
    """, [user_id]).fetchall()
    out = []
    for r in rows:
        # A row stored as printed (unresolved) is excluded above: its unit
        # can't say what scale it is on, so it is never re-resolved by name.
        cid = r["canonical_id"] or breg.canonical_of(r["biomarker_name"], r["unit"])
        if cid != canonical_id:
            continue
        try:
            value, unit = breg.to_canonical_units(cid, r["value"], r["unit"])
            low, _ = breg.to_canonical_units(cid, r["reference_low"], r["unit"])
            high, _ = breg.to_canonical_units(cid, r["reference_high"], r["unit"])
        except Exception:
            value, unit, low, high = r["value"], r["unit"], r["reference_low"], r["reference_high"]
        if value is None:
            continue
        out.append({"date": str(r["test_date"]), "value": float(value), "unit": unit,
                    "low": float(low) if low is not None else None, "high": float(high) if high is not None else None})
    return out[-limit:]


def _blood_pressure(conn, user_id, field: str, spec: dict, limit: int = 30) -> list[dict]:
    rows = conn.execute(f"""
        SELECT date, {field} AS v FROM withings_blood_pressure
        WHERE user_id = ? AND {field} IS NOT NULL ORDER BY timestamp DESC LIMIT ?
    """, [user_id, limit]).fetchall()
    return [{"date": str(r["date"]), "value": float(r["v"]), "unit": "mmHg",
             "low": spec.get("range_low"), "high": spec.get("range_high")} for r in reversed(rows)]


def _body(conn, user_id, field: str, spec: dict, limit: int = 30) -> list[dict]:
    rows = conn.execute(f"""
        SELECT date, {field} AS v FROM withings_measurements
        WHERE user_id = ? AND {field} IS NOT NULL AND COALESCE(is_outlier, FALSE) = FALSE
        ORDER BY timestamp DESC LIMIT ?
    """, [user_id, limit]).fetchall()
    unit = "kg" if field == "weight" else "%"
    return [{"date": str(r["date"]), "value": float(r["v"]), "unit": unit,
             "low": spec.get("range_low"), "high": spec.get("range_high")} for r in reversed(rows)]


def _wearable(conn, user_id, field: str, spec: dict, limit: int = 30) -> list[dict]:
    if field == "resting_heart_rate":
        rows = conn.execute("""
            SELECT day, lowest_heart_rate AS v FROM oura_sleep_sessions
            WHERE user_id = ? AND lowest_heart_rate IS NOT NULL ORDER BY day DESC LIMIT ?
        """, [user_id, limit]).fetchall()
        return [{"date": str(r["day"]), "value": float(r["v"]), "unit": "bpm",
                 "low": spec.get("range_low"), "high": spec.get("range_high")} for r in reversed(rows)]
    return []   # no irregular-rhythm feed on record


def _history(conn, user_id, condition: str) -> list[dict]:
    rows = conn.execute("""
        SELECT condition, diagnosed_year FROM personal_medical_history
        WHERE user_id = ? AND lower(condition) LIKE ?
    """, [user_id, f"%{condition.lower()}%"]).fetchall()
    # The table keeps a year, not a date (HUD-139: this read a diagnosed_date
    # column that never existed, so the history row was always dropped).
    return [{"date": f"{int(r['diagnosed_year'])}-01-01" if r["diagnosed_year"] else "", "value": 1.0, "unit": "diagnosis", "low": None, "high": 0}
            for r in rows]


def _read(conn, user_id, spec: dict) -> list[dict]:
    src = spec.get("source")
    if src == "blood":
        return _blood(conn, user_id, spec["canonical_id"])
    if src == "blood_pressure":
        return _blood_pressure(conn, user_id, spec["field"], spec)
    if src == "body":
        return _body(conn, user_id, spec["field"], spec)
    if src == "wearable":
        return _wearable(conn, user_id, spec["field"], spec)
    if src == "history":
        return _history(conn, user_id, spec["condition"])
    return []


def observations_for(conn, user_id, spec: dict) -> list[dict]:
    """A failed read is no observations — under a savepoint. It used to
    roll the whole transaction back, which threw away every row the stage
    had written before it (found with HUD-109: a missing
    personal_medical_history emptied the stage)."""
    try:
        conn.execute("SAVEPOINT prior_obs")
    except Exception:  # noqa: BLE001 — a connection without savepoints
        try:
            return _read(conn, user_id, spec)
        except Exception as e:  # noqa: BLE001
            if _is_tenancy_error(e):
                raise
            logger.warning("prior_phenotype: %s observations failed: %s", spec, e)
            return []
    try:
        out = _read(conn, user_id, spec)
        conn.execute("RELEASE SAVEPOINT prior_obs")
        return out
    except Exception as e:  # noqa: BLE001
        if _is_tenancy_error(e):
            raise
        logger.warning("prior_phenotype: %s observations failed: %s", spec, e)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT prior_obs")
        except Exception:  # noqa: BLE001
            pass
    return []


# ------------------------------------------------------------------ prior --

def _is_tenancy_error(exc: Exception) -> bool:
    """Never swallow db_context principal/tenancy enforcement errors.
    No try around this: one swallowed an ImportError here for months, and
    the answer was False for everything (HUD-491)."""
    return isinstance(exc, (db_context.NoDbContext, db_context.PrincipalChanged, db_context.PrincipalConflict))


def _run_pgx_query(conn, sql: str, user_id, gene: str) -> tuple[bool, Optional[dict[str, Any]]]:
    """Execute one PharmCAT query inside a savepoint. Returns (ok, row_dict).
    Re-raises db_context tenancy errors; releases the savepoint on both
    success and rollback."""
    use_sp = True
    try:
        conn.execute("SAVEPOINT prior_pgx")
    except Exception as e:  # noqa: BLE001 — connection without savepoints
        if _is_tenancy_error(e):
            raise
        use_sp = False
    try:
        r = conn.execute(sql, [user_id, gene]).fetchone()
        if use_sp:
            conn.execute("RELEASE SAVEPOINT prior_pgx")
        return True, (dict(r) if r else None)
    except Exception as e:  # noqa: BLE001
        if _is_tenancy_error(e):
            raise
        if use_sp:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT prior_pgx")
                conn.execute("RELEASE SAVEPOINT prior_pgx")
            except Exception:  # noqa: BLE001
                pass
        logger.warning("prior_phenotype: pharmcat_diplotypes lookup for %s failed: %s", gene, e)
        return False, None


def _pgx_call(conn, user_id, gene: str) -> Optional[dict[str, Any]]:
    """Read a called PharmCAT diplotype for `gene`, including missing-position
    depth backing columns so unconfirmed --missing-to-ref calls are never
    treated as T1 or confirmed reference."""
    sql_full = """
        SELECT gene, diplotype, phenotype, COALESCE(status, 'called') AS status,
               n_positions_missing, missing_depth_ok
        FROM pharmcat_diplotypes
        WHERE user_id = ? AND UPPER(gene) = UPPER(?)
        LIMIT 1
    """
    ok, row = _run_pgx_query(conn, sql_full, user_id, gene)
    if ok:
        return row
    # Minimal test schemas may omit n_positions_missing/missing_depth_ok;
    # fall back only when the full query errored.
    sql_min = """
        SELECT gene, diplotype, phenotype, COALESCE(status, 'called') AS status
        FROM pharmcat_diplotypes
        WHERE user_id = ? AND UPPER(gene) = UPPER(?)
        LIMIT 1
    """
    ok_min, row_min = _run_pgx_query(conn, sql_min, user_id, gene)
    return row_min if ok_min else None


def _count_risk_copies(call: dict[str, Any], target_alt: Optional[str],
                       ref_base: Optional[str] = None) -> Optional[int]:
    """Count copies of `target_alt` (which may equal `ref_base`, e.g. MBOAT7
    rs641738 where GRCh38 REF='T' is the liver-fat risk allele) in a site_calls
    row. Fails closed (returns None) on partial no-calls or numeric VCF
    genotypes when `target_alt` is specified without `call['alt']` to verify
    multiallelic identity."""
    want = target_alt.strip().upper() if target_alt else None
    spec_ref = (ref_base or "").strip().upper()
    ref = (call.get("ref") or spec_ref).strip().upper()
    # For single-allele insertions (e.g. HSD17B13 T>TA at 87310240 vs right-aligned
    # A>AA at 87310241), derive the exact inserted sequence so only matching bases count.
    inserted_seq = want[len(spec_ref):] if (want and spec_ref and len(want) > len(spec_ref) and want.startswith(spec_ref)) else None
    if call.get("status") == "hom_ref":
        if want and ref and want == ref:
            return 2
        return 0
    gt = str(call.get("genotype") or "").strip()
    if not gt or "." in gt:
        return None
    parts = [p.strip() for p in gt.replace("|", "/").split("/") if p.strip()]
    if not parts:
        return None
    if all(p.isdigit() for p in parts):
        if want:
            if not call.get("alt"):
                return None
            alts = [a.strip().upper() for a in str(call["alt"]).split(",")]
            count = 0
            for p in parts:
                idx = int(p)
                if idx == 0:
                    if ref and ref == want and not inserted_seq:
                        count += 1
                elif 1 <= idx <= len(alts):
                    a = alts[idx - 1]
                    if inserted_seq:
                        # Exact match on left/right-aligned or untrimmed insertion: alt must equal ref + inserted_seq
                        if a == ref + inserted_seq:
                            count += 1
                    elif a == want:
                        count += 1
            return count
        return sum(1 for p in parts if p != "0")
    if want:
        return sum(1 for p in parts if p.upper() == want)
    return 0


def _format_alleles(call: dict[str, Any], site_spec: dict[str, Any]) -> Optional[str]:
    """Human-readable carried alleles ('G/A', 'A/A') from a site_calls row so
    UI surfaces never render raw VCF numeric genotypes ('0/1', '1/1')."""
    if call.get("status") == "hom_ref":
        ref = (call.get("ref") or site_spec.get("ref") or "").strip().upper()
        return f"{ref}/{ref}" if ref else None
    gt = str(call.get("genotype") or "").strip()
    if not gt or "." in gt:
        return None
    parts = [p.strip() for p in gt.replace("|", "/").split("/") if p.strip()]
    if not parts:
        return None
    if all(p.isdigit() for p in parts):
        ref = (call.get("ref") or site_spec.get("ref") or "").strip().upper()
        alt_str = call.get("alt")
        if not ref or not alt_str:
            return None
        alts = [a.strip().upper() for a in str(alt_str).split(",")]
        bases = []
        for p in parts:
            idx = int(p)
            if idx == 0:
                bases.append(ref)
            elif 1 <= idx <= len(alts):
                bases.append(alts[idx - 1])
            else:
                return None
        return "/".join(bases)
    return "/".join(p.upper() for p in parts)


def prior_for(conn, user_id, spec: dict, apoe_excluded: bool = False) -> dict[str, Any]:
    """{available, level, percentile, tier, value} for a map entry's prior,
    from the score's full version or its APOE-excluded one (HUD-109)."""
    out: dict[str, Any] = {"available": False, "level": None, "percentile": None, "tier": None, "value": {}}
    kind = spec.get("type", "prs")
    positive_only = bool(spec.get("positive_only"))
    if spec.get("kind"):
        out["value"]["kind"] = spec["kind"]
    if spec.get("recommended_test"):
        out["value"]["recommended_test"] = spec["recommended_test"]
    if "prs" in kind and spec.get("pgs_id"):
        r = conn.execute("SELECT percentile, calibrated, evidence_tier, ancestry_method, coverage FROM prs_scores "
                         "WHERE user_id = ? AND pgs_id = ? AND COALESCE(apoe_excluded, false) = ?",
                         [user_id, spec["pgs_id"], bool(apoe_excluded)]).fetchone()
        if r and r["calibrated"] and r["percentile"] is not None:
            out.update(available=True, percentile=float(r["percentile"]), tier=r["evidence_tier"],
                       level=prior_level_from_percentile(float(r["percentile"])))
            out["value"]["prs"] = {"pgs_id": spec["pgs_id"] + ("_xAPOE" if apoe_excluded else ""),
                                   "percentile": float(r["percentile"]),
                                   "ancestry_method": r["ancestry_method"], "coverage": r["coverage"]}
    if "pgx" in kind and spec.get("pgx_gene"):
        pgx = _pgx_call(conn, user_id, spec["pgx_gene"])
        if pgx and pgx.get("status") == "called" and pgx.get("diplotype"):
            from .pgx_display import reference_positions_backed
            backed = reference_positions_backed(pgx)
            pheno = str(pgx.get("phenotype") or "").strip()
            segments = [seg.strip().lower() for seg in pheno.split(";") if seg.strip()]
            high_set = {p.lower() for p in (spec.get("pgx_high_phenotypes") or [])}
            normal_set = {
                "normal function", "normal metabolizer",
                "likely normal function", "likely normal metabolizer",
            }
            # Require unanimous classification across semicolon-separated
            # PharmCAT phenotype strings so ambiguous calls never promote.
            is_high = bool(segments) and all(any(h in seg for h in high_set) for seg in segments)
            is_normal = bool(segments) and all(seg in normal_set for seg in segments)
            if is_high:
                out["value"]["pgx"] = {
                    "gene": pgx["gene"],
                    "diplotype": pgx["diplotype"],
                    "phenotype": pheno or None,
                }
                out["available"] = True
                out["level"] = "high"
                out["tier"] = "T1" if backed else "T2"
            elif is_normal and backed and not positive_only:
                out["value"]["pgx"] = {
                    "gene": pgx["gene"],
                    "diplotype": pgx["diplotype"],
                    "phenotype": pheno or None,
                }
                out["available"] = True
                out["level"] = "low"
                out["tier"] = "T1"
            elif is_normal and positive_only:
                # Explicitly normal on a positive-only PGx entry (e.g. SLCO1B1
                # *1/*1): do not fall back to site-level variants and do not
                # emit level="low" / discordant-low.
                out["value"]["pgx_resolved_negative"] = True
    skip_variants = bool(out["available"] and "pgx" in out["value"]) or bool(out["value"].pop("pgx_resolved_negative", False))
    if "variants" in kind and spec.get("sites") and not skip_variants:
        from .site_calls import site_calls
        query_loci = []
        for s in spec["sites"]:
            query_loci.append((s["chrom"], s["pos"]))
            for ap in s.get("alt_pos") or []:
                query_loci.append((s["chrom"], int(ap)))
        calls = site_calls(conn, user_id, query_loci)
        min_copies = int(spec.get("min_copies", 1))
        req_site_min = spec.get("require_site_min") or {}
        sites_pos_only = positive_only or bool(spec.get("sites_positive_only"))
        high_tier = spec.get("sites_tier") or spec.get("tier") or "T1"
        sites_out = []
        risk_copies = 0
        protective_copies = 0
        site_high_triggered = False
        has_per_site_thresholds = any("min_copies" in s for s in spec["sites"])
        copies_by_rsid: dict[str, int] = {}
        determined = True
        for s in spec["sites"]:
            c = calls[(s["chrom"], s["pos"])]
            # For indels whose VCF normalization may sit at an adjacent position
            # (e.g., HSD17B13 T>TA at 87310240 vs A>AA at 87310241), prefer a
            # carried variant call at alt_pos when the primary pos has none.
            if c["status"] != "variant" and s.get("alt_pos"):
                for ap in s["alt_pos"]:
                    alt_c = calls.get((s["chrom"], int(ap)))
                    if alt_c and alt_c["status"] == "variant":
                        c = alt_c
                        break
            effect = s.get("effect") or "risk"
            target_allele = (s.get("protective_allele") if effect == "protective"
                             else (s.get("risk_allele") or s.get("alt")))
            strand_ambig = bool(c.get("strand_ambiguous"))
            copies: Optional[int] = None
            if strand_ambig:
                # Never promote strand-ambiguous palindromic array calls.
                determined = False
            elif c["status"] in ("variant", "hom_ref"):
                copies = _count_risk_copies(c, target_allele, s.get("ref"))
                if copies is None:
                    determined = False
            else:
                determined = False
            site_entry: dict[str, Any] = {
                "rsid": s["rsid"], "name": s.get("name"), "status": c["status"],
                "genotype": c.get("genotype"), "alleles": _format_alleles(c, s),
                "depth": c.get("depth"), "copies": copies,
                "inferred": bool(c.get("inferred")),
                "basis": c["basis"],
            }
            if effect == "protective":
                site_entry["effect"] = "protective"
            if strand_ambig:
                site_entry["strand_ambiguous"] = True
            sites_out.append(site_entry)
            if copies is not None:
                copies_by_rsid[s["rsid"]] = copies
                if effect == "protective":
                    protective_copies += copies
                else:
                    site_min = int(s.get("min_copies", min_copies))
                    if has_per_site_thresholds:
                        if copies >= site_min:
                            site_high_triggered = True
                            risk_copies += copies
                    else:
                        risk_copies += copies
        out["value"]["sites"] = sites_out
        if protective_copies:
            out["value"]["protective_copies"] = protective_copies
        meets_req_sites = all(copies_by_rsid.get(rsid, 0) >= int(req) for rsid, req in req_site_min.items())
        is_high = (site_high_triggered if has_per_site_thresholds else (risk_copies >= min_copies)) and meets_req_sites
        if is_high:
            out["available"] = True
            out["level"] = "high"
            out["tier"] = out["tier"] or high_tier
        elif determined and not sites_pos_only:
            out["available"] = True
            level = "low"
            out["level"] = level if out["level"] is None else ("high" if "high" in (level, out["level"]) else out["level"])
            out["tier"] = out["tier"] or "T2"
        elif not out["available"] and not determined:
            out["value"]["note"] = "a site could not be read (no call and no depth on record)"
    return out


# ------------------------------------------------------------------ stage --

def judge(prior: dict, judged: list[dict], history_on_record: bool, direction: str,
          consecutive: int = 3) -> tuple[str, str]:
    """(status, rule) for one entry. `judged` holds readings only; a diagnosis
    is passed as `history_on_record`."""
    status, rule = classify(prior["level"] if prior["available"] else None, judged, direction, consecutive)
    if history_on_record and prior["available"] and prior["level"] == "high":
        return "concordant", "prior high; diagnosis on record"
    if status == "insufficient-data" and not prior["available"] and not judged and not history_on_record:
        rule = "no genetic prior and no observations on record"
    return status, rule


def run_stage(conn, user_id, *, log: Optional[Log] = None) -> dict[str, Any]:
    log = log or (lambda _m: None)
    cfg = load_map()
    defaults = cfg.get("defaults") or {}
    consecutive = int(defaults.get("consecutive", 3))
    summary: dict[str, int] = {}
    from .disclosure import XAPOE_PGS_IDS
    # Both versions for everyone (HUD-109): an entry whose prior is a score
    # with an APOE-excluded version is evaluated again from that version.
    versions = [(entry, False) for entry in cfg.get("entries") or []]
    versions += [(entry, True) for entry in cfg.get("entries") or []
                 if "prs" in entry["prior"].get("type", "prs") and entry["prior"].get("pgs_id") in XAPOE_PGS_IDS]
    for entry, excluded_version in versions:
        prior = prior_for(conn, user_id, entry["prior"], apoe_excluded=excluded_version)
        observed: dict[str, Any] = {}
        judged_all: list[dict] = []
        latest: dict[str, Any] = {}
        history_on_record = False
        for spec in entry.get("observed") or []:
            obs = observations_for(conn, user_id, spec)
            observed[spec["label"]] = obs[-5:]
            if obs:
                latest_item = dict(obs[-1])
                if spec.get("context_only"):
                    latest_item["context_only"] = True
                latest[spec["label"]] = latest_item
                if spec.get("context_only"):
                    continue
                if spec.get("source") == "history":
                    # A diagnosis is a fact, not a reading (HUD-139): it never
                    # ages out of a last-three window, and it isn't a trend.
                    history_on_record = True
                else:
                    judged_all.extend(obs)
        judged_all.sort(key=lambda o: o.get("date") or "")
        entry_consecutive = int(entry.get("consecutive", consecutive))
        direction = entry.get("direction", "higher")
        entry_kind = entry["prior"].get("kind")
        if entry_kind == "medication":
            # Pharmacogenomic relevance overlay (e.g. SLCO1B1 + lipids): never
            # frame normal/controlled lipids as 'Outperforming genes' or imply
            # the pharmacogene caused baseline lipid elevation.
            if prior["available"] and prior["level"] == "high":
                judged_valid = [o for o in judged_all if in_range(o["value"], o.get("low"), o.get("high")) is not None]
                groups = _group_by_date(judged_valid)
                if groups:
                    recent_out = any(out_in_direction(o["value"], o.get("low"), o.get("high"), direction) for o in groups[-1])
                    status = "concordant"
                    rule = ("pharmacogenomic variant with elevated lipids; check statin choice and dose"
                            if recent_out else
                            "pharmacogenomic variant; review statin choice and dose if taking or considering statins")
                else:
                    status = "insufficient-data"
                    rule = "pharmacogenomic variant; upload lipids or check statin dosing"
                framing = ("pharmacogenomic relevance: altered drug transport affects medication choice "
                           "and dose regardless of whether current labs are controlled")
            else:
                status = "insufficient-data"
                rule = "no actionable pharmacogenomic variant on record"
                framing = FRAMING[status]
        else:
            status, rule = judge(prior, judged_all, history_on_record, direction, entry_consecutive)
            framing = FRAMING[status]
        trend = trend_of([o["value"] for o in judged_all[-6:]])
        prior_val = dict(prior["value"])
        prior_val["level"] = prior["level"]
        prior_val["direction"] = direction
        prior_val["observation_count"] = len(_group_by_date(
            [o for o in judged_all if in_range(o["value"], o.get("low"), o.get("high")) is not None]
        ))
        conn.execute("""
            INSERT INTO prior_phenotype_status
                (user_id, entry_key, prior_label, prior_type, prior_value, prior_percentile, prior_tier,
                 prior_available, observed, latest_observed, trend, status, rule, framing, map_version,
                 apoe_excluded, evaluated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (user_id, entry_key, apoe_excluded) DO UPDATE SET
                prior_label = EXCLUDED.prior_label, prior_type = EXCLUDED.prior_type,
                prior_value = EXCLUDED.prior_value, prior_percentile = EXCLUDED.prior_percentile,
                prior_tier = EXCLUDED.prior_tier, prior_available = EXCLUDED.prior_available,
                observed = EXCLUDED.observed, latest_observed = EXCLUDED.latest_observed, trend = EXCLUDED.trend,
                status = EXCLUDED.status, rule = EXCLUDED.rule, framing = EXCLUDED.framing,
                map_version = EXCLUDED.map_version, evaluated_at = now()
        """, [user_id, entry["key"], entry["prior"].get("label"), entry["prior"].get("type", "prs"),
              json.dumps(prior_val), prior["percentile"], prior["tier"], prior["available"],
              json.dumps(observed), json.dumps(latest), trend, status, rule, framing, cfg.get("version"),
              excluded_version])
        if excluded_version:
            continue
        summary[status] = summary.get(status, 0) + 1
        log(f"{entry['key']}: {status} — {rule}")
    keys = [e["key"] for e in cfg.get("entries") or []]
    if keys:
        placeholders = ",".join("?" for _ in keys)
        conn.execute(f"DELETE FROM prior_phenotype_status WHERE user_id = ? AND entry_key NOT IN ({placeholders})",
                     [user_id, *keys])
        # An excluded version whose score lost its excluded artifact leaves.
        # With none left, every excluded row (NOT IN (NULL) matches nothing).
        xkeys = [e["key"] for e, x in versions if x]
        xnot = f" AND entry_key NOT IN ({','.join('?' for _ in xkeys)})" if xkeys else ""
        conn.execute(f"DELETE FROM prior_phenotype_status WHERE user_id = ? AND COALESCE(apoe_excluded, false){xnot}",
                     [user_id, *xkeys])
    conn.commit()
    return summary


def run_stage_for_all(conn, log: Optional[Log] = None) -> set:
    users = [r["user_id"] for r in conn.execute(
        "SELECT DISTINCT user_id FROM variants WHERE user_id IS NOT NULL").fetchall()]
    done = set()
    for uid in users:
        try:
            run_stage(conn, uid, log=log)
            done.add(uid)
        except Exception as e:  # noqa: BLE001
            logger.exception("prior_phenotype failed for %s: %s", uid, e)
    return done


def load_status(conn, user_id, entry_key: Optional[str] = None) -> list[dict[str, Any]]:
    q = "SELECT * FROM prior_phenotype_status WHERE user_id = ?"
    params: list = [user_id]
    if entry_key:
        q += " AND entry_key = ?"
        params.append(entry_key)
    q += " ORDER BY entry_key"
    out = []
    for r in conn.execute(q, params).fetchall():
        d = dict(r)
        for k in ("prior_value", "observed", "latest_observed"):
            if isinstance(d.get(k), str):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    pass
        d["evaluated_at"] = str(d.get("evaluated_at"))
        out.append(d)
    # A prior resting on APOE or an Alzheimer's score leaves while APOE is
    # not shown (HUD-66); a prior that is a withheld score is withheld
    # (HUD-109 review S1): the observed measures stay, the prior goes.
    from .disclosure import apoe_hidden, mentions_apoe, row_is_apoe, withheld_prior, withheld_score_ids
    for d in out:
        d["apoe_excluded"] = bool(d.get("apoe_excluded"))
    if out and not apoe_hidden(conn, user_id):
        return [d for d in out if not d["apoe_excluded"]]       # never both (HUD-109)
    if out:
        # An entry evaluated from a score's APOE-excluded version replaces
        # the full one (HUD-109 phase B1); otherwise a withheld score's prior
        # is withheld.
        have_x = {d["entry_key"] for d in out if d["apoe_excluded"]}
        out = [d for d in out if d["apoe_excluded"] or d["entry_key"] not in have_x]
        withheld = withheld_score_ids(conn, user_id)
        pgs_of = {e["key"]: e["prior"].get("pgs_id") for e in load_map().get("entries") or []}
        out = [withheld_prior(d) if not d["apoe_excluded"] and pgs_of.get(d.get("entry_key")) in withheld
               and "prs" in str(d.get("prior_type") or "prs") else d for d in out]
        out = [d for d in out if not (row_is_apoe(d) or mentions_apoe(
            d.get("entry_key"), d.get("prior_label"), d.get("prior_value")))]
    return out


def entries_for_biomarker(canonical_id: str) -> list[dict]:
    """Map entries whose observed measures include this biomarker."""
    return [e for e in load_map().get("entries") or []
            if any(o.get("canonical_id") == canonical_id for o in e.get("observed") or [])]


def entries_for_pgs(pgs_id: str) -> list[dict]:
    return [e for e in load_map().get("entries") or [] if e["prior"].get("pgs_id") == pgs_id]
