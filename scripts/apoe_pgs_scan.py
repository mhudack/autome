#!/usr/bin/env python3
"""Which selected polygenic scores are led by the APOE region (HUD-66).

A score whose largest absolute weight sits in the APOE region (GRCh38
chr19:44,800,000-45,000,000: NECTIN2, TOMM40, APOE, APOC1, APOC2) reads
largely as an APOE result — an LDL score led by rs7412 is an ε2 call by
another name — so it is hidden with APOE. This walks EVERY score in the
current selection (the one backend/services/pgs_catalog.py derives from
the vendored catalog snapshot), streams its harmonized GRCh38 scoring file
from the PGS Catalog FTP, and records where its top weight sits.

Output: backend/data/pgs_catalog/top_weights.json — {pgs_id: {chr, pos,
weight, n}} plus the selection's hash. mcp_server/test_apoe_preference.py
fails when the selection has a score this file doesn't cover (rerun this)
or when a region-led score is missing from disclosure.APOE_PGS_IDS.

    .venv/bin/python scripts/apoe_pgs_scan.py            # only what's missing
    .venv/bin/python scripts/apoe_pgs_scan.py --all      # rescan everything
    .venv/bin/python scripts/apoe_pgs_scan.py --print-ids

Each file is streamed through curl | gzip -dc | awk; nothing is kept on disk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "backend", "data", "pgs_catalog", "top_weights.json")

# Header-aware: find hm_chr / hm_pos / effect_weight by name, keep the row
# with the largest |weight|. Lines starting with # are metadata.
AWK = r'''
BEGIN { FS = "\t"; best = -1; n = 0 }
/^#/ { next }
!hdr { for (i = 1; i <= NF; i++) { if ($i == "hm_chr") c = i; if ($i == "hm_pos") p = i;
                                   if ($i == "effect_weight") w = i; if ($i == "rsID") r = i;
                                   if ($i == "hm_rsID") hr = i }
       hdr = 1; next }
{ n++; if (!w) next; x = $w + 0; a = (x < 0 ? -x : x);
  if (a > best) { best = a; bc = (c ? $c : ""); bp = (p ? $p : ""); bw = x;
                  br = (hr && $hr != "" ? $hr : (r ? $r : "")) } }
END { printf "%s\t%s\t%s\t%d\t%d\t%s\n", bc, bp, bw, n, (w ? 1 : 0), br }
'''


def selection() -> list[dict]:
    """The selected scores, as pgs_selected computes them, from the snapshot."""
    from backend.services import pgs_catalog as P
    snap = P.load_snapshot()
    rows = P.parse_snapshot(snap)
    by_id = {r["pgs_id"]: r for r in rows}
    rule = set(P.rule_selected_ids(rows))
    fam = {m["pgs_id"] for m in P.family_members(rows)}
    cov = {p["pgs_id"] for p in P.coverage_picks(rows, snap, rule | fam) if p["pgs_id"]}
    exc = {x["pgs_id"] for x in P.FORCE_EXCLUDE}
    ids = sorted((rule | fam | cov) - exc)
    return [by_id[i] for i in ids
            if by_id[i]["scoring_file_url"] and by_id[i]["dev_ancestry_class"] in P.EUR_CLASSES]


def selection_hash(sel: list[dict]) -> str:
    h = hashlib.sha256()
    for r in sel:
        h.update(f"{r['pgs_id']}|{r['scoring_file_url']}\n".encode())
    return h.hexdigest()[:16]


def harmonized_url(pgs_id: str) -> str:
    return (f"https://ftp.ebi.ac.uk/pub/databases/spot/pgs/scores/{pgs_id}/ScoringFiles/"
            f"Harmonized/{pgs_id}_hmPOS_GRCh38.txt.gz")


def scan(pgs_id: str) -> dict:
    cmd = f"curl -sfL --retry 3 '{harmonized_url(pgs_id)}' | gzip -dc | awk '{AWK}'"
    out = subprocess.run(["bash", "-o", "pipefail", "-c", cmd], capture_output=True, text=True, timeout=3600)
    if out.returncode != 0:
        raise RuntimeError(f"{pgs_id}: {out.stderr.strip()[:200] or out.returncode}")
    c, p, w, n, has_w, rsid = out.stdout.rstrip("\n").split("\t")
    # A top variant the catalog could not place on GRCh38 keeps its rsID,
    # so the check can still tell whether it is an APOE site.
    return {"chr": c or None, "pos": int(p) if p.isdigit() else None, "rsid": rsid or None,
            "weight": float(w) if w not in ("", None) else None, "n": int(n), "weights": bool(int(has_w))}


def led(v: dict) -> bool:
    """Top absolute weight in the region, or (unplaced) at a named site."""
    from backend.services.disclosure import in_apoe_region, is_apoe_site
    return in_apoe_region(v.get("chr"), v.get("pos")) or (v.get("chr") is None and is_apoe_site(rsid=v.get("rsid")))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--print-ids", action="store_true")
    ap.add_argument("--ids", nargs="*", help="rescan only these")
    args = ap.parse_args()
    sel = selection()
    data = json.load(open(OUT)) if os.path.exists(OUT) else {"scores": {}}
    done = data.get("scores", {})
    todo = [r["pgs_id"] for r in sel if args.all or r["pgs_id"] not in done
            or r["pgs_id"] in (args.ids or ()) or (done[r["pgs_id"]].get("chr") is None)]
    print(f"{len(sel)} selected; scanning {len(todo)}", flush=True)
    failed = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futs = {pool.submit(scan, i): i for i in todo}
        for k, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            try:
                done[i] = f.result()
                if led(done[i]):
                    print(f"  {i} led by the APOE region: chr{done[i]['chr']}:{done[i]['pos']}", flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append(i)
                print(f"  FAIL {e}", flush=True)
            if k % 25 == 0:
                print(f"  {k}/{len(todo)}", flush=True)
                json.dump({"selection_hash": None, "scores": dict(sorted(done.items()))}, open(OUT, "w"), indent=1)
    complete = not failed and all(r["pgs_id"] in done for r in sel)
    json.dump({"selection_hash": selection_hash(sel) if complete else None,
               "region": "chr19:44800000-45000000 (GRCh38)",
               "scores": dict(sorted(done.items()))}, open(OUT, "w"), indent=1)
    ids = sorted(i for i, v in done.items() if led(v))
    print(f"led by the region: {' '.join(ids)}")
    if failed:
        print(f"{len(failed)} failed: {' '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
