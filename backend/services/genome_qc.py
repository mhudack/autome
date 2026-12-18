"""Genotype QC on import.

Every genome load ends with a stored report (genome_qc_reports): what the
VCF header says about the sample, caller and reference; the build the
scorer confirmed; counts by variant type; Ti/Tv and het/hom; call rate;
depth (from the calls' own DP, and from the reads' depth at the asserted
sites when that is on record); a sex check of the genome against the
profile; concordance with the genome it replaced, at a fixed subsample
of that genome's calls taken before it was deleted; and a status. A
`fail` blocks the downstream stages and is shown on the Upload page.

What cannot be measured without the aligned reads is said so, not
defaulted: contamination (VerifyBamID2) and genome-wide fraction ≥ 20x
are `not assessable` until a CRAM/BAM is registered.
"""

from __future__ import annotations

import gzip
import json
import re
import statistics
from typing import Any, Callable, Optional

Log = Callable[[str], None]

# Whole-genome Ti/Tv. GATK-filtered call sets sit in 2.0–2.2; DRAGEN's
# hard-filtered set for the loaded 40x genome measured 1.948 over all SNVs,
# which is a sound genome, not a failed one. So 2.0–2.2 is the expected
# band (outside it is a warning) and a hard failure needs a value that is
# actually wrong — below 1.8 or above 2.3 (array-like or contaminated).
TITV_WGS = (2.0, 2.2)
TITV_WGS_HARD = (1.8, 2.3)
CONTAMINATION_MAX = 0.02
CONCORDANCE_SITES = 200_000  # size of the subsample kept from the previous genome

# Calls that carry the ALT (backend/services/genome_sources.py).
_CARRIED = "zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')"

_TRANSITIONS = {("A", "G"), ("G", "A"), ("C", "T"), ("T", "C")}
# GRCh38 pseudoautosomal regions on chrX.
_PAR = ((10_001, 2_781_479), (155_701_383, 156_030_895))


# ------------------------------------------------------------- pure parts --

def variant_type(ref: str, alt: str) -> str:
    if len(ref) == 1 and len(alt) == 1 and ref.isalpha() and alt.isalpha():
        return "snv"
    if ref.isalpha() and alt.isalpha():
        return "indel"
    return "other"


def titv(pairs) -> Optional[float]:
    ti = tv = 0
    for ref, alt in pairs:
        if variant_type(ref, alt) != "snv":
            continue
        if (ref.upper(), alt.upper()) in _TRANSITIONS:
            ti += 1
        else:
            tv += 1
    return round(ti / tv, 3) if tv else None


def zygosity_of(genotype: Optional[str]) -> Optional[str]:
    gt = (genotype or "").replace("|", "/")
    parts = [p for p in gt.split("/") if p not in ("", "False", "True")]
    if not parts or any(p == "." for p in parts):
        return None
    if len(parts) == 1:
        return "hemizygous"
    return "hom" if parts[0] == parts[1] else "het"


def het_hom(genotypes) -> Optional[float]:
    het = hom = 0
    for g in genotypes:
        z = zygosity_of(g)
        if z == "het":
            het += 1
        elif z == "hom":
            hom += 1
    return round(het / hom, 3) if hom else None


def infer_sex(x_het_rate: Optional[float], n_chry: int) -> tuple[Optional[str], str]:
    """(sex, basis). A real chrY carries thousands of calls; a female
    genome has next to none and a high heterozygous fraction on chrX
    outside the PARs."""
    if n_chry >= 500 and (x_het_rate is None or x_het_rate < 0.25):
        return "male", f"{n_chry:,} chrY calls; chrX heterozygosity {x_het_rate}"
    if n_chry < 100 and x_het_rate is not None and x_het_rate >= 0.4:
        return "female", f"{n_chry} chrY calls; chrX heterozygosity {x_het_rate}"
    return None, f"ambiguous: {n_chry} chrY calls, chrX heterozygosity {x_het_rate}"


def status_of(metrics: dict[str, Any], profile_sex: Optional[str], platform: str = "wgs") -> tuple[str, list, list]:
    """(status, failures, warnings) from the rules: sex mismatch with the
    profile, contamination above 2%, Ti/Tv outside 2.0–2.2 for WGS."""
    failures: list[str] = []
    warnings: list[str] = []
    sx, px = metrics.get("sex_inferred"), (profile_sex or "").lower() or None
    if sx and px and sx != px:
        failures.append(f"sex check: genome reads as {sx}, profile says {px}")
    elif not px:
        warnings.append("sex check: profile sex not recorded; genome reads as " + (sx or "ambiguous"))
    elif not sx:
        warnings.append("sex check: could not infer sex from the genome")
    c = metrics.get("contamination")
    if c is not None and c > CONTAMINATION_MAX:
        failures.append(f"contamination {c:.1%} above {CONTAMINATION_MAX:.0%}")
    elif c is None:
        warnings.append("contamination not assessable without aligned reads")
    t = metrics.get("titv")
    if platform == "wgs" and t is not None:
        if not (TITV_WGS_HARD[0] <= t <= TITV_WGS_HARD[1]):
            failures.append(f"Ti/Tv {t} outside {TITV_WGS_HARD[0]}–{TITV_WGS_HARD[1]} for WGS")
        elif not (TITV_WGS[0] <= t <= TITV_WGS[1]):
            warnings.append(f"Ti/Tv {t} outside the expected {TITV_WGS[0]}–{TITV_WGS[1]} for a GATK-filtered WGS set")
    if metrics.get("build") not in (None, "GRCh38"):
        failures.append(f"build {metrics.get('build')}: liftover is not available; upload a GRCh38 call set")
    if metrics.get("call_rate") is not None and metrics["call_rate"] < 0.98:
        warnings.append(f"call rate {metrics['call_rate']:.3f}")
    conc = metrics.get("concordance")
    if conc is not None and conc < 0.99:
        warnings.append(f"concordance with the previous genome {conc:.3%} at {metrics.get('concordance_sites')} sites")
    return ("fail" if failures else "warn" if warnings else "pass"), failures, warnings


def parse_vcf_header(path) -> dict[str, Any]:
    """Sample name, caller and version, reference and source lines from a
    VCF header (plain or gzipped)."""
    info: dict[str, Any] = {"sample_name": None, "caller": None, "caller_version": None,
                            "reference": None, "platform": "wgs"}
    opener = gzip.open if str(path).endswith(".gz") else open
    try:
        with opener(path, "rt", errors="replace") as f:
            for line in f:
                if not line.startswith("#"):
                    break
                if line.startswith("#CHROM"):
                    cols = line.rstrip("\n").split("\t")
                    info["sample_name"] = cols[9] if len(cols) > 9 else None
                    break
                if line.startswith("##DRAGENCommandLine=<ID=dragen"):
                    info["caller"] = "DRAGEN"
                    m = re.search(r'Version="SW: ([^",]+)', line)
                    info["caller_version"] = m.group(1) if m else None
                elif line.startswith("##source=") and not info["caller"]:
                    info["caller"] = line.split("=", 1)[1].strip()
                elif line.startswith("##reference="):
                    info["reference"] = line.split("=", 1)[1].strip()
                elif line.startswith("##GATKCommandLine") and not info["caller"]:
                    info["caller"] = "GATK"
                    m = re.search(r'Version="?([^",>]+)', line)
                    info["caller_version"] = m.group(1) if m else None
    except Exception:
        pass
    return info


# ------------------------------------------------------------- database --

def snapshot_concordance_sample(cur, user_id, platform: str = "wgs", log: Optional[Log] = None) -> int:
    """Before a genome is deleted: keep a fixed subsample of its calls
    (every site whose hashed position lands in the sample) so the next
    load can be compared with it. Replaces the previous sample.

    `cur` is the load's own raw cursor (psycopg2, %s placeholders) and this
    never commits (HUD-400): the sample is written in the load's
    transaction, so a load that rolls back rolls the sample back too, and
    QC never compares the genome that stayed with a sample of itself."""
    log = log or (lambda _m: None)
    if platform not in ("wgs", "array"):
        raise ValueError(f"unknown platform {platform!r}")
    user_id = int(user_id)
    cur.execute("DELETE FROM genome_concordance_sample WHERE user_id = %s", (user_id,))
    cur.execute(f"""
        INSERT INTO genome_concordance_sample (user_id, chrom, pos, ref, alt, genotype, source_platform)
        SELECT user_id, chrom, pos, ref, alt, genotype, '{platform}'
        FROM variants
        WHERE user_id = %s AND ref IS NOT NULL AND alt IS NOT NULL
          AND (hashtext(chrom || ':' || pos::text) %% 25) = 0
        ON CONFLICT DO NOTHING
    """, (user_id,))
    n = cur.rowcount if isinstance(getattr(cur, "rowcount", None), int) else 0
    log(f"concordance sample: {max(n, 0):,} calls kept from the previous genome")
    return max(n, 0)


def _norm_gt_sql(col: str) -> str:
    """Canonicalize phase separator (`|` -> `/`) and het allele order (`1/0` -> `0/1`)
    so concordance compares unphased genotypes across phased vs unphased re-imports."""
    unphased = f"replace({col}, '|', '/')"
    return (
        f"CASE {unphased} "
        f"WHEN '1/0' THEN '0/1' "
        f"WHEN '2/0' THEN '0/2' "
        f"WHEN '2/1' THEN '1/2' "
        f"ELSE {unphased} END"
    )


def _concordance(conn, user_id) -> tuple[Optional[float], int, Optional[str]]:
    from .disclosure import exclude_sites_sql      # hidden positions out (HUD-109)
    v_gt = _norm_gt_sql("v.genotype")
    s_gt = _norm_gt_sql("s.genotype")
    row = conn.execute(f"""
        SELECT COUNT(*) AS n,
               COUNT(*) FILTER (WHERE {v_gt} = {s_gt}) AS agree,
               MIN(s.source_platform) AS platform
        FROM genome_concordance_sample s
        JOIN variants v ON v.user_id = s.user_id AND v.chrom = s.chrom AND v.pos = s.pos
                        AND v.ref = s.ref AND v.alt = s.alt
        WHERE s.user_id = ? AND {{gate}}
    """.replace("{gate}", exclude_sites_sql("s", rsid=False, ref=True)), [user_id]).fetchone()
    total = conn.execute("SELECT COUNT(*) AS n FROM genome_concordance_sample WHERE user_id = ? AND "
                         + exclude_sites_sql(rsid=False, ref=True), [user_id]).fetchone()["n"]
    if not total:
        return None, 0, "no previous genome sample on record"
    n = row["n"] or 0
    if not n:
        return 0.0, 0, f"none of the {total:,} sampled sites of the previous ({row['platform']}) genome are called here"
    return round((row["agree"] or 0) / n, 5), n, f"against the previous {row['platform']} genome at {n:,} overlapping sites of {total:,} sampled"


def _profile_sex(conn, user_id) -> Optional[str]:
    for sql in ("SELECT sex FROM users WHERE id = ?",
                "SELECT biological_sex AS sex FROM users WHERE id = ?",
                "SELECT sex FROM health_questionnaire WHERE user_id = ? ORDER BY id DESC LIMIT 1"):
        try:
            r = conn.execute(sql, [user_id]).fetchone()
            if r and r["sex"]:
                return str(r["sex"]).lower()
        except Exception:
            conn.rollback()
    return None


def run_qc(conn, user_id, *, job_id: Optional[str] = None, vcf_path: Optional[str] = None,
           file_sha256: Optional[str] = None, platform: str = "wgs", log: Optional[Log] = None) -> dict[str, Any]:
    """Compute and store the report for the genome currently loaded."""
    log = log or (lambda _m: None)
    m: dict[str, Any] = dict(parse_vcf_header(vcf_path) if vcf_path else
                             {"sample_name": None, "caller": None, "caller_version": None, "reference": None})
    m["platform"] = platform
    # Variant counts, Ti/Tv and het/hom are over calls that carry the ALT:
    # an array writes a `0/0` row (alt `.`) at every assayed reference site,
    # which is neither a transition nor a transversion. The call rate is over
    # every row, since a reference call is a call (spec §2.2). Sex is read
    # from carried calls: a chrY reference call is still a chrY call.
    # The positions hidden with APOE are left out for everyone (HUD-109):
    # their few hundred rows can't move a genome-wide figure, and counted
    # they would differ between an ε4/ε4 and an ε3/ε3 genome.
    from .app_rls import set_local_timeouts
    from .disclosure import exclude_sites_sql
    set_local_timeouts(conn, statement="5min")
    apoe_gate = exclude_sites_sql(ref=True)
    counts = conn.execute(f"""
        SELECT COUNT(*) FILTER (WHERE {_CARRIED}) AS n,
               COUNT(*) AS n_rows,
               COUNT(*) FILTER (WHERE {_CARRIED} AND length(ref) = 1 AND length(alt) = 1) AS n_snv,
               COUNT(*) FILTER (WHERE {_CARRIED} AND (length(ref) > 1 OR length(alt) > 1) AND ref ~ '^[ACGTacgt]+$' AND alt ~ '^[ACGTacgt]+$') AS n_indel,
               COUNT(*) FILTER (WHERE genotype IS NULL OR genotype LIKE '%.%') AS n_nocall,
               COUNT(*) FILTER (WHERE zygosity = 'heterozygous') AS n_het,
               COUNT(*) FILTER (WHERE zygosity = 'homozygous_alt') AS n_hom,
               COUNT(*) FILTER (WHERE {_CARRIED} AND length(ref) = 1 AND length(alt) = 1 AND
                    ((upper(ref), upper(alt)) IN (('A','G'),('G','A'),('C','T'),('T','C')))) AS n_ti,
               COUNT(*) FILTER (WHERE {_CARRIED} AND length(ref) = 1 AND length(alt) = 1 AND
                    upper(alt) IN ('A','C','G','T') AND NOT
                    ((upper(ref), upper(alt)) IN (('A','G'),('G','A'),('C','T'),('T','C')))) AS n_tv,
               COUNT(*) FILTER (WHERE chrom IN ('chrY', 'Y') AND genotype NOT LIKE '%.%') AS n_chry,
               AVG(depth) AS depth_mean,
               PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY depth) AS depth_median
        FROM variants WHERE user_id = ? AND {apoe_gate}
    """, [user_id]).fetchone()
    n = counts["n"] or 0
    n_rows = counts["n_rows"] or 0
    m.update({
        "n_variants": n, "n_snv": counts["n_snv"], "n_indel": counts["n_indel"],
        "n_other": n - (counts["n_snv"] or 0) - (counts["n_indel"] or 0),
        "titv": round(counts["n_ti"] / counts["n_tv"], 3) if counts["n_tv"] else None,
        "het_hom": round(counts["n_het"] / counts["n_hom"], 3) if counts["n_hom"] else None,
        "call_rate": round(1 - (counts["n_nocall"] or 0) / n_rows, 5) if n_rows else None,
        "depth_mean": round(float(counts["depth_mean"]), 2) if counts["depth_mean"] is not None else None,
        "depth_median": float(counts["depth_median"]) if counts["depth_median"] is not None else None,
        "depth_source": "DP of the variant calls (not a genome-wide figure)",
        "n_chry": counts["n_chry"] or 0,
    })
    x = conn.execute("""
        SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE zygosity = 'heterozygous') AS het
        FROM variants WHERE user_id = ? AND chrom IN ('chrX', 'X')
          AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
          AND NOT (pos BETWEEN ? AND ?) AND NOT (pos BETWEEN ? AND ?)
    """, [user_id, *_PAR[0], *_PAR[1]]).fetchone()
    m["x_het_rate"] = round(x["het"] / x["n"], 4) if x["n"] else None
    m["sex_inferred"], sex_basis = infer_sex(m["x_het_rate"], m["n_chry"])
    m["sex_profile"] = _profile_sex(conn, user_id)
    m["sex_check"] = sex_basis
    # Depth at the asserted sites, when depth was imported (reads) or came
    # with a bundle's gVCF blocks (asserted_depth, HUD-321).
    frac, note = asserted_depth(conn, user_id, exclude_sites_sql)
    m["fraction_ge_20x"] = frac
    if note:
        m["depth_source"] += f"; {note}"
    m["contamination"], m["contamination_source"] = None, "not assessable without aligned reads (VerifyBamID2)"
    try:
        from .prs_scoring import detect_build
        b = detect_build(conn, user_id)
        m["build"] = b.get("build")
    except Exception:
        m["build"] = None
    m["concordance"], m["concordance_sites"], m["concordance_note"] = _concordance(conn, user_id)
    status, failures, warnings = status_of(m, m["sex_profile"], platform)
    conn.execute("""
        INSERT INTO genome_qc_reports
            (user_id, job_id, file_sha256, sample_name, caller, caller_version, reference, build, platform,
             n_variants, n_snv, n_indel, n_other, titv, het_hom, call_rate, depth_mean, depth_median,
             depth_source, fraction_ge_20x, contamination, contamination_source, sex_inferred, sex_profile,
             sex_check, x_het_rate, n_chry, concordance, concordance_sites, concordance_note, status,
             failures, warnings, apoe_excluded)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, TRUE)
    """, [user_id, job_id, file_sha256, m["sample_name"], m["caller"], m["caller_version"], m["reference"],
          m["build"], platform, m["n_variants"], m["n_snv"], m["n_indel"], m["n_other"], m["titv"], m["het_hom"],
          m["call_rate"], m["depth_mean"], m["depth_median"], m["depth_source"], m["fraction_ge_20x"],
          m["contamination"], m["contamination_source"], m["sex_inferred"], m["sex_profile"], m["sex_check"],
          m["x_het_rate"], m["n_chry"], m["concordance"], m["concordance_sites"], m["concordance_note"],
          status, json.dumps(failures), json.dumps(warnings)])
    conn.commit()
    m.update(status=status, failures=failures, warnings=warnings, job_id=job_id)
    log(f"QC {status}: Ti/Tv {m['titv']}, het/hom {m['het_hom']}, sex {m['sex_inferred']} "
        f"(profile {m['sex_profile']}), concordance {m['concordance']}"
        + (f"; FAIL: {'; '.join(failures)}" if failures else ""))
    return m


def asserted_depth(conn, user_id, exclude_sites_sql, sites=None) -> tuple[Optional[float], Optional[str]]:
    """(fraction of the asserted sites at >= 20x, a note), or (None, None)
    with no depth on record. The denominator is every asserted site, not
    only those with a depth row: a bundle writes rows only where a block
    covers the site, so counting rows alone overstates coverage. A site
    counts at >= 20x with a depth row of >= 20 that isn't a no-call (a
    LowGQ block can be deep), or a variant call there at depth >= 20."""
    d = conn.execute("SELECT COUNT(*) AS n, AVG(depth) AS mean, "
                     "COUNT(*) FILTER (WHERE call_status IS NOT NULL) AS blocks "
                     f"FROM user_locus_depth WHERE user_id = ? AND {exclude_sites_sql(rsid=False)}",
                     [user_id]).fetchone()
    if not d or not d["n"]:
        return None, None
    kind = "gVCF block depth" if d["blocks"] else "reads depth"
    note = f"{kind} at {d['n']:,} asserted sites, mean {float(d['mean']):.1f}"
    if sites is None:
        try:
            from pipeline.depth import assertion_sites
            from .disclosure import position_hidden
            sites = [(c, p) for c, p, _ in assertion_sites(conn) if not position_hidden(c, p)]
        except Exception:  # noqa: BLE001 — no annotation tables: rows are all there is
            sites = None
    good = {(r["chrom"], int(r["pos"])) for r in conn.execute(
        "SELECT chrom, pos FROM user_locus_depth WHERE user_id = ? AND depth >= 20 "
        f"AND call_status IS DISTINCT FROM 'no_call' AND {exclude_sites_sql(rsid=False)}",
        [user_id]).fetchall()}
    if not sites:
        return round(len(good) / d["n"], 4), note
    by: dict[str, list[int]] = {}
    for c, p in sites:
        by.setdefault(c, []).append(int(p))
    for chrom, ps in by.items():
        for i in range(0, len(ps), 2000):
            chunk = ps[i:i + 2000]
            for r in conn.execute(
                    f"SELECT chrom, pos FROM variants WHERE user_id = ? AND chrom = ? "
                    f"AND pos IN ({', '.join('?' for _ in chunk)}) AND depth >= 20",
                    [user_id, chrom, *chunk]).fetchall():
                good.add((r["chrom"], int(r["pos"])))
    asserted = {(c, int(p)) for c, p in sites}
    return round(len(good & asserted) / len(asserted), 4), note + f", of {len(asserted):,} asserted sites"


def latest_qc(conn, user_id) -> Optional[dict[str, Any]]:
    r = conn.execute("SELECT * FROM genome_qc_reports WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
                     [user_id]).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("failures", "warnings"):
        if isinstance(d.get(k), str):
            try:
                d[k] = json.loads(d[k])
            except Exception:
                pass
    d["created_at"] = str(d.get("created_at"))
    return d


def qc_blocks(conn, user_id) -> Optional[list]:
    """The failures of the latest report when it failed, else None."""
    q = latest_qc(conn, user_id)
    if q and q.get("status") == "fail":
        return q.get("failures") or ["QC failed"]
    return None
