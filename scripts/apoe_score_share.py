#!/usr/bin/env python3
"""How much of each polygenic score is APOE (HUD-109 §1.4), phase A part.

For every vendored score artifact (backend/data/prs_reference/PGS*.json)
this computes, in each 1000 Genomes superpopulation, exactly:

  region share  Var(the score's region subscore) / Var(the score)
  APOE share    Var(that subscore fitted on ε4 and ε2 allele counts) / Var(the score)

where the region subscore sums the artifact's own weights over the rows an
APOE-excluded version would drop (chr19:44.8–45.0 Mb, or overlapping a
span on the LD list), the genotypes are the 2504 unrelated samples of the
same high-coverage panel the artifacts were built from (one remote bcftools
region query, about 7 MB), and Var(the score) is the artifact's own
reference SD for that superpopulation. Effect alleles are aligned the way
backend/services/prs.py aligns them (the artifacts carry the panel's own
alleles, so no strand flips arise).

Output: backend/data/pgs_catalog/apoe_share.json. The selected (pgsc_calc)
scores' shares need their harmonized scoring files streamed and the
runner's reference distributions; that is phase B (docs/hud-109-phase-b.md)
and the file says so (`selection: null`). Until then REGION_LED_PGS_IDS
plus REGION_WEIGHTED_PGS_IDS stay the gate, and
backend/services/test_apoe_score_share.py checks that every vendored score
with an APOE share >= 0.5% anywhere is in it.

    .venv/bin/python scripts/apoe_score_share.py

Needs bcftools and network to the 1000 Genomes FTP (reuses
scripts/apoe_ld_positions.py's query).
"""

from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import apoe_ld_positions as L  # noqa: E402

OUT = os.path.join(ROOT, "backend", "data", "pgs_catalog", "apoe_share.json")
REF_DIR = os.path.join(ROOT, "backend", "data", "prs_reference")
THRESHOLD = 0.005


def dropped(chrom: str, pos: int, ref: str) -> bool:
    """A row an APOE-excluded score drops: in chr19:44.8–45.0 Mb or on the list."""
    from backend.services import disclosure as DISC
    return DISC.in_apoe_region(chrom, pos) or DISC.position_hidden(chrom, pos, ref)


def _dosages(records, bits, n_haps) -> dict:
    """(pos, ref, alt) -> {pop: [alt count per sample]}."""
    out = {}
    for rec, acc in zip(records, bits):
        per = {}
        for p in L.POPS:
            x = acc[p]
            per[p] = [((x >> (2 * k)) & 1) + ((x >> (2 * k + 1)) & 1) for k in range(n_haps[p] // 2)]
        out[rec] = per
    return out


def _var(y: list[float]) -> float:
    n = len(y)
    m = sum(y) / n
    return sum((v - m) ** 2 for v in y) / n


def _fitted_var(y: list[float], x1: list[int], x2: list[int]) -> float:
    """Variance of the least-squares fit of y on (1, x1, x2)."""
    n = len(y)
    mx1, mx2, my = sum(x1) / n, sum(x2) / n, sum(y) / n
    a = [v - mx1 for v in x1]
    b = [v - mx2 for v in x2]
    c = [v - my for v in y]
    saa = sum(v * v for v in a)
    sbb = sum(v * v for v in b)
    sab = sum(u * v for u, v in zip(a, b))
    sac = sum(u * v for u, v in zip(a, c))
    sbc = sum(u * v for u, v in zip(b, c))
    det = saa * sbb - sab * sab
    if det == 0:
        if saa == 0 and sbb == 0:
            return 0.0
        if saa == 0:
            return (sbc * sbc / sbb) / n
        if sbb == 0 or abs(det) < 1e-12:
            return (sac * sac / saa) / n
    b1 = (sac * sbb - sbc * sab) / det
    b2 = (sbc * saa - sac * sab) / det
    return _var([b1 * u + b2 * v for u, v in zip(a, b)])


def build() -> dict:
    bt = L.bcftools()
    panel = L.fetch_panel()
    with tempfile.TemporaryDirectory() as work:
        samples, body = L.query_region(bt, panel, work)
    records, bits, n_haps = L.parse_haplotypes(samples, body, panel)
    dos = _dosages(records, bits, n_haps)
    e4, e2 = dos[L.E4], dos[L.E2]
    by_pos: dict[int, list] = {}
    for rec in records:
        by_pos.setdefault(rec[0], []).append(rec)
    out = {}
    for path in sorted(p for p in glob.glob(os.path.join(REF_DIR, "PGS*.json"))
                       if re.fullmatch(r"PGS\d{6}\.json", os.path.basename(p))):
        art = json.load(open(path))
        vs = art.get("variants") or []
        region_rows = [v for v in vs if v.get("chrom") in ("chr19", "19") and dropped("chr19", int(v["pos"]), v.get("ref") or "")]
        sub = {p: [0.0] * (n_haps[p] // 2) for p in L.POPS}
        matched = 0
        for v in region_rows:
            eff, oth = (v.get("effect") or "").upper(), (v.get("other") or "").upper()
            hit = None
            for rec in by_pos.get(int(v["pos"]), []):
                _, ref, alt = rec
                if eff == alt and oth in ("", ref):
                    hit = (rec, False)
                    break
                if eff == ref and oth in ("", alt):
                    hit = (rec, True)
                    break
            if not hit:
                continue
            matched += 1
            rec, flip = hit
            w = float(v["weight"])
            for p in L.POPS:
                d = dos[rec][p]
                sub[p] = [s + w * ((2 - g) if flip else g) for s, g in zip(sub[p], d)]
        share = {}
        for p in L.POPS:
            sd = float((art.get("distributions") or {}).get(p, {}).get("sd") or 0)
            if not sd:
                share[p] = None
                continue
            total = sd * sd
            share[p] = {"region": round(_var(sub[p]) / total, 5),
                        "apoe": round(_fitted_var(sub[p], e4[p], e2[p]) / total, 5)}
        out[art["pgs_id"]] = {"trait": art.get("trait"), "n_variants": len(vs), "region_rows": len(region_rows),
                              "dropped_rows": len(region_rows), "matched": matched, "method": "exact",
                              "share": share,
                              "max_apoe_share": max((s["apoe"] for s in share.values() if s), default=0.0)}
    return {
        "generated_by": "scripts/apoe_score_share.py (HUD-109 §1.4, phase A: vendored artifacts)",
        "generated_on": _dt.date.today().isoformat(),
        "panel": L.VCF_URL,
        "input_sha256": hashlib.sha256(body).hexdigest(),
        "dropped_rule": "chr19:44,800,000-45,000,000 or overlapping a span of backend/data/apoe/hidden_positions.tsv",
        "share_rule": "Var(region subscore) and Var(its fit on e4, e2 counts) over the artifact's reference SD^2, "
                      "per 1000G superpopulation (2504 unrelated)",
        "threshold": THRESHOLD,
        "vendored": out,
        "selection": None,
        "selection_hash": None,
        "selection_note": "the selected pgsc_calc scores are phase B (docs/hud-109-phase-b.md)",
    }


def main() -> int:
    data = build()
    with open(OUT, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
    for pid, v in data["vendored"].items():
        if v["region_rows"]:
            shares = " ".join(f"{p} {s['apoe']:.2%}" for p, s in v["share"].items() if s)
            print(f"{pid} region_rows={v['region_rows']} matched={v['matched']} apoe: {shares}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
