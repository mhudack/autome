#!/usr/bin/env python3
"""The positions hidden with APOE, from linkage disequilibrium (HUD-109).

While a person has not chosen to see APOE, every row of theirs at a
position that predicts ε4 or ε2 is hidden. This builds that list from the
same 1000 Genomes panel the PRS reference uses (high-coverage, 2504
unrelated samples, GRCh38-native, phased) over chr19:44.4–45.4 Mb (±500 kb
around APOE). A record is listed when any of these holds:

  * haplotype r² >= 0.2 with ε4 (rs429358-C) or ε2 (rs7412-T) in any of
    the five superpopulations;
  * PPV >= 0.8 for ε4 or ε2 with at least 10 alt haplotypes in that
    superpopulation (rare variants that sit almost only on ε4 haplotypes
    have low r² but are nearly decisive for whoever carries them);
  * it lies in the APOE gene ±1 kb (rare APOE coding variants are APOE
    results themselves);
  * it is named below (NAMED): a site the panel doesn't carry that is an
    APOE-region result in its own right — the TOMM40 '523 poly-T, which
    the panel's filters drop and which lies 3 kb outside the gene window.

Outputs, both sorted, values rounded to 4 places, with a provenance header
(URLs, input sha256, thresholds, command, generated_on, body_sha256):

  backend/data/apoe/hidden_positions.tsv   the list, with rsIDs from dbSNP
  backend/data/apoe/ld_table.tsv.gz        every record in the window

backend/services/disclosure.py reads the list and fails closed (hides the
whole window) if it is missing, unparseable or its body hash is wrong.
backend/services/test_apoe_ld_positions.py checks the list against the
table offline, and with APOE_LD_RECOMPUTE=1 reruns this and diffs it.

    .venv/bin/python scripts/apoe_ld_positions.py              # write
    .venv/bin/python scripts/apoe_ld_positions.py --out DIR    # write elsewhere

Needs bcftools on PATH (or BCFTOOLS) and network to the 1000 Genomes FTP
and NCBI. Roughly a minute. Pure Python: haplotypes are held as integer
bitsets, so r² and PPV are exact counts.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "backend", "data", "apoe")

VCF_URL = ("https://ftp.1000genomes.ebi.ac.uk/vol1/ftp/data_collections/1000G_2504_high_coverage/working/"
           "20220422_3202_phased_SNV_INDEL_SV/"
           "1kGP_high_coverage_Illumina.chr19.filtered.SNV_INDEL_SV_phased_panel.vcf.gz")
PANEL_URL = ("https://ftp.1000genomes.ebi.ac.uk/vol1/ftp/release/20130502/"
             "integrated_call_samples_v3.20130502.ALL.panel")
DBSNP_URL = "https://ftp.ncbi.nih.gov/snp/archive/b156/VCF/GCF_000001405.40.gz"
DBSNP_CONTIG = "NC_000019.10"

CHROM = "chr19"
WINDOW = (44_400_000, 45_400_000)
GENE = (44_902_787, 44_910_396)          # APOE (ENSG00000130203) ±1 kb
E4 = (44908684, "T", "C")                 # rs429358, ε4 = C
E2 = (44908822, "C", "T")                 # rs7412, ε2 = T
# Sites listed whatever the panel says: (pos, ref, rsid). The '523 poly-T
# length is read as an APOE-linked Alzheimer's marker; dbSNP b156 places it
# at 44899791 C + 23 T.
NAMED = ((44899791, "C" + "T" * 23, "rs10524523"),)
POPS = ("AFR", "AMR", "EAS", "EUR", "SAS")
N_SAMPLES = 2504
R2_MIN = 0.2
PPV_MIN = 0.8
PPV_N_MIN = 10

LIST_COLUMNS = ("chrom", "pos", "end", "ref", "alt", "rsid", "max_r2", "r2_pop", "r2_target",
                "max_ppv", "ppv_pop", "ppv_n", "reason")
TABLE_COLUMNS = ("pos", "ref", "alt", "max_r2", "max_ppv", "ppv_n")


def bcftools() -> str:
    exe = os.environ.get("BCFTOOLS") or shutil.which("bcftools") or "/opt/homebrew/bin/bcftools"
    if not os.path.exists(exe) and not shutil.which(exe):
        raise SystemExit("bcftools not found (set BCFTOOLS)")
    return exe


def _pipeline(cmds: list[list[str]], cwd: str) -> bytes:
    """cmd1 | cmd2 | ... ; every stage must exit 0."""
    procs = []
    prev = None
    for c in cmds:
        p = subprocess.Popen(c, stdin=prev, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
        if prev is not None:
            prev.close()
        prev = p.stdout
        procs.append(p)
    out = procs[-1].stdout.read()
    errs = []
    for c, p in zip(cmds, procs):
        p.wait()
        err = p.stderr.read().decode(errors="replace")
        if p.returncode != 0:
            errs.append(f"{' '.join(c[:3])}…: exit {p.returncode}: {err.strip()[:300]}")
    if errs:
        raise RuntimeError("; ".join(errs))
    return out


def fetch_panel() -> dict[str, str]:
    with urllib.request.urlopen(PANEL_URL, timeout=120) as r:
        text = r.read().decode()
    panel = {}
    for line in text.splitlines():
        c = line.split()
        if len(c) >= 3 and c[0] != "sample":
            panel[c[0]] = c[2]
    assert len(panel) == N_SAMPLES, f"panel has {len(panel)} samples, expected {N_SAMPLES}"
    assert set(panel.values()) == set(POPS), set(panel.values())
    return panel


def query_region(bt: str, panel: dict[str, str], work: str) -> tuple[list[str], bytes]:
    ids = os.path.join(work, "samples.txt")
    with open(ids, "w") as f:
        f.write("\n".join(sorted(panel)) + "\n")
    region = f"{CHROM}:{WINDOW[0]}-{WINDOW[1]}"
    out = _pipeline([
        [bt, "view", "-r", region, "-S", ids, "--force-samples", "-Ou", VCF_URL],
        [bt, "norm", "-m", "-any", "-Ou"],
        [bt, "query", "-H", "-f", r"%POS\t%REF\t%ALT[\t%GT]\n"],
    ], cwd=work)
    header, _, body = out.partition(b"\n")
    cols = header.decode().lstrip("# ").split("\t")
    samples = [c.split("]", 1)[1].rsplit(":", 1)[0] for c in cols[3:]]
    return samples, body


def query_dbsnp(bt: str, work: str) -> tuple[dict, dict, bytes]:
    region = f"{DBSNP_CONTIG}:{WINDOW[0]}-{WINDOW[1]}"
    out = _pipeline([
        [bt, "view", "-r", region, "-Ou", DBSNP_URL],
        [bt, "norm", "-m", "-any", "-Ou"],
        [bt, "query", "-f", r"%POS\t%REF\t%ALT\t%ID\t%INFO/GENEINFO\n"],
    ], cwd=work)
    rs: dict = {}
    genes: dict = {}
    for line in out.decode().splitlines():
        pos, ref, alt, rid, geneinfo = line.split("\t")
        key = (int(pos), ref, alt)
        if rid.startswith("rs") and (key not in rs or int(rid[2:]) < int(rs[key][2:])):
            rs[key] = rid
        if geneinfo not in (".", ""):
            genes.setdefault(int(pos), set()).update(g.split(":")[0] for g in geneinfo.split("|") if g)
    return rs, genes, out


def listed_genes(rows: list[dict], genes_at: dict) -> list[str]:
    """dbSNP's genes at every listed position: the genes whose stored
    per-gene counts can include a hidden row."""
    out: set = set()
    spans = [(r["pos"], r["end"]) for r in rows if reasons(r)] + [(p, p + len(ref) - 1) for p, ref, _ in NAMED]
    for lo, hi in spans:
        for p in range(lo, hi + 1):
            out |= genes_at.get(p, set())
    return sorted(out)


def parse_haplotypes(samples: list[str], body: bytes, panel: dict[str, str]):
    """Records and, per record, one int bitset per superpopulation over its
    2N haplotypes. Asserts every GT is phased and called."""
    keep = [(i, panel[s]) for i, s in enumerate(samples) if s in panel]
    assert len(keep) == N_SAMPLES, f"{len(keep)} of {N_SAMPLES} panel samples in the VCF"
    # Haplotype slot per pop: sample k of pop p owns bits 2k and 2k+1.
    slot = {}
    counts = {p: 0 for p in POPS}
    for i, p in keep:
        slot[i] = (p, counts[p])
        counts[p] += 1
    n_haps = {p: 2 * counts[p] for p in POPS}
    records, bits = [], []
    for line in body.decode().splitlines():
        c = line.split("\t")
        pos, ref, alt = int(c[0]), c[1], c[2]
        acc = {p: 0 for p in POPS}
        for i, p in keep:
            g = c[3 + i]
            if len(g) != 3 or g[1] != "|" or g[0] not in "01" or g[2] not in "01":
                raise AssertionError(f"{pos} {ref}>{alt}: genotype {g!r} for {samples[i]} is not phased 0/1")
            k = slot[i][1]
            if g[0] == "1":
                acc[p] |= 1 << (2 * k)
            if g[2] == "1":
                acc[p] |= 1 << (2 * k + 1)
        records.append((pos, ref, alt))
        bits.append(acc)
    return records, bits, n_haps


def _r2(n: int, a: int, b: int, ab: int) -> float:
    den = a * (n - a) * b * (n - b)
    if den == 0:
        return 0.0
    num = n * ab - a * b
    return num * num / den


def compute(records, bits, n_haps):
    idx = {r: k for k, r in enumerate(records)}
    assert E4 in idx, "ε4 site 44908684 T>C missing from the panel"
    assert E2 in idx, "ε2 site 44908822 C>T missing from the panel"
    targets = (("e4", bits[idx[E4]]), ("e2", bits[idx[E2]]))
    tcount = {name: {p: t[p].bit_count() for p in POPS} for name, t in targets}
    rows = []
    for (pos, ref, alt), acc in zip(records, bits):
        best_r2 = (0.0, "", "")
        ppv_any = (0.0, 0, "", "")     # (ppv, n, pop, target) over everything
        ppv_big = None                 # the same over n >= PPV_N_MIN
        for p in POPS:
            x = acc[p]
            a = x.bit_count()
            for name, t in targets:
                b = tcount[name][p]
                ab = (x & t[p]).bit_count()
                r2 = _r2(n_haps[p], a, b, ab)
                if r2 > best_r2[0]:
                    best_r2 = (r2, p, name)
                if a:
                    ppv = ab / a
                    cand = (ppv, a, p, name)
                    if (ppv, a) > (ppv_any[0], ppv_any[1]):
                        ppv_any = cand
                    if a >= PPV_N_MIN and (ppv_big is None or (ppv, a) > (ppv_big[0], ppv_big[1])):
                        ppv_big = cand
        ppv = ppv_big or ppv_any
        rows.append({"pos": pos, "ref": ref, "alt": alt, "end": pos + len(ref) - 1,
                     "max_r2": round(best_r2[0], 4), "r2_pop": best_r2[1], "r2_target": best_r2[2],
                     "max_ppv": round(ppv[0], 4), "ppv_n": ppv[1], "ppv_pop": ppv[2], "ppv_target": ppv[3]})
    return rows


def reasons(row: dict) -> list[str]:
    """Why a table row is on the list. The one rule, used by the script and
    by the offline test (on the rounded values the table records)."""
    out = []
    if row["max_r2"] >= R2_MIN:
        out.append("r2")
    if row["max_ppv"] >= PPV_MIN and row["ppv_n"] >= PPV_N_MIN:
        out.append("ppv")
    end = row["pos"] + len(row["ref"]) - 1
    if row["pos"] <= GENE[1] and end >= GENE[0]:
        out.append("gene")
    return out


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v) if v not in (None, "") else "."


def _header(meta: list[tuple[str, str]], body: str) -> str:
    lines = [f"## {k}={v}" for k, v in meta]
    lines.append(f"## body_sha256={hashlib.sha256(body.encode()).hexdigest()}")
    return "\n".join(lines) + "\n"


def render(rows: list[dict], rsids: dict, meta: list[tuple[str, str]]) -> tuple[str, bytes]:
    rows = sorted(rows, key=lambda r: (r["pos"], r["ref"], r["alt"]))
    listed = []
    for r in rows:
        why = reasons(r)
        if why:
            listed.append({**r, "chrom": CHROM, "rsid": rsids.get((r["pos"], r["ref"], r["alt"]), "."),
                           "reason": ",".join(why)})
    for pos, ref, rsid in NAMED:
        listed.append({"chrom": CHROM, "pos": pos, "end": pos + len(ref) - 1, "ref": ref, "alt": ".",
                       "rsid": rsid, "max_r2": None, "r2_pop": None, "r2_target": None, "max_ppv": None,
                       "ppv_pop": None, "ppv_n": None, "reason": "named"})
    listed.sort(key=lambda r: (r["pos"], r["ref"], r["alt"]))
    body = "\t".join(LIST_COLUMNS) + "\n" + "".join(
        "\t".join(_fmt(r[c]) for c in LIST_COLUMNS) + "\n" for r in listed)
    tsv = _header(meta, body) + body
    tbody = "\t".join(TABLE_COLUMNS) + "\n" + "".join(
        "\t".join(_fmt(r[c]) for c in TABLE_COLUMNS) + "\n" for r in rows)
    table = (_header(meta, tbody) + tbody).encode()
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        gz.write(table)
    return tsv, buf.getvalue()


def build(generated_on: str | None = None) -> tuple[str, bytes, dict]:
    bt = bcftools()
    panel = fetch_panel()
    with tempfile.TemporaryDirectory() as work:     # remote indexes land in cwd
        samples, body = query_region(bt, panel, work)
        rsids, genes_at, dbsnp_out = query_dbsnp(bt, work)
    records, bits, n_haps = parse_haplotypes(samples, body, panel)
    rows = compute(records, bits, n_haps)
    meta = [
        ("source", "scripts/apoe_ld_positions.py (HUD-109)"),
        ("build", "GRCh38"),
        ("vcf", VCF_URL),
        ("samples", f"{PANEL_URL} ({N_SAMPLES} unrelated; superpopulation from column 3)"),
        ("dbsnp", f"{DBSNP_URL} ({DBSNP_CONTIG} as {CHROM}; rsIDs for rsID-only lookups)"),
        ("window", f"{CHROM}:{WINDOW[0]}-{WINDOW[1]}"),
        ("targets", "e4=chr19:44908684 T>C (rs429358), e2=chr19:44908822 C>T (rs7412)"),
        ("rule", f"max haplotype r2 >= {R2_MIN} over 5 superpopulations x 2 targets; "
                 f"OR PPV >= {PPV_MIN} for e4 or e2 with >= {PPV_N_MIN} alt haplotypes in that superpopulation; "
                 f"OR overlaps the APOE gene +-1 kb {CHROM}:{GENE[0]}-{GENE[1]}; "
                 f"OR named: {', '.join(r for _, _, r in NAMED)}"),
        ("command", "bcftools view -r <window> -S <2504 ids> --force-samples <vcf> | bcftools norm -m -any "
                    "| bcftools query -f '%POS\\t%REF\\t%ALT[\\t%GT]\\n'; "
                    "dbSNP: bcftools view -r <window> <dbsnp> | bcftools norm -m -any "
                    "| bcftools query -f '%POS\\t%REF\\t%ALT\\t%ID\\t%INFO/GENEINFO\\n'"),
        ("input_sha256", hashlib.sha256(body).hexdigest()),
        ("dbsnp_sha256", hashlib.sha256(dbsnp_out).hexdigest()),
        ("records", str(len(rows))),
        ("genes", ",".join(listed_genes(rows, genes_at))),
        ("generated_on", generated_on or _dt.date.today().isoformat()),
    ]
    tsv, table = render(rows, rsids, meta)
    stats = {"records": len(rows)}
    for why in ("r2", "ppv", "gene"):
        stats[why] = sum(1 for r in rows if why in reasons(r))
    listed = [r for r in rows if reasons(r)]
    stats["listed"] = len(listed)
    stats["ppv_only"] = sum(1 for r in rows if reasons(r) == ["ppv"])
    stats["named"] = len(NAMED)
    stats["listed"] += len(NAMED)
    stats["span"] = (min(r["pos"] for r in listed), max(r["end"] for r in listed))
    stats["rsids"] = sum(1 for line in tsv.splitlines()
                         if line and not line.startswith(("#", "chrom")) and line.split("\t")[5] != ".")
    return tsv, table, stats


RSIDS_MODULE = os.path.join(ROOT, "backend", "services", "apoe_rsids.py")


def render_rsids_module(tsv: str) -> str:
    """backend/services/apoe_rsids.py: the list's rsIDs as code, the
    fallback when the list file is refused."""
    rs = set()
    for line in tsv.splitlines():
        if line and not line.startswith(("#", "chrom")):
            r = line.split("\t")[5]
            if r != ".":
                rs.add(r.lower())
    ordered = sorted(rs, key=lambda x: int(x[2:]))
    lines = ['"""The LD list\'s rsIDs, as code (HUD-109 review #9).', "",
             "Generated by scripts/apoe_ld_positions.py with backend/data/apoe/hidden_positions.tsv.",
             "disclosure.load_hidden_list falls back to these when the list file is missing or",
             "refused, so an rsID-only lookup of a listed proxy stays hidden then too.",
             "backend/services/test_apoe_ld_positions.py fails when the two differ.", '"""', "",
             "FALLBACK_RSIDS = ("]
    quoted = [f'"{r}"' for r in ordered]
    for i in range(0, len(quoted), 9):
        lines.append("    " + ", ".join(quoted[i:i + 9]) + ",")
    lines += [")", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--generated-on", default=None)
    args = ap.parse_args()
    tsv, table, stats = build(args.generated_on)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "hidden_positions.tsv"), "w") as f:
        f.write(tsv)
    with open(os.path.join(args.out, "ld_table.tsv.gz"), "wb") as f:
        f.write(table)
    module = RSIDS_MODULE if os.path.abspath(args.out) == os.path.abspath(OUT_DIR) \
        else os.path.join(args.out, "apoe_rsids.py")
    with open(module, "w") as f:
        f.write(render_rsids_module(tsv))
    print(stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
