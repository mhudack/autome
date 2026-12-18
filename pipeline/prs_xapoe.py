#!/usr/bin/env python3
"""APOE-excluded versions of the vendored polygenic scores (HUD-109 phase B1).

For each vendored artifact with any weight at a position hidden with APOE
(the LD list's spans, or chr19:44,800,000-45,000,000), this writes
`backend/data/prs_reference/PGSxxxxxx.xapoe.json`: the same score with
every such variant removed, and its reference distribution recalibrated by
scoring the 1000 Genomes panel with the reduced variant set — exactly the
way pipeline/prs_reference.py built the full one (same panel, same remote
tabix reads, same alignment). The mean or SD of the full distribution is
never shifted (spec §1.3).

Each artifact also records:
  * `dropped`: the variants taken out (chrom, pos, weight);
  * `flank_apoe_share`: per superpopulation, the share of the excluded
    score's variance that ε4/ε2 dosage still explains through the variants
    it keeps in chr19:44.0-45.8 Mb (spec §4.1; must stay under 0.1%).

    .venv/bin/python pipeline/prs_xapoe.py                 # every score that needs one
    .venv/bin/python pipeline/prs_xapoe.py PGS000019 ...   # these only
    .venv/bin/python pipeline/prs_xapoe.py --verify PGS000019   # also rescore the
                                                           # full set and compare

Needs tabix and bcftools, and network to the 1000 Genomes FTP. Minutes for
a sparse score; PGS002012 (50k sites) is about an hour.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import statistics
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "pipeline"))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import prs_reference as R  # noqa: E402
from prs import ScoreVariant  # noqa: E402  (prs_reference put backend/services on the path)

FLANK = (44_000_000, 45_800_000)
FLANK_MAX = 0.001
ALZHEIMER = ("PGS000334",)


def _load(pgs_id: str) -> dict:
    path = os.path.join(R.OUT_DIR, f"{pgs_id}.json")
    if os.path.exists(path + ".gz"):
        with gzip.open(path + ".gz", "rt") as f:
            return json.load(f)
    with open(path) as f:
        return json.load(f)


def dropped(chrom: str, pos: int, ref: str) -> bool:
    from backend.services import disclosure as DISC
    return DISC.in_apoe_region(chrom, pos) or DISC.position_hidden(chrom, pos, ref)


def needs_xapoe() -> list[str]:
    """Vendored scores with any variant at a hidden position, minus
    Alzheimer's (hidden outright)."""
    from backend.services import disclosure as DISC
    return sorted(DISC.VENDORED_REGION_PGS_IDS - set(ALZHEIMER))


def _variants(art: dict) -> list[ScoreVariant]:
    return [ScoreVariant(chrom=v["chrom"], pos=int(v["pos"]), effect_allele=v["effect"],
                         other_allele=v["other"], weight=float(v["weight"])) for v in art["variants"]]


def _dist(vals: list[float]) -> dict:
    vals = sorted(vals)
    rounded = [round(x, 4) for x in vals]
    return {"n": len(vals), "n_distinct": len(set(rounded)), "mean": round(statistics.fmean(vals), 6),
            "sd": round(statistics.pstdev(vals), 6) if len(vals) > 1 else 0.0, "sorted_scores": rounded}


def _flank_share(art_vars: list[dict], sample_scores: dict, panel: dict) -> dict:
    """§4.1: the variance ε4/ε2 dosage explains in the excluded score
    through the variants it keeps in the flank, per superpopulation, over
    the excluded score's own per-sample variance (2504 unrelated)."""
    import apoe_ld_positions as L
    import apoe_score_share as SS
    flank = [v for v in art_vars if v["chrom"] in ("chr19", "19") and FLANK[0] <= int(v["pos"]) <= FLANK[1]]
    unrelated = L.fetch_panel()
    bt = L.bcftools()
    old = L.WINDOW
    L.WINDOW = FLANK
    try:
        with tempfile.TemporaryDirectory() as work:
            samples, body = L.query_region(bt, unrelated, work)
    finally:
        L.WINDOW = old
    records, bits, n_haps = L.parse_haplotypes(samples, body, unrelated)
    dos = SS._dosages(records, bits, n_haps)
    e4, e2 = dos[L.E4], dos[L.E2]
    by_pos: dict = {}
    for rec in records:
        by_pos.setdefault(rec[0], []).append(rec)
    # Sample order within each pop, as parse_haplotypes laid them out.
    order = {p: [s for s in samples if unrelated.get(s) == p] for p in L.POPS}
    sub = {p: [0.0] * (n_haps[p] // 2) for p in L.POPS}
    for v in flank:
        eff, oth = v["effect"].upper(), (v.get("other") or "").upper()
        for rec in by_pos.get(int(v["pos"]), []):
            _, ref, alt = rec
            flip = None
            if eff == alt and oth in ("", ref):
                flip = False
            elif eff == ref and oth in ("", alt):
                flip = True
            if flip is None:
                continue
            for p in L.POPS:
                sub[p] = [s + float(v["weight"]) * ((2 - g) if flip else g) for s, g in zip(sub[p], dos[rec][p])]
            break
    out = {}
    for p in L.POPS:
        total = SS._var([sample_scores[s] for s in order[p] if s in sample_scores])
        out[p] = round(SS._fitted_var(sub[p], e4[p], e2[p]) / total, 6) if total else None
    return out


def dropped_means(pgs_id: str, art: dict, panel: dict) -> dict:
    """Per superpopulation, the mean of the dropped variants' subscore over
    the same 3202 samples. Linear: full.mean - excluded.mean must equal it
    (the geneticist's check; test_prs_xapoe.py asserts it)."""
    full = _variants(art)
    gone = [v for v, raw in zip(full, art["variants"]) if dropped(v.chrom, v.pos, raw.get("ref") or "")]
    d = R.score_reference(f"{pgs_id}_dropped", gone, panel)
    return {sp: dist["mean"] for sp, dist in d["distributions"].items()}


def rebuild_full(pgs_id: str, panel: dict) -> dict:
    """Rebuild a stale vendored full artifact from the PGS Catalog scoring
    file with today's prs_reference (e.g. PGS001232, built Aug 10 2026,
    before haploid chrX calls were scored: every man's chrX dosages were
    dropped). Keeps the artifact's shape — no per-sample scores, as the
    other vendored artifacts — and updates its index.json entry."""
    old = _load(pgs_id)
    parsed_id, variants = R.load_score(pgs_id)
    art = R.score_reference(parsed_id or pgs_id, variants, panel)
    art.pop("sample_scores", None)
    art["trait"], art["category"] = old.get("trait"), old.get("category", "clinical")
    art["rebuilt"] = "HUD-109 B1: rebuilt with haploid chrX scoring (pipeline/prs_xapoe.py --rebuild-full)"
    with open(os.path.join(R.OUT_DIR, f"{pgs_id}.json"), "w") as fh:
        json.dump(art, fh)
    ipath = os.path.join(R.OUT_DIR, "index.json")
    with open(ipath) as fh:
        index = json.load(fh)
    for e in index["scores"]:
        if e["pgs_id"] == pgs_id:
            e["coverage"], e["n_used"] = art["coverage"], art["n_used"]
    with open(ipath, "w") as fh:
        json.dump(index, fh, indent=2)
    print(f"{pgs_id}: full artifact rebuilt, {art['n_used']} sites; EUR mean {old['distributions']['EUR']['mean']} -> "
          f"{art['distributions']['EUR']['mean']}", flush=True)
    return art


def build(pgs_id: str, panel: dict, verify: bool = False) -> dict:
    t0 = time.time()
    art = _load(pgs_id)
    full = _variants(art)
    keep = [v for v, raw in zip(full, art["variants"]) if not dropped(v.chrom, v.pos, raw.get("ref") or "")]
    gone = [{"chrom": raw["chrom"], "pos": raw["pos"], "weight": raw["weight"]}
            for v, raw in zip(full, art["variants"]) if dropped(v.chrom, v.pos, raw.get("ref") or "")]
    print(f"{pgs_id}: {len(full)} sites, dropping {len(gone)}", flush=True)
    x = R.score_reference(f"{pgs_id}_xAPOE", keep, panel)
    check = None
    if verify:
        f = R.score_reference(f"{pgs_id}_verify", full, panel)
        # The same samples, the same mean and SD to 6 places, and sorted
        # scores within one unit of their 4-place rounding (the artifact's
        # sums ran in another order).
        per = {}
        for sp, a in art["distributions"].items():
            b = f["distributions"].get(sp) or {}
            diffs = [abs(x - y) for x, y in zip(a["sorted_scores"], b.get("sorted_scores") or [])]
            per[sp] = {"n": a["n"] == b.get("n"), "mean": a["mean"] == b.get("mean"), "sd": a["sd"] == b.get("sd"),
                       "max_sorted_diff": round(max(diffs), 6) if diffs else None}
        ok = all(v["n"] and v["mean"] and v["sd"] and (v["max_sorted_diff"] or 0) <= 1.0001e-4 for v in per.values())
        check = {"full_rescored_matches_artifact": ok, "per_population": per}
        print(f"  verify: full rescore reproduces the vendored artifact: {ok}", flush=True)
    flank = _flank_share(x["variants"], x["sample_scores"], panel)
    out = {
        "pgs_id": pgs_id,
        "apoe_excluded": True,
        "build": "GRCh38",
        "reference_panel": art.get("reference_panel"),
        "reference_version": art.get("reference_version"),
        "trait": art.get("trait"),
        "category": art.get("category"),
        "n_score_variants": art.get("n_score_variants"),
        "n_used": x["n_used"],
        "n_used_full": art.get("n_used"),
        "coverage": round(x["n_used"] / art["n_score_variants"], 4) if art.get("n_score_variants") else 0.0,
        "skipped_chromosomes": x.get("skipped_chromosomes", []),
        "site_counts": x.get("site_counts"),
        "effect_allele_freq": x["effect_allele_freq"],
        "variants": x["variants"],
        "distributions": x["distributions"],
        "dropped": gone,
        "dropped_rule": "chr19:44,800,000-45,000,000 or overlapping a span of backend/data/apoe/hidden_positions.tsv",
        "flank_apoe_share": flank,
        "dropped_subscore_mean": dropped_means(pgs_id, art, panel),
        "method": "1000G panel rescored with the reduced variant set (pipeline/prs_xapoe.py)",
        "built_seconds": round(time.time() - t0, 1),
    }
    if check:
        out["verification"] = check
    path = os.path.join(R.OUT_DIR, f"{pgs_id}.xapoe.json")
    with open(path, "w") as fh:
        json.dump(out, fh)
    print(f"  wrote {os.path.relpath(path, REPO)} in {out['built_seconds']}s; flank APOE share {flank}", flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--rebuild-full", action="store_true",
                    help="rebuild the vendored full artifact first (stale builds), then the excluded one")
    ap.add_argument("--dropped-only", action="store_true",
                    help="only add dropped_subscore_mean to existing .xapoe.json files")
    args = ap.parse_args()
    ids = args.ids or needs_xapoe()
    panel = R.load_panel()
    for pid in ids:
        if args.dropped_only:
            path = os.path.join(R.OUT_DIR, f"{pid}.xapoe.json")
            with open(path) as fh:
                x = json.load(fh)
            x["dropped_subscore_mean"] = dropped_means(pid, _load(pid), panel)
            with open(path, "w") as fh:
                json.dump(x, fh)
            print(f"{pid}: dropped_subscore_mean {x['dropped_subscore_mean']}", flush=True)
            continue
        if args.rebuild_full:
            rebuild_full(pid, panel)
        build(pid, panel, verify=args.verify)
    return 0


if __name__ == "__main__":
    sys.exit(main())
