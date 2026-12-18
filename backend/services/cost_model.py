"""Cost per user: pricing what services/usage.py recorded (HUD-38).

Three parts:

* rates() — the rate table: list prices (Anthropic API for AI, Fly for the
  machines and volumes), $0 for the free third-party APIs, and the fixed
  costs. Every number is a list price to confirm on the invoice. Override
  any of it with COST_RATES_JSON (a JSON object merged over the defaults).
* build_summary() — pure: events, storage snapshots and who-is-what in;
  out come two views that are never added together:
    unit economics  what each person costs at API rates, as if nothing ran on
                    the subscription: the number pricing needs.
    cash burn       what the month actually costs: fixed costs (machines,
                    volumes, the subscription) plus metered API-key spend.
  plus the typical free / heavy / genome user, the one-time cost of a genome
  import (kept out of the monthly run rate), a per-feature breakdown and the
  flags. Tested without a database.
* load_summary() / snapshot_storage() — the database halves.

Who is what (there is no billing yet, so these are stated definitions,
returned with every summary as DEFINITIONS):

  active     used the app that month: a weekly_activity row first seen in it.
             Background work (the 04:00 weather and geocoding loop, a
             scheduled re-run) never makes anyone active.
  operator   an OPERATORS account. Shown, never typical.
  genome     has a whole-genome source (wgs_vcf or genome_bundle) imported
             before the month ended.
  heavy      the paid proxy until billing exists: active, non-genome,
             non-operator, in the top quarter of the month's server-paid AI
             calls by rank, and above the group's median.
  free       every other active, non-genome, non-operator person.

"Typical" is the median person in a group, with n beside it; a group of
fewer than MIN_GROUP people has no typical figure ("too few people") and
the summary carries the report's estimate instead.

Nothing here outputs an address or a name: people are user ids. Operator
status is decided from addresses inside load_summary and discarded there.
"""

from __future__ import annotations

import json
import logging
import os
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

GB = 1024 ** 3
SECONDS_PER_MONTH = 30.44 * 24 * 3600
MIN_GROUP = 5

DEFAULT_RATES: dict[str, Any] = {
    "as_of": "2026-10-11",
    "label": "list prices, not checked against an invoice",
    # USD per million tokens, Anthropic first-party API list prices (the
    # claude-api reference's model table, cached Oct 6 2026; cache reads for
    # Opus 5.5 and Sonnet 5.5 at 0.05x input per the live pricing page's
    # footnote, checked by finance Oct 11 2026). cache_write is
    # the 5-minute cache (1.25x input); cache_write_1h the 1-hour cache (2x
    # input). Haiku 5.5's price doubles fivefold for prompts over 100k tokens.
    "ai_models": {
        "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20,
                            "cache_write": 5.00, "cache_write_1h": 8.00},
        "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10,
                              "cache_write": 2.50, "cache_write_1h": 4.00},
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01,
                             "cache_write": 0.125, "cache_write_1h": 0.20,
                             "long_context": {"above_input_tokens": 100_000,
                                              "input": 0.50, "output": 2.50}},
        "claude-fable-5-1": {"input": 10.00, "output": 50.00, "cache_read": 0.25,
                             "cache_write": 12.50, "cache_write_1h": 20.00},
        "claude-opus-5": {"input": 5.00, "output": 25.00, "cache_read": 0.50,
                          "cache_write": 6.25, "cache_write_1h": 10.00},
    },
    "ai_default_model": "claude-opus-5-5",
    # A server-paid run that reported nothing (the operator's session; a
    # timeout) is ESTIMATED at this many tokens, and shown as an estimate.
    "ai_unmetered_call_tokens": {"input": 20000, "output": 1500},
    # Fly, lhr (docs.fly.io/about/pricing, Oct 11 2026): performance-2x is
    # $74.89/month with 4 GB, $6.81 per extra GB. Restored to 16 GB under
    # HUD-511 (Dec 5 2026; 8 GB Nov 2–Dec 5 2026 under HUD-429).
    "machine_usd_per_month": 156.61,
    "volume_usd_per_gb_month": 0.15,          # provisioned capacity
    "db_usd_per_gb_month": 0.15,
    "db_replication_factor": 2,               # fulldna-db primary + replica
    # Used bytes cost more than the volume price: volumes are provisioned
    # ahead of use (imports need 2x free), and snapshots copy them. Applied to
    # every used GB, files and database alike.
    "storage_effective_multiplier": 1.6,
    "snapshot_usd_per_gb_month": 0.08,
    "snapshot_free_gb": 10,
    # Fixed monthly costs; None is "not set" and shown that way.
    "fixed_usd_per_month": {
        "app_machine": 156.61,
        "db_machines": 102.13,                # 2x performance-1x 4 GB, lhr (HUD-429)
        "claude_subscription": None,
    },
    # Provisioned volume sizes, unattached volumes included (Fly bills them).
    # Sizes as measured Nov 2, 2026: the live app volume and the database
    # volumes. The three unattached ones (50 GB) were deleted that day
    # (HUD-429); Fly bills any new one like any other.
    "provisioned_volume_gb": {"app": 20, "db": 40, "unattached": 0},
    "snapshot_gb": None,
    "external_api_usd_per_call": {"nominatim": 0.0, "postcodes_io": 0.0, "open_meteo": 0.0},
}

# The report's estimates (docs/cost-per-user.md), shown where a group is too
# small for a typical figure.
DOC_ESTIMATES = {
    "free": "under $0.05 own Claude; $1–$3 shared fallback",
    "heavy": "under $0.10 own Claude; $7–$15 shared fallback",
    "genome": "$1–$2 storage plus use; $6–$12 per import, one-time",
}

DEFINITIONS = {
    "active": "Used the app in the month (signed in and did something). Background jobs don't count.",
    "operator": "Runs the service. Listed, never counted as typical.",
    "genome": "Has imported a whole genome.",
    "heavy": "Stands in for paid: the busiest quarter of people by AI requests we paid for, "
             "and above the median.",
    "free": "Everyone else who was active.",
    "typical": "The median person in the group. A group of fewer than five has no typical figure; "
               "the report's estimate is shown instead.",
    "measured": "AI requests we paid for, priced from token counts or the cost Claude reported, plus "
                "storage from the latest daily measurement and third-party API calls.",
    "estimated": "AI requests we paid for that reported no token counts, priced at a standard size "
                 "per request.",
    "unit_economics": "What each person costs at API list prices, as if nothing ran on the subscription.",
    "cash_burn": "What the month costs in cash: fixed costs plus metered API spend.",
    "one_time": "A genome import's processing and DNA insights, counted once, outside the monthly cost.",
}

COMPONENT_LABELS = {
    "ai": "AI", "storage": "Storage", "external": "Third-party APIs",
    "compute": "Genome processing", "insights": "DNA insights",
}

ONE_TIME_FEATURES = frozenset({"dna_insights"})
IMPORT_JOBS = frozenset({"vcf", "genome", "array"})
OPEN_METEO_DAILY_LIMIT = 10_000
NOMINATIM_PER_SECOND = 1


def rates() -> dict:
    """DEFAULT_RATES with COST_RATES_JSON merged over it (one level deep)."""
    out = json.loads(json.dumps(DEFAULT_RATES))
    raw = os.getenv("COST_RATES_JSON")
    if raw:
        try:
            over = json.loads(raw)
            if isinstance(over, dict):
                for k, v in over.items():
                    if isinstance(v, dict) and isinstance(out.get(k), dict):
                        out[k].update(v)
                    else:
                        out[k] = v
        except ValueError:
            logger.warning("COST_RATES_JSON is not valid JSON; using the defaults")
    return out


# ─── Pricing one event ───────────────────────────────────────────────


def _num(meta: dict, key: str) -> float:
    v = meta.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def ai_paid_by_server(meta: dict) -> bool:
    """"own" is the person's login or key: free to us. "server" and
    "unknown" (a timeout, an older broker) count as the server's."""
    return meta.get("billing") != "own"


def token_price(meta: dict, r: dict) -> Optional[float]:
    """USD for the run's reported tokens at list price, or None if it
    reported none."""
    models = r.get("ai_models") or {}
    model = meta.get("model") if meta.get("model") in models else r.get("ai_default_model")
    p = dict(models.get(model) or {})
    inp, out = _num(meta, "input_tokens"), _num(meta, "output_tokens")
    cr, cw = _num(meta, "cache_read_tokens"), _num(meta, "cache_write_tokens")
    cw1h = min(_num(meta, "cache_write_1h_tokens"), cw)
    if not (inp or out or cr or cw):
        return None
    # The long-prompt tier is per request. A multi-turn run reports its turns'
    # tokens summed, so judge the average turn, not the total.
    lc = p.get("long_context")
    per_turn = (inp + cr + cw) / max(1.0, _num(meta, "turns"))
    if isinstance(lc, dict) and per_turn > lc.get("above_input_tokens", float("inf")):
        p["input"], p["output"] = lc.get("input", p.get("input", 0)), lc.get("output", p.get("output", 0))
    return (inp * p.get("input", 0) + out * p.get("output", 0) + cr * p.get("cache_read", 0)
            + (cw - cw1h) * p.get("cache_write", 0)
            + cw1h * p.get("cache_write_1h", p.get("cache_write", 0))) / 1e6


def price_ai(meta: dict, r: dict) -> tuple[float, float, Optional[float]]:
    """(measured USD, estimated USD, token-priced USD or None) for one
    server-paid AI event.

    Measured prefers the CLI's own total_cost_usd (it prices every model the
    run used, cache TTLs included), then the reported tokens at list price.
    A run that reported neither is estimated. A failed API request isn't
    billed, so it costs nothing."""
    priced = token_price(meta, r)
    if meta.get("path") == "api" and meta.get("ok") is False and priced is None:
        return 0.0, 0.0, None
    if _num(meta, "reported_cost_usd"):
        return _num(meta, "reported_cost_usd"), 0.0, priced
    if priced is not None:
        return priced, 0.0, priced
    models = r.get("ai_models") or {}
    p = models.get(r.get("ai_default_model")) or {}
    est = r.get("ai_unmetered_call_tokens") or {}
    return 0.0, (est.get("input", 0) * p.get("input", 0) + est.get("output", 0) * p.get("output", 0)) / 1e6, None


def cash_ai(meta: dict, measured: float) -> float:
    """Cash for one AI event: only the API key is billed per request; the
    CLI, the tenant fallback and the operator session run on the subscription."""
    return measured if meta.get("path") == "api" else 0.0


# ─── The summary ─────────────────────────────────────────────────────


@dataclass
class PersonMonth:
    user_id: Optional[int]
    ai_calls_server: int = 0
    ai_calls_own: int = 0
    ai_calls_unmetered: int = 0
    ai_input_tokens: int = 0
    ai_output_tokens: int = 0
    ai_wall_s: float = 0.0
    ai_usd: float = 0.0
    ai_usd_estimated: float = 0.0
    ai_usd_reported: float = 0.0          # measured from the CLI's own figure...
    ai_usd_reported_at_tokens: float = 0.0  # ...and the same runs at list price
    external_calls: int = 0
    external_usd: float = 0.0
    db_gb: float = 0.0
    file_gb: float = 0.0
    genome_storage_gb: float = 0.0
    storage_usd: float = 0.0
    storage_complete: bool = True
    storage_measured_on: Optional[str] = None
    cash_usd: float = 0.0
    # One-time (a genome import), outside the monthly run rate.
    imports: int = 0
    compute_seconds: float = 0.0
    compute_usd: float = 0.0
    insights_usd: float = 0.0
    insights_usd_estimated: float = 0.0

    @property
    def measured_usd(self) -> float:
        return self.ai_usd + self.storage_usd + self.external_usd

    @property
    def one_time_usd(self) -> float:
        return self.compute_usd + self.insights_usd + self.insights_usd_estimated

    def row(self) -> dict:
        r = lambda v: round(v, 4)  # noqa: E731
        return {
            "user_id": self.user_id,
            "ai_calls_server": self.ai_calls_server, "ai_calls_own": self.ai_calls_own,
            "ai_calls_unmetered": self.ai_calls_unmetered,
            "ai_input_tokens": self.ai_input_tokens, "ai_output_tokens": self.ai_output_tokens,
            "ai_wall_s": round(self.ai_wall_s, 1),
            "ai_usd": r(self.ai_usd), "ai_usd_estimated": r(self.ai_usd_estimated),
            "external_calls": self.external_calls, "external_usd": r(self.external_usd),
            "db_gb": r(self.db_gb), "file_gb": r(self.file_gb),
            "genome_storage_gb": r(self.genome_storage_gb),
            "storage_usd": r(self.storage_usd), "storage_complete": self.storage_complete,
            "storage_measured_on": self.storage_measured_on,
            "measured_usd": r(self.measured_usd), "estimated_usd": r(self.ai_usd_estimated),
            "cash_usd": r(self.cash_usd),
            "one_time": {"imports": self.imports, "compute_seconds": round(self.compute_seconds, 1),
                         "compute_usd": r(self.compute_usd), "insights_usd": r(self.insights_usd),
                         "insights_usd_estimated": r(self.insights_usd_estimated),
                         "total_usd": r(self.one_time_usd)},
        }


def _median(vs: list[float]) -> Optional[float]:
    return round(statistics.median(vs), 4) if vs else None


def _group_stats(people: list[PersonMonth], kind: str, recorded: bool) -> dict:
    n = len(people)
    base = {"n": n, "too_few": n < MIN_GROUP, "not_recorded": not recorded,
            "doc_estimate": DOC_ESTIMATES.get(kind)}
    if not recorded or n < MIN_GROUP:
        return {**base, "median_measured_usd": None, "median_estimated_usd": None,
                "mean_measured_usd": None, "p90_measured_usd": None, "median_breakdown": None}
    measured = sorted(p.measured_usd for p in people)
    p90 = measured[min(n - 1, int(round(0.9 * (n - 1))))]
    return {**base,
            "median_measured_usd": _median(measured),
            "median_estimated_usd": _median([p.ai_usd_estimated for p in people]),
            "mean_measured_usd": round(statistics.fmean(measured), 4),
            "p90_measured_usd": round(p90, 4),
            "median_breakdown": {
                "ai": _median([p.ai_usd for p in people]),
                "storage": _median([p.storage_usd for p in people]),
                "external": _median([p.external_usd for p in people]),
                "ai_calls_server": _median([float(p.ai_calls_server) for p in people]),
            }}


def classify(people: dict, *, active: set, genome: set, operators: set) -> dict:
    """user_id -> 'operator' | 'genome' | 'heavy' | 'free' for active people."""
    out: dict[int, str] = {}
    rest = []
    for uid in sorted(active):
        if uid in operators:
            out[uid] = "operator"
        elif uid in genome:
            out[uid] = "genome"
        else:
            rest.append(uid)
    # By rank, not by a threshold: call counts are small integers with many
    # ties, and "at or above the 75th percentile" took nearly everyone.
    calls = {u: (people[u].ai_calls_server if u in people else 0) for u in rest}
    median = statistics.median(calls.values()) if calls else 0
    ranked = sorted(rest, key=lambda u: (-calls[u], u))
    heavy = {u for u in ranked[:max(1, len(rest) // 4)] if calls[u] > max(median, 0)}
    for uid in rest:
        out[uid] = "heavy" if uid in heavy else "free"
    return out


def fixed_costs(r: dict) -> dict:
    """The month's fixed costs, item by item; None where a rate isn't set."""
    items: dict[str, Optional[float]] = dict(r.get("fixed_usd_per_month") or {})
    vol = float(r.get("volume_usd_per_gb_month") or 0)
    for name, gb in (r.get("provisioned_volume_gb") or {}).items():
        items[f"volume_{name}"] = None if gb is None else round(float(gb) * vol, 2)
    snap = r.get("snapshot_gb")
    items["snapshots"] = None if snap is None else round(
        max(0.0, float(snap) - float(r.get("snapshot_free_gb") or 0))
        * float(r.get("snapshot_usd_per_gb_month") or 0), 2)
    known = [v for v in items.values() if isinstance(v, (int, float))]
    return {"items": items, "known_usd": round(sum(known), 2),
            "not_set": sorted(k for k, v in items.items() if v is None)}


def _ts(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            return None
    return None


def build_summary(month: str, events: Iterable[dict], snapshots: Iterable[dict], *,
                  active: set, genome: set, operators: set,
                  recording_since: Optional[datetime] = None,
                  r: Optional[dict] = None) -> dict:
    """The dashboard's whole answer for one month. Pure."""
    r = r or rates()
    start, end = month_bounds(month)
    rs = _ts(recording_since)
    recorded = rs is not None and rs < end
    people: dict[Optional[int], PersonMonth] = {}
    features: dict[str, dict] = {}
    external: dict[str, int] = {}
    meteo_days: dict[str, int] = {}
    nominatim_seconds: dict[str, int] = {}
    machine_per_s = float(r.get("machine_usd_per_month") or 0) / SECONDS_PER_MONTH

    def person(uid) -> PersonMonth:
        if uid not in people:
            people[uid] = PersonMonth(uid)
        return people[uid]

    for e in events:
        uid = e.get("user_id")
        meta = e.get("meta") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        cat = e.get("category")
        units = float(e.get("units") or 0)
        p = person(uid)
        if cat == "ai":
            feat = str(meta.get("feature") or "other")
            f = features.setdefault(feat, {"feature": feat, "calls": 0, "server_calls": 0,
                                           "input_tokens": 0, "output_tokens": 0,
                                           "measured_usd": 0.0, "estimated_usd": 0.0,
                                           "one_time": feat in ONE_TIME_FEATURES})
            f["calls"] += 1
            p.ai_wall_s += _num(meta, "wall_ms") / 1000
            if not ai_paid_by_server(meta):
                p.ai_calls_own += 1
                continue
            measured, estimated, at_tokens = price_ai(meta, r)
            if _num(meta, "reported_cost_usd") and at_tokens is not None:
                p.ai_usd_reported += measured
                p.ai_usd_reported_at_tokens += at_tokens
            p.cash_usd += cash_ai(meta, measured)
            f["server_calls"] += 1
            f["input_tokens"] += int(_num(meta, "input_tokens"))
            f["output_tokens"] += int(_num(meta, "output_tokens"))
            f["measured_usd"] += measured
            f["estimated_usd"] += estimated
            if feat in ONE_TIME_FEATURES:
                p.insights_usd += measured
                p.insights_usd_estimated += estimated
                continue
            p.ai_calls_server += 1
            p.ai_calls_unmetered += 1 if estimated else 0
            p.ai_input_tokens += int(_num(meta, "input_tokens") + _num(meta, "cache_read_tokens")
                                     + _num(meta, "cache_write_tokens"))
            p.ai_output_tokens += int(_num(meta, "output_tokens"))
            p.ai_usd += measured
            p.ai_usd_estimated += estimated
        elif cat == "genome_compute":
            p.compute_seconds += units
            p.compute_usd += units * machine_per_s
            if meta.get("job") in IMPORT_JOBS and meta.get("ok") is not False:
                p.imports += 1
        elif cat == "external_api":
            prov = str(meta.get("provider") or "other")
            external[prov] = external.get(prov, 0) + 1
            p.external_calls += 1
            usd = float((r.get("external_api_usd_per_call") or {}).get(prov, 0) or 0)
            p.external_usd += usd
            p.cash_usd += usd
            at = _ts(e.get("occurred_at"))
            if at is not None:
                if prov == "open_meteo":
                    d = at.date().isoformat()
                    meteo_days[d] = meteo_days.get(d, 0) + 1
                elif prov == "nominatim":
                    s = at.replace(microsecond=0).isoformat()
                    nominatim_seconds[s] = nominatim_seconds.get(s, 0) + 1

    from . import r2_storage as _r2
    vol = float(r.get("volume_usd_per_gb_month") or 0)
    dbr = float(r.get("db_usd_per_gb_month") or 0) * float(r.get("db_replication_factor") or 1)
    mult = float(r.get("storage_effective_multiplier") or 1)
    r2_file_rate = float(r.get("r2_usd_per_gb_month", 0.015))
    file_rate_effective = r2_file_rate if _r2.is_uploads_configured() else (vol * mult)
    for s in snapshots:
        p = person(s.get("user_id"))
        parts = [s.get(k) for k in ("db_bytes_genome", "db_bytes_other",
                                    "file_bytes_genome", "file_bytes_other")]
        p.storage_complete = all(v is not None for v in parts)
        dbg, dbo, fg, fo = (int(v or 0) for v in parts)
        p.db_gb, p.file_gb = (dbg + dbo) / GB, (fg + fo) / GB
        p.genome_storage_gb = (dbg + fg) / GB
        p.storage_usd = (p.db_gb * dbr * mult) + (p.file_gb * file_rate_effective)
        m = s.get("measured_on")
        p.storage_measured_on = m.isoformat() if hasattr(m, "isoformat") else (str(m) if m else None)

    shared = people.pop(None, None)
    kinds = classify(people, active=set(active), genome=genome, operators=operators)
    groups: dict[str, list[PersonMonth]] = {"free": [], "heavy": [], "genome": [], "operator": []}
    rows, imports = [], []
    for uid in sorted(set(people) | set(active)):
        p = person(uid)
        kind = kinds.get(uid, "inactive")
        if kind in groups:
            groups[kind].append(p)
        rows.append({**p.row(), "type": kind, "active": uid in active})
        if p.imports or p.one_time_usd:
            imports.append({"user_id": uid, "type": kind, "operator": uid in operators,
                            **p.row()["one_time"]})

    fixed = fixed_costs(r)
    n_active = len([u for u in active if u not in operators])
    everyone = list(people.values()) + ([shared] if shared else [])
    metered_cash = sum(p.cash_usd for p in everyone)
    import_totals = [i["total_usd"] for i in imports if i["imports"]]
    reported = sum(p.ai_usd_reported for p in everyone)
    at_tokens = sum(p.ai_usd_reported_at_tokens for p in everyone)

    return {
        "month": month,
        "recording_since": rs.isoformat() if rs else None,
        "recorded": recorded,
        "rates": r,
        "definitions": DEFINITIONS,
        "labels": COMPONENT_LABELS,
        "min_group": MIN_GROUP,
        # Unit economics: per person, at API rates. Never added to cash burn.
        "typical": {k: _group_stats(groups[k], k, recorded) for k in ("free", "heavy", "genome")},
        "one_time": {
            "imports": imports,
            "median_import_usd": _median(import_totals) if len(import_totals) >= MIN_GROUP else None,
            "n": len(import_totals), "too_few": len(import_totals) < MIN_GROUP,
            "doc_estimate": "$6–$12 of DNA insights plus under $0.15 of processing",
        },
        # Cash burn: the month in cash. Never added to unit economics.
        "cash": {
            "fixed": fixed,
            "metered_usd": round(metered_cash, 2),
            "known_total_usd": round(fixed["known_usd"] + metered_cash, 2),
            "active_users": n_active,
            "per_active_user_usd": round((fixed["known_usd"] + metered_cash) / n_active, 2)
            if n_active else None,
        },
        "reported_vs_tokens": {"reported_usd": round(reported, 4),
                               "at_list_price_usd": round(at_tokens, 4),
                               "difference_usd": round(reported - at_tokens, 4)},
        "users": rows,
        "by_feature": sorted(({**f, "measured_usd": round(f["measured_usd"], 4),
                               "estimated_usd": round(f["estimated_usd"], 4)}
                              for f in features.values()),
                             key=lambda f: -(f["measured_usd"] + f["estimated_usd"])),
        "shared": (shared.row() if shared else None),
        "external_calls": external,
        "flags": flags(meteo_days=meteo_days, nominatim_seconds=nominatim_seconds,
                       people=everyone),
    }


def flags(*, meteo_days: dict, nominatim_seconds: dict, people: list) -> list[dict]:
    """What this month's numbers say about the limits that make cost
    non-linear. The standing explanations are in docs/cost-per-user.md."""
    out = []
    if meteo_days:
        day, n = max(meteo_days.items(), key=lambda kv: kv[1])
        out.append({"key": "open_meteo", "value": n, "limit": OPEN_METEO_DAILY_LIMIT, "on": day,
                    "text": f"Open-Meteo: {n:,} calls on the busiest day, of the free tier's "
                            f"{OPEN_METEO_DAILY_LIMIT:,}."})
    if nominatim_seconds:
        sec, n = max(nominatim_seconds.items(), key=lambda kv: kv[1])
        out.append({"key": "nominatim", "value": n, "limit": NOMINATIM_PER_SECOND, "on": sec,
                    "text": f"Nominatim: {n} lookups in the busiest second, of the public "
                            f"server's {NOMINATIM_PER_SECOND}."})
    unmetered = sum(p.ai_calls_unmetered for p in people)
    if unmetered:
        out.append({"key": "unmetered_ai", "value": unmetered, "limit": None, "on": None,
                    "text": f"{unmetered:,} AI requests the service paid for reported no token "
                            "counts and are estimated."})
    incomplete = sum(1 for p in people if not p.storage_complete)
    if incomplete:
        out.append({"key": "storage_incomplete", "value": incomplete, "limit": None, "on": None,
                    "text": f"Storage for {incomplete:,} people was only partly measured."})
    return out


# ─── The database halves ─────────────────────────────────────────────


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """'2026-10' -> (Oct 1 00:00 UTC, Nov 1 00:00 UTC). ValueError if malformed."""
    if not isinstance(month, str) or len(month) != 7 or month[4] != "-":
        raise ValueError("month must be YYYY-MM")
    y, m = (int(x) for x in month.split("-", 1))
    if not (2000 <= y <= 2100 and 1 <= m <= 12):
        raise ValueError("month must be YYYY-MM")
    start = datetime(y, m, 1, tzinfo=timezone.utc)
    end = datetime(y + (m == 12), 1 if m == 12 else m + 1, 1, tzinfo=timezone.utc)
    return start, end


def _ids(conn, sql: str, params=()) -> set:
    return {int(r["user_id"]) for r in conn.execute(sql, params).fetchall() if r["user_id"] is not None}


def operator_ids(conn) -> set:
    """Operator accounts' ids. Addresses are read here and go no further."""
    from ..auth.config import auth_config
    out = set()
    # Agents (HUD-240) are never operators, and have no address worth reading.
    for r in conn.execute("SELECT id, email FROM users WHERE kind = 'person'").fetchall():
        try:
            if r["email"] and auth_config.is_operator(r["email"]):
                out.add(int(r["id"]))
        except Exception:  # noqa: BLE001
            continue
    return out


def load_summary(conn, month: str) -> dict:
    start, end = month_bounds(month)
    events = [dict(r) for r in conn.execute(
        "SELECT user_id, category, units, meta, occurred_at FROM usage_events "
        "WHERE occurred_at >= %s AND occurred_at < %s", (start, end)).fetchall()]
    snapshots = [dict(r) for r in conn.execute(
        "SELECT DISTINCT ON (user_id) user_id, measured_on, db_bytes_genome, db_bytes_other, "
        "db_rows, file_bytes_genome, file_bytes_other FROM usage_storage_snapshots "
        "WHERE measured_on < %s ORDER BY user_id, measured_on DESC", (end.date(),)).fetchall()]
    active = _ids(conn, "SELECT DISTINCT user_id FROM weekly_activity "
                        "WHERE first_at >= %s AND first_at < %s", (start, end))
    genome = _ids(conn, "SELECT DISTINCT user_id FROM genome_sources "
                        "WHERE kind IN ('wgs_vcf', 'genome_bundle') AND imported_at < %s", (end,))
    since = conn.execute("SELECT min(occurred_at) AS t FROM usage_events").fetchone()
    return build_summary(month, events, snapshots, active=active, genome=genome,
                         operators=operator_ids(conn),
                         recording_since=(since or {}).get("t") if since else None)


# ─── Storage snapshot ────────────────────────────────────────────────

GENOME_TABLE_PREFIXES = ("variants", "genome_", "user_allele", "user_gene", "user_clinvar",
                         "user_callable", "user_locus", "user_haplogroups", "user_ancestry", "user_apoe",
                         "prs_", "pharmcat_", "gene_assessments", "wgs_analyses",
                         "absolute_risk", "dna_", "variant_density", "prior_phenotype")
GENOME_FILE_SUFFIXES = (".vcf", ".vcf.gz", ".bcf", ".tbi", ".csi", ".genome", ".cram", ".crai",
                        ".bam", ".bai")

_PER_PERSON_RELATIONS = (
    "SELECT c.relname AS name FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'user_id' AND NOT a.attisdropped "
    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'm')"
)


def statement_timeout_ms() -> int:
    try:
        return max(1000, int(os.getenv("COST_SNAPSHOT_STATEMENT_TIMEOUT_MS", "600000")))
    except ValueError:
        return 600000


def is_genome_table(name: str) -> bool:
    return name.startswith(GENOME_TABLE_PREFIXES)


def db_bytes_by_user(conn) -> tuple[dict[int, dict], dict]:
    """(user_id -> {db_bytes_genome, db_bytes_other, db_rows}, failures).

    Each per-person table's total size (indexes and TOAST included),
    apportioned by row share. Each count runs under statement_timeout; a
    table that fails is named in `failures` (by kind) so the caller writes
    NULL for that kind rather than an undercount."""
    out: dict[int, dict] = {}
    failed = {"genome": [], "other": []}
    conn.execute(f"SET statement_timeout = {statement_timeout_ms()}")
    try:
        for rel in [r["name"] for r in conn.execute(_PER_PERSON_RELATIONS).fetchall()]:
            if not rel.replace("_", "").isalnum():
                continue   # identifiers only; the name is interpolated below
            kind = "genome" if is_genome_table(rel) else "other"
            try:
                size = int(conn.execute("SELECT pg_total_relation_size(%s::regclass) AS b",
                                        (f'public."{rel}"',)).fetchone()["b"] or 0)
                from . import db_context
                if db_context.current_mode() == "bound":
                    # Rows per person and nothing else: hh_ops reads no one's rows here (m245).
                    counts = conn.execute("SELECT user_id, n FROM hh_admin.owner_row_counts(%s)", (rel,)).fetchall()
                else:
                    counts = conn.execute(
                        f'SELECT user_id, COUNT(*) AS n FROM public."{rel}" '
                        "WHERE user_id IS NOT NULL GROUP BY user_id").fetchall()
            except Exception as e:  # noqa: BLE001 — a timeout, or one odd table
                logger.warning("cost snapshot: %s not counted (%s)", rel, type(e).__name__)
                failed[kind].append(rel)
                try:
                    conn.rollback()
                    conn.execute(f"SET statement_timeout = {statement_timeout_ms()}")
                except Exception:  # noqa: BLE001
                    pass
                continue
            total = sum(int(c["n"]) for c in counts) or 0
            key = f"db_bytes_{kind}"
            for c in counts:
                try:
                    uid = int(c["user_id"])
                except (TypeError, ValueError):
                    continue
                d = out.setdefault(uid, {"db_bytes_genome": 0, "db_bytes_other": 0, "db_rows": 0})
                d["db_rows"] += int(c["n"])
                if total:
                    d[key] += int(size * int(c["n"]) / total)
    finally:
        try:
            conn.execute("RESET statement_timeout")
        except Exception:  # noqa: BLE001
            pass
    return out, failed


def people_for_files(conn) -> dict:
    """user_id -> account_data.Person for every account, from one read of
    the addresses (load_person reads every account's address per person)."""
    from . import account_data as A
    stored: dict[int, list] = {}
    # Agents (HUD-240) own no uploads or folders.
    for r in conn.execute("SELECT id, email FROM users WHERE kind = 'person'").fetchall():
        stored.setdefault(int(r["id"]), []).insert(0, (r["email"] or "").strip())
    for r in conn.execute("SELECT user_id, email FROM user_identities").fetchall():
        if r["user_id"] is None:
            continue
        a = (r["email"] or "").strip()
        lst = stored.setdefault(int(r["user_id"]), [])
        if a and a not in lst:
            lst.append(a)
    # Each address, with everyone who has it: the folders a person may own
    # outright are the ones no one else's address hashes to.
    holders: dict[str, set] = {}
    for uid, lst in stored.items():
        for a in lst:
            if a:
                holders.setdefault(a, set()).add(uid)
                holders.setdefault(a.lower(), set()).add(uid)
    every = set(holders)
    out = {}
    for uid, lst in stored.items():
        mine = [a for a in lst if a]
        lowered = []
        for a in mine:
            if a.lower() not in lowered:
                lowered.append(a.lower())
        only_mine = {a for a in set(mine) | set(lowered) if holders.get(a) == {uid}}
        out[uid] = A.Person(uid, lowered, every - only_mine, mine)
    return out


def _tree_bytes(path: Path) -> list[tuple[str, int]]:
    out = []
    if path.is_file():
        return [(str(path), path.stat().st_size)]
    for root, _dirs, files in os.walk(path, followlinks=False):
        for f in files:
            p = Path(root) / f
            if not p.is_symlink():
                out.append((str(p), p.stat().st_size))
    return out


def file_bytes_for(conn, person) -> dict:
    """{file_bytes_genome, file_bytes_other} for one person's uploads: the
    folders and referenced files account deletion would remove
    (account_data.plan_files), each file counted once across R2 and local disk.
    Raises on an I/O or R2 error, so the caller records "not measured" rather
    than a partial sum."""
    from . import account_data as A, blob_store
    plan = A.plan_files(conn, person)
    root = A.upload_root()
    # Canonical key -> size so objects present in both R2 and local disk during
    # backfill are never double-counted.
    seen: dict[str, int] = dict(
        blob_store.measure_r2_upload_bytes(plan.dirs, plan.files, plan.wiki_images, root=root)
    )
    for p in list(plan.dirs) + list(plan.files):
        if Path(p).exists():
            for path, size in _tree_bytes(Path(p)):
                k = blob_store.upload_key_for_path(path, root=root) or path
                if k not in seen:
                    seen[k] = size
    for path, shared in plan.wiki_images:
        if not shared and Path(path).exists():
            for f, size in _tree_bytes(Path(path)):
                k = blob_store.wiki_image_key(Path(f).name) or f
                if k not in seen:
                    seen[k] = size
    genome = sum(s for f, s in seen.items() if f.lower().endswith(GENOME_FILE_SUFFIXES))
    return {"file_bytes_genome": genome, "file_bytes_other": sum(seen.values()) - genome}


SNAPSHOT_SQL = (
    "INSERT INTO usage_storage_snapshots (user_id, measured_on, db_bytes_genome, "
    "db_bytes_other, db_rows, file_bytes_genome, file_bytes_other) "
    "SELECT %s, %s, %s, %s, %s, %s, %s WHERE EXISTS (SELECT 1 FROM users WHERE id = %s) "
    "ON CONFLICT (user_id, measured_on) DO UPDATE SET "
    "db_bytes_genome = EXCLUDED.db_bytes_genome, db_bytes_other = EXCLUDED.db_bytes_other, "
    "db_rows = EXCLUDED.db_rows, file_bytes_genome = EXCLUDED.file_bytes_genome, "
    "file_bytes_other = EXCLUDED.file_bytes_other, measured_at = now()"
)


def snapshot_storage(conn, *, today: Optional[date] = None) -> dict:
    """Measure every person's storage and write today's rows. Slow. A kind
    that couldn't be measured is NULL, never 0. Counts only in the return
    value."""
    today = today or datetime.now(timezone.utc).date()
    db, failed = db_bytes_by_user(conn)
    people = people_for_files(conn)
    written = files_failed = 0
    for uid in sorted(people):
        d = db.get(uid, {"db_bytes_genome": 0, "db_bytes_other": 0, "db_rows": 0})
        dbg = None if failed["genome"] else d["db_bytes_genome"]
        dbo = None if failed["other"] else d["db_bytes_other"]
        rows = None if (failed["genome"] or failed["other"]) else d["db_rows"]
        try:
            f = file_bytes_for(conn, people[uid])
        except Exception as e:  # noqa: BLE001
            logger.warning("cost snapshot: files for user %s not measured (%s)", uid, type(e).__name__)
            files_failed += 1
            f = {"file_bytes_genome": None, "file_bytes_other": None}
        cur = conn.execute(SNAPSHOT_SQL, (uid, today, dbg, dbo, rows,
                                          f["file_bytes_genome"], f["file_bytes_other"], uid))
        # Counted only if a row was written: an account deleted mid-snapshot
        # writes nothing (the guard in SNAPSHOT_SQL).
        n = getattr(cur, "rowcount", None)
        if n is None:
            n = getattr(getattr(cur, "_cursor", None), "rowcount", 1)
        written += 1 if n else 0
    conn.commit()
    return {"people": written, "measured_on": today.isoformat(),
            "tables_failed": len(failed["genome"]) + len(failed["other"]),
            "files_failed": files_failed}
