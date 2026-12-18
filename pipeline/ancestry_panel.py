#!/usr/bin/env python3
"""PRS Phase 3a — build a PCA ancestry-inference panel (#56).

Picks a genome-spread set of common biallelic SNPs (AIMs) from the 1000 Genomes
high-coverage GRCh38 panel, runs a standardized PCA over the 3202 reference
samples, and stores the marker list (with per-marker mean/sd), the PC loadings,
and per-superpopulation centroids.

The backend (Phase 3b) projects the user onto these loadings — a pure
matrix-vector multiply, no numpy at runtime — and assigns the nearest
superpopulation, which selects the reference distribution for calibration.

Run offline (needs numpy + tabix):
    /tmp/pavenv/bin/python pipeline/ancestry_panel.py
"""

import json
import os
import subprocess
import sys
import tempfile

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "pipeline"))
from prs_reference import kg_vcf_url, load_panel, _gt_alleles, OUT_DIR, SUPERPOPS  # noqa: E402

WINDOW_STEP = 3_000_000   # one AIM per ~3 Mb
WINDOW_WIDTH = 5_000      # search slice at each window
K = 10                    # principal components
TARGET_MAF = 0.30         # prefer common, informative SNPs
_ACGT = set("ACGT")

# GRCh38 autosome lengths (bp) — only used to lay out search windows.
CHROM_LEN = {
    "chr1": 248956422, "chr2": 242193529, "chr3": 198295559, "chr4": 190214555,
    "chr5": 181538259, "chr6": 170805979, "chr7": 159345973, "chr8": 145138636,
    "chr9": 138394717, "chr10": 133797422, "chr11": 135086622, "chr12": 133275309,
    "chr13": 114364328, "chr14": 107043718, "chr15": 101991189, "chr16": 90338345,
    "chr17": 83257441, "chr18": 80373285, "chr19": 58617616, "chr20": 64444167,
    "chr21": 46709983, "chr22": 50818468,
}


def _alt_dosage(gt_field, ref, alts):
    pair = _gt_alleles(gt_field, ref, alts)
    if pair is None:
        return None
    return sum(1 for a in pair if a == alts[0])  # biallelic: count ALT


def collect_markers():
    """Return (markers, dosage_matrix). markers: list of dicts; dosage_matrix:
    samples x markers alt-dosage (np.float, NaN for missing)."""
    panel = load_panel()
    markers = []
    columns = []          # each: np.array over samples (NaN missing)
    samples = None

    for chrom, length in CHROM_LEN.items():
        wins = list(range(WINDOW_STEP, length - WINDOW_WIDTH, WINDOW_STEP))
        with tempfile.NamedTemporaryFile("w", suffix=".bed", delete=False) as bed:
            for c in wins:
                bed.write(f"{chrom}\t{c}\t{c + WINDOW_WIDTH}\n")
            bedpath = bed.name
        try:
            proc = subprocess.run(["tabix", "-h", "-R", bedpath, kg_vcf_url(chrom)],
                                  capture_output=True, text=True, timeout=900)
        finally:
            os.unlink(bedpath)
        if proc.returncode != 0:
            print(f"  ! tabix {chrom}: {proc.stderr.strip()[:100]}", file=sys.stderr)
            continue

        # Best (closest to TARGET_MAF) biallelic SNP per window index.
        best = {}   # win_idx -> (maf_dist, marker, dosages)
        for line in proc.stdout.splitlines():
            if line.startswith("##"):
                continue
            cols = line.split("\t")
            if line.startswith("#CHROM"):
                if samples is None:
                    samples = cols[9:]
                continue
            if len(cols) < 10:
                continue
            ref, alt = cols[3], cols[4]
            if len(ref) != 1 or len(alt) != 1 or ref not in _ACGT or alt not in _ACGT:
                continue
            pos = int(cols[1])
            widx = (pos - WINDOW_STEP) // WINDOW_STEP
            dos = np.full(len(samples), np.nan)
            ac = an = 0
            for i, field in enumerate(cols[9:]):
                d = _alt_dosage(field, ref, [alt])
                if d is None:
                    continue
                dos[i] = d
                ac += d
                an += 2
            if an == 0:
                continue
            maf = min(ac / an, 1 - ac / an)
            if maf < 0.05:
                continue
            dist = abs(maf - TARGET_MAF)
            if widx not in best or dist < best[widx][0]:
                best[widx] = (dist, {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt}, dos)

        for _, marker, dos in best.values():
            markers.append(marker)
            columns.append(dos)
        print(f"  {chrom}: {len(best)} AIMs (running {len(markers)})")

    X = np.array(columns).T  # samples x markers
    return panel, samples, markers, X


def main():
    print("Building AIM panel from 1000G…")
    panel, samples, markers, X = collect_markers()
    print(f"{len(markers)} AIMs over {len(samples)} samples; running PCA…")

    # Impute missing with column mean, then standardize.
    col_mean = np.nanmean(X, axis=0)
    inds = np.where(np.isnan(X))
    X[inds] = np.take(col_mean, inds[1])
    mean = X.mean(axis=0)
    sd = X.std(axis=0)
    sd[sd == 0] = 1.0
    Z = (X - mean) / sd

    # PCA via SVD; PC scores = U*S, loadings = Vt.T[:, :K].
    U, S, Vt = np.linalg.svd(Z, full_matrices=False)
    loadings = Vt[:K].T                      # markers x K
    scores = Z @ loadings                    # samples x K

    # Per-superpopulation centroids in PC space.
    sp_of = [panel.get(s) for s in samples]
    centroids = {}
    for sp in SUPERPOPS:
        idx = [i for i, p in enumerate(sp_of) if p == sp]
        if idx:
            centroids[sp] = scores[idx].mean(axis=0).round(4).tolist()

    out = {
        "build": "GRCh38",
        "reference_panel": "1000G high-coverage 3202",
        "k": K,
        "markers": [
            {**m, "mean": round(float(mean[i]), 5), "sd": round(float(sd[i]), 5)}
            for i, m in enumerate(markers)
        ],
        "loadings": np.round(loadings, 5).tolist(),   # markers x K
        "centroids": centroids,
        # Per-sample PC scores and population, for the PC-regression
        # calibration of every polygenic score (prs_scoring.fit_pc_regression).
        "sample_pcs": {s: np.round(scores[i], 4).tolist() for i, s in enumerate(samples)},
        "sample_population": {s: sp_of[i] for i, s in enumerate(samples)},
    }
    path = os.path.join(OUT_DIR, "ancestry_panel.json")
    with open(path, "w") as f:
        json.dump(out, f)
    print(f"Wrote {len(markers)} markers, k={K}, centroids {list(centroids)} "
          f"-> {os.path.relpath(path, REPO)}")


if __name__ == "__main__":
    main()
