#!/usr/bin/env python3
"""PRS panel alleles at A/T and C/G sites, for the chip strand rule (HUD-71 §1).

A homozygous chip call of the GRCh38 base's complement is a hom-alt only
when the site's known alleles are exactly {R, complement(R)}. This builds the
PRS side of that evidence: for every position in the harmonized GRCh38
scoring file of every selected score (the 844 `pgs_selected` computes, as
scripts/apoe_pgs_scan.py derives them from the vendored snapshot), plus the
ref/effect/other of every in-app artifact, the UNION of the alleles any row
names there:

  * position hm_chr/hm_pos (normalized to chrN; empty → skipped);
  * alleles effect_allele, other_allele and each `/`-separated
    hm_inferOtherAllele, single A/C/G/T letters only;
  * rows with hm_match_chr or hm_match_pos `False` are skipped.

Only positions whose union holds A and T, or C and G, are written (no other
site can confirm a call), and nothing in the APOE region
(disclosure.APOE_REGION, chr19:44.8–45.0 Mb), which PRS is never consulted
about (§1.5). One addition to §1.2's single-letter rule: where some score
names an indel allele at a position whose letters are exactly a
complementary pair, the position is left out — the indel is a third allele,
and without this PGS001232's A>AGG at chr6:116792598 would gain a scored
site on a chip (the scorer aligns a confirmed T/T there).

Output: backend/data/pgs_catalog/panel_alleles.tsv.gz (`chrom pos alleles
n_scores`, alleles as sorted letters), with a header carrying the
selection hash and the scores that could not be read. Migration m180 loads
it into prs_panel_alleles; backend/services/test_panel_alleles.py fails when
its hash differs from the selection's.

    .venv/bin/python scripts/build_panel_alleles.py            # all 844, ~1 h
    .venv/bin/python scripts/build_panel_alleles.py --jobs 12

Each file is streamed through curl | gzip -dc | awk; nothing is kept on disk.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import gzip
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import numpy as np          # the 900M-row aggregation; the tests use union_py instead
except ImportError:             # pragma: no cover — CI has no numpy, and needs only AWK + union_py
    np = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
OUT = os.path.join(ROOT, "backend", "data", "pgs_catalog", "panel_alleles.tsv.gz")
ARTIFACTS = os.path.join(ROOT, "backend", "data", "prs_reference")

CHROMS = [str(i) for i in range(1, 23)] + ["X", "Y", "MT"]
CHROM_INDEX = {c: i + 1 for i, c in enumerate(CHROMS)}
CHROM_NAME = {i + 1: ("chrM" if c == "MT" else f"chr{c}") for i, c in enumerate(CHROMS)}
BIT = {"A": 1, "C": 2, "G": 4, "T": 8}
LETTERS = "ACGT"
INDEL = 16      # some score names an allele longer than one base here

# Header-aware; emits "<chrom index> <pos> <allele bitmask>" per usable row.
# Bit 16: an allele the table can't spell (an indel: two or more bases, or
# "-"), which is a third allele at the site like any other.
AWK = r'''
BEGIN { FS = "\t"; split("1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 X Y MT", cs, " ");
        for (i = 1; i <= 25; i++) ci[cs[i]] = i; ci["M"] = 25 }
/^#/ { next }
!hdr { for (i = 1; i <= NF; i++) { h[$i] = i } hdr = 1;
       if (!("hm_chr" in h) || !("hm_pos" in h)) { print "NOHM" > "/dev/stderr"; exit 3 } next }
{ c = $(h["hm_chr"]); sub(/^chr/, "", c); p = $(h["hm_pos"]);
  if (c == "" || !(c in ci) || p !~ /^[0-9]+$/) next;
  if (("hm_match_chr" in h) && $(h["hm_match_chr"]) == "False") next;
  if (("hm_match_pos" in h) && $(h["hm_match_pos"]) == "False") next;
  delete seen;
  if ("effect_allele" in h) seen[toupper($(h["effect_allele"]))] = 1;
  if ("other_allele" in h) seen[toupper($(h["other_allele"]))] = 1;
  if ("hm_inferOtherAllele" in h) { n = split($(h["hm_inferOtherAllele"]), xs, "/");
       for (k = 1; k <= n; k++) seen[toupper(xs[k])] = 1 }
  m = ("A" in seen) * 1 + ("C" in seen) * 2 + ("G" in seen) * 4 + ("T" in seen) * 8;
  for (a in seen) if (a == "-" || a ~ /^[ACGT][ACGT]+$/) { m += 16; break }
  if (m) print ci[c], p, m }
'''


def awk_rows(text: str) -> list[tuple[int, int, int]]:
    """Parse AWK's output: (chrom index, pos, allele bitmask) per row."""
    vals = [int(x) for x in text.split()]
    return [tuple(vals[i:i + 3]) for i in range(0, len(vals), 3)]


def union_py(scores: dict[str, list[tuple[int, int, int]]]) -> dict[tuple[str, int], tuple[str, int]]:
    """The whole build in plain Python, for a handful of rows: {(chrom, pos):
    (alleles, n_scores)} over the positions `keep` would write. The tests
    hold the slice the fixtures use to this, and this to AWK's output."""
    from backend.services.disclosure import in_apoe_region
    masks: dict = {}
    counts: dict = {}
    for _sid, rows in scores.items():
        seen = set()
        for ci, pos, m in rows:
            k = (ci, pos)
            masks[k] = masks.get(k, 0) | m
            seen.add(k)
        for k in seen:
            counts[k] = counts.get(k, 0) + 1
    out = {}
    for (ci, pos), m in masks.items():
        if not ((m & 9) == 9 or (m & 6) == 6):
            continue
        if m & INDEL and bin(m & 15).count("1") == 2:
            continue
        chrom = CHROM_NAME[ci]
        if in_apoe_region(chrom, pos):
            continue
        out[(chrom, pos)] = ("".join(a for a in LETTERS if m & BIT[a]), counts[(ci, pos)])
    return out


def harmonized_url(pgs_id: str) -> str:
    return (f"https://ftp.ebi.ac.uk/pub/databases/spot/pgs/scores/{pgs_id}/ScoringFiles/"
            f"Harmonized/{pgs_id}_hmPOS_GRCh38.txt.gz")


def _awk() -> str:
    for cand in ("gawk", "awk"):
        if subprocess.run(["bash", "-c", f"command -v {cand}"], capture_output=True).returncode == 0:
            return cand
    raise SystemExit("no awk")


def dedupe(keys: np.ndarray, masks: np.ndarray, counts: np.ndarray):
    """Group by key: OR the masks, sum the counts."""
    if not len(keys):
        return keys, masks, counts
    order = np.argsort(keys, kind="stable")
    keys, masks, counts = keys[order], masks[order], counts[order]
    starts = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]])
    return keys[starts], np.bitwise_or.reduceat(masks, starts), np.add.reduceat(counts, starts)


def to_arrays(rows: np.ndarray):
    """(n, 3) [chrom index, pos, mask] → one score's (keys, masks, counts=1)."""
    keys = (rows[:, 0].astype(np.int64) << 32) | rows[:, 1].astype(np.int64)
    masks = rows[:, 2].astype(np.uint8)
    k, m, _ = dedupe(keys, masks, np.zeros(len(keys), dtype=np.uint32))
    return k, m, np.ones(len(k), dtype=np.uint32)


def scan(pgs_id: str, awk: str, tries: int = 4) -> np.ndarray:
    """One score's rows. A truncated transfer (EBI drops long ones: "gzip:
    unexpected end of file") is retried from the start; a file that fails
    every time is reported, never half-read."""
    import time
    cmd = f"curl -sfL --retry 5 --retry-delay 5 '{harmonized_url(pgs_id)}' | gzip -dc | {awk} '{AWK}'"
    for attempt in range(tries):
        out = subprocess.run(["bash", "-o", "pipefail", "-c", cmd], capture_output=True, timeout=4 * 3600)
        if out.returncode == 0:
            break
        if attempt == tries - 1:
            raise RuntimeError(f"{pgs_id}: {out.stderr.decode(errors='replace').strip()[:200] or out.returncode}")
        time.sleep(10 * (attempt + 1))
    # Text → int64 in C; a Python list of 40M byte strings would not fit eight times over.
    flat = np.fromstring(out.stdout.decode("ascii"), dtype=np.int64, sep=" ") if out.stdout.strip() \
        else np.zeros(0, dtype=np.int64)
    return flat.reshape(-1, 3)


def artifact_rows(selected: set[str]) -> tuple[np.ndarray, list[str]]:
    """ref/effect/other of every in-app artifact. A score that is also in
    the selection already counts once through its harmonized file."""
    rows, ids = [], []
    for path in sorted(glob.glob(os.path.join(ARTIFACTS, "PGS*.json"))):
        d = json.load(open(path))
        ids.append(d.get("pgs_id"))
        for v in d.get("variants") or []:
            c = str(v.get("chrom") or "").removeprefix("chr")
            if c == "M":
                c = "MT"
            if c not in CHROM_INDEX or v.get("pos") is None:
                continue
            m = 0
            for k in ("ref", "effect", "other"):
                a = str(v.get(k) or "").upper()
                if a in BIT:
                    m |= BIT[a]
                elif a == "-" or (len(a) > 1 and set(a) <= set(LETTERS)):
                    m |= INDEL
            if m:
                rows.append((CHROM_INDEX[c], int(v["pos"]), m))
    return np.array(rows, dtype=np.int64).reshape(-1, 3), ids


def keep(keys: np.ndarray, masks: np.ndarray) -> np.ndarray:
    """Positions that can confirm (A+T or C+G in the union), outside the
    APOE region. A union that is exactly a complementary pair plus an indel
    allele is left out: the indel is a third allele the table can't spell,
    so the pair must not confirm there (a row of three or four letters
    vetoes on its own and stays)."""
    from backend.services.disclosure import APOE_REGION
    at = (masks & 9) == 9
    cg = (masks & 6) == 6
    snv = masks & 15
    n_letters = (snv & 1) + ((snv >> 1) & 1) + ((snv >> 2) & 1) + ((snv >> 3) & 1)
    indel_pair = ((masks & INDEL) != 0) & (n_letters == 2)
    chrom = keys >> 32
    pos = keys & 0xFFFFFFFF
    apoe = (chrom == CHROM_INDEX["19"]) & (pos >= APOE_REGION[1]) & (pos <= APOE_REGION[2])
    return (at | cg) & ~apoe & ~indel_pair


def write(path: str, keys, masks, counts, header: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        for k, v in header.items():
            gz.write(f"# {k}={json.dumps(v, sort_keys=True)}\n".encode())
        gz.write(b"chrom\tpos\talleles\tn_scores\n")
        buf = []
        for k, m, n in zip(keys.tolist(), masks.tolist(), counts.tolist()):
            letters = "".join(a for a in LETTERS if m & BIT[a])
            buf.append(f"{CHROM_NAME[k >> 32]}\t{k & 0xFFFFFFFF}\t{letters}\t{min(n, 32767)}\n")
            if len(buf) >= 100_000:
                gz.write("".join(buf).encode())
                buf = []
        gz.write("".join(buf).encode())
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--limit", type=int, help="first N scores only (a dry run; no hash written)")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    if np is None:
        raise SystemExit("numpy is needed for the full build (pip install numpy)")

    from apoe_pgs_scan import selection, selection_hash
    sel = selection()
    ids = [r["pgs_id"] for r in sel]
    todo = ids[: args.limit] if args.limit else ids
    print(f"{len(sel)} selected; streaming {len(todo)}", flush=True)

    awk = _awk()
    lock = threading.Lock()
    pending: list[tuple] = []
    state = {"keys": np.zeros(0, np.int64), "masks": np.zeros(0, np.uint8),
             "counts": np.zeros(0, np.uint32), "pending_rows": 0, "rows": 0}

    def consolidate():
        ks = [state["keys"]] + [p[0] for p in pending]
        ms = [state["masks"]] + [p[1] for p in pending]
        cs = [state["counts"]] + [p[2] for p in pending]
        state["keys"], state["masks"], state["counts"] = dedupe(np.concatenate(ks), np.concatenate(ms),
                                                                np.concatenate(cs))
        pending.clear()
        state["pending_rows"] = 0

    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futs = {pool.submit(scan, i, awk): i for i in todo}
        for n, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            try:
                rows = f.result()
            except Exception as e:  # noqa: BLE001
                failed.append(i)
                print(f"  FAIL {e}", flush=True)
                continue
            k, m, c = to_arrays(rows)
            with lock:
                pending.append((k, m, c))
                state["pending_rows"] += len(k)
                state["rows"] += len(rows)
                if state["pending_rows"] > 150_000_000:
                    consolidate()
            if n % 25 == 0:
                print(f"  {n}/{len(todo)} scores, {state['rows']:,} rows", flush=True)

    art, art_ids = artifact_rows(set(ids))
    if len(art):
        k, m, c = to_arrays(art)
        # Artifacts of selected scores add alleles, not a second score count.
        c[:] = 0 if all(a in set(ids) for a in art_ids) else 1
        pending.append((k, m, c))
    consolidate()
    keys, masks, counts = state["keys"], state["masks"], state["counts"]
    sel_mask = keep(keys, masks)
    print(f"{len(keys):,} positions in the union; {int(sel_mask.sum()):,} can confirm a palindromic call",
          flush=True)
    keys, masks, counts = keys[sel_mask], masks[sel_mask], counts[sel_mask]
    complete = not failed and not args.limit
    header = {
        "selection_hash": selection_hash(sel) if complete else None,
        "n_scores": len(todo) - len(failed),
        "scores_missing": sorted(failed),
        "artifacts": sorted(a for a in art_ids if a),
        "region_excluded": "chr19:44800000-45000000 (GRCh38)",
        "indel_pairs_excluded": True,
        "built": dt.date.today().isoformat(),
        "n_sites": int(len(keys)),
    }
    write(args.out, keys, masks, counts, header)
    print(f"wrote {args.out}: {len(keys):,} sites; {len(failed)} scores unreadable", flush=True)
    from backend.services.panel_alleles import file_sha256
    print(f"SHA-256 {file_sha256(args.out)}\n  paste into backend/services/panel_alleles.py VENDORED_SHA256 "
          "(the loader refuses any other file)", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
