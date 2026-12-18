"""What the genome says at one position: a variant, a depth-backed
homozygous reference, or nothing that can be asserted.

The genome on record is a variants-only VCF. A row at a position is a
call; no row is *either* homozygous reference or a site the sequencer
never covered, and the two are indistinguishable from the VCF alone.
Every "you don't carry X" in the product used to rest on reading absence
as reference. It now rests on this module: absence is `hom_ref` only when
`user_locus_depth` says the site had at least MIN_DEPTH reads, `no_call`
when it says fewer, and `not_determined` when nothing is on record —
and a negative statement is allowed only for `hom_ref`.

Depth comes from one of two places. From the aligned reads (CRAM/BAM),
which are not on the server: pipeline/depth.py exports the sites the
product asserts about as a BED, and imports `samtools depth` / mosdepth
output computed where the reads are. Or from a `.genome` bundle's gVCF
reference blocks (HUD-321): the importer stores a verdict per asserted
site, `call_status` 'hom_ref' (a PASS 0/0 block at minimum depth >= 20 and
GQ >= 20) or 'no_call' (any other block), and that verdict is the answer.

The neighborhood fallback (enough deep calls within 5 kb) is an
inference, not depth at the site. It is used only for a genome with no
block data, its basis says "inferred from nearby calls", and its status is
`not_determined` (flagged `inferred`): it never supports a negative (HUD-345).

A genotyping array (23andMe, AncestryDNA) is different (spec §1, §4.4): the
file reports every site on the chip, `0/0` included, so the row is the whole
answer. With an array as the primary genome, a site with no row is
`not_assayed` — never reference — and the depth rule and the neighborhood
fallback are off. A `0/0` row from either source is `hom_ref`, "genotype on
record".
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

MIN_DEPTH = 20
MIN_GQ = 20
# Neighborhood coverage: with no depth at the exact base, an absent site is
# flagged as inferred (not_determined, never a negative) when the calls around
# it suggest the region was sequenced — at least NEIGHBORHOOD_MIN_CALLS variant calls within
# NEIGHBORHOOD_WINDOW bases, at a median depth of MIN_DEPTH or more. It
# tracks variant density, not sequencing at the base, so it is labeled
# "inferred from nearby calls" and never used once a genome has gVCF block
# data (HUD-321).
NEIGHBORHOOD_WINDOW = 5_000
NEIGHBORHOOD_MIN_CALLS = 5
INFERRED_LABEL = "inferred from nearby calls"
NO_BLOCK_BASIS = "no variant called and no gVCF reference block covers the site"

# Why a gVCF block makes a site a no-call, from user_locus_depth.filter.
BLOCK_NO_CALL_BASIS = {
    "low_depth": "minimum depth {depth} below {min}",
    "low_gq": "genotype quality {gq} below {min}",
    "LowGQ": "the gVCF filtered the block (LowGQ)",
    "LowDepth": "the gVCF filtered the block (LowDepth)",
    "LowDepth;LowGQ": "the gVCF filtered the block (LowDepth;LowGQ)",
    "filtered": "the gVCF filtered the block",
    "no_call": "the gVCF has a no-call block here",
    "non_ref": "non-reference evidence at this position, no call on record",
    "not_callable": "the bundle marks the site not callable",
    "low_confidence": "the bundle marks the site low confidence",
}

NEGATIVE_OK = ("variant", "hom_ref")

# The call-quality columns site_calls reads from a sequenced genome's rows.
QUALITY_COLUMNS = ", genotype_quality, call_confidence, call_origin, allele_balance"

# Every status a site can have. `not_assayed` exists only for an array
# primary genome: the position is not on the chip. `withheld` is a site the
# product will not report (APOE on an ε4-negative AncestryDNA file).
STATUSES = ("variant", "hom_ref", "no_call", "not_determined", "not_assayed", "withheld")

# APOE's defining sites. On an AncestryDNA primary whose rs429358 is called
# without the ε4 allele (C), neither site's genotype is given out by any
# path: rs429358 T/T with rs7412 C/C *is* ε3/ε3, and an ε4-negative result
# from an Ancestry file is not reported until the chip's APOE probes are
# verified (spec §4.6, §10; review G3 follow-up). The importer stores both
# as `./.` and sets `coverage.apoe_withheld`; this module answers "withheld"
# for them either way, so a genome stored before that rule is covered too.
APOE_RS429358 = ("chr19", 44908684)
APOE_RS7412 = ("chr19", 44908822)
APOE_LOCI = (APOE_RS429358, APOE_RS7412)
APOE_WITHHELD_BASIS = ("withheld: an ε4-negative APOE result from an AncestryDNA file is not "
                       "reported until the chip's APOE probes are verified")


def _carries_e4(row: Optional[dict[str, Any]]) -> Optional[bool]:
    """True/False for a called rs429358 row, None for no row or a no-call."""
    if row is None:
        return None
    gt = row.get("genotype")
    zyg = (row.get("zygosity") or "").lower()
    if not gt or gt in ("./.", ".", "./") or zyg in ("nocall", "missing"):
        return None
    if zyg in ("homozygous_ref",) or gt in ("0/0", "0|0", "0"):
        return False
    return "C" in str(row.get("alt") or "").upper().split(",")


def apoe_withheld(source: Optional[dict[str, Any]], rs429358_row: Optional[dict[str, Any]]) -> bool:
    """Whether the APOE sites are withheld for this genome."""
    source = source or {}
    if source.get("kind") != "array" or source.get("vendor") != "ancestry":
        return False
    cov = source.get("coverage") or {}
    if isinstance(cov, dict) and cov.get("apoe_withheld"):
        return True
    return _carries_e4(rs429358_row) is False


APOE_RSIDS = ("rs429358", "rs7412")


def is_apoe_site(chrom: Optional[str] = None, pos: Optional[int] = None, rsid: Optional[str] = None) -> bool:
    if rsid and str(rsid).lower() in APOE_RSIDS:
        return True
    try:
        return (_chrom_key(chrom or ""), int(pos)) in APOE_LOCI if pos is not None else False
    except (TypeError, ValueError):
        return False


def apoe_withheld_for(conn, user_id, source: Optional[dict[str, Any]] = None) -> bool:
    """`apoe_withheld` for the person's primary genome, reading rs429358's
    row only when the source record doesn't already say."""
    if source is None:
        from .genome_sources import primary_source
        source = primary_source(conn, user_id) or {}
    if source.get("kind") != "array" or source.get("vendor") != "ancestry":
        return False
    cov = source.get("coverage") or {}
    if isinstance(cov, dict) and cov.get("apoe_withheld"):
        return True
    r = conn.execute("SELECT genotype, zygosity, alt FROM variants WHERE user_id = ? AND chrom = ? AND pos = ?",
                     [user_id, *APOE_RS429358]).fetchone()
    return apoe_withheld(source, dict(r) if r else None)


def withhold_row(row: dict[str, Any]) -> dict[str, Any]:
    """A variants row at an APOE site with the genotype taken out (every
    key kept, so response models and iOS decoders see the same shape)."""
    out = dict(row)
    for k in ("genotype", "vcf_genotype"):
        if k in out:
            out[k] = "./."
    for k in ("alt",):
        if k in out:
            out[k] = "."
    if "zygosity" in out:
        out["zygosity"] = "missing"
    out.update(withheld=True, status="withheld", basis=APOE_WITHHELD_BASIS)
    return out


def withheld_call() -> dict[str, Any]:
    return {"status": "withheld", "genotype": None, "depth": None, "basis": APOE_WITHHELD_BASIS,
            "assay": "array", "withheld": True, "no_call_reason": "apoe_withheld"}


# Why a chip site is a no-call, from `variants.no_call_reason` (HUD-71 §3.2).
# A row without a reason (written before m181) reads the generic line.
NO_CALL_BASIS = {
    "no_call": "No call: on the chip, no genotype reported.",
    "nonref_het": "No call: the chip reported two alleles, neither the reference base.",
    "strand_mismatch": "No call: the chip's alleles fit this site only on the opposite strand.",
    "non_acgt": "No call: the call or the reference base isn't A, C, G or T.",
    "heterozygous_haploid": "No call: a heterozygous call on a single-copy chromosome.",
    "discordant_probes": "No call: two probes at this position disagree.",
    "liftover_other_chrom": "No call: the chip reports this probe on another chromosome; GRCh38 places it here.",
}


def classify_absent(depth: Optional[int]) -> str:
    """The status of a site with no variant row, from its read depth."""
    if depth is None:
        return "not_determined"
    return "hom_ref" if depth >= MIN_DEPTH else "no_call"


def classify_array(variant_row: Optional[dict[str, Any]], source: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One site of an array primary genome: the row is the whole answer."""
    from .genome_sources import NO_CALL_ARRAY_BASIS, assayed_basis, not_assayed_basis
    if variant_row is None:
        return {"status": "not_assayed", "genotype": None, "depth": None,
                "basis": not_assayed_basis(source), "assay": "array", "no_call_reason": None}
    gt = variant_row.get("genotype")
    zyg = (variant_row.get("zygosity") or "").lower()
    if not gt or gt in ("./.", ".", "./") or zyg in ("nocall", "missing"):
        reason = variant_row.get("no_call_reason") or None
        if reason == "apoe_withheld":
            return withheld_call()
        return {"status": "no_call", "genotype": gt, "depth": None,
                "basis": NO_CALL_BASIS.get(reason, NO_CALL_ARRAY_BASIS), "assay": "array",
                "no_call_reason": reason}
    status = "hom_ref" if (zyg == "homozygous_ref" or gt in ("0/0", "0|0", "0")) else "variant"
    out = {"status": status, "genotype": gt, "ref": variant_row.get("ref"), "alt": variant_row.get("alt"),
           "depth": None, "basis": assayed_basis(source),
           "assay": "array", "no_call_reason": None}
    if variant_row.get("strand_ambiguous"):
        out["strand_ambiguous"] = True
    return out


def block_no_call_basis(locus: dict[str, Any]) -> str:
    reason = locus.get("filter") or "filtered"
    text = BLOCK_NO_CALL_BASIS.get(reason, f"the gVCF filtered the block ({reason})")
    return text.format(depth=locus.get("depth"), gq=locus.get("gq"), min=MIN_DEPTH)


def classify_block(locus: dict[str, Any]) -> dict[str, Any]:
    """An absent site with a gVCF block verdict (user_locus_depth.call_status)."""
    d, gq = locus.get("depth"), locus.get("gq")
    if locus.get("call_status") == "hom_ref" and d is not None and d >= MIN_DEPTH \
            and (gq is None or gq >= MIN_GQ):
        return {"status": "hom_ref", "genotype": None, "depth": d, "depth_basis": "gvcf_block",
                "basis": f"no variant called; gVCF reference block (PASS, minimum depth {d}"
                         + (f", GQ {gq}" if gq is not None else "") + ")"}
    if locus.get("call_status") == "hom_ref":
        locus = {**locus, "filter": "low_depth" if (d is None or d < MIN_DEPTH) else "low_gq"}
    return {"status": "no_call", "genotype": None, "depth": d, "depth_basis": "gvcf_block",
            "no_call_reason": locus.get("filter"),
            "basis": f"no variant called; {block_no_call_basis(locus)}"}


def classify(variant_row: Optional[dict[str, Any]], depth: Optional[int],
             neighborhood: Optional[tuple[int, float]] = None,
             locus: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One site → {status, genotype, depth, basis}.

    `variant_row` is the person's `variants` row at the site (genotype,
    ref, alt, zygosity, depth) or None; `depth` is the locus depth from
    the reads, used when there is no row (a row carries its own DP);
    `locus` is the user_locus_depth row, whose `call_status` (from a gVCF
    block) decides an absent site outright; `neighborhood` is (n_calls,
    median_depth) of the calls within NEIGHBORHOOD_WINDOW, used when there
    is none of these."""
    if variant_row is not None:
        gt = variant_row.get("genotype")
        zyg = (variant_row.get("zygosity") or "").lower()
        row_depth = variant_row.get("depth")
        if not gt or gt in ("./.", ".", "./") or zyg in ("nocall", "missing"):
            return {"status": "no_call", "genotype": gt, "depth": row_depth,
                    "basis": "the VCF has a no-call at this site"}
        if zyg == "homozygous_ref" or gt in ("0/0", "0|0", "0"):
            status = "hom_ref"
        else:
            status = "variant"
        row_gq = variant_row.get("genotype_quality")
        if status == "hom_ref":
            # A 0/0 on record is a negative: the same floor as any other
            # (HUD-322), when the row carries depth or GQ at all.
            origin = str(variant_row.get("call_origin") or "").lower()
            conf = str(variant_row.get("call_confidence") or "").lower()
            short = ((row_depth is not None and row_depth < MIN_DEPTH)
                     or (row_gq is not None and row_gq < MIN_GQ)
                     or origin == "imputed" or conf == "low")
            if short:
                why = (f"depth {row_depth} below {MIN_DEPTH}" if row_depth is not None and row_depth < MIN_DEPTH
                       else f"GQ {row_gq} below {MIN_GQ}" if row_gq is not None and row_gq < MIN_GQ
                       else "imputed, not observed" if origin == "imputed"
                       else "rated low confidence")
                return {"status": "no_call", "genotype": gt, "depth": row_depth, "low_confidence": True,
                        "basis": f"0/0 on record but {why}: not enough to call reference"}
            basis = (f"genotype on record (depth {row_depth})" if row_depth is not None
                     else "genotype on record")
            return {"status": status, "genotype": gt, "ref": variant_row.get("ref"), "alt": variant_row.get("alt"),
                    "depth": row_depth, "basis": basis}
        from .call_quality import EXCLUDED, assess
        q = assess(variant_row)
        if q["grade"] == EXCLUDED:
            # Never drives a flag, finding or insight (HUD-322): not a call
            # anything downstream may use, and not a covered site.
            return {"status": "no_call", "genotype": gt, "depth": row_depth, "low_confidence": True,
                    "call_quality": q, "basis": q["label"]}
        basis = (f"called in the VCF (depth {row_depth})" if row_depth is not None
                 else "called in the VCF")
        return {"status": status, "genotype": gt, "ref": variant_row.get("ref"), "alt": variant_row.get("alt"),
                "depth": row_depth, "basis": basis, "call_quality": q}
    if locus and locus.get("call_status"):
        return classify_block(locus)
    status = classify_absent(depth)
    if status == "not_determined" and neighborhood:
        n_calls, med = neighborhood
        if n_calls >= NEIGHBORHOOD_MIN_CALLS and med >= MIN_DEPTH:
            # An inference is never a negative (HUD-345): no depth at the
            # site, so the status is not_determined and NEGATIVE_OK says no.
            return {"status": "not_determined", "genotype": None, "depth": None, "depth_basis": "neighborhood",
                    "inferred": True, "neighborhood_median_depth": int(med),
                    "basis": f"no variant called; {INFERRED_LABEL}: {n_calls} calls within "
                             f"{NEIGHBORHOOD_WINDOW // 1000} kb at median depth {int(med)}, "
                             "no read depth at the site"}
        if n_calls:
            return {"status": "not_determined", "genotype": None, "depth": None,
                    "basis": f"no variant called; only {n_calls} call(s) within {NEIGHBORHOOD_WINDOW // 1000} kb "
                             f"at median depth {int(med)} — too few to infer the region was sequenced"}
    basis = {
        "hom_ref": f"no variant called; {depth} reads cover the site (≥{MIN_DEPTH})",
        "no_call": f"no variant called and only {depth} reads cover the site (<{MIN_DEPTH})",
        "not_determined": "no variant called, no read depth on record, and no calls within "
                          f"{NEIGHBORHOOD_WINDOW // 1000} kb",
    }[status]
    return {"status": status, "genotype": None, "depth": depth, "basis": basis,
            "depth_basis": "reads" if depth is not None else None}


def negative_allowed(call: dict[str, Any]) -> bool:
    """May the product say the person does not carry an allele here?"""
    return call.get("status") in NEGATIVE_OK


def phrase_absence(call: dict[str, Any]) -> str:
    """How a negative reads: asserted only from a depth-backed reference."""
    s = call.get("status")
    if s == "not_assayed":
        return "not tested by your chip"
    if s == "withheld":
        return "not reported (AncestryDNA APOE probes not yet verified)"
    if s == "no_call" and call.get("assay") == "array":
        return "not determined (no call on the chip)"
    if s == "hom_ref" and call.get("assay") == "array":
        return "not carried (homozygous reference, genotype on record from the chip)"
    if call.get("depth_basis") == "neighborhood":
        return (f"not determined (no depth at the site; {INFERRED_LABEL}: median depth "
                f"{call.get('neighborhood_median_depth')} within {NEIGHBORHOOD_WINDOW // 1000} kb)")
    if s == "hom_ref":
        d = call.get("depth")
        if call.get("depth_basis") == "gvcf_block":
            return f"not carried (homozygous reference, gVCF reference block at minimum depth {d})"
        return f"not carried (homozygous reference, depth {d})" if d is not None else "not carried (homozygous reference)"
    if s == "no_call" and call.get("depth_basis") == "gvcf_block":
        return f"not determined ({str(call.get('basis') or '').removeprefix('no variant called; ')})"
    if s == "no_call" and call.get("low_mappability"):
        return f"not determined ({call['low_mappability']} is a low-mappability region; no negative is stated there)"
    if s == "no_call" and call.get("low_confidence"):
        return f"not determined ({call.get('basis')})"
    if s == "no_call":
        return f"not determined (depth {call.get('depth')} below {MIN_DEPTH})"
    if call.get("basis") == NO_BLOCK_BASIS:
        return "not determined (no gVCF reference block covers the site)"
    return "not determined (no read depth on record for the site)"


# ---------------------------------------------------------------- lookup --

def _chrom_key(chrom: str) -> str:
    c = (chrom or "").strip()
    return c if c.startswith("chr") else f"chr{c}"


def fetch_loci(conn, user_id, loci: Iterable[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
    """{(chrom, pos): user_locus_depth row} (depth, call_status, gq, filter,
    source) for the loci given."""
    loci = list(dict.fromkeys((_chrom_key(c), int(p)) for c, p in loci))
    if not loci:
        return {}
    out: dict[tuple[str, int], dict[str, Any]] = {}
    if _is_postgres_conn(conn):
        for i in range(0, len(loci), _BLOCK_BATCH_SIZE):
            chunk = loci[i:i + _BLOCK_BATCH_SIZE]
            chroms = [c for c, _ in chunk]
            positions = [p for _, p in chunk]
            for r in conn.execute(
                    "SELECT d.chrom, d.pos, d.depth, d.call_status, d.gq, d.filter, d.source "
                    "FROM UNNEST(CAST(? AS text[]), CAST(? AS bigint[])) AS q(chrom, pos) "
                    "JOIN user_locus_depth d ON d.user_id = ? AND d.chrom = q.chrom AND d.pos = q.pos",
                    [chroms, positions, user_id]).fetchall():
                d = dict(r)
                d["depth"] = int(d["depth"]) if d.get("depth") is not None else None
                out[(r["chrom"], int(r["pos"]))] = d
        return out
    for i in range(0, len(loci), 500):
        chunk = loci[i:i + 500]
        where = " OR ".join("(chrom = ? AND pos = ?)" for _ in chunk)
        params: list[Any] = [user_id]
        for c, p in chunk:
            params.extend([c, p])
        for r in conn.execute(
                f"SELECT chrom, pos, depth, call_status, gq, filter, source FROM user_locus_depth "
                f"WHERE user_id = ? AND ({where})", params).fetchall():
            d = dict(r)
            d["depth"] = int(d["depth"]) if d.get("depth") is not None else None
            out[(r["chrom"], int(r["pos"]))] = d
    return out


def _is_tenancy_error(exc: Exception) -> bool:
    from . import db_context
    return isinstance(exc, (db_context.NoDbContext, db_context.PrincipalChanged, db_context.PrincipalConflict))


def _query_with_savepoint(conn, name: str, fn):
    """Run a lookup against an optional table (e.g. user_callable_blocks in
    minimal unit-test SQLite schemas) without aborting the outer transaction
    or swallowing db_context tenancy errors."""
    use_sp = True
    try:
        conn.execute(f"SAVEPOINT {name}")
    except Exception as e:  # noqa: BLE001
        if _is_tenancy_error(e):
            raise
        use_sp = False
    try:
        res = fn()
        if use_sp:
            conn.execute(f"RELEASE SAVEPOINT {name}")
        return res
    except Exception as e:  # noqa: BLE001
        if _is_tenancy_error(e):
            raise
        if use_sp:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                conn.execute(f"RELEASE SAVEPOINT {name}")
            except Exception:  # noqa: BLE001
                pass
        return None


def _is_postgres_conn(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


_BLOCK_BATCH_SIZE = 2_000


def fetch_blocks(conn, user_id, loci: Iterable[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
    """{(chrom, pos): block verdict} from the user's `bgzip`+`tabix` callable
    blocks store (HUD-518), falling back to Postgres/SQLite `user_callable_blocks`
    (HUD-507) when no tabix file exists.

    Intervals are strictly disjoint per `(user_id, chrom)`. Enforces APOE
    disclosure gating on the tabix path to match Postgres RLS."""
    loci = list(dict.fromkeys((_chrom_key(c), int(p)) for c, p in loci))
    if not loci:
        return {}

    try:
        from . import callable_blocks_store as CBS
        if CBS.has_tabix_blocks(user_id):
            from . import disclosure as DISC
            hide_apoe = DISC.apoe_hidden(conn, user_id)
            return CBS.query_tabix_blocks(user_id, loci, hide_apoe=hide_apoe)
    except Exception as exc:  # noqa: BLE001
        if _is_tenancy_error(exc):
            raise

    def _row_dict(pos: int, d: dict[str, Any]) -> dict[str, Any]:
        return {
            "chrom": d["chrom"],
            "pos": pos,
            "depth": int(d["min_depth"]) if d.get("min_depth") is not None else None,
            "call_status": d.get("call_status"),
            "gq": int(d["gq"]) if d.get("gq") is not None else None,
            "filter": d.get("filter"),
            "source": d.get("source"),
            "block_start": int(d["start_pos"]),
            "block_end": int(d["end_pos"]),
        }

    def _run() -> dict[tuple[str, int], dict[str, Any]]:
        out: dict[tuple[str, int], dict[str, Any]] = {}
        if _is_postgres_conn(conn):
            for i in range(0, len(loci), _BLOCK_BATCH_SIZE):
                chunk = loci[i:i + _BLOCK_BATCH_SIZE]
                chroms = [c for c, _ in chunk]
                positions = [p for _, p in chunk]
                rows = conn.execute(
                    "SELECT q.chrom, q.pos, b.start_pos, b.end_pos, b.min_depth, "
                    "       b.call_status, b.gq, b.filter, b.source "
                    "FROM UNNEST(CAST(? AS text[]), CAST(? AS bigint[])) AS q(chrom, pos) "
                    "JOIN LATERAL ("
                    "  SELECT start_pos, end_pos, min_depth, call_status, gq, filter, source "
                    "  FROM user_callable_blocks "
                    "  WHERE user_id = ? AND chrom = q.chrom AND start_pos <= q.pos "
                    "  ORDER BY start_pos DESC LIMIT 1"
                    ") b ON b.end_pos >= q.pos",
                    [chroms, positions, user_id],
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    pos = int(d["pos"])
                    out[(d["chrom"], pos)] = _row_dict(pos, d)
            return out

        for chrom, pos in loci:
            r = conn.execute(
                "SELECT chrom, start_pos, end_pos, min_depth, call_status, gq, filter, source "
                "FROM user_callable_blocks "
                "WHERE user_id = ? AND chrom = ? AND start_pos <= ? "
                "ORDER BY start_pos DESC LIMIT 1",
                [user_id, chrom, pos],
            ).fetchone()
            if r is None:
                continue
            d = dict(r)
            if int(d["end_pos"]) < pos:
                continue
            out[(chrom, pos)] = _row_dict(pos, d)
        return out

    return _query_with_savepoint(conn, "sc_callable_blocks", _run) or {}


def fetch_depths(conn, user_id, loci: Iterable[tuple[str, int]]) -> dict[tuple[str, int], int]:
    """{(chrom, pos): depth} for the loci whose depth can back a reference
    call. A site a gVCF block made a no-call is left out whatever its
    depth (a LowGQ block can be deep): to a caller reading depth >= 20 as
    covered, it has no depth on record."""
    loci = [(_chrom_key(c), int(p)) for c, p in loci]
    found = fetch_loci(conn, user_id, loci)
    missing = [l for l in loci if l not in found]
    if missing:
        found.update(fetch_blocks(conn, user_id, missing))
    return {k: r["depth"] for k, r in found.items()
            if r["depth"] is not None and r.get("call_status") != "no_call"}


def has_depth_data(conn, user_id) -> bool:
    r = conn.execute("SELECT 1 FROM user_locus_depth WHERE user_id = ? LIMIT 1", [user_id]).fetchone()
    if r is not None:
        return True
    try:
        from . import callable_blocks_store as CBS
        if CBS.has_tabix_blocks(user_id):
            return True
    except Exception as exc:  # noqa: BLE001
        if _is_tenancy_error(exc):
            raise
    blk = _query_with_savepoint(
        conn, "sc_has_blocks_depth",
        lambda: conn.execute("SELECT 1 FROM user_callable_blocks WHERE user_id = ? LIMIT 1", [user_id]).fetchone(),
    )
    return blk is not None


def has_block_data(conn, user_id) -> bool:
    """Whether the person's depth includes gVCF block verdicts (a bundle
    import). With them, an absent site outside every block is
    not_determined; nothing is inferred from nearby calls."""
    # Check SQL `user_locus_depth` first so a cold container does not hydrate
    # 180 MB from R2 just to answer a boolean when asserted-site verdicts exist.
    r = conn.execute("SELECT 1 FROM user_locus_depth WHERE user_id = ? AND call_status IS NOT NULL LIMIT 1",
                     [user_id]).fetchone()
    if r is not None:
        return True
    try:
        from . import callable_blocks_store as CBS
        if CBS.has_tabix_blocks(user_id):
            return True
    except Exception as exc:  # noqa: BLE001
        if _is_tenancy_error(exc):
            raise
    blk = _query_with_savepoint(
        conn, "sc_has_blocks",
        lambda: conn.execute("SELECT 1 FROM user_callable_blocks WHERE user_id = ? LIMIT 1", [user_id]).fetchone(),
    )
    return blk is not None


def site_calls(conn, user_id, loci: Iterable[tuple[str, int]],
               source: Optional[dict[str, Any]] = None) -> dict[tuple[str, int], dict[str, Any]]:
    """{(chrom, pos): classify(...)} for each locus, from the person's
    variant rows and their locus depths — or, when the primary genome is an
    array, from the rows alone (`classify_array`). `source` is the primary
    genome_sources row when the caller already has it."""
    loci = [(_chrom_key(c), int(p)) for c, p in loci]
    if not loci:
        return {}
    if source is None:
        from .genome_sources import primary_source
        source = primary_source(conn, user_id) or {}
    array = source.get("kind") == "array"
    rows: dict[tuple[str, int], dict] = {}
    unique_loci = list(dict.fromkeys(loci))
    extra_cols = ", strand_ambiguous, no_call_reason" if array else QUALITY_COLUMNS
    if _is_postgres_conn(conn):
        v_cols = ", ".join(f"v.{c.strip()}" for c in f"chrom, pos, rsid, ref, alt, genotype, zygosity, depth{extra_cols}".split(","))
        for i in range(0, len(unique_loci), _BLOCK_BATCH_SIZE):
            chunk = unique_loci[i:i + _BLOCK_BATCH_SIZE]
            chroms = [c for c, _ in chunk]
            positions = [p for _, p in chunk]
            for r in conn.execute(
                    f"SELECT {v_cols} "
                    "FROM UNNEST(CAST(? AS text[]), CAST(? AS bigint[])) AS q(chrom, pos) "
                    "JOIN variants v ON v.user_id = ? AND v.chrom = q.chrom AND v.pos = q.pos",
                    [chroms, positions, user_id]).fetchall():
                rows[(r["chrom"], int(r["pos"]))] = dict(r)
    else:
        for i in range(0, len(unique_loci), 500):
            chunk = unique_loci[i:i + 500]
            where = " OR ".join("(chrom = ? AND pos = ?)" for _ in chunk)
            params: list[Any] = [user_id]
            for c, p in chunk:
                params.extend([c, p])
            for r in conn.execute(
                    f"SELECT chrom, pos, rsid, ref, alt, genotype, zygosity, depth"
                    f"{extra_cols} FROM variants "
                    f"WHERE user_id = ? AND ({where})", params).fetchall():
                rows[(r["chrom"], int(r["pos"]))] = dict(r)
    if array:
        out = {l: classify_array(rows.get(l), source) for l in loci}
        if source.get("vendor") == "ancestry" and any(l in APOE_LOCI for l in loci):
            first = rows.get(APOE_RS429358)
            if first is None and APOE_RS429358 not in loci:
                r = conn.execute("SELECT genotype, zygosity, alt FROM variants "
                                 "WHERE user_id = ? AND chrom = ? AND pos = ?",
                                 [user_id, *APOE_RS429358]).fetchone()
                first = dict(r) if r else None
            if apoe_withheld(source, first):
                for l in loci:
                    if l in APOE_LOCI:
                        out[l] = withheld_call()
        return out
    absent = [l for l in loci if l not in rows]
    found = fetch_loci(conn, user_id, absent)
    unfound = [l for l in absent if l not in found]
    if unfound:
        found.update(fetch_blocks(conn, user_id, unfound))
    blocks = has_block_data(conn, user_id)
    hoods = {} if blocks else neighborhoods(conn, user_id, [l for l in absent if l not in found])
    out = {l: classify(rows.get(l), (found.get(l) or {}).get("depth"), hoods.get(l), found.get(l))
           for l in loci}
    if blocks:
        for l in absent:
            if l not in found and out[l]["status"] == "not_determined":
                out[l]["basis"] = NO_BLOCK_BASIS
    # No negatives where reads mis-map (MHC, KIR, paralogs): a 0/0 there
    # can be the other copy's reads (HUD-322).
    from .call_quality import low_mappability
    for l, c in out.items():
        if c["status"] == "hom_ref":
            region = low_mappability(*l)
            if region:
                out[l] = {**c, "status": "no_call", "low_mappability": region,
                          "basis": f"{c['basis']}; but {region} is a low-mappability region, where a "
                                   "reference call can be the paralog's reads, so no negative is stated"}
    return out


def neighborhoods(conn, user_id, loci: Iterable[tuple[str, int]]) -> dict[tuple[str, int], tuple[int, float]]:
    """{(chrom, pos): (n_calls, median_depth)} over the person's calls within
    NEIGHBORHOOD_WINDOW of each locus."""
    unique_loci = list(dict.fromkeys((_chrom_key(c), int(p)) for c, p in loci))
    if not unique_loci:
        return {}
    out: dict[tuple[str, int], tuple[int, float]] = {}
    if _is_postgres_conn(conn):
        for i in range(0, len(unique_loci), 500):
            chunk = unique_loci[i:i + 500]
            chroms = [c for c, _ in chunk]
            positions = [p for _, p in chunk]
            for r in conn.execute(
                "SELECT q.chrom, q.pos, s.n, s.med "
                "FROM UNNEST(CAST(? AS text[]), CAST(? AS bigint[])) AS q(chrom, pos) "
                "CROSS JOIN LATERAL ("
                "  SELECT COUNT(*) AS n, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY depth) AS med "
                "  FROM variants "
                "  WHERE user_id = ? AND chrom = q.chrom "
                "    AND pos BETWEEN q.pos - ? AND q.pos + ? AND depth IS NOT NULL"
                ") s "
                "WHERE s.n > 0",
                [chroms, positions, user_id, NEIGHBORHOOD_WINDOW, NEIGHBORHOOD_WINDOW],
            ).fetchall():
                out[(r["chrom"], int(r["pos"]))] = (int(r["n"]), float(r["med"]))
        return out
    for chrom, pos in unique_loci:
        r = conn.execute("""
            SELECT COUNT(*) AS n, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY depth) AS med
            FROM variants
            WHERE user_id = ? AND chrom = ? AND pos BETWEEN ? AND ? AND depth IS NOT NULL
        """, [user_id, chrom, pos - NEIGHBORHOOD_WINDOW, pos + NEIGHBORHOOD_WINDOW]).fetchone()
        if r and r["n"]:
            out[(chrom, pos)] = (int(r["n"]), float(r["med"]))
    return out


def site_call(conn, user_id, chrom: str, pos: int) -> dict[str, Any]:
    return site_calls(conn, user_id, [(chrom, pos)])[(_chrom_key(chrom), int(pos))]


# ---------------------------------------------------- rsid -> GRCh38 pos --

_CURATED_RSID_POS: Optional[dict[str, tuple[str, int]]] = None
_PHARMCAT_RSID_POS: Optional[dict[str, tuple[str, int]]] = None


def _curated_rsid_positions() -> dict[str, tuple[str, int]]:
    """In-memory GRCh38 coordinates from curated product maps (prior_phenotype_map,
    APOE, and curated gene-lab correlations)."""
    global _CURATED_RSID_POS
    if _CURATED_RSID_POS is not None:
        return _CURATED_RSID_POS
    mapping: dict[str, tuple[str, int]] = {}
    try:
        from .prior_phenotype import load_map
        for entry in load_map().get("entries") or []:
            for s in (entry.get("prior") or {}).get("sites") or []:
                if s.get("rsid") and s.get("chrom") and s.get("pos"):
                    mapping[str(s["rsid"]).lower()] = (_chrom_key(s["chrom"]), int(s["pos"]))
    except Exception:  # noqa: BLE001
        pass
    try:
        from .apoe import SITES as APOE_SITES
        for rsid, s in APOE_SITES.items():
            mapping.setdefault(rsid.lower(), (_chrom_key(s["chrom"]), int(s["pos"])))
    except Exception:  # noqa: BLE001
        pass
    try:
        from .correlations import _LOCI_CATALOG
        for rsid, tup in _LOCI_CATALOG.items():
            mapping.setdefault(rsid.lower(), (_chrom_key(tup[0]), int(tup[1])))
    except Exception:  # noqa: BLE001
        pass
    _CURATED_RSID_POS = mapping
    return mapping


def _pharmcat_rsid_positions() -> dict[str, tuple[str, int]]:
    """Lazily read GRCh38 rsID positions from the local PharmCAT positions VCF
    when present."""
    global _PHARMCAT_RSID_POS
    if _PHARMCAT_RSID_POS is not None:
        return _PHARMCAT_RSID_POS
    mapping: dict[str, tuple[str, int]] = {}
    try:
        from pipeline.genome_tools import PHARMCAT_VERSION, TOOLS
        path = TOOLS / f"pharmcat_positions_{PHARMCAT_VERSION}.vcf"
        if path.is_file():
            with open(path) as f:
                for line in f:
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split("\t", 4)
                    if len(parts) < 3:
                        continue
                    chrom, pos_s, vid = parts[0], parts[1], parts[2]
                    for tok in vid.split(";"):
                        tok = tok.strip().lower()
                        if tok.startswith("rs") and tok[2:].isdigit():
                            try:
                                mapping.setdefault(tok, (_chrom_key(chrom), int(pos_s)))
                            except ValueError:
                                pass
    except Exception:  # noqa: BLE001
        pass
    _PHARMCAT_RSID_POS = mapping
    return mapping


_RSID_RE = re.compile(r"^rs\d+$")


def resolve_rsid_position(conn, rsid: str) -> Optional[dict[str, Any]]:
    """Resolve an rsID to a GRCh38 `{chrom, pos, position_source, resolved_rsid}`
    using shared reference tables already loaded (ClinVar, curated clinical
    maps, GWAS associations when carrying coordinates, and PharmCAT positions),
    following `rsid_merges` if present (HUD-507). Never reads another user's
    `variants` rows or carried-variant caches like `snpedia_annotations`."""
    key = (rsid or "").strip().lower()
    if not _RSID_RE.match(key):
        return None
    candidates = [key]
    merged = _query_with_savepoint(
        conn, "sc_rsid_merge",
        lambda: conn.execute(
            "SELECT current_rsid FROM rsid_merges WHERE old_rsid = ? LIMIT 1", [key]
        ).fetchone(),
    )
    if merged and merged["current_rsid"]:
        m = str(merged["current_rsid"]).strip().lower()
        if _RSID_RE.match(m) and m not in candidates:
            candidates.append(m)

    # 1. ClinVar (authoritative GRCh38 coordinates; indexed on rsid)
    for cand in candidates:
        row = _query_with_savepoint(
            conn, "sc_rsid_clinvar",
            lambda c=cand: conn.execute(
                "SELECT chrom, pos FROM clinvar_annotations "
                "WHERE rsid = ? AND chrom IS NOT NULL AND pos IS NOT NULL "
                "ORDER BY id LIMIT 1", [c]
            ).fetchone(),
        )
        if row:
            return {"chrom": _chrom_key(row["chrom"]), "pos": int(row["pos"]),
                    "position_source": "clinvar", "resolved_rsid": cand}

    # 2. Curated GRCh38 maps (prior_phenotype_map, APOE, gene-lab correlations)
    curated = _curated_rsid_positions()
    for cand in candidates:
        if cand in curated:
            c, p = curated[cand]
            return {"chrom": c, "pos": p, "position_source": "curated_reference",
                    "resolved_rsid": cand}

    # 3. GWAS associations (if GRCh38 chrom/pos columns exist in the table; indexed on rsid)
    for cand in candidates:
        row = _query_with_savepoint(
            conn, "sc_rsid_gwas",
            lambda c=cand: conn.execute(
                "SELECT chrom, pos FROM gwas_associations "
                "WHERE rsid = ? AND chrom IS NOT NULL AND pos IS NOT NULL "
                "ORDER BY id LIMIT 1", [c]
            ).fetchone(),
        )
        if row:
            return {"chrom": _chrom_key(row["chrom"]), "pos": int(row["pos"]),
                    "position_source": "gwas", "resolved_rsid": cand}

    # 4. PharmCAT GRCh38 positions VCF (when present on disk)
    pcat = _pharmcat_rsid_positions()
    for cand in candidates:
        if cand in pcat:
            c, p = pcat[cand]
            return {"chrom": c, "pos": p, "position_source": "pharmcat",
                    "resolved_rsid": cand}

    return None
