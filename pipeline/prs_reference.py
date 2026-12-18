#!/usr/bin/env python3
"""PRS Phase 2 — build ancestry-matched reference distributions (#56).

For each chosen PGS Catalog score this:
  1. downloads the harmonized GRCh38 scoring file,
  2. pulls the score's sites from the 1000 Genomes high-coverage GRCh38 panel
     (3202 samples) via *remote* tabix range reads — only the needed bytes, no
     multi-GB download,
  3. scores every reference sample with the SAME alignment as the user scorer
     (backend/services/prs.py: strand-aware, A/T & C/G dropped),
  4. groups samples by 1000G superpopulation (EUR/AFR/EAS/SAS/AMR) and writes a
     reference distribution per (score, ancestry) to backend/data/prs_reference/.

The artifacts are what Phase 4 turns into a calibrated percentile. Run offline:
    python pipeline/prs_reference.py
"""

import gzip
import io
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "backend", "services"))
from prs import parse_pgs_scoring_file, effect_dosage, is_strand_ambiguous  # noqa: E402

OUT_DIR = os.path.join(REPO, "backend", "data", "prs_reference")

# The eight clinically-validated conditions (#65), tractable GRCh38-harmonized
# scores. (The "psychiatric excluded" rule that used to live here is gone:
# depression came in 2026-08-10, schizophrenia and bipolar on 2026-08-14.)
SCORES = {
    "PGS000019": "Coronary artery disease",
    "PGS000125": "Type 2 diabetes",
    "PGS000035": "Atrial fibrillation",
    "PGS000061": "LDL cholesterol",
    "PGS000050": "Breast cancer",
    "PGS000714": "Prostate cancer",
    "PGS000859": "Chronic kidney disease",
    "PGS000037": "Asthma",
    # Expansion (2026-08) — every id verified against the PGS Catalog API
    # before being trusted; three of the first guesses resolved to entirely
    # different traits, which is why this list is verified, not remembered.
    "PGS000334": "Late-onset Alzheimer's disease",
    "PGS000055": "Colorectal cancer",
    "PGS000043": "Venous thromboembolism",
    "PGS000339": "Cutaneous melanoma",
    "PGS000350": "Primary open-angle glaucoma",
    "PGS002269": "Age-related macular degeneration",
    "PGS000301": "Systolic blood pressure",
    "PGS000302": "Diastolic blood pressure",
    # Clinical-question expansion (2026-08-10): each answers an open finding
    # in the insights — TSAT 71% without HFE variants, the Long QT pair, the
    # 98.7th-pct glaucoma score with measured-normal pressures, and diagnosed
    # depression. Bipolar was wanted too but both catalog scores are ~950k
    # dense models — intractable here (documented in the insight instead).
    "PGS002031": "Disorders of iron metabolism",
    "PGS000768": "QT interval",
    "PGS000879": "Intraocular pressure",
    "PGS000145": "Depression (ICD-10)",
    # Psychiatric pair (2026-08-14). Both are dense genome-wide models and
    # nothing sparser exists: bipolar has exactly ONE score in the whole
    # catalog (PGS002786, 948,996 variants) and schizophrenia's smallest of
    # five is PGS000133 at 604,645. The largest artifact built here so far is
    # educational attainment at 50,413 sites, which took about an hour of
    # remote tabix — so expect roughly 12h for schizophrenia and 19h for
    # bipolar, and expect some big chromosomes to hit the 1800s timeout twice
    # and drop out, which costs coverage (recorded in the artifact) rather
    # than the run. Build them one at a time, in the background.
    "PGS000133": "Schizophrenia",
    "PGS002786": "Bipolar disorder",
    # Parkinson's: Nalls 2019, the C+T score rather than the 90 genome-wide
    # significant loci — same study, more of the variance, and 1,805 sites is
    # cheap. Twelve PD scores in the catalog; this is the best-powered.
    "PGS000903": "Parkinson's disease",
    # Lewy body dementia was asked for and does NOT exist in the PGS Catalog —
    # no trait, no score, under any spelling. The nearby all-cause dementia
    # scores are Alzheimer's-dominated and would be a proxy wearing another
    # condition's name, so nothing is substituted. Late-onset Alzheimer's is
    # already covered by PGS000334.
}

# For-fun traits — same calibrated machinery, different framing. Verified
# against the catalog API like everything else. The dense education models
# (300k-950k variants) stay out of reach — per-chromosome remote tabix
# blows the 600s timeout above ~100k sites — but the sparser UKB-derived
# scores below fit: ~2,300 sites per chromosome at 50k variants.
FUN_SCORES = {
    "PGS000297": "Height",
    "PGS000906": "Longevity",
    "PGS000336": "Chronotype (morningness)",
    "PGS001123": "Coffee consumption",
    # Smaller score first: education takes ~an hour of remote reads and
    # shouldn't hold the intelligence artifact hostage.
    "PGS001232": "Fluid intelligence",
    "PGS002012": "Educational attainment",
}

# An hour per chromosome. The dense psychiatric scores put 40-80k sites on
# chr1/chr2 and EBI's mirror is not fast; the old 1800s ceiling would have
# skipped the biggest chromosomes of exactly the scores that need them most.
CHROM_TIMEOUT = int(os.environ.get("PRS_CHROM_TIMEOUT", 3600))
BACKOFF_SECONDS = int(os.environ.get("PRS_BACKOFF", 60))

# Artifacts above this many used sites are written gzipped: a 950k-variant
# score is ~130MB of JSON, and `fly deploy` tars the working tree.
GZIP_ABOVE = 100_000


def _write_checkpoint(path, raw, eaf, used_variants, n_used, samples, done, skipped,
                      counts=None):
    """Persist mid-score progress, atomically.

    A dense score is a 12-20 hour walk over 24 chromosomes. Without this, a
    machine bounce at chr20 throws away 16 hours of remote reads — which is
    the single thing most likely to make an overnight run fail to produce
    anything at all.
    """
    tmp = f"{path}.tmp"
    with gzip.open(tmp, "wt") as f:
        json.dump({"raw": raw, "eaf": eaf, "used_variants": used_variants,
                   "n_used": n_used, "samples": samples,
                   "done": sorted(done), "skipped": skipped,
                   "counts": counts or {}}, f)
    os.replace(tmp, path)


PGS_FTP = ("https://ftp.ebi.ac.uk/pub/databases/spot/pgs/scores/"
           "{id}/ScoringFiles/Harmonized/{id}_hmPOS_GRCh38.txt.gz")

KG_BASE = ("https://ftp.1000genomes.ebi.ac.uk/vol1/ftp/data_collections/"
           "1000G_2504_high_coverage")
KG_PANEL = f"{KG_BASE}/20130606_g1k_3202_samples_ped_population.txt"
_KG_DIR = KG_BASE + "/working/20220422_3202_phased_SNV_INDEL_SV/"


def kg_vcf_url(chrom: str) -> str:
    # chrX has a ".v2" suffix in this release; autosomes don't.
    suffix = ".v2" if chrom == "chrX" else ""
    return (f"{_KG_DIR}1kGP_high_coverage_Illumina.{chrom}"
            f".filtered.SNV_INDEL_SV_phased_panel{suffix}.vcf.gz")

SUPERPOPS = ("EUR", "AFR", "EAS", "SAS", "AMR")


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "fulldna-prs/1"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def load_panel() -> dict:
    """sample_id -> superpopulation."""
    text = _fetch(KG_PANEL).decode()
    pop = {}
    header = None
    for line in text.splitlines():
        cols = line.split()
        if header is None:
            header = cols
            continue
        row = dict(zip(header, cols))
        sid = row.get("SampleID")
        sp = row.get("Superpopulation")
        if sid and sp:
            pop[sid] = sp
    return pop


def load_score(pgs_id: str):
    raw = _fetch(PGS_FTP.format(id=pgs_id))
    lines = gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode().splitlines()
    parsed_id, variants = parse_pgs_scoring_file(lines)
    return parsed_id or pgs_id, variants


def _gt_alleles(gt_field, ref, alts):
    """Resolve a sample's GT (e.g. '0|1') to its nucleotides, or None.

    A diploid call gives two; a haploid call — a man's chrX outside the
    pseudoautosomal regions, written `1` rather than `1|1` — gives one,
    and its dosage is then 0 or 1 with the site's allele number counted
    once. A no-call, a token that is not an allele index, or an index past
    the site's alleles is None."""
    sep = "|" if "|" in gt_field else "/"
    parts = gt_field.split(":")[0].split(sep)
    if len(parts) not in (1, 2):
        return None
    alleles = [ref] + alts
    out = []
    for p in parts:
        if p in (".", ""):
            return None
        try:
            idx = int(p)
        except ValueError:
            return None
        if idx < 0 or idx >= len(alleles):
            return None
        out.append(alleles[idx])
    return tuple(out)


def score_reference(pgs_id: str, variants, panel: dict) -> dict:
    # Group score variants by chromosome (VCF contig naming "chrN").
    # Why a score site is not in the artifact, counted apart: a coverage
    # figure alone cannot say whether the panel lacks the sites, the
    # scoring file omitted the other allele, or the alleles did not match.
    counts = {"ambiguous_dropped": 0, "other_allele_missing": 0,
              "probe_mismatch": 0, "not_in_panel": 0}
    by_chrom = {}
    for v in variants:
        if v.other_allele and is_strand_ambiguous(v.effect_allele, v.other_allele):
            counts["ambiguous_dropped"] += 1
            continue
        if not v.other_allele:
            # With one allele the probe can only match a site whose REF and
            # ALT are both that allele, i.e. never; it was silently dropped.
            counts["other_allele_missing"] += 1
            continue
        by_chrom.setdefault(v.chrom, {})[v.pos] = v

    samples: list = []
    raw = {}            # sample_id -> running raw score
    eaf = {}            # "chrom:pos" -> effect-allele frequency in the panel
    used_variants = []  # aligned variants w/ 1000G ref — drives user scoring
    n_used = 0
    skipped: list = []  # chromosomes that failed three times — recorded, not hidden

    # Resume: a dense score is a 12-20 hour walk over 24 chromosomes, so the
    # partial state is persisted after each one. A run that dies at chr20 —
    # OOM, network, a machine bounce — picks up at chr20 instead of starting
    # the whole score again. Delete the .ckpt to force a clean rebuild.
    ckpt_path = os.path.join(OUT_DIR, f".{pgs_id}.ckpt.json.gz")
    done: set = set()
    if os.path.exists(ckpt_path):
        try:
            with gzip.open(ckpt_path, "rt") as f:
                ck = json.load(f)
            raw = ck["raw"]
            eaf = ck["eaf"]
            used_variants = ck["used_variants"]
            n_used = ck["n_used"]
            samples = ck["samples"]
            done = set(ck["done"])
            skipped = ck.get("skipped", [])
            for k, n in (ck.get("counts") or {}).items():
                if k in ("probe_mismatch", "not_in_panel"):
                    counts[k] = n
            print(f"  resuming: {len(done)} chromosomes already scored "
                  f"({n_used} sites)", flush=True)
        except Exception as e:                       # a half-written checkpoint
            print(f"  ! checkpoint unreadable ({e}); starting this score over",
                  file=sys.stderr)
            done = set()

    for chrom, posmap in sorted(by_chrom.items()):
        if chrom in done:
            print(f"  {chrom}: already scored, skipping", flush=True)
            continue
        print(f"  {chrom}: {len(posmap)} sites…", flush=True)
        url = kg_vcf_url(chrom)

        ok = False
        for attempt in (1, 2, 3):
            # Accumulate this chromosome on the side. A stream that dies half
            # way has already contributed dosages, and there is no way to take
            # them back out of a running total — so nothing merges until the
            # chromosome finishes, and a retry starts it clean.
            chrom_raw: dict = {}
            chrom_eaf: dict = {}
            chrom_vars: list = []
            chrom_mismatch = 0
            chrom_seen: set = set()

            with tempfile.NamedTemporaryFile("w", suffix=".bed", delete=False) as bed:
                for pos in sorted(posmap):
                    bed.write(f"{chrom}\t{pos - 1}\t{pos}\n")
                bedpath = bed.name

            # Streamed, not buffered. capture_output=True held a whole
            # chromosome's VCF in one string — 80k sites across 3202 samples is
            # over a gigabyte, doubled again by splitlines() — and the dense
            # scores would exhaust the box before they ever finished.
            proc = subprocess.Popen(
                ["tabix", "-h", "-R", bedpath, url],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                bufsize=1 << 20,
            )
            deadline = time.time() + CHROM_TIMEOUT
            try:
                for line in proc.stdout:
                    if line.startswith("##"):
                        continue
                    cols = line.rstrip("\n").split("\t")
                    if line.startswith("#CHROM"):
                        samples = cols[9:]
                        continue
                    if len(cols) < 10:
                        continue
                    pos = int(cols[1])
                    v = posmap.get(pos)
                    if v is None:
                        continue
                    ref, alts = cols[3], cols[4].split(",")
                    chrom_seen.add(pos)
                    # Confirm the score's alleles are present (strand-aware).
                    probe = effect_dosage((ref, alts[0]), v.effect_allele, v.other_allele)
                    if probe is None:
                        chrom_mismatch += 1
                        continue
                    chrom_vars.append({
                        "chrom": v.chrom, "pos": v.pos, "ref": ref,
                        "effect": v.effect_allele, "other": v.other_allele or ref,
                        "weight": v.weight,
                    })
                    ac = an = 0
                    for smp, field in zip(samples, cols[9:]):
                        pair = _gt_alleles(field, ref, alts)
                        if pair is None:
                            continue
                        dose = effect_dosage(pair, v.effect_allele, v.other_allele)
                        if dose is None:
                            continue
                        chrom_raw[smp] = chrom_raw.get(smp, 0.0) + dose * v.weight
                        ac += dose
                        an += len(pair)          # 1 for a haploid chrX call
                    chrom_eaf[v.key] = round(ac / an, 6) if an else None
                    # Checked per site rather than per line: a stalled read
                    # blocks in the for-loop, and the kill below is what frees
                    # it, so the deadline has to be tested where work happens.
                    if time.time() > deadline:
                        raise TimeoutError(f"exceeded {CHROM_TIMEOUT}s")
                proc.wait(timeout=120)
                if proc.returncode:
                    err = (proc.stderr.read() or "").strip()[:160]
                    raise RuntimeError(f"tabix exit {proc.returncode}: {err}")
                ok = True
            except (TimeoutError, RuntimeError, OSError, ValueError) as e:
                wait = BACKOFF_SECONDS * attempt
                print(f"  ! {chrom} attempt {attempt}/3 failed: {e}"
                      + (f"; retrying in {wait}s" if attempt < 3 else ""),
                      file=sys.stderr, flush=True)
                if attempt < 3:
                    time.sleep(wait)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                proc.stderr.close()
                os.unlink(bedpath)

            if ok:
                break

        if not ok:
            print(f"  ! {chrom} failed three times — skipping it. Coverage drops "
                  f"by up to {len(posmap)} sites and the artifact records it.",
                  file=sys.stderr, flush=True)
            skipped.append(chrom)
            done.add(chrom)          # don't retry it on resume; it's recorded
            _write_checkpoint(ckpt_path, raw, eaf, used_variants, n_used,
                              samples, done, skipped, counts)
            continue

        # Merge the finished chromosome, then checkpoint.
        for smp, val in chrom_raw.items():
            raw[smp] = raw.get(smp, 0.0) + val
        for smp in samples:
            raw.setdefault(smp, 0.0)
        eaf.update(chrom_eaf)
        used_variants.extend(chrom_vars)
        n_used += len(chrom_vars)
        counts["probe_mismatch"] += chrom_mismatch
        counts["not_in_panel"] += len(set(posmap) - chrom_seen)
        done.add(chrom)
        _write_checkpoint(ckpt_path, raw, eaf, used_variants, n_used,
                          samples, done, skipped, counts)
        print(f"    {chrom} done — {len(chrom_vars)} sites used, "
              f"{chrom_mismatch} allele mismatches, "
              f"{len(set(posmap) - chrom_seen)} not in panel; "
              f"{n_used} total, checkpointed", flush=True)

    # Group raw scores by superpopulation → distribution.
    dists = {}
    for grp in (*SUPERPOPS, "ALL"):
        vals = sorted(
            raw[s] for s in raw
            if grp == "ALL" or panel.get(s) == grp
        )
        if not vals:
            continue
        rounded = [round(x, 4) for x in vals]
        dists[grp] = {
            "n": len(vals),
            "n_distinct": len(set(rounded)),      # the scorer withholds a percentile below 50
            "mean": round(statistics.fmean(vals), 6),
            "sd": round(statistics.pstdev(vals), 6) if len(vals) > 1 else 0.0,
            "sorted_scores": rounded,             # exact percentile lookup
        }

    # The score is complete; the checkpoint has done its job.
    if os.path.exists(ckpt_path):
        os.unlink(ckpt_path)

    return {
        "pgs_id": pgs_id,
        "build": "GRCh38",
        "reference_panel": "1000G high-coverage 3202",
        "n_score_variants": len(variants),
        "n_used": n_used,
        "coverage": round(n_used / len(variants), 4) if variants else 0.0,
        # Named, not implied: a coverage number alone can't tell you whether it
        # is low because the panel lacks the sites or because chr2 timed out.
        "skipped_chromosomes": skipped,
        # Score sites that are not in the artifact, by cause.
        "site_counts": counts,
        "effect_allele_freq": eaf,           # for user-side mean-dosage substitution
        "variants": used_variants,           # ref allele lets user scoring treat
                                             # absent sites as homozygous-reference
        "distributions": dists,
        # Per-sample raw scores, so the scorer can regress the score on the
        # reference samples' PCs (the continuous ancestry adjustment) rather
        # than pick a population label.
        "sample_scores": {s: round(v, 4) for s, v in raw.items()},
        "reference_version": "1000G high-coverage 3202 (GRCh38)",
    }


def panel_scores() -> dict:
    """{pgs_id: (trait, category)} from panel.json — the config is the
    list; the SCORES/FUN_SCORES dicts above are kept as the documented
    history of why each score was chosen."""
    path = os.path.join(OUT_DIR, "panel.json")
    if not os.path.exists(path):
        return {**{k: (v, "clinical") for k, v in SCORES.items()},
                **{k: (v, "fun") for k, v in FUN_SCORES.items()}}
    with open(path) as f:
        cfg = json.load(f)
    return {e["pgs_id"]: (e["trait"], e.get("category", "clinical")) for e in cfg.get("scores", [])}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    print("Loading 1000G population panel…")
    panel = load_panel()
    print(f"  {len(panel)} samples; superpops: "
          f"{ {sp: sum(1 for v in panel.values() if v == sp) for sp in SUPERPOPS} }")

    index = []
    all_scores = panel_scores()
    for pgs_id, (trait, category) in all_scores.items():
        # Existing artifacts are kept: rebuilding all of them means hours of
        # remote tabix for distributions that haven't changed. Delete a score's
        # json to force its rebuild.
        path = os.path.join(OUT_DIR, f"{pgs_id}.json")
        gz_path = f"{path}.gz"
        if os.path.exists(gz_path):
            path = gz_path
        if os.path.exists(path):
            art = (json.load(gzip.open(path, "rt")) if path.endswith(".gz")
                   else json.load(open(path)))
            if art.get("category") != category:
                art["category"] = category
                if path.endswith(".gz"):
                    with gzip.open(path, "wt") as f:
                        json.dump(art, f)
                else:
                    json.dump(art, open(path, "w"))
            index.append({"pgs_id": pgs_id, "trait": art.get("trait", trait),
                          "category": category,
                          "coverage": art["coverage"], "n_used": art["n_used"]})
            print(f"\n{pgs_id} ({trait}) — artifact exists, keeping")
            continue
        print(f"\n{pgs_id} ({trait}) — fetching score…")
        parsed_id, variants = load_score(pgs_id)
        print(f"  {len(variants)} variants; scoring 1000G…")
        art = score_reference(parsed_id, variants, panel)
        art["trait"] = trait
        art["category"] = category
        if art["n_used"] > GZIP_ABOVE:
            path = os.path.join(OUT_DIR, f"{pgs_id}.json.gz")
            with gzip.open(path, "wt") as f:
                json.dump(art, f)
        else:
            path = os.path.join(OUT_DIR, f"{pgs_id}.json")
            with open(path, "w") as f:
                json.dump(art, f)
        note = (f"; SKIPPED {','.join(art['skipped_chromosomes'])}"
                if art.get("skipped_chromosomes") else "")
        sc = art.get("site_counts") or {}
        print(f"  used {art['n_used']}/{art['n_score_variants']} "
              f"(coverage {art['coverage']:.0%}; dropped: "
              f"{sc.get('ambiguous_dropped', 0)} strand-ambiguous, "
              f"{sc.get('other_allele_missing', 0)} without other allele, "
              f"{sc.get('probe_mismatch', 0)} allele mismatches, "
              f"{sc.get('not_in_panel', 0)} not in panel); wrote "
              f"{os.path.relpath(path, REPO)}{note}")
        index.append({"pgs_id": pgs_id, "trait": trait, "category": category,
                      "coverage": art["coverage"],
                      "n_used": art["n_used"]})

    with open(os.path.join(OUT_DIR, "index.json"), "w") as f:
        json.dump({"scores": index}, f, indent=2)
    print(f"\nWrote {len(index)} reference distributions to {os.path.relpath(OUT_DIR, REPO)}")


if __name__ == "__main__":
    main()
