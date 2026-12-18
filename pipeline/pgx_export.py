"""Pure helpers behind pipeline/genome_tools.py: VCF export from `variants`
rows, PharmCAT output parsing, status derivation, the chrY liftover strand
rule, and the haplogroup callers' report formats.

Nothing here touches the database, Java or the network, so all of it is
covered by pipeline/test_genome_tools.py. genome_tools.py is the thin
orchestration layer that fetches rows, runs the tools and stores results.

Why this exists (September 2026 audit, C1/C2): the stored PharmCAT calls
were reference for every gene. The old flow pre-subset the DRAGEN VCF by
exact position, ran the preprocessor with --missing-to-ref, then picked the
jar's input with `sorted(glob("pharmcat.preprocessed*.vcf*"))[0]` — which
is the preprocessor's *missing positions report* (every row 0|0), not the
preprocessed genotypes. The jar faithfully called *1/*1 for a sample with no
variants. On top of that the writer used an email as user_id against the
integer column, so nothing could be recomputed. This module makes each step
a small function with a test.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

# ── Contig order ─────────────────────────────────────────────────────────────

PRIMARY_CONTIGS = [f"chr{i}" for i in range(1, 23)] + ["chrX", "chrY", "chrM"]
_CONTIG_RANK = {c: i for i, c in enumerate(PRIMARY_CONTIGS)}


def contig_key(chrom: str) -> tuple[int, str]:
    """Sort key: primary contigs in karyotype order, everything else after,
    alphabetically. `chrM` sorts last among the primaries, matching the
    reference FASTA's .fai order (which is what tabix/bcftools expect)."""
    return (_CONTIG_RANK.get(chrom, len(PRIMARY_CONTIGS)), chrom)


# ── PharmCAT positions file ──────────────────────────────────────────────────

def read_positions(path: Path | str) -> dict[tuple[str, int], dict]:
    """(chrom, pos) -> {"alts": set[str], "ref": str, "gene": str | None}
    from pharmcat_positions_<version>.vcf. Several rows may share a position
    (different ALTs); their ALTs are merged so any of them counts as a match."""
    out: dict[tuple[str, int], dict] = {}
    with open(path) as f:
        for line in f:
            if line.startswith("#"):
                continue
            c = line.rstrip("\n").split("\t")
            if len(c) < 5:
                continue
            key = (c[0], int(c[1]))
            gene = None
            if len(c) > 7:
                m = re.search(r"(?:^|;)PX=([^;]+)", c[7])
                gene = m.group(1) if m else None
            entry = out.setdefault(key, {"alts": set(), "ref": c[3], "gene": gene, "rsids": set()})
            entry["alts"].update(a for a in c[4].split(",") if a and a != ".")
            entry.setdefault("rsids", set()).update(
                x for x in c[2].split(";") if x.lower().startswith("rs"))
    return out


# ── Genotype strings ─────────────────────────────────────────────────────────

def normalize_gt(genotype: str | None) -> str:
    """The `variants.genotype` string as a VCF GT field.

    The bundle loader writes '0/1', '1/1', '1' (haploid) and './.'; the
    legacy VCF loader wrote '1/False' and '1/True' (cyvcf2's phase flag
    appended, audit H7). Those become the haploid '1' they meant. The
    separator is preserved so a phased '0|1' stays phased."""
    if genotype is None:
        return "./."
    g = str(genotype).strip()
    if not g:
        return "./."
    sep = "|" if "|" in g else "/"
    parts = [p for p in g.split(sep) if p not in ("False", "True", "")]
    if not parts:
        return "./."
    return sep.join(parts)


def gt_is_haploid(gt: str) -> bool:
    return "/" not in gt and "|" not in gt


# ── Selecting rows at PharmCAT positions ─────────────────────────────────────

def select_rows_at_positions(rows: Iterable[Mapping], positions: Mapping[tuple[str, int], dict]
                             ) -> list[dict]:
    """One row per PharmCAT position.

    Several rows at one position are a multi-allelic record the loader or
    the bundle stored one row per ALT, and in each the other ALT reads as
    `0` (HUD-323). Written out one row alone, `1/0` would tell PharmCAT the
    person carries the reference. So they are joined back into the record
    they were split from (`alleles.merge_site` in the longest REF's frame:
    `A>G 1/0` + `A>C 0/1` is `A>G,C 1/2`), which PharmCAT's preprocessor
    normalizes itself. Rows that cannot be one call are written as the row
    whose ALT is a PharmCAT ALT for the site (else the first), with the
    genotype `./.`: missing, never reference. Rows at positions PharmCAT
    does not ask about are dropped."""
    from backend.services.alleles import merge_site, record_frame

    by_pos: dict[tuple[str, int], list[dict]] = {}
    for r in rows:
        key = (r["chrom"], int(r["pos"]))
        if key in positions:
            by_pos.setdefault(key, []).append(dict(r))
    out = []
    for key, site in by_pos.items():
        if len(site) == 1:
            out.append(site[0])
            continue
        tuples = [(r["ref"], r["alt"], r.get("genotype")) for r in site]
        frame = record_frame(tuples)
        merged = merge_site(tuples, frame, indel_anchor_as_ref=False)
        if merged is not None:
            row = dict(site[frame])
            row["ref"], row["alt"], row["genotype"] = merged
        else:
            alts = positions[key]["alts"]
            row = dict(next((r for r in site if r["alt"] in alts), site[0]))
            row["genotype"] = "./."
        out.append(row)
    return sorted(out, key=lambda r: (contig_key(r["chrom"]), int(r["pos"])))


# ── VCF writing ──────────────────────────────────────────────────────────────

def read_fai_lengths(path: Path | str) -> dict[str, int]:
    """contig -> length from a samtools .fai (first two columns)."""
    out: dict[str, int] = {}
    p = Path(path)
    if not p.exists():
        return out
    with open(p) as f:
        for line in f:
            c = line.split("\t")
            if len(c) >= 2:
                try:
                    out[c[0]] = int(c[1])
                except ValueError:
                    pass
    return out


def vcf_lines(rows: Iterable[Mapping], sample: str, *,
              contig_lengths: Mapping[str, int] | None = None,
              contigs: Sequence[str] | None = None,
              source: str = "fulldna-variants") -> list[str]:
    """A complete single-sample VCF (as lines without newlines).

    Rows are sorted by contig then position; REF/ALT come from the row, GT
    from `normalize_gt`. Contig header lines are emitted for every contig
    that appears (plus any in `contigs`), with lengths when known — bcftools
    and the PharmCAT preprocessor both want them present."""
    body_rows = sorted(rows, key=lambda r: (contig_key(r["chrom"]), int(r["pos"])))
    seen = []
    for r in body_rows:
        if r["chrom"] not in seen:
            seen.append(r["chrom"])
    for c in contigs or ():
        if c not in seen:
            seen.append(c)
    seen.sort(key=contig_key)

    lengths = contig_lengths or {}
    out = ["##fileformat=VCFv4.2", f"##source={source}"]
    for c in seen:
        if c in lengths:
            out.append(f"##contig=<ID={c},length={lengths[c]}>")
        else:
            out.append(f"##contig=<ID={c}>")
    out.append('##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">')
    out.append("\t".join(["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER",
                          "INFO", "FORMAT", sample]))
    for r in body_rows:
        rsid = r.get("rsid") or "."
        out.append("\t".join([
            r["chrom"], str(int(r["pos"])), rsid, r["ref"], r["alt"], ".", "PASS", ".",
            "GT", normalize_gt(r.get("genotype")),
        ]))
    return out


def write_vcf(rows: Iterable[Mapping], sample: str, path: Path | str, **kw) -> Path:
    p = Path(path)
    p.write_text("\n".join(vcf_lines(rows, sample, **kw)) + "\n")
    return p


# ── chrX ploidy for a male ───────────────────────────────────────────────────

# GRCh38 pseudoautosomal regions on chrX (1-based, inclusive). Calls inside
# them are genuinely diploid in a male; everything else on chrX is hemizygous.
CHRX_PAR = ((10_001, 2_781_479), (155_701_383, 156_030_895))


def chrx_is_par(pos: int) -> bool:
    return any(lo <= pos <= hi for lo, hi in CHRX_PAR)


def haploidize_chrx_line(line: str) -> str:
    """For a male sample: collapse a homozygous diploid GT on non-PAR chrX
    to its haploid form ('0/0' -> '0', '1|1' -> '1').

    The preprocessor's --missing-to-ref fills absent positions as '0/0'
    regardless of contig, so a male's G6PD block comes out mixed-ploidy —
    real haploid calls next to filled diploid references. PharmCAT reads
    ploidy at G6PD to decide hemizygous vs. two-copy; mixed input gets it a
    single-allele 'Unknown'. A heterozygous non-PAR call is left alone: it
    is either a PAR-boundary artifact or a real problem, and neither is
    ours to hide. Only the GT (first FORMAT field) is touched."""
    if line.startswith("#"):
        return line
    f = line.rstrip("\n").split("\t")
    if len(f) < 10 or f[0] != "chrX" or chrx_is_par(int(f[1])):
        return line
    fmt = f[8].split(":")
    if not fmt or fmt[0] != "GT":
        return line
    sample = f[9].split(":")
    gt = sample[0]
    sep = "|" if "|" in gt else "/"
    alleles = gt.split(sep)
    if len(alleles) == 2 and alleles[0] == alleles[1] and alleles[0] != ".":
        sample[0] = alleles[0]
        f[9] = ":".join(sample)
        return "\t".join(f) + ("\n" if line.endswith("\n") else "")
    return line


def infer_sex(n_chry_haploid: int, n_chry_total: int) -> str | None:
    """'male' when the genome carries a real chrY (thousands of haploid
    calls in a WGS), 'female' when it carries essentially none, else None.
    The pseudoautosomal rows are diploid on both, so the haploid count is
    the discriminating one. This is the genome's own sex, which is what
    G6PD ploidy needs; it is not a field anyone typed in."""
    if n_chry_haploid >= 500:
        return "male"
    if n_chry_total < 50:
        return "female"
    return None


# ── PharmCAT phenotype.json ──────────────────────────────────────────────────

# Genes PharmCAT cannot call from an SNV/indel VCF: CYP2D6 needs structural
# variant / copy-number calling (Aldy, Cyrius, StellarPGx), the HLA genes
# need an HLA typer, MT-RNR1 is not matched by the named-allele matcher in
# 3.4. PharmCAT reports these with callSource NONE; they are listed here so
# the row exists and says so even if a future version changes the marker.
NOT_CALLABLE_FROM_VCF = frozenset({"CYP2D6", "HLA-A", "HLA-B", "MT-RNR1"})

STATUS_CALLED = "called"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_UNKNOWN = "unknown"
STATUS_NOT_CALLABLE = "not_callable"


def _diplotype_label(d: Mapping) -> str:
    label = d.get("label")
    if label:
        return str(label)
    names = [a.get("name", "?") for a in (d.get("allele1"), d.get("allele2")) if a]
    return "/".join(names) if names else "?"


def parse_phenotype(phenotype: Mapping) -> dict[str, dict]:
    """gene -> {diplotypes: [labels], phenotypes: [..], activity_scores: [..],
    call_source: str|None} from PharmCAT's <base>.phenotype.json.

    `geneReports` maps gene symbol directly to its report in 3.x (no
    CPIC/DPWG level; that split exists only in report.json). Every gene is
    returned, including Unknown ones — the caller decides what to store."""
    out: dict[str, dict] = {}
    reports = phenotype.get("geneReports") or {}
    # Defensive: tolerate a source-keyed layout {"CPIC": {gene: report}}.
    items: list[tuple[str, Mapping]] = []
    for k, v in reports.items():
        if isinstance(v, Mapping) and "sourceDiplotypes" not in v and all(
                isinstance(x, Mapping) for x in v.values()):
            items.extend(v.items())
        else:
            items.append((k, v))
    for gene, rep in items:
        if not isinstance(rep, Mapping):
            continue
        if gene in out:
            continue
        dips = rep.get("sourceDiplotypes") or []
        labels = [_diplotype_label(d) for d in dips]
        phenos: list[str] = []
        scores: list[str] = []
        for d in dips:
            for p in d.get("phenotypes") or []:
                if p and p not in phenos:
                    phenos.append(str(p))
            s = d.get("activityScore")
            if s not in (None, "", "n/a", "No Result") and str(s) not in scores:
                scores.append(str(s))
        out[gene] = {
            "diplotypes": labels,
            "phenotypes": phenos,
            "activity_scores": scores,
            "call_source": rep.get("callSource"),
        }
    return out


def derive_status(gene: str, parsed: Mapping, sex: str | None) -> str:
    """'called' | 'ambiguous' | 'unknown' | 'not_callable'.

    not_callable wins for the genes PharmCAT cannot type from a VCF, for
    anything PharmCAT itself marks callSource NONE, and for G6PD when the
    sample's sex is unknown (its call depends on ploidy). Otherwise: more
    than one candidate diplotype is ambiguous; a lone Unknown is unknown;
    one real diplotype is called."""
    if gene in NOT_CALLABLE_FROM_VCF or (parsed.get("call_source") or "").upper() == "NONE":
        return STATUS_NOT_CALLABLE
    if gene == "G6PD" and sex not in ("male", "female"):
        return STATUS_NOT_CALLABLE
    labels = [str(x) for x in parsed.get("diplotypes") or []]
    real = [x for x in labels if not x.startswith("Unknown")]
    if len(real) > 1:
        return STATUS_AMBIGUOUS
    if len(real) == 1:
        return STATUS_CALLED
    return STATUS_UNKNOWN


def gene_rows(parsed: Mapping[str, dict], sex: str | None) -> list[dict]:
    """The per-gene rows to store: gene, status, diplotype (the call, or the
    ' | '-joined candidates when ambiguous, or None), phenotype, activity
    score."""
    rows = []
    for gene, p in sorted(parsed.items()):
        status = derive_status(gene, p, sex)
        labels = [x for x in p["diplotypes"] if not str(x).startswith("Unknown")]
        if status == STATUS_CALLED:
            diplotype = labels[0]
        elif status == STATUS_AMBIGUOUS:
            diplotype = " | ".join(labels)
        else:
            diplotype = None
        rows.append({
            "gene": gene,
            "status": status,
            "diplotype": diplotype,
            "phenotype": "; ".join(p["phenotypes"]) if status in (STATUS_CALLED, STATUS_AMBIGUOUS) else None,
            "activity_score": "; ".join(p["activity_scores"]) if status in (STATUS_CALLED, STATUS_AMBIGUOUS) else None,
            "n_candidates": len(labels),
        })
    return rows


# ── PharmCAT report.json ─────────────────────────────────────────────────────

def _annotation_genes(ann: Mapping) -> str | None:
    genes: set[str] = set()
    for g in ann.get("genotypes") or []:
        if not isinstance(g, Mapping):
            continue
        for d in g.get("diplotypes") or []:
            if isinstance(d, Mapping) and d.get("gene"):
                genes.add(str(d["gene"]))
        # Older layout: {gene: diplotype}
        for k, v in g.items():
            if k != "diplotypes" and isinstance(v, (str, Mapping)):
                genes.add(str(k))
    return ",".join(sorted(genes)) or None


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, Mapping):
        return "; ".join(f"{k}: {x}" for k, x in v.items())
    if isinstance(v, (list, tuple)):
        return "; ".join(str(x) for x in v)
    return str(v)


def parse_report(report: Mapping) -> list[dict]:
    """Drug recommendations from <base>.report.json: one dict per annotation
    with a non-empty drugRecommendation. `drugs` is keyed by source label
    ("CPIC Guideline Annotation", "DPWG Guideline Annotation", ...); the
    guideline's own `source` (CPIC_GUIDELINE) is normalized to its first
    token so the stored value reads CPIC / DPWG / FDA."""
    out = []
    for source_label, drugs in (report.get("drugs") or {}).items():
        for drug, entry in (drugs or {}).items():
            for guideline in entry.get("guidelines") or []:
                src = str(guideline.get("source") or source_label).split("_")[0].split()[0]
                for ann in guideline.get("annotations") or []:
                    rec = " ".join(str(ann.get("drugRecommendation") or "").split())
                    if not rec:
                        continue
                    cls = ann.get("classification")
                    if isinstance(cls, Mapping):
                        cls = cls.get("term")
                    out.append({
                        "drug": drug,
                        "source": src,
                        "genes": _annotation_genes(ann),
                        "classification": str(cls) if cls else None,
                        "recommendation": rec[:2000],
                        "implications": " ".join(_text(ann.get("implications")).split())[:2000],
                    })
    return out


# ── The preprocessor's missing-positions report ──────────────────────────────

def count_missing(path: Path | str) -> tuple[int, dict[str, int]]:
    """(total, per-gene) rows in <base>.missing_pgx_var.vcf — the PGx
    positions the input did not cover, which --missing-to-ref then filled as
    reference. Gene from the INFO PX tag."""
    p = Path(path)
    total = 0
    per_gene: dict[str, int] = {}
    if not p.exists():
        return 0, {}
    with open(p) as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            total += 1
            c = line.split("\t")
            m = re.search(r"(?:^|;)PX=([^;]+)", c[7]) if len(c) > 7 else None
            if m:
                per_gene[m.group(1)] = per_gene.get(m.group(1), 0) + 1
    return total, per_gene


def missing_positions(path: Path | str) -> dict[str, list[str]]:
    """gene -> ["chrom:pos", ...] from the missing-positions report: the
    PGx sites --missing-to-ref asserted as reference without a call."""
    p = Path(path)
    out: dict[str, list[str]] = {}
    if not p.exists():
        return out
    with open(p) as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            c = line.split("\t")
            if len(c) < 8:
                continue
            m = re.search(r"(?:^|;)PX=([^;]+)", c[7])
            gene = m.group(1) if m else "?"
            chrom = c[0] if c[0].startswith("chr") else f"chr{c[0]}"
            out.setdefault(gene, []).append(f"{chrom}:{c[1]}")
    return out


def depth_check_pharmcat(conn, user_id, min_depth: int = 20) -> dict[str, dict]:
    """For each gene, whether every position PharmCAT filled as reference
    was in fact covered (>= min_depth reads in user_locus_depth). A gene
    with no missing positions is ok; one with a missing position that has
    no depth on record is not ok and its min depth is None. Writes
    missing_depth_ok / missing_min_depth and returns {gene: {...}}."""
    from backend.services.site_calls import fetch_depths
    rows = conn.execute(
        "SELECT gene, missing_positions FROM pharmcat_diplotypes WHERE user_id = ?",
        [user_id]).fetchall()
    result: dict[str, dict] = {}
    for r in rows:
        raw = r["missing_positions"]
        if isinstance(raw, str):
            raw = json.loads(raw) if raw else []
        loci = []
        for token in raw or []:
            chrom, pos = str(token).split(":")
            loci.append((chrom, int(pos)))
        if not loci:
            ok, mn = True, None
        else:
            depths = fetch_depths(conn, user_id, loci)
            vals = [depths.get((c if c.startswith("chr") else f"chr{c}", p)) for c, p in loci]
            if any(v is None for v in vals):
                ok, mn = False, (min(v for v in vals if v is not None) if any(v is not None for v in vals) else None)
            else:
                mn = min(vals)  # type: ignore[type-var]
                ok = mn >= min_depth
        conn.execute("UPDATE pharmcat_diplotypes SET missing_depth_ok = ?, missing_min_depth = ? "
                     "WHERE user_id = ? AND gene = ?", [ok, mn, user_id, r["gene"]])
        result[r["gene"]] = {"n_missing": len(loci), "depth_ok": ok, "min_depth": mn}
    conn.commit()
    return result


# ── Bundle comparison ────────────────────────────────────────────────────────

def bundle_diplotypes(pgx_calls) -> dict[str, str]:
    """gene -> diplotype from genome_bundles.pgx_calls (the bundle's own
    pharmacogenomics table: gene_symbol / diplotype)."""
    out: dict[str, str] = {}
    for row in pgx_calls or []:
        if not isinstance(row, Mapping):
            continue
        gene = row.get("gene_symbol") or row.get("gene")
        dip = row.get("diplotype")
        if gene and dip:
            out[str(gene)] = str(dip)
    return out


# ── Arrays (HUD-29, spec §2.4, §4.4) ─────────────────────────────────────────
#
# A genotyping chip reports every site it assays, `0/0` included, so its
# PharmCAT input is built differently from a whole genome's: every PharmCAT
# position is written, with the chip's call where it has one (an explicit
# `0/0` for a reference call), and `./.` where the chip had no call or does
# not assay the position at all. The preprocessor then runs WITHOUT
# --missing-to-ref: nothing is assumed reference that the chip did not
# report as reference.

ARRAY_TOOL_SUFFIX = "array-no-fill"
# variants.no_call_reason values whose row marks a position, not an assay
# there (genome_array.parse.POSITION_ONLY_REASONS).
POSITION_ONLY_REASONS = frozenset({"liftover_other_chrom"})
WGS_TOOL_SUFFIX = "missing-to-ref"

# Not assayable from a chip at all, whatever the array file holds: CYP2D6
# star alleles depend on copy number, the *5 deletion and duplications; the
# HLA genes need typing. Their rows say so and carry no phenotype.
ARRAY_NOT_CALLABLE = frozenset({"CYP2D6", "HLA-A", "HLA-B"})
ARRAY_CYP2D6_NOTE = "Copy number and gene deletions/duplications not assayable from a chip."
ARRAY_NOT_CALLABLE_NOTE = "Not callable from array data."

# Repeat polymorphisms a chip does not genotype: UGT1A1*28 is the (TA)n
# promoter repeat (rs3064744, also catalogued as rs8175347). Always written
# as `./.`, i.e. not assayed.
ARRAY_UNASSAYABLE_RSIDS = frozenset({"rs3064744", "rs8175347"})


def _missing_gt(chrom: str, pos: int, sex: str | None) -> str:
    if sex == "male" and chrom in ("chrX", "chrY") and not (chrom == "chrX" and chrx_is_par(pos)):
        return "."
    return "./."


def array_rows_at_positions(rows: Iterable[Mapping], positions: Mapping[tuple[str, int], dict],
                            sex: str | None = None) -> tuple[list[dict], dict[tuple[str, int], str]]:
    """(rows to export, {(chrom, pos): state}) for an array genome.

    Every PharmCAT position gets exactly one row. A position the chip
    called keeps its genotype; a reference call whose stored ALT is '.'
    (the chip says nothing about which ALT) takes the positions file's ALT
    so the record is a well-formed biallelic site; a no-call and a
    position the chip does not assay are written `./.` (haploid `.` on a
    male's non-PAR X/Y). `state` is `called`, `no_call` or `not_assayed`
    per position. A position-only row (`no_call_reason`
    liftover_other_chrom: the chip assayed that probe on another
    chromosome) is not assayed here (HUD-71 §3.2)."""
    rows = [r for r in rows if r.get("no_call_reason") not in POSITION_ONLY_REASONS]
    picked = {(r["chrom"], int(r["pos"])): r for r in select_rows_at_positions(rows, positions)}
    out: list[dict] = []
    state: dict[tuple[str, int], str] = {}
    for key, spec in positions.items():
        chrom, pos = key
        alts = sorted(spec.get("alts") or [])
        default_alt = ",".join(alts) if alts else "."
        r = picked.get(key)
        unassayable = bool(set(spec.get("rsids") or ()) & ARRAY_UNASSAYABLE_RSIDS)
        if r is None or unassayable:
            state[key] = "not_assayed"
            out.append({"chrom": chrom, "pos": pos, "rsid": None, "ref": spec["ref"],
                        "alt": default_alt, "genotype": _missing_gt(chrom, pos, sex)})
            continue
        gt = normalize_gt(r.get("genotype"))
        row = dict(r)
        if "." in gt.replace("|", "/").split("/"):
            state[key] = "no_call"
            row["genotype"] = _missing_gt(chrom, pos, sex)
        else:
            state[key] = "called"
            row["genotype"] = gt
        if not row.get("alt") or row["alt"] == ".":
            row["alt"] = default_alt
        out.append(row)
    out.sort(key=lambda r: (contig_key(r["chrom"]), int(r["pos"])))
    return out, state


def array_coverage(positions: Mapping[tuple[str, int], dict],
                   state: Mapping[tuple[str, int], str]) -> dict:
    """{"positions_total", "positions_assayed", "positions_called",
    "per_gene": {gene: {"defining", "assayed", "called"}}, "label"}.

    A position is assayed when the chip reports it (a call or a no-call)
    and called when it has a genotype. The per-gene `defining` count is the
    positions file's PX tag."""
    per_gene: dict[str, dict[str, int]] = {}
    total = assayed = called = 0
    for key, spec in positions.items():
        st = state.get(key, "not_assayed")
        total += 1
        g = per_gene.setdefault(spec.get("gene") or "?", {"defining": 0, "assayed": 0, "called": 0})
        g["defining"] += 1
        if st != "not_assayed":
            assayed += 1
            g["assayed"] += 1
        if st == "called":
            called += 1
            g["called"] += 1
    return {"positions_total": total, "positions_assayed": assayed, "positions_called": called,
            "per_gene": dict(sorted(per_gene.items())),
            "label": pgx_coverage_label(assayed, total)}


def pgx_coverage_label(assayed: int, total: int) -> str:
    """"Chip: 38 of 52 PharmCAT positions assayed" (spec §4.9)."""
    return f"Chip: {assayed:,} of {total:,} PharmCAT positions assayed"


def gene_coverage_label(gene: str, assayed: int | None, defining: int | None) -> str | None:
    """"3 of 9 defining positions assayed"; CYP2D6 and HLA read as not
    callable from a chip. No gene-name prefix: the label sits on the gene's
    own row, which already names it (review P4)."""
    if gene == "CYP2D6":
        return ARRAY_CYP2D6_NOTE
    if gene in ARRAY_NOT_CALLABLE:
        return ARRAY_NOT_CALLABLE_NOTE
    if assayed is None or defining is None:
        return None
    return f"{assayed} of {defining} defining positions assayed"


# Genes a chip can never settle: UGT1A1's decisive allele, *28, is the (TA)n
# promoter repeat, which no array assays, so even a non-reference UGT1A1
# diplotype from a chip could be hiding a *28 (review G2).
ARRAY_NOT_DETERMINED = frozenset({"UGT1A1"})
STATUS_NOT_DETERMINED = "not_determined"

_REFERENCE_ALLELE = re.compile(r"^\*1[A-Z]?$|reference", re.I)


def is_reference_diplotype(labels: Iterable[str]) -> bool:
    """True when every candidate diplotype is made only of the gene's
    reference allele (`*1/*1`, `*1A/*1A`, `Reference/Reference`, `B
    (reference)`, `rs12979860 reference (C)/…`). Such a call is what
    PharmCAT returns when it saw no defining variant, so it is only as good
    as the positions it saw."""
    labels = [str(x) for x in labels if x and not str(x).startswith("Unknown")]
    if not labels:
        return False
    for label in labels:
        for allele in label.split("/"):
            if not _REFERENCE_ALLELE.search(allele.strip()):
                return False
    return True


# ── Partly assayed pharmacogenes (HUD-71 §2) ────────────────────────────────
#
# A chip types a few of a gene's defining positions. PharmCAT, run without
# --missing-to-ref, still names a diplotype from what it saw — and every
# `*1` half of it may hide a non-normal allele the chip never tested
# (CYP2C19 `*1/*2` with *3 untested can be `*2/*3`). Rule B: a phenotype
# stands only when every non-normal allele at >= 1% in the person's
# ancestry group is tested (any group, when the placement isn't
# confident), the candidate diplotypes agree on the phenotype, and for DPYD
# the AMP Tier 1 set is tested whatever its frequency. It then carries
# RARE_UNTESTED_NOTE when any non-normal allele went untested. A gene whose
# every candidate is made of no-function alleles the chip called
# non-reference is kept regardless (nothing untested could make it better).
# Everything else is not determined. The allele table is vendored:
# pipeline/data/pgx_alleles_<PharmCAT version>.json (scripts/gen_pgx_alleles.py).

PGX_ALLELES_DIR = Path(__file__).resolve().parent / "data"
FREQUENCY_FLOOR = 0.01
RARE_UNTESTED_NOTE = "Rare variants not tested on this chip"
NO_FUNCTION = "No function"
# user_ancestry superpopulation → CPIC frequency groups (the higher of two
# where the 1000 Genomes group spans both).
ANCESTRY_GROUPS = {
    "EUR": ("European",),
    "AFR": ("Sub-Saharan African", "African American/Afro-Caribbean"),
    "EAS": ("East Asian",),
    "SAS": ("Central/South Asian",),
    "AMR": ("Latino", "American"),
}
# AMP Tier 1 (DPYD): required whatever the frequency — *2A is 0.8% in
# Europeans, under the floor, and fluoropyrimidine toxicity is fatal.
ALWAYS_REQUIRED = {
    "DPYD": ("c.1905+1G>A (*2A)", "c.1679T>G (*13)", "c.2846A>T", "c.1129-5923C>G, c.1236G>A (HapB3)"),
}


def pgx_alleles_path(version: str) -> Path:
    return PGX_ALLELES_DIR / f"pgx_alleles_{version}.json"


def load_pgx_alleles(version: str) -> dict:
    """The vendored allele table for a PharmCAT version. A table built for
    another version is refused: its definitions are not the jar's."""
    data = json.loads(pgx_alleles_path(version).read_text())
    if (data.get("_meta") or {}).get("pharmcat_version") != version:
        raise ValueError(f"pgx allele table is for PharmCAT {data.get('_meta', {}).get('pharmcat_version')}, "
                         f"not {version}")
    return data


def ancestry_group(superpopulation: str | None, confident) -> str | None:
    """The CPIC group key for a confident placement, else None (any group)."""
    if not confident or not superpopulation:
        return None
    sp = str(superpopulation).upper()
    return sp if sp in ANCESTRY_GROUPS else None


def allele_frequency(allele: Mapping, group: str | None) -> float | None:
    """The allele's frequency in the group (the higher of its CPIC groups);
    with no figure for the group, or no group, its highest anywhere."""
    freq = {k: v for k, v in (allele.get("freq") or {}).items() if v is not None}
    if group:
        vals = [freq[g] for g in ANCESTRY_GROUPS.get(group, ()) if g in freq]
        if vals:
            return max(vals)
    return max(freq.values()) if freq else None


def _gt_non_reference(gt: str | None) -> bool:
    parts = normalize_gt(gt).replace("|", "/").split("/")
    return any(p not in ("0", ".", "") for p in parts)


def _label_alleles(label: str) -> list[str]:
    out = []
    for half in str(label).split("/"):
        out += [x.strip() for x in half.split(" + ") if x.strip()]
    return out


def variants_detected(gene: str, table: Mapping | None, positions: Mapping | None,
                      state: Mapping, genotypes: Mapping) -> list[dict]:
    """[{rsid, chrom, pos, genotype}] at the chip's called non-reference
    positions that identify a non-normal allele of the gene (with no allele
    table for the gene: any of its defining positions)."""
    keys: dict[tuple[str, int], str | None] = {}
    if table:
        for a in table.values():
            if a.get("non_normal"):
                for chrom, pos, rsid in a.get("identifying") or []:
                    keys.setdefault((chrom, int(pos)), rsid)
    else:
        for k, spec in (positions or {}).items():
            if spec.get("gene") == gene:
                keys.setdefault(k, next(iter(sorted(spec.get("rsids") or [])), None))
    out = []
    for k in sorted(keys, key=lambda k: (contig_key(k[0]), k[1])):
        gt = genotypes.get(k)
        if state.get(k) == "called" and _gt_non_reference(gt):
            out.append({"rsid": keys[k], "chrom": k[0], "pos": k[1], "genotype": normalize_gt(gt)})
    return out


def judge_gene(gene: str, labels: Sequence[str], phenotypes: Sequence[str], table: Mapping | None,
               meta: Mapping | None, coverage: Mapping, state: Mapping, genotypes: Mapping,
               group: str | None) -> dict:
    """Rule B for one gene's PharmCAT call. {"keep": bool, "note": str|None,
    "why": str, "untested": [...], "missing": [...]}."""
    def tested(a: Mapping) -> bool:
        return any(state.get((c, int(p))) == "called" for c, p, _r in a.get("identifying") or [])

    if not table or not (meta or {}).get("classified", True):
        # No CPIC functions to tell normal from not: every position must be called.
        ok = coverage.get("defining") is not None and (coverage.get("called") or 0) >= coverage["defining"]
        return {"keep": ok, "note": None, "untested": [], "missing": [],
                "why": "every defining position called" if ok else "no allele functions; positions uncalled"}
    non_normal = {n: a for n, a in table.items() if a.get("non_normal")}
    untested = sorted(n for n, a in non_normal.items() if not tested(a))
    # Kept always: every candidate made only of no-function alleles the chip
    # called non-reference.
    real = [l for l in labels if l and not str(l).startswith("Unknown")]

    def called_no_function(name: str) -> bool:
        a = table.get(name)
        if not a or a.get("function") != NO_FUNCTION:
            return False
        return any(state.get((c, int(p))) == "called" and _gt_non_reference(genotypes.get((c, int(p))))
                   for c, p, _r in a.get("identifying") or [])
    if real and all(all(called_no_function(x) for x in _label_alleles(l)) for l in real):
        return {"keep": True, "note": None, "untested": untested, "missing": [],
                "why": "every candidate is no-function alleles called non-reference"}
    single = bool((meta or {}).get("single_variant"))
    required = {n for n, a in non_normal.items()
                if single or (allele_frequency(a, group) or 0) >= FREQUENCY_FLOOR}
    required |= {n for n in ALWAYS_REQUIRED.get(gene, ()) if n in non_normal}
    missing = sorted(n for n in required if n in untested)
    if missing:
        return {"keep": False, "note": None, "untested": untested, "missing": missing,
                "why": f"untested at >= {FREQUENCY_FLOOR:.0%} in {group or 'any group'}"
                       + (" or AMP Tier 1" if gene in ALWAYS_REQUIRED else "")}
    if len({str(p) for p in phenotypes if p}) > 1:
        return {"keep": False, "note": None, "untested": untested, "missing": [],
                "why": "candidate diplotypes disagree on phenotype"}
    return {"keep": True, "note": RARE_UNTESTED_NOTE if untested else None, "untested": untested,
            "missing": [], "why": "common non-normal alleles tested"}


def array_gene_rows(parsed: Mapping[str, dict], sex: str | None,
                    coverage: Mapping | None = None, *, state: Mapping | None = None,
                    genotypes: Mapping | None = None, positions: Mapping | None = None,
                    group: str | None = None, alleles: Mapping | None = None) -> list[dict]:
    """`gene_rows` for an array genome: CYP2D6 and HLA are never called
    (status not_callable, no diplotype, no phenotype) whatever PharmCAT
    returned; UGT1A1 is `not_determined` (its *28 repeat is not on any
    chip); every other called gene goes through rule B (`judge_gene`),
    which keeps it — with RARE_UNTESTED_NOTE when a non-normal allele went
    untested — or leaves it `not_determined`. `state`/`genotypes` are per
    position (`array_rows_at_positions`), `group` the confident ancestry
    (`ancestry_group`), `alleles` the vendored table (`load_pgx_alleles`).
    Every row carries the gene's position counts, `coverage_note` and
    `variants_detected`."""
    rows = gene_rows(parsed, sex)
    per_gene = (coverage or {}).get("per_gene") or {}
    state = state or {}
    genotypes = genotypes or {}
    alleles = alleles or {}
    meta_genes = (alleles.get("_meta") or {}).get("genes") or {}
    for r in rows:
        gene = r["gene"]
        g = per_gene.get(gene) or {}
        table = alleles.get(gene) if gene != "_meta" else None
        r["coverage_note"] = None
        if gene in ARRAY_NOT_CALLABLE:
            r.update(status=STATUS_NOT_CALLABLE, diplotype=None, phenotype=None, activity_score=None)
        elif gene in ARRAY_NOT_DETERMINED and r["status"] != STATUS_NOT_CALLABLE:
            r.update(status=STATUS_NOT_DETERMINED, diplotype=None, phenotype=None, activity_score=None)
        elif r["status"] in (STATUS_CALLED, STATUS_AMBIGUOUS):
            p = parsed.get(gene, {})
            verdict = judge_gene(gene, p.get("diplotypes") or [], p.get("phenotypes") or [], table,
                                 meta_genes.get(gene), g, state, genotypes, group)
            r["rule"] = verdict["why"]
            if verdict["keep"]:
                r["coverage_note"] = verdict["note"]
            else:
                r.update(status=STATUS_NOT_DETERMINED, diplotype=None, phenotype=None, activity_score=None)
        r["variants_detected"] = variants_detected(gene, table, positions, state, genotypes)
        r["positions_total"] = g.get("defining")
        r["positions_assayed"] = g.get("assayed")
        r["coverage_label"] = gene_coverage_label(gene, g.get("assayed"), g.get("defining"))
    return rows


def export_genotypes(rows: Iterable[Mapping]) -> dict[tuple[str, int], str]:
    """{(chrom, pos): genotype} from `array_rows_at_positions`' export rows."""
    return {(r["chrom"], int(r["pos"])): normalize_gt(r.get("genotype")) for r in rows}


def coverage_from_stored(rows: Iterable[Mapping]) -> dict | None:
    """From stored pharmcat_diplotypes rows (dicts with gene, assay,
    positions_total, positions_assayed): the chip-coverage summary an API
    or MCP tool shows, or None for a whole-genome run. The overall figure
    is the sum over genes, so a position is counted under its own gene."""
    rows = [dict(r) for r in rows]
    if not rows or not any((r.get("assay") or "wgs") == "array" for r in rows):
        return None
    per_gene = {}
    total = assayed = 0
    for r in rows:
        t, a = r.get("positions_total"), r.get("positions_assayed")
        per_gene[r["gene"]] = {"defining": t, "assayed": a,
                               "label": gene_coverage_label(r["gene"], a, t)}
        total += t or 0
        assayed += a or 0
    return {"positions_total": total, "positions_assayed": assayed,
            "label": pgx_coverage_label(assayed, total), "per_gene": per_gene}


def array_recommendations(recs: Iterable[Mapping], gene_rows: Iterable[Mapping] | None = None) -> list[dict]:
    """Drop recommendations that rest on a gene a chip cannot call (CYP2D6,
    HLA), on UGT1A1, or on any gene `array_gene_rows` left not determined;
    a kept one resting on a gene with a coverage note carries the note."""
    drop = set(ARRAY_NOT_CALLABLE) | set(ARRAY_NOT_DETERMINED)
    drop |= {g["gene"] for g in (gene_rows or ())
             if g.get("status") in (STATUS_NOT_CALLABLE, STATUS_NOT_DETERMINED)}
    noted = {g["gene"]: g["coverage_note"] for g in (gene_rows or ()) if g.get("coverage_note")}
    out = []
    for r in recs:
        genes = {g.strip() for g in (r.get("genes") or "").split(",") if g.strip()}
        if genes & drop:
            continue
        kept = dict(r)
        notes = sorted({noted[g] for g in genes if g in noted})
        kept["coverage_note"] = "; ".join(notes) if notes else None
        out.append(kept)
    return out


def non_reference_rows(rows: Iterable[Mapping]) -> list[dict]:
    """Rows whose genotype carries a non-reference allele."""
    out = []
    for r in rows:
        parts = normalize_gt(r.get("genotype")).replace("|", "/").split("/")
        if any(p not in ("0", ".") for p in parts):
            out.append(dict(r))
    return out


def called_rows(rows: Iterable[Mapping]) -> list[dict]:
    """Rows with a genotype, reference calls (`0`, `0/0`) included; no-calls
    (`.`, `./.`) dropped. A chip's haplogroup input (review G4): on an array
    a reference call is an assayed ancestral state, which both Haplogrep's
    chip mode and yhaplo use to rule branches out. Leaving them out made
    every untested branch look as likely as a tested-ancestral one."""
    out = []
    for r in rows:
        parts = normalize_gt(r.get("genotype")).replace("|", "/").split("/")
        if parts and all(p not in (".", "") for p in parts):
            out.append(dict(r))
    return out


def haplogrep_cmd(binary: str, vcf: str, out: str, *, array: bool,
                  tree: str = "phylotree-rcrs@17.3") -> list[str]:
    """Haplogrep3 classify. `--chip` for an array: Haplogrep then scores
    only the positions present in the VCF (the chip's probes) instead of
    reading every absent rCRS position as reference."""
    cmd = [binary, "classify", "--tree", tree, "--in", vcf, "--out", out, "--extend-report"]
    if array:
        cmd.append("--chip")
    return cmd


def preprocessor_cmd(python: str, script: str, vcf_gz: str, work: str, base: str,
                     *, array: bool) -> list[str]:
    """The PharmCAT preprocessor command. --missing-to-ref only for a whole
    genome, whose absent positions are (depth-checked) reference; never for
    an array, whose absent positions were not assayed."""
    cmd = [python, script, "-vcf", vcf_gz]
    if not array:
        cmd.append("--missing-to-ref")
    return cmd + ["-o", work, "-bf", base]


def tool_version_for(version: str, *, array: bool) -> str:
    return f"pharmcat-{version} {ARRAY_TOOL_SUFFIX if array else WGS_TOOL_SUFFIX}"


# ── chrY liftover strand rule ────────────────────────────────────────────────

_COMP = str.maketrans("ACGTacgtNn", "TGCAtgcaNn")


def reverse_complement(seq: str) -> str:
    return seq.translate(_COMP)[::-1]


def lift_alleles(ref: str, alt: str, strand: str) -> tuple[str, str]:
    """REF/ALT after liftover. A minus-strand hit means the hg19 contig runs
    the other way at that site, so the alleles are reverse-complemented;
    the old script left them as-is, and yhaplo — which checks alleles
    against its own database — silently dropped every such site."""
    if strand == "-":
        return reverse_complement(ref), reverse_complement(alt)
    return ref, alt


# ── Haplogroup caller reports ────────────────────────────────────────────────

def parse_haplogrep(text: str) -> dict | None:
    """First sample of a haplogrep3 classify TSV -> {haplogroup, quality}."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    header = [h.strip().strip('"') for h in lines[0].split("\t")]
    row = [v.strip().strip('"') for v in lines[1].split("\t")]
    d = dict(zip(header, row))
    hg = d.get("Haplogroup")
    if not hg:
        return None
    q = d.get("Quality")
    try:
        quality = float(q) if q not in (None, "") else None
    except ValueError:
        quality = None
    return {"haplogroup": hg, "quality": quality, "sample": d.get("SampleID")}


def parse_yhaplo(text: str) -> dict | None:
    """yhaplo haplogroups.<name>.txt: `sample  short  short-with-SNP  long`.
    Returns {haplogroup (SNP form, e.g. R-Y2905), short, long_form}."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            return {"sample": parts[0], "short": parts[1],
                    "haplogroup": parts[2], "long_form": parts[3]}
    return None


def count_derived_snps(text: str) -> int:
    """yhaplo derived.snps.<name>.txt: one line per sample, the sample id
    followed by the derived SNP names on the path to the call."""
    for line in text.splitlines():
        parts = line.split()
        if parts:
            return max(0, len(parts) - 1)
    return 0


# A Y call resting on fewer derived sites than this is not stored: with a
# handful of matches yhaplo still emits a leaf, and a leaf reads as
# confident. A WGS male lifts thousands of chrY sites; a few hundred are
# derived on the path for a European R1a. Twenty is well below any real
# sample and well above what noise produces.
Y_MIN_INFORMATIVE = 20


def y_call_acceptable(n_informative: int, haplogroup: str | None,
                      minimum: int = Y_MIN_INFORMATIVE) -> bool:
    if not haplogroup or haplogroup in ("A", "A0-T", "root"):
        return False
    return n_informative >= minimum
