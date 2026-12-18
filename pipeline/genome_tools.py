"""PharmCAT and haplogroup calling from the `variants` table.

Runs on the server, where Java, bgzip/tabix and bcftools are in the image
and the tools persist under /data/tools (see ensure_tools). The genome is
read from the database, not a file: `variants` is the one store every
loader writes, and the VCF the previous genome came in as is not the genome
that is loaded now.

    cd /data/FullDNA
    python3 -m pipeline.genome_tools --email user@example.com --all
    python3 -m pipeline.genome_tools --email user@example.com --pharmcat
    python3 -m pipeline.genome_tools --email user@example.com --haplogroups

PharmCAT: the user's rows at PharmCAT's positions become a proper
single-sample VCF (one row per position — see pgx_export.select_rows_at_
positions), the preprocessor fills the positions the genome does not carry
as reference (--missing-to-ref; recorded on every row via tool_version and
n_positions_missing), and the jar runs on the preprocessor's *genotype*
output, chosen by name rather than by the first glob hit. That last part is
the bug the September 2026 audit found: the old glob returned the
preprocessor's missing-positions report, a VCF of nothing but 0|0, so
every gene was reference.

Arrays (HUD-29): when the primary genome is a genotyping chip, every
PharmCAT position is exported — the chip's call, an explicit `0/0` for a
reference call, `./.` for a no-call or a position the chip does not assay —
and the preprocessor runs without --missing-to-ref (tool_version
"pharmcat-X array-no-fill"). CYP2D6 and HLA are stored not callable; each
gene row carries how many of its defining positions the chip assayed
(positions_total, positions_assayed; pgx_export.coverage_from_stored).
Every other gene goes through HUD-71's rule B (pgx_export.judge_gene, over
the vendored pipeline/data/pgx_alleles_<version>.json and the person's
confident ancestry from user_ancestry): kept, with coverage_note when rare
non-normal alleles went untested, or not_determined with variants_detected.

Haplogroups: chrM to Haplogrep3, chrY to yhaplo after a GRCh38 -> GRCh37
liftover that reverse-complements alleles on minus-strand hits. A Y call is
stored only when enough derived sites support it. For an array, every
called chrM/chrY row goes in, reference (ancestral) calls included, and
Haplogrep runs with --chip; a non-male array genome gets no paternal call.

Raw tool outputs stay on disk under /data/genome/<tool>/ — a parser bug
should never mean re-running the tools. The parsers are in pgx_export.py,
where they have tests.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from pipeline import pgx_export as X  # noqa: E402

DATA = Path("/data")
TOOLS = DATA / "tools"
GENOME_DIR = DATA / "genome"
WORK = GENOME_DIR / "work"
REFERENCE_FAI = DATA / "cache" / "reference" / "hg38.fa.bgz.fai"
LIFTOVER_CHAIN = DATA / "cache" / "reference" / "hg38ToHg19.over.chain.gz"
LIFTOVER_CHAIN_URL = "https://hgdownload.soe.ucsc.edu/goldenPath/hg38/liftOver/hg38ToHg19.over.chain.gz"

PHARMCAT_VERSION = "3.4.0"
PHARMCAT_BASE = f"https://github.com/PharmGKB/PharmCAT/releases/download/v{PHARMCAT_VERSION}"
HAPLOGREP_VERSION = "3.3.2"
HAPLOGREP_URL = (f"https://github.com/genepi/haplogrep3/releases/download/"
                 f"v{HAPLOGREP_VERSION}/haplogrep3-{HAPLOGREP_VERSION}-linux.tar.gz")

INPUT_SOURCE = "variants"


def _log(msg: str) -> None:
    print(f"[genome-tools] {msg}", flush=True)


def run(cmd: list[str] | str, log=_log, **kw) -> subprocess.CompletedProcess:
    log(f"$ {cmd if isinstance(cmd, str) else ' '.join(str(c) for c in cmd)}")
    kw.setdefault("cwd", str(WORK))
    return subprocess.run(cmd, shell=isinstance(cmd, str), check=True,
                          capture_output=True, text=True, **kw)


def fetch(url: str, dest: Path, log=_log) -> Path:
    if dest.exists():
        log(f"cached: {dest.name}")
        return dest
    from backend.services import blob_store
    if blob_store.hydrate_reference_file(dest, dest.name, prefix="tools", log=log):
        return dest
    log(f"downloading {url}")
    import urllib.request
    tmp = dest.with_suffix(dest.suffix + ".part")
    urllib.request.urlretrieve(url, tmp)
    tmp.rename(dest)
    blob_store.publish_reference_file(dest, dest.name, prefix="tools", log=log)
    return dest


# ── Setup ────────────────────────────────────────────────────────────────────

def ensure_tools(log=_log) -> dict[str, Path]:
    TOOLS.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)

    jar = fetch(f"{PHARMCAT_BASE}/pharmcat-{PHARMCAT_VERSION}-all.jar",
                TOOLS / f"pharmcat-{PHARMCAT_VERSION}-all.jar", log)
    positions = fetch(f"{PHARMCAT_BASE}/pharmcat_positions_{PHARMCAT_VERSION}.vcf",
                      TOOLS / f"pharmcat_positions_{PHARMCAT_VERSION}.vcf", log)

    preproc_dir = TOOLS / f"preprocessor-{PHARMCAT_VERSION}"
    if not preproc_dir.exists():
        tarball = fetch(f"{PHARMCAT_BASE}/pharmcat-preprocessor-{PHARMCAT_VERSION}.tar.gz",
                        TOOLS / f"pharmcat-preprocessor-{PHARMCAT_VERSION}.tar.gz", log)
        with tarfile.open(tarball) as tf:
            tf.extractall(preproc_dir)
    # The preprocessor's python deps go in a venv on the volume — the image
    # venv is wiped on every deploy.
    preproc_venv = TOOLS / "preproc-venv"
    if not (preproc_venv / "bin" / "python3").exists():
        run([sys.executable, "-m", "venv", str(preproc_venv)], log)
        req = next(preproc_dir.rglob("requirements.txt"), None)
        if req:
            run([str(preproc_venv / "bin" / "pip"), "install", "-q", "-r", str(req)], log)

    haplogrep_dir = TOOLS / f"haplogrep3-{HAPLOGREP_VERSION}"
    if not haplogrep_dir.exists():
        tarball = fetch(HAPLOGREP_URL, TOOLS / f"haplogrep3-{HAPLOGREP_VERSION}.tar.gz", log)
        haplogrep_dir.mkdir(parents=True)
        with tarfile.open(tarball) as tf:
            tf.extractall(haplogrep_dir)

    yhaplo_venv = TOOLS / "yhaplo-venv"
    if not (yhaplo_venv / "bin" / "yhaplo").exists():
        run([sys.executable, "-m", "venv", str(yhaplo_venv)], log)
        # pysam: yhaplo's VCF reader. pyliftover: yhaplo's SNP database is
        # GRCh37 — feeding it GRCh38 positions "succeeds" with haplogroup A,
        # the tree root, i.e. zero informative sites matched.
        run([str(yhaplo_venv / "bin" / "pip"), "install", "-q", "pysam", "pyliftover",
             "git+https://github.com/23andMe/yhaplo.git"], log)
    for mod, dist in (("pysam", "pysam"), ("pyliftover", "pyliftover")):
        probe = subprocess.run([str(yhaplo_venv / "bin" / "python3"), "-c", f"import {mod}"],
                               capture_output=True)
        if probe.returncode != 0:
            run([str(yhaplo_venv / "bin" / "pip"), "install", "-q", dist], log)

    preproc_script = next(
        (f for f in preproc_dir.rglob("pharmcat_vcf_preprocessor*") if f.is_file()), None)
    hg_bin = next((f for f in haplogrep_dir.rglob("haplogrep3") if f.is_file()), None)

    return {"jar": jar, "positions": positions, "preproc": preproc_dir,
            "preproc_script": preproc_script, "preproc_venv": preproc_venv,
            "haplogrep": haplogrep_dir, "haplogrep_bin": hg_bin,
            "yhaplo": yhaplo_venv / "bin" / "yhaplo",
            "yhaplo_python": yhaplo_venv / "bin" / "python3",
            "liftover_chain": LIFTOVER_CHAIN if LIFTOVER_CHAIN.is_file() else None}


# ── Database reads ───────────────────────────────────────────────────────────

def resolve_user_id(conn, email: str) -> int:
    row = conn.execute("SELECT id FROM users WHERE email = ?", [email]).fetchone()
    if not row:
        raise SystemExit("no user with that email")
    return int(row["id"])


def fetch_rows_at_positions(conn, user_id: int, keys: list[tuple[str, int]]) -> list[dict]:
    """Variant rows at the given (chrom, pos) keys, chunked the way
    prs_scoring does it — a single IN list of a few thousand row tuples
    blows Postgres's parse stack."""
    out: list[dict] = []
    CHUNK = 1000
    for i in range(0, len(keys), CHUNK):
        pairs = tuple(keys[i:i + CHUNK])
        rows = conn.execute(
            "SELECT id, chrom, pos, rsid, ref, alt, genotype, no_call_reason FROM variants "
            "WHERE user_id = %s AND (chrom, pos) IN %s ORDER BY id",
            (user_id, pairs)).fetchall()
        out.extend(dict(r) for r in rows)
    return out


def fetch_contig_rows(conn, user_id: int, chrom: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, chrom, pos, rsid, ref, alt, genotype FROM variants "
        "WHERE user_id = %s AND chrom = %s ORDER BY pos, id",
        (user_id, chrom)).fetchall()
    return [dict(r) for r in rows]


def genome_sex(conn, user_id: int, *, array: bool = False) -> str | None:
    """The genome's sex from chrY. An array writes a row at every Y probe
    for everyone — a female's are no-calls — so for an array only rows
    with a genotype count."""
    called = " AND genotype NOT LIKE '%.%'" if array else ""
    row = conn.execute(
        "SELECT COUNT(*) AS total, "
        "COUNT(*) FILTER (WHERE genotype NOT LIKE '%/%' AND genotype NOT LIKE '%|%') AS haploid "
        f"FROM variants WHERE user_id = %s AND chrom = 'chrY'{called}",
        (user_id,)).fetchone()
    return X.infer_sex(int(row["haploid"] or 0), int(row["total"] or 0))


def primary_is_array(conn, user_id: int) -> tuple[bool, dict]:
    """(is the primary genome an array, its genome_sources row or {})."""
    try:
        from backend.services.genome_sources import primary_source
        src = primary_source(conn, user_id) or {}
    except Exception:  # noqa: BLE001
        src = {}
    return src.get("kind") == "array", src


def ancestry_group_for(conn, user_id: int) -> str | None:
    """The person's confident ancestry group for the chip PGx rule
    (user_ancestry, written by the PRS stage before PGx runs), or None."""
    try:
        row = conn.execute("SELECT superpopulation, confident FROM user_ancestry WHERE user_id = %s",
                           (user_id,)).fetchone()
    except Exception:  # noqa: BLE001 — no estimate: the any-group rule
        conn.rollback()
        return None
    return X.ancestry_group(row["superpopulation"], row["confident"]) if row else None


def latest_bundle_pgx(conn, user_id: int) -> dict[str, str]:
    row = conn.execute(
        "SELECT pgx_calls FROM genome_bundles WHERE user_id = %s "
        "ORDER BY imported_at DESC LIMIT 1", (user_id,)).fetchone()
    if not row or not row["pgx_calls"]:
        return {}
    calls = row["pgx_calls"]
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except ValueError:
            return {}
    return X.bundle_diplotypes(calls)


# ── bgzip helpers ────────────────────────────────────────────────────────────

def bgzip_index(vcf: Path, log=_log) -> Path:
    """bgzip + tabix a plain VCF; returns the .vcf.gz path."""
    run(["bgzip", "-f", str(vcf)], log)
    gz = vcf.with_suffix(vcf.suffix + ".gz")
    run(["tabix", "-f", "-p", "vcf", str(gz)], log)
    return gz


def _rewrite_bgz(src: Path, dest: Path, transform, log=_log) -> Path:
    plain = dest.with_suffix("") if dest.suffix in (".gz", ".bgz") else dest
    with gzip.open(src, "rt") as fin, open(plain, "w") as fout:
        for line in fin:
            fout.write(transform(line))
    run(["bgzip", "-f", str(plain)], log)
    produced = plain.with_suffix(plain.suffix + ".gz")
    if produced != dest:
        shutil.move(str(produced), str(dest))
    run(["tabix", "-f", "-p", "vcf", str(dest)], log)
    return dest


# ── PharmCAT ─────────────────────────────────────────────────────────────────

def run_pgx_for_user(user_id: int, log=_log, *, sex: str | None = None,
                     tools: dict | None = None) -> dict:
    """Export the user's variants at PharmCAT positions, preprocess, run
    PharmCAT, store per-gene calls with a status and the bundle's own call
    beside them. Returns a summary dict."""
    from backend.database import get_db_connection

    user_id = int(user_id)
    tools = tools or ensure_tools(log)
    sample = f"user{user_id}"
    base = f"pharmcat.{sample}"
    out_dir = GENOME_DIR / "pharmcat"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Every pattern below has a "." straight after the user id: `user1*`
    # also matched user12's files, so a failed run could clean up another
    # person's work in progress or read their phenotype in as this one's
    # (tenancy audit, Oct 2026).
    for stale in list(WORK.glob(f"{base}.*")) + list(out_dir.glob(f"{base}.*")):
        stale.unlink()

    positions = X.read_positions(tools["positions"])
    log(f"{len(positions):,} PharmCAT positions")

    conn = get_db_connection()
    try:
        array, source = primary_is_array(conn, user_id)
        raw = fetch_rows_at_positions(conn, user_id, sorted(positions.keys()))
        sex_source = "argument"
        if sex is None and array and source.get("sex_inferred") in ("male", "female"):
            sex, sex_source = source["sex_inferred"], "array_import"
        if sex is None:
            sex = genome_sex(conn, user_id, array=array)
            sex_source = "inferred_from_chrY" if sex else "unknown"
        bundle = latest_bundle_pgx(conn, user_id)
        group = ancestry_group_for(conn, user_id) if array else None
    finally:
        conn.close()
    coverage = None
    if array:
        rows, state = X.array_rows_at_positions(raw, positions, sex)
        coverage = X.array_coverage(positions, state)
        log(f"array: {coverage['label']}; {coverage['positions_called']:,} called; "
            f"ancestry group {group or 'not confident (any group)'}")
    else:
        rows = X.select_rows_at_positions(raw, positions)
    log(f"{len(raw):,} variant rows at PharmCAT positions -> {len(rows):,} exported; "
        f"sex={sex or 'unknown'} ({sex_source})")

    contig_lengths = X.read_fai_lengths(REFERENCE_FAI)
    plain = WORK / f"{base}.vcf"
    X.write_vcf(rows, sample, plain, contig_lengths=contig_lengths,
                contigs=sorted({c for c, _ in positions}, key=X.contig_key))
    vcf_gz = bgzip_index(plain, log)

    # Preprocessor: normalizes against the reference and fills every PharmCAT
    # position the genome does not carry as 0/0. The input has one row per
    # position, so nothing is "trumped".
    if not tools.get("preproc_script"):
        raise RuntimeError("PharmCAT preprocessor script not found under /data/tools")
    # An array's absent positions were not assayed: never filled as reference.
    run(X.preprocessor_cmd(str(tools["preproc_venv"] / "bin" / "python3"), str(tools["preproc_script"]),
                           str(vcf_gz), str(WORK), base, array=array), log)
    preprocessed = WORK / f"{base}.preprocessed.vcf.bgz"
    if not preprocessed.exists():
        candidates = [p for p in WORK.glob(f"{base}.*vcf*")
                      if "missing_pgx_var" not in p.name and p != vcf_gz
                      and not p.name.endswith((".tbi", ".csi"))]
        if not candidates:
            raise RuntimeError(f"preprocessor produced no genotype VCF under {WORK}")
        preprocessed = candidates[0]
    missing_path = WORK / f"{base}.missing_pgx_var.vcf"
    if array:
        # Nothing was filled; the "missing" positions are the ones the chip
        # does not assay, counted from the export rather than the report.
        n_missing = coverage["positions_total"] - coverage["positions_assayed"]
        missing_per_gene = {g: c["defining"] - c["assayed"] for g, c in coverage["per_gene"].items()}
        missing_sites = {}
        for (c, p), st in state.items():
            if st == "not_assayed":
                missing_sites.setdefault(positions[(c, p)].get("gene") or "?", []).append(f"{c}:{p}")
        log(f"preprocessor output: {preprocessed.name}; {n_missing} positions not assayed (not filled)")
    else:
        n_missing, missing_per_gene = X.count_missing(missing_path)
        missing_sites = X.missing_positions(missing_path)
        log(f"preprocessor output: {preprocessed.name}; {n_missing} positions filled as reference")

    if sex == "male" and not array:
        # Filled references on chrX come out diploid; a male's G6PD block
        # must be haploid throughout for PharmCAT to call it hemizygous.
        preprocessed = _rewrite_bgz(preprocessed, WORK / f"{base}.haploidX.vcf.bgz",
                                    X.haploidize_chrx_line, log)

    run(["java", "-jar", str(tools["jar"]), "-vcf", str(preprocessed),
         "-o", str(out_dir), "-bf", base, "--reporter-extended", "-reporterJson"], log)

    phen_path = out_dir / f"{base}.phenotype.json"
    rep_path = out_dir / f"{base}.report.json"
    if not phen_path.exists():
        phen_path = next(out_dir.glob(f"{base}.*phenotype.json"), None)
        rep_path = next(out_dir.glob(f"{base}.*report.json"), None)
    if not phen_path:
        raise RuntimeError(f"no phenotype.json for {base} in {out_dir}")
    phenotype = json.loads(phen_path.read_text())
    report = json.loads(rep_path.read_text()) if rep_path and rep_path.exists() else None

    parsed = X.parse_phenotype(phenotype)
    if array:
        gene_rows = X.array_gene_rows(parsed, sex, coverage, state=state, genotypes=X.export_genotypes(rows),
                                      positions=positions, group=group,
                                      alleles=X.load_pgx_alleles(PHARMCAT_VERSION))
    else:
        gene_rows = X.gene_rows(parsed, sex)
    recs = X.parse_report(report) if report else []
    if array:
        # A drug recommendation resting on a gene a chip cannot call is not
        # one to store (CYP2D6, HLA).
        recs = X.array_recommendations(recs, gene_rows)
    tool_version = X.tool_version_for(PHARMCAT_VERSION, array=array)

    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM pharmcat_diplotypes WHERE user_id = ?", [user_id])
        conn.execute("DELETE FROM pharmcat_recommendations WHERE user_id = ?", [user_id])
        for g in gene_rows:
            conn.execute("""
                INSERT INTO pharmcat_diplotypes
                    (user_id, gene, diplotype, phenotype, activity_score, tool_version,
                     status, n_positions_missing, input_source, bundle_diplotype, generated_at,
                     missing_positions, assay, positions_total, positions_assayed,
                     coverage_note, variants_detected)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?)
            """, [user_id, g["gene"], g["diplotype"], g["phenotype"], g["activity_score"],
                  tool_version, g["status"], missing_per_gene.get(g["gene"], 0),
                  INPUT_SOURCE, bundle.get(g["gene"]),
                  json.dumps(missing_sites.get(g["gene"], [])),
                  "array" if array else "wgs", g.get("positions_total"), g.get("positions_assayed"),
                  g.get("coverage_note"),
                  json.dumps(g["variants_detected"]) if array else None])
        conn.commit()
        if not array:
            # Depth backs a reference fill; an array run filled nothing.
            try:
                X.depth_check_pharmcat(conn, user_id)
            except Exception as e:  # noqa: BLE001
                log(f"PharmCAT depth check skipped: {e}")
        for r in recs:
            conn.execute("""
                INSERT INTO pharmcat_recommendations
                    (user_id, drug, source, genes, classification,
                     recommendation, implications, tool_version, coverage_note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [user_id, r["drug"], r["source"], r["genes"], r["classification"],
                  r["recommendation"], r["implications"],
                  f"pharmcat-{PHARMCAT_VERSION}" + (f" {X.ARRAY_TOOL_SUFFIX}" if array else ""),
                  r.get("coverage_note")])
        conn.commit()
    finally:
        conn.close()

    by_status: dict[str, int] = {}
    for g in gene_rows:
        by_status[g["status"]] = by_status.get(g["status"], 0) + 1
    disagreements = [
        (g["gene"], g["diplotype"], bundle[g["gene"]]) for g in gene_rows
        if g["status"] == X.STATUS_CALLED and g["gene"] in bundle
        and bundle[g["gene"]] != g["diplotype"]]
    for gene, dip, bdip in disagreements:
        log(f"  {gene}: PharmCAT {dip} vs bundle {bdip}")
    summary = {
        "user_id": user_id, "sample": sample, "sex": sex, "sex_source": sex_source,
        "n_rows_exported": len(rows), "n_positions_missing": n_missing,
        "genes": by_status, "n_recommendations": len(recs),
        "bundle_disagreements": disagreements,
        "calls": {g["gene"]: (g["status"], g["diplotype"]) for g in gene_rows},
        "ancestry_group": group if array else None,
        "assay": "array" if array else "wgs",
        "tool_version": tool_version,
        "coverage": coverage,
    }
    log(f"stored {len(gene_rows)} gene rows {by_status}, {len(recs)} recommendations")
    return summary


# ── Haplogroups ──────────────────────────────────────────────────────────────

LIFT_SCRIPT = '''\
"""GRCh38 -> GRCh37 liftover of a chrY VCF for yhaplo, run inside the yhaplo
venv (pyliftover lives there). Alleles on minus-strand hits are
reverse-complemented via pipeline.pgx_export.lift_alleles."""
import sys
sys.path.insert(0, sys.argv[3])
from pyliftover import LiftOver
from pipeline.pgx_export import lift_alleles

lo = LiftOver(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else LiftOver("hg38", "hg19")
hdr, rows = [], []
n_in = 0
for line in open(sys.argv[1]):
    if line.startswith("#"):
        hdr.append(line)
        continue
    n_in += 1
    f = line.rstrip("\\n").split("\\t")
    hit = lo.convert_coordinate("chrY", int(f[1]) - 1)
    if not hit or hit[0][0] != "chrY":
        continue
    f[1] = str(hit[0][1] + 1)
    f[3], f[4] = lift_alleles(f[3], f[4], hit[0][2])
    rows.append(f)
rows.sort(key=lambda f: int(f[1]))
with open(sys.argv[2], "w") as out:
    out.writelines(hdr)
    seen = set()
    for f in rows:
        if f[1] in seen:
            continue
        seen.add(f[1])
        out.write("\\t".join(f) + "\\n")
print(f"{len(rows)} of {n_in} lifted")
'''


def run_haplogroups_for_user(user_id: int, log=_log, *, tools: dict | None = None) -> dict:
    """Maternal (Haplogrep3 on chrM) and paternal (yhaplo on lifted chrY)
    haplogroups from the variants table. A paternal failure or a thin Y
    call must not cost the maternal result its store."""
    from backend.database import get_db_connection

    user_id = int(user_id)
    tools = tools or ensure_tools(log)
    sample = f"user{user_id}"
    contig_lengths = X.read_fai_lengths(REFERENCE_FAI)
    hg_dir = GENOME_DIR / "haplogroups"
    hg_dir.mkdir(parents=True, exist_ok=True)

    conn = get_db_connection()
    try:
        array, src = primary_is_array(conn, user_id)
        chrm = fetch_contig_rows(conn, user_id, "chrM")
        chry = fetch_contig_rows(conn, user_id, "chrY")
    finally:
        conn.close()
    if array:
        # A chip writes a row at every probe. Every called row goes to the
        # callers, reference calls included: an assayed ancestral state is
        # evidence (Haplogrep in --chip mode, yhaplo's ancestral SNPs).
        # No-calls are dropped. A female's chip still carries Y probes,
        # some with stray calls; no paternal line is read from her file.
        chrm, chry = X.called_rows(chrm), X.called_rows(chry)
        if src.get("sex_inferred") != "male":
            chry = []
    log(f"{len(chrm)} chrM rows, {len(chry)} chrY rows")

    results: list[dict] = []
    summary: dict = {"user_id": user_id, "maternal": None, "paternal": None}

    # Maternal.
    if chrm and tools.get("haplogrep_bin"):
        chrm_vcf = X.write_vcf(chrm, sample, WORK / f"chrM.{sample}.vcf",
                               contig_lengths=contig_lengths)
        out = hg_dir / f"haplogrep.{sample}.txt"
        run(X.haplogrep_cmd(str(tools["haplogrep_bin"]), str(chrm_vcf), str(out), array=array), log)
        report = out if out.exists() else next(hg_dir.glob(f"haplogrep.{sample}.*"), None)
        parsed = X.parse_haplogrep(report.read_text()) if report else None
        if parsed:
            results.append({"lineage": "maternal", "haplogroup": parsed["haplogroup"],
                            "quality": parsed["quality"], "long_form": None,
                            "method": f"haplogrep3-{HAPLOGREP_VERSION}",
                            "n_sites_lifted": None,
                            "n_informative": len(X.non_reference_rows(chrm)) if array else len(chrm)})
            summary["maternal"] = parsed
    else:
        log("no chrM rows or no haplogrep3 binary — maternal skipped")

    # Paternal.
    try:
        if not chry:
            raise RuntimeError("no chrY rows")
        chry_vcf = X.write_vcf(chry, sample, WORK / f"chrY.{sample}.hg38.vcf",
                               contig_lengths=contig_lengths)
        lift_script = WORK / "lift_chry.py"
        lift_script.write_text(LIFT_SCRIPT)
        lifted = WORK / f"chrY.{sample}.hg19.vcf"
        chain_path = tools.get("liftover_chain")
        if not chain_path:
            LIFTOVER_CHAIN.parent.mkdir(parents=True, exist_ok=True)
            chain_path = fetch(LIFTOVER_CHAIN_URL, LIFTOVER_CHAIN, log)
        lift_cmd = [str(tools["yhaplo_python"]), str(lift_script), str(chry_vcf), str(lifted), str(REPO), str(chain_path)]
        res = run(lift_cmd, log)
        n_lifted = sum(1 for ln in lifted.read_text().splitlines() if ln and not ln.startswith("#"))
        log(f"liftover: {res.stdout.strip()}")
        lifted_gz = bgzip_index(lifted, log)
        ydir = hg_dir / f"yhaplo.{sample}"
        if ydir.exists():
            shutil.rmtree(ydir)
        run([str(tools["yhaplo"]), "-i", str(lifted_gz), "-o", str(ydir), "-ds"], log)
        hg_file = next(ydir.rglob("haplogroups.*.txt"), None)
        parsed = X.parse_yhaplo(hg_file.read_text()) if hg_file else None
        ds_file = next(ydir.rglob("derived.snps.*.txt"), None)
        n_informative = X.count_derived_snps(ds_file.read_text()) if ds_file else 0
        summary["paternal"] = {**(parsed or {}), "n_sites_lifted": n_lifted,
                               "n_informative": n_informative}
        if parsed and X.y_call_acceptable(n_informative, parsed["haplogroup"]):
            results.append({"lineage": "paternal", "haplogroup": parsed["haplogroup"],
                            "quality": None, "long_form": parsed["long_form"],
                            "method": "yhaplo", "n_sites_lifted": n_lifted,
                            "n_informative": n_informative})
        else:
            log(f"paternal call refused: {parsed and parsed.get('haplogroup')} on "
                f"{n_informative} derived sites (minimum {X.Y_MIN_INFORMATIVE})")
            summary["paternal"]["refused"] = True
    except Exception as e:  # noqa: BLE001
        log(f"paternal haplogroup failed (maternal still stored): {e}")
        summary["paternal_error"] = str(e)

    if not results:
        raise RuntimeError("no haplogroups called")
    conn = get_db_connection()
    try:
        for r in results:
            conn.execute("""
                INSERT INTO user_haplogroups
                    (user_id, lineage, haplogroup, quality, method, long_form,
                     n_sites_lifted, n_informative, generated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (user_id, lineage) DO UPDATE SET
                    haplogroup = EXCLUDED.haplogroup,
                    quality = EXCLUDED.quality,
                    method = EXCLUDED.method,
                    long_form = EXCLUDED.long_form,
                    n_sites_lifted = EXCLUDED.n_sites_lifted,
                    n_informative = EXCLUDED.n_informative,
                    generated_at = CURRENT_TIMESTAMP
            """, [user_id, r["lineage"], r["haplogroup"],
                  None if r["quality"] is None else str(r["quality"]),
                  r["method"], r["long_form"], r["n_sites_lifted"], r["n_informative"]])
        conn.commit()
    finally:
        conn.close()
    log(f"stored haplogroups: {[(r['lineage'], r['haplogroup']) for r in results]}")
    summary["stored"] = [(r["lineage"], r["haplogroup"]) for r in results]
    return summary


# ── CLI ──────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    who = ap.add_mutually_exclusive_group()
    who.add_argument("--email", default=os.getenv("AUTOME_OWNER_EMAIL", ""), help="owner's users.email")
    who.add_argument("--user-id", type=int, help="owner's users.id (skips the email lookup)")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--pharmcat", action="store_true")
    ap.add_argument("--haplogroups", action="store_true")
    ap.add_argument("--sex", choices=["male", "female"],
                    help="override the sex inferred from chrY (G6PD ploidy)")
    args = ap.parse_args(argv)
    if not (args.pharmcat or args.haplogroups):
        args.all = True

    from backend.database import get_db_connection
    if args.user_id is not None:
        user_id = args.user_id
    else:
        conn = get_db_connection()
        try:
            user_id = resolve_user_id(conn, args.email)
        finally:
            conn.close()
    _log(f"user_id={user_id}")

    tools = ensure_tools()
    if args.all or args.pharmcat:
        s = run_pgx_for_user(user_id, sex=args.sex, tools=tools)
        _log(json.dumps({k: v for k, v in s.items() if k != "calls"}, default=str))
    if args.all or args.haplogroups:
        s = run_haplogroups_for_user(user_id, tools=tools)
        _log(json.dumps(s, default=str))
    _log("done")


if __name__ == "__main__":
    import backend.db_owner  # noqa: F401  (the schema owner: before anything opens the pool)
    main()
