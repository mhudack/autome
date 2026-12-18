#!/usr/bin/env python3
"""Build 26-population 1000 Genomes centroids in the exact 887-AIM PCA space.

Reads `backend/data/prs_reference/ancestry_panel.json` (WITHOUT modifying it,
so PRS config hashes and reference artifacts stay untouched), fetches the exact
887 marker genotypes for all 3,202 high-coverage 1000 Genomes samples via
remote `tabix`, projects every sample onto the stored standardized loadings,
verifies that recomputed superpopulation centroids match `ancestry_panel.json`,
and writes all 26 population centroids to:

    backend/data/ancestry/subpop_centroids.json

Run offline (needs numpy + tabix):
    .venv/bin/python pipeline/ancestry_subpops.py
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "pipeline"))
from prs_reference import KG_PANEL, SUPERPOPS, _gt_alleles, kg_vcf_url  # noqa: E402

PANEL_PATH = os.path.join(REPO, "backend", "data", "prs_reference", "ancestry_panel.json")
OUT_PATH = os.path.join(REPO, "backend", "data", "ancestry", "subpop_centroids.json")

POP_META: dict[str, dict[str, str]] = {
    # EUR
    "CEU": {"name": "Northern & Western European (CEU)", "official": "Utah Residents (CEPH) with Northern and Western European Ancestry", "region": "Northern & Western Europe", "superpopulation": "EUR"},
    "FIN": {"name": "Finnish", "official": "Finnish in Finland", "region": "Northern Europe", "superpopulation": "EUR"},
    "GBR": {"name": "British", "official": "British in England and Scotland", "region": "Northern & Western Europe", "superpopulation": "EUR"},
    "IBS": {"name": "Iberian (Spain)", "official": "Iberian Population in Spain", "region": "Southern Europe", "superpopulation": "EUR"},
    "TSI": {"name": "Tuscan (Italy)", "official": "Toscani in Italia", "region": "Southern Europe", "superpopulation": "EUR"},
    # AFR
    "ACB": {"name": "African Caribbean (Barbados)", "official": "African Caribbeans in Barbados", "region": "African Diaspora (Americas)", "superpopulation": "AFR"},
    "ASW": {"name": "African Ancestry (SW USA)", "official": "Americans of African Ancestry in SW USA", "region": "African Diaspora (Americas)", "superpopulation": "AFR"},
    "ESN": {"name": "Esan (Nigeria)", "official": "Esan in Nigeria", "region": "West Africa", "superpopulation": "AFR"},
    "GWD": {"name": "Gambian", "official": "Gambian in Western Divisions in the Gambia", "region": "West Africa", "superpopulation": "AFR"},
    "LWK": {"name": "Luhya (Kenya)", "official": "Luhya in Webuye, Kenya", "region": "East Africa", "superpopulation": "AFR"},
    "MSL": {"name": "Mende (Sierra Leone)", "official": "Mende in Sierra Leone", "region": "West Africa", "superpopulation": "AFR"},
    "YRI": {"name": "Yoruba (Nigeria)", "official": "Yoruba in Ibadan, Nigeria", "region": "West Africa", "superpopulation": "AFR"},
    # EAS
    "CDX": {"name": "Dai (Southwest China)", "official": "Chinese Dai in Xishuangbanna, China", "region": "East & Southeast Asia", "superpopulation": "EAS"},
    "CHB": {"name": "Han Chinese (Beijing)", "official": "Han Chinese in Beijing, China", "region": "East Asia", "superpopulation": "EAS"},
    "CHS": {"name": "Southern Han Chinese", "official": "Southern Han Chinese", "region": "East Asia", "superpopulation": "EAS"},
    "JPT": {"name": "Japanese", "official": "Japanese in Tokyo, Japan", "region": "East Asia", "superpopulation": "EAS"},
    "KHV": {"name": "Kinh (Vietnam)", "official": "Kinh in Ho Chi Minh City, Vietnam", "region": "Southeast Asia", "superpopulation": "EAS"},
    # SAS
    "BEB": {"name": "Bengali (Bangladesh)", "official": "Bengali from Bangladesh", "region": "South Asia", "superpopulation": "SAS"},
    "GIH": {"name": "Gujarati", "official": "Gujarati Indian from Houston, Texas", "region": "South Asia", "superpopulation": "SAS"},
    "ITU": {"name": "Telugu", "official": "Indian Telugu from the UK", "region": "South Asia", "superpopulation": "SAS"},
    "PJL": {"name": "Punjabi", "official": "Punjabi from Lahore, Pakistan", "region": "South Asia", "superpopulation": "SAS"},
    "STU": {"name": "Sri Lankan Tamil", "official": "Sri Lankan Tamil from the UK", "region": "South Asia", "superpopulation": "SAS"},
    # AMR
    "CLM": {"name": "Colombian", "official": "Colombians from Medellin, Colombia", "region": "Latin America", "superpopulation": "AMR"},
    "MXL": {"name": "Mexican Ancestry", "official": "Mexican Ancestry from Los Angeles, USA", "region": "Latin America", "superpopulation": "AMR"},
    "PEL": {"name": "Peruvian", "official": "Peruvians from Lima, Peru", "region": "Latin America", "superpopulation": "AMR"},
    "PUR": {"name": "Puerto Rican", "official": "Puerto Ricans from Puerto Rico", "region": "Latin America", "superpopulation": "AMR"},
}


def load_full_panel() -> dict[str, tuple[str, str]]:
    """Return {sample_id: (population, superpopulation)} from the 1000G 3202 pedigree file."""
    req = urllib.request.Request(KG_PANEL, headers={"User-Agent": "fulldna-ancestry/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = r.read().decode()
    out: dict[str, tuple[str, str]] = {}
    header = None
    for line in text.splitlines():
        cols = line.split()
        if not cols:
            continue
        if header is None:
            header = cols
            continue
        row = dict(zip(header, cols))
        sid = row.get("SampleID")
        pop = row.get("Population")
        sp = row.get("Superpopulation")
        if sid and pop and sp:
            out[sid] = (pop, sp)
    return out


def _alt_dosage(gt_field: str, ref: str, alt: str) -> float:
    pair = _gt_alleles(gt_field, ref, [alt])
    if pair is None:
        return np.nan
    return float(sum(1 for a in pair if a == alt))


def _fetch_chrom(chrom: str, chrom_markers: list[tuple[int, dict]]) -> tuple[str, list[str], dict[int, np.ndarray]]:
    """Fetch exact panel marker dosages for one chromosome via remote tabix."""
    by_key: dict[tuple[int, str, str], int] = {
        (int(m["pos"]), m["ref"], m["alt"]): idx for idx, m in chrom_markers
    }
    positions = sorted({int(m["pos"]) for _, m in chrom_markers})
    with tempfile.NamedTemporaryFile("w", suffix=".bed", delete=False) as bed:
        for pos in positions:
            bed.write(f"{chrom}\t{pos - 1}\t{pos}\n")
        bedpath = bed.name
    url = kg_vcf_url(chrom)
    try:
        last_err = ""
        for attempt in (1, 2, 3):
            proc = subprocess.run(
                ["tabix", "-h", "-R", bedpath, url],
                capture_output=True, text=True, timeout=300,
            )
            if proc.returncode == 0:
                break
            last_err = proc.stderr.strip()
            time.sleep(2 * attempt)
        else:
            raise RuntimeError(f"tabix failed on {chrom}: {last_err}")
    finally:
        os.unlink(bedpath)

    samples: list[str] = []
    dosages: dict[int, np.ndarray] = {}
    for line in proc.stdout.splitlines():
        if line.startswith("##"):
            continue
        cols = line.split("\t")
        if line.startswith("#CHROM"):
            samples = cols[9:]
            continue
        if len(cols) < 10:
            continue
        key = (int(cols[1]), cols[3], cols[4])
        marker_idx = by_key.get(key)
        if marker_idx is None:
            continue
        ref, alt = cols[3], cols[4]
        dos = np.fromiter(
            (_alt_dosage(field, ref, alt) for field in cols[9:]),
            dtype=np.float64,
            count=len(samples),
        )
        dosages[marker_idx] = dos
    return chrom, samples, dosages


def main() -> None:
    t0 = time.time()
    with open(PANEL_PATH) as f:
        panel = json.load(f)

    markers = panel["markers"]
    loadings = np.asarray(panel["loadings"], dtype=np.float64)  # (M, K)
    stored_centroids = panel["centroids"]
    k = int(panel["k"])
    n_markers = len(markers)
    print(f"Loaded {n_markers} AIMs (k={k}) from {os.path.relpath(PANEL_PATH, REPO)}")

    sample_meta = load_full_panel()
    print(f"Loaded 1000G population panel: {len(sample_meta)} samples")

    by_chrom: dict[str, list[tuple[int, dict]]] = {}
    for idx, m in enumerate(markers):
        by_chrom.setdefault(m["chrom"], []).append((idx, m))

    samples: list[str] | None = None
    all_dosages: dict[int, np.ndarray] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(_fetch_chrom, chrom, cm): chrom
            for chrom, cm in by_chrom.items()
        }
        for fut in concurrent.futures.as_completed(futs):
            chrom, chrom_samples, chrom_dos = fut.result()
            if samples is None:
                samples = chrom_samples
            elif samples != chrom_samples:
                raise RuntimeError(f"Sample order mismatch on {chrom}")
            all_dosages.update(chrom_dos)
            print(f"  {chrom}: matched {len(chrom_dos)}/{len(by_chrom[chrom])} markers", flush=True)

    assert samples is not None
    if len(all_dosages) != n_markers:
        raise RuntimeError(f"Expected {n_markers} markers, matched {len(all_dosages)}")

    # Assemble samples x markers matrix and project onto the EXACT stored mean/sd/loadings.
    X = np.empty((len(samples), n_markers), dtype=np.float64)
    means = np.empty(n_markers, dtype=np.float64)
    sds = np.empty(n_markers, dtype=np.float64)
    for i, m in enumerate(markers):
        col = all_dosages[i]
        mu = float(m["mean"])
        sd = float(m["sd"]) or 1.0
        means[i] = mu
        sds[i] = sd
        X[:, i] = np.where(np.isnan(col), mu, col)

    Z = (X - means) / sds
    scores = Z @ loadings  # (n_samples, K)

    # Verify recomputed superpopulation centroids match ancestry_panel.json!
    max_diff = 0.0
    for sp in SUPERPOPS:
        idx = [i for i, s in enumerate(samples) if (sample_meta.get(s) or (None, None))[1] == sp]
        recomputed = scores[idx].mean(axis=0)
        stored = np.asarray(stored_centroids[sp], dtype=np.float64)
        diff = float(np.max(np.abs(recomputed - stored)))
        max_diff = max(max_diff, diff)
        print(f"  Verify {sp} (n={len(idx)}): max |recomputed - stored| = {diff:.5f}")
    if max_diff > 0.05:
        raise RuntimeError(f"Superpopulation centroid mismatch too large: {max_diff:.5f}")

    # Compute 26-population centroids.
    populations: dict[str, dict] = {}
    for pop_code in sorted(POP_META):
        meta = POP_META[pop_code]
        idx = [i for i, s in enumerate(samples) if (sample_meta.get(s) or (None, None))[0] == pop_code]
        if not idx:
            raise RuntimeError(f"No samples found for population {pop_code}")
        sp_set = {sample_meta[samples[i]][1] for i in idx}
        if sp_set != {meta["superpopulation"]}:
            raise RuntimeError(f"Superpopulation mismatch for {pop_code}: {sp_set} vs {meta['superpopulation']}")
        centroid = np.round(scores[idx].mean(axis=0), 4).tolist()
        # Within-population spread (mean Euclidean distance to centroid in k-PC space)
        spread = float(np.mean(np.linalg.norm(scores[idx] - scores[idx].mean(axis=0), axis=1)))
        populations[pop_code] = {
            "code": pop_code,
            "name": meta["name"],
            "official_name": meta["official"],
            "region": meta["region"],
            "superpopulation": meta["superpopulation"],
            "n": len(idx),
            "centroid": centroid,
            "spread": round(spread, 3),
        }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    out = {
        "build": "GRCh38",
        "reference_panel": "1000G high-coverage 3202",
        "panel_source": "backend/data/prs_reference/ancestry_panel.json",
        "k": k,
        "n_markers": n_markers,
        "n_samples": len(samples),
        "superpop_verification_max_abs_diff": round(max_diff, 5),
        "populations": populations,
    }
    with open(OUT_PATH, "w") as f:
        json.dump(out, f, indent=2)
    print(f"Wrote {len(populations)} population centroids in {time.time() - t0:.1f}s -> {os.path.relpath(OUT_PATH, REPO)}")


if __name__ == "__main__":
    main()
