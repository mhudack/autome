#!/usr/bin/env python3
"""Add homozygous-reference records to a hard-filtered WGS VCF at every
scoring-file SNP the VCF does not mention.

A DRAGEN hard-filtered VCF lists only sites where the sample differs from
the reference, so to a scorer every other site looks absent rather than
0/0, and a genome-wide score matches half its variants. At 40x coverage
an absent site is homozygous reference with overwhelming probability;
this makes that assumption explicit, once, and records it in the header
(`##FullDNA_absent_as_homref=1`) so the app can carry it to the row.

Only SNPs are filled: the reference base at the position decides which
of the scoring file's two alleles is REF, and a site where neither
matches is skipped (a build or strand problem, not ours to guess).
Absent indels stay absent.

    fill_homref.py --vcf in.vcf.gz --fasta ref.fa --scores /data/scores --out filled.vcf.gz
"""
from __future__ import annotations

import argparse
import glob
import gzip
import os
import subprocess
import sys
from multiprocessing import Pool

import pysam

ACGT = {"A", "C", "G", "T"}


def sites_in(path: str) -> set:
    """(chrom, pos, allele_a, allele_b) SNP sites from one harmonized
    scoring file. Chromosome as the VCF spells it (chr1)."""
    out = set()
    with gzip.open(path, "rt") as f:
        header = None
        for line in f:
            if line.startswith("#"):
                continue
            parts = line.rstrip("\n").split("\t")
            if header is None:
                header = {name: i for i, name in enumerate(parts)}
                ic, ip = header.get("hm_chr"), header.get("hm_pos")
                ie, io, ii = header.get("effect_allele"), header.get("other_allele"), header.get("hm_inferOtherAllele")
                if ic is None or ip is None or ie is None:
                    return out
                continue
            try:
                chrom, pos, ea = parts[ic], parts[ip], parts[ie]
            except IndexError:
                continue
            if not pos or not chrom:
                continue
            oa = parts[io] if io is not None and io < len(parts) and parts[io] else (
                parts[ii] if ii is not None and ii < len(parts) else "")
            if len(ea) != 1 or len(oa) != 1 or ea not in ACGT or oa not in ACGT or ea == oa:
                continue
            c = chrom if chrom.startswith("chr") else f"chr{chrom}"
            if c == "chrMT":
                c = "chrM"
            out.add((c, int(pos), ea, oa))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vcf", required=True)
    ap.add_argument("--fasta", required=True)
    ap.add_argument("--scores", required=True, help="directory of *.txt.gz harmonized scoring files")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args()

    files = sorted(glob.glob(os.path.join(a.scores, "**", "*.txt.gz"), recursive=True))
    print(f"scoring files: {len(files)}", flush=True)
    # The union over ~900M scoring-file rows takes half an hour; it is cached
    # beside the output so a failure later in the script does not repeat it.
    cache = a.out + ".sites.tsv.gz"
    union: set = set()
    if os.path.exists(cache):
        with gzip.open(cache, "rt") as f:
            for line in f:
                c, p, ea, oa = line.rstrip("\n").split("\t")
                union.add((c, int(p), ea, oa))
        print(f"union loaded from cache: {len(union):,} sites", flush=True)
    else:
        with Pool(a.workers) as pool:
            for i, s in enumerate(pool.imap_unordered(sites_in, files, chunksize=4), 1):
                union |= s
                if i % 50 == 0:
                    print(f"  {i}/{len(files)} files, {len(union):,} distinct SNP sites", flush=True)
        print(f"distinct SNP sites across scores: {len(union):,}", flush=True)
        with gzip.open(cache + ".tmp", "wt") as f:
            for c, p, ea, oa in union:
                f.write(f"{c}\t{p}\t{ea}\t{oa}\n")
        os.replace(cache + ".tmp", cache)

    vcf = pysam.VariantFile(a.vcf)
    sample = list(vcf.header.samples)[0]
    present: dict[str, set] = {}
    n_rec = 0
    for rec in vcf.fetch():
        present.setdefault(rec.chrom, set()).add(rec.pos)
        n_rec += 1
    print(f"VCF records: {n_rec:,} on {len(present)} contigs", flush=True)
    contig_order = {c: i for i, c in enumerate(vcf.header.contigs)}

    fa = pysam.FastaFile(a.fasta)
    fa_contigs = set(fa.references)
    to_fill = sorted((s for s in union if s[1] not in present.get(s[0], ()) and s[0] in contig_order and s[0] in fa_contigs),
                     key=lambda s: (contig_order[s[0]], s[1]))
    print(f"sites absent from VCF: {len(to_fill):,}", flush=True)

    fill_path = a.out + ".fill.vcf"
    n_written = n_mismatch = 0
    seen_pos = set()
    with open(fill_path, "w") as w:
        hdr = str(vcf.header).rstrip("\n").split("\n")
        hdr.insert(len(hdr) - 1, "##FullDNA_absent_as_homref=1")
        hdr.insert(len(hdr) - 1, '##INFO=<ID=FILLED,Number=0,Type=Flag,Description="Site absent from the hard-filtered VCF; genotype set to 0/0 on the assumption of reference coverage">')
        w.write("\n".join(hdr) + "\n")
        for chrom, pos, ea, oa in to_fill:
            if (chrom, pos) in seen_pos:
                continue
            ref = fa.fetch(chrom, pos - 1, pos).upper()
            if ref == ea:
                alt = oa
            elif ref == oa:
                alt = ea
            else:
                n_mismatch += 1
                continue
            seen_pos.add((chrom, pos))
            w.write(f"{chrom}\t{pos}\t.\t{ref}\t{alt}\t.\tPASS\tFILLED\tGT\t0/0\n")
            n_written += 1
    print(f"filled: {n_written:,}  skipped (neither allele is the reference base): {n_mismatch:,}", flush=True)

    subprocess.run(["bgzip", "-f", "-@", "4", fill_path], check=True)
    subprocess.run(["tabix", "-f", "-p", "vcf", fill_path + ".gz"], check=True)
    subprocess.run(["bcftools", "concat", "-a", "--threads", "4", "-Oz", "-o", a.out, a.vcf, fill_path + ".gz"], check=True)
    subprocess.run(["tabix", "-f", "-p", "vcf", a.out], check=True)
    print(f"wrote {a.out} for sample {sample}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
