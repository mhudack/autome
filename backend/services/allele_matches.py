"""Per-person allele binding for the rsID-keyed sources.

`user_allele_matches` holds, for each of the person's variants and each
association at its rsID, how the source's allele or genotype fits the
alleles they carry (backend/services/alleles.py), and the part of the
source that applies to that fit:

  * gwas      — the risk allele on the forward strand, and how many
                copies the person carries (0, 1, 2; 0 or 1 for a haploid
                call)
  * snpedia   — the person's genotype as the page names it (on the
                page's strand), and that genotype page's magnitude,
                repute and summary when it has been fetched
  * pharmgkb  — the annotation's per-genotype text for the genotype
                the person has; one row per carried allele when the
                annotation is written per allele rather than per
                genotype

Rows are written for usable fits (forward, complement, ambiguous). A
PharmGKB annotation whose per-genotype rows cannot be read against the
site at all — star alleles, an indel spelling that does not resolve —
gets one row with strand `unresolved` and no genotype text, so the
consumers' "has genotype rows but none for this genotype" exclusion does
not drop it: it is shown at variant level instead. An association whose
allele fits neither strand has no row and is reported by nothing.

A position with more than one row is a multi-allelic record stored one
row per ALT (HUD-323), where a row's `0` is the other ALT rather than the
reference. Each row there is read as the whole site's call
(`alleles.merge_site`), and each source row gets one match per site, from
the row that reads it best (`alleles.frame_order`: an SNV before an indel),
not one per ALT.

`source_id` is the source table's serial id and is what the joins use.
`source_key` is the source's own stable key — the GWAS study_key, the
PharmGKB clinical annotation id, the SNPedia rsID — so that a match row
left over from before a re-import can be told from a current one. The
importers rebuild this table for every person with variants at the end
of a run (refresh_all_allele_matches), which is what keeps the ids from
dangling in the first place.

Rebuilt after every genome load and after the source tables change; the
classify functions are pure so they can be tested without a database.
"""

from __future__ import annotations

import io
import re
import time
from typing import Callable, Iterable, Optional

from . import db_context
from .alleles import (Fit, carries, fit_allele, fit_genotype, genotype_string, letter_alleles,
                      SiteCall, frame_order, merge_site, site_alleles)

Log = Callable[[str], None]

COLUMNS = ("user_id", "source", "variant_id", "source_id", "source_key", "rsid", "strand", "copies",
           "source_allele", "user_genotype", "source_genotype", "magnitude", "repute",
           "summary", "annotation_text")

# Rows per COPY. The first version built one string for every row of the
# person's matches before sending any of it; at ~1.5M rows that is a
# buffer the size of the table.
COPY_BATCH = 50_000


# ------------------------------------------------------------ classify --

def _unknown_alt(alt: Optional[str]) -> bool:
    """A reference call from a genotyping chip (`0/0`, alt `.`) names no
    alternate allele. Its site is the reference base alone, so the only
    honest fit is a source allele that *is* the reference on the forward
    strand: a complement fit against a single base is a strand guess, and a
    source allele that is neither could be the real (unknown) ALT."""
    return not alt or alt.strip() in (".", "")


def _site_alt(alt: Optional[str]) -> str:
    return "" if _unknown_alt(alt) else alt


def classify_gwas(genotype: str, ref: str, alt: str, risk_allele: Optional[str],
                  merged: bool = False) -> Optional[dict]:
    """A GWAS row → match fields, or None when it cannot be bound.

    `risk_allele` is the per-SNP token the importer stored — the letter
    alone, or the catalog's `rs123-A` form; both are accepted. `?` means
    the study did not report one. `merged`: the call was rebuilt from a
    split site, where the strand fit is stricter (`alleles.fit_allele`)."""
    unknown = _unknown_alt(alt)
    alt = _site_alt(alt)
    letters = letter_alleles(genotype, ref, alt)
    if letters is None or not risk_allele:
        return None
    base = risk_allele.rsplit("-", 1)[-1].strip().upper()
    if not re.fullmatch(r"[ACGT]+", base):
        return None
    fit = fit_allele(base, ref, alt, merged=merged)
    if not fit.usable or (unknown and fit.strand != "forward"):
        return None
    return {
        "strand": fit.strand,
        "copies": carries(letters, fit.alleles) if fit.strand != "ambiguous" else None,
        "source_allele": fit.alleles[0],
        "user_genotype": genotype_string(letters),
        "source_genotype": None,
    }


_BASES = frozenset("ACGT")


def classify_snpedia(genotype: str, ref: str, alt: str, orientation: Optional[str],
                     genotype_rows: dict[str, dict]) -> Optional[dict]:
    """A SNPedia rsID → the person's genotype on the page's strand and the
    genotype page's values if `genotype_rows` (page genotype → row) has it.

    A haploid call looks up the doubled page: a hemizygous T is
    `Rs...(T;T)` on SNPedia. With no orientation on record the page's
    strand is unknown; the forward letters are written and flagged
    ambiguous, and no genotype page is claimed. A no-call has no row, and
    neither has a call with an allele that is not a base (an indel, or
    OTHER at a split site): SNPedia names no page for it."""
    letters = letter_alleles(genotype, ref, _site_alt(alt))
    if letters is None or len(letters) not in (1, 2) or any(a not in _BASES for a in letters):
        return None
    if orientation in ("plus", "minus"):
        page_geno = genotype_string(letters, orientation, diploid=True)
        strand = "forward" if orientation == "plus" else "complement"
    else:
        page_geno = genotype_string(letters, diploid=True)
        strand = "ambiguous"
    row = genotype_rows.get(page_geno) if strand != "ambiguous" else None
    return {
        "strand": strand,
        "copies": None,
        "source_allele": None,
        "user_genotype": genotype_string(letters),
        "source_genotype": page_geno,
        "magnitude": row.get("magnitude") if row else None,
        "repute": row.get("repute") if row else None,
        "summary": row.get("summary") if row else None,
    }


def normalize_pharmgkb_token(token: str, ref: str, alt: str) -> Optional[str]:
    """One PharmGKB allele token → the site allele it names, as written on
    the forward strand, or None when it cannot be read against the site.

    At an indel site PharmGKB writes `del`, `ins` or `-`, or the inserted
    bases without the anchor base the VCF carries (`AAG` for a C>CAAG).
    Those are resolved by length: the shorter of ref/alt is the deletion
    allele, the longer the insertion. At a SNP site a base is returned as
    is; the strand fit is the caller's job."""
    t = (token or "").strip().upper()
    site = site_alleles(ref, alt)
    if t in site:
        return t
    by_len = sorted(site, key=len)
    indel = len(by_len) == 2 and len(by_len[0]) != len(by_len[1])
    if not indel:
        return t if re.fullmatch(r"[ACGT]", t) else None
    short, long = by_len
    if t in ("DEL", "-", ""):
        return short
    if t == "INS":
        return long
    if re.fullmatch(r"[ACGT]+", t) and (short + t == long or t + short == long):
        return long
    return None


def _pharmgkb_fit(g: str, ref: str, alt: str, merged: bool = False) -> Optional[tuple[str, Fit]]:
    """A PharmGKB genotype/allele string → ("genotype"|"allele", Fit), or
    None when it cannot be read against the site at all."""
    site = site_alleles(ref, alt)
    if "/" in g:
        toks = [t.strip() for t in g.split("/")]
        if len(toks) != 2:
            return None
    elif re.fullmatch(r"[ACGT]{2}", g, re.I) and g.upper() not in site:
        toks = [g[0], g[1]]
    else:
        toks = [g]
    norm = [normalize_pharmgkb_token(t, ref, alt) for t in toks]
    if any(n is None for n in norm):
        return None
    kind = "genotype" if len(norm) == 2 else "allele"
    single_bases = all(re.fullmatch(r"[ACGT]", n) for n in norm)
    if all(n in site for n in norm) and not (merged and single_bases):
        return kind, Fit("forward", tuple(norm))
    # Single bases not on the forward strand: try the complement. A
    # multi-base allele has no other-strand reading here.
    if not single_bases:
        return kind, Fit("none", ())
    if kind == "genotype":
        return kind, fit_genotype(norm[0] + norm[1], ref, alt, merged=merged)
    return kind, fit_allele(norm[0], ref, alt, merged=merged)


_STRAND_RANK = {"forward": 0, "complement": 1, "ambiguous": 2}


def classify_pharmgkb(genotype: str, ref: str, alt: str,
                      allele_rows: Iterable[dict], merged: bool = False) -> list[dict]:
    """A PharmGKB annotation → the per-genotype rows that are the person's.

    PharmGKB writes genotypes as `CT`, `TT`, single alleles as `T`, and
    indels as `del/del`, `AAG/del`, `ins`; on no declared strand, so the
    fit is inferred and flagged when both strands would do. Star-allele
    rows (`*1/*2`) cannot be read here.

    Returns, in order: the one genotype row that is the person's (best
    strand fit), then one row per single-allele row whose allele they
    carry, in the order given (the caller orders by id). When no row can
    be read against the site and none matched, one `unresolved` marker
    row, so the annotation stays visible at variant level. Empty when the
    rows were readable and none is the person's."""
    unknown = _unknown_alt(alt)
    alt = _site_alt(alt)
    letters = letter_alleles(genotype, ref, alt)
    if letters is None:
        return []
    geno_hits: list[tuple[int, Fit, dict]] = []
    allele_hits: list[tuple[Fit, dict]] = []
    unresolved = False
    for r in allele_rows:
        g = (r.get("genotype") or "").strip()
        if not g:
            continue
        parsed = None if "*" in g else _pharmgkb_fit(g, ref, alt, merged)
        if parsed is None or not parsed[1].usable:
            unresolved = True
            continue
        kind, fit = parsed
        if unknown and fit.strand != "forward":
            continue
        if kind == "genotype":
            if carries(letters, fit.alleles) == 1:
                geno_hits.append((_STRAND_RANK[fit.strand], fit, r))
        elif (carries(letters, fit.alleles) or 0) >= 1:
            allele_hits.append((fit, r))

    def row(fit: Fit, r: dict) -> dict:
        return {
            "strand": fit.strand,
            "copies": None,
            "source_allele": None,
            "user_genotype": genotype_string(letters),
            "source_genotype": r.get("genotype"),
            "annotation_text": r.get("annotation_text"),
        }

    out: list[dict] = []
    if geno_hits:
        _, fit, r = min(geno_hits, key=lambda h: h[0])
        out.append(row(fit, r))
    out.extend(row(fit, r) for fit, r in allele_hits)
    if out:
        return out
    if unresolved:
        return [{
            "strand": "unresolved",
            "copies": None,
            "source_allele": None,
            "user_genotype": genotype_string(letters),
            "source_genotype": None,
            "annotation_text": None,
        }]
    return []


# --------------------------------------------------- split multi-allelic --

SPLIT_SITES_SQL = """
    SELECT id, chrom, pos, ref, alt, genotype
    FROM (
        SELECT id, chrom, pos, ref, alt, genotype,
               COUNT(*) OVER (PARTITION BY chrom, pos) AS site_rows
        FROM variants
        WHERE user_id = ?
    ) t
    WHERE site_rows > 1
    ORDER BY chrom, pos, id
"""


def split_sites(conn, user_id: int) -> dict[tuple[str, int], list[dict]]:
    """{(chrom, pos): [rows]} for every position where the person has more
    than one row: a multi-allelic record stored one row per ALT (HUD-323).
    About 96k positions on a whole genome, so it is held in memory."""
    out: dict[tuple[str, int], list[dict]] = {}
    for r in conn.execute(SPLIT_SITES_SQL, (user_id,)):
        out.setdefault((r["chrom"], int(r["pos"])), []).append(dict(r))
    return out


def site_call(sites: dict, variant_id, chrom: str, pos, ref: str, alt: str,
              genotype: str) -> tuple[Optional[tuple[str, str, str]], int]:
    """The person's call at this row's site, as (ref, alt, genotype) in the
    row's own frame, and the row's rank among the rows there (0 first;
    see `alleles.preferred_frame`). A row alone at its position comes back
    as it is, rank 0; a split site that cannot be read as one call comes
    back None, and is matched by nothing rather than read as reference.
    A call rebuilt from a split site is an `alleles.SiteCall` with
    `merged` set, for the stricter strand fit."""
    rows = sites.get((chrom, int(pos))) if sites else None
    ids = [r["id"] for r in rows] if rows else []
    if not rows or variant_id not in ids:
        return (ref, alt, genotype), 0
    tuples = [(r["ref"], r["alt"], r["genotype"]) for r in rows]
    i = ids.index(variant_id)
    merged = merge_site(tuples, i)
    return (SiteCall(merged, merged=True) if merged is not None else None), frame_order(tuples).index(i)


class SplitSitePicker:
    """One match per source row per site. Every row of a split site joins
    the same rsID, and read from each row the site is the same call, so
    without this a study is counted once per ALT. Candidates at split
    sites are held back; the one from the best-ranked row that matched is
    kept. Rows alone at their position pass straight through."""

    def __init__(self) -> None:
        self._held: dict[tuple, tuple[int, list[tuple]]] = {}

    def offer(self, key: tuple, rank: int, rows: list[tuple], split: bool) -> list[tuple]:
        if not split:
            return rows
        cur = self._held.get(key)
        if cur is None or rank < cur[0]:
            self._held[key] = (rank, rows)
        return []

    def held(self) -> Iterable[list[tuple]]:
        for key in sorted(self._held, key=repr):
            yield self._held[key][1]


# -------------------------------------------------------------- refresh --

def _copy_value(v) -> str:
    if v is None:
        return "\\N"
    return str(v).replace("\\", "\\\\").replace("\t", " ").replace("\n", " ").replace("\r", " ")


# How long a rebuild waits for a genome load's lock (HUD-400). A load runs
# for minutes and rebuilds the matches itself when it finishes, so past
# this the rebuild gives up (ImportInProgress) rather than hold a
# connection, and the all-users rebuild moves on to the next person.
LOAD_LOCK_TIMEOUT_MS = 30_000


def refresh_allele_matches(user_id: int, log: Log = print) -> dict:
    """Rebuild user_allele_matches for one person. Returns counts by source.

    The delete and the COPYs are one transaction, so a reader never sees
    the table half-built; the rows are sent in COPY_BATCH-sized pieces
    rather than as one buffer."""
    from ..database import get_db_context, get_raw_connection, return_raw_connection

    started = time.time()
    user_id = int(user_id)
    counts = {"gwas": 0, "snpedia": 0, "pharmgkb": 0, "pharmgkb_unresolved": 0}

    raw = get_raw_connection()
    cur = raw.cursor()
    pending: list[tuple] = []

    def flush() -> None:
        if not pending:
            return
        buf = io.StringIO("\n".join("\t".join(_copy_value(x) for x in row) for row in pending) + "\n")
        db_context.bulk_copy(cur, "user_allele_matches", COLUMNS, buf)
        pending.clear()

    def emit(row: tuple) -> None:
        pending.append(row)
        if len(pending) >= COPY_BATCH:
            flush()

    def emit_all(rows: list[tuple]) -> None:
        for row in rows:
            emit(row)
            counts[row[1]] += 1
            if row[1] == "pharmgkb" and row[6] == "unresolved":
                counts["pharmgkb_unresolved"] += 1

    picker = SplitSitePicker()

    try:
        # Wait out a genome load for this person before taking any row lock
        # (HUD-400). The load deletes the person's variants, which cascades
        # into this table, and holds those locks until it commits. Deleting
        # here first and then COPYing rows that reference old variant ids
        # deadlocked with it, and Postgres could abort the load; with no
        # match rows yet, the COPY failed its foreign key after the load
        # committed. Taken first and held to this transaction's end, the
        # lock means the rebuild reads whichever genome the load left.
        # A load that finds it held waits (IMPORT_LOCK_WAIT_S), before it
        # deletes. The wait here is bounded by lock_timeout, set back to
        # the default once the lock is held.
        from .genome_store import IMPORT_LOCK_NAMESPACE, ImportInProgress, _lock_key
        cur.execute(f"SET LOCAL lock_timeout = {int(LOAD_LOCK_TIMEOUT_MS)}")
        try:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(user_id)))
        except Exception as e:
            if getattr(e, "pgcode", None) == "55P03":      # lock_not_available
                raise ImportInProgress("a genome load for this person is running; "
                                       "it rebuilds the allele matches when it finishes") from e
            raise
        cur.execute("SET LOCAL lock_timeout = DEFAULT")
        cur.execute("SET LOCAL statement_timeout = '10min'")
        cur.execute("SET LOCAL idle_in_transaction_session_timeout = '10min'")
        cur.execute("DELETE FROM user_allele_matches WHERE user_id = %s", (user_id,))
        with get_db_context() as conn:
            conn.execute("SET LOCAL statement_timeout = '10min'")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout = '10min'")
            # Positions with more than one row: a multi-allelic record split
            # one row per ALT, where a row's `0` is the other ALT (HUD-323).
            sites = split_sites(conn, user_id)
            counts["split_sites"] = len(sites)

            def call(r):
                return site_call(sites, r["variant_id"], r["chrom"], r["pos"], r["ref"], r["alt"], r["genotype"])

            def at_split(r) -> bool:
                return (r["chrom"], int(r["pos"])) in sites

            # GWAS: every association at a carried rsID that names a risk allele.
            for r in conn.execute("""
                SELECT v.id AS variant_id, v.rsid, v.chrom, v.pos, v.genotype, v.ref, v.alt,
                       g.id AS source_id, g.study_key, g.risk_allele
                FROM variants v JOIN gwas_associations g ON g.rsid = v.rsid
                WHERE v.user_id = ? AND g.risk_allele IS NOT NULL
            """, (user_id,)):
                site, rank = call(r)
                m = classify_gwas(site[2], site[0], site[1], r["risk_allele"],
                                  merged=getattr(site, "merged", False)) if site else None
                if m:
                    emit_all(picker.offer(("gwas", r["source_id"], r["chrom"], r["pos"]), rank, [
                        (user_id, "gwas", r["variant_id"], r["source_id"], r["study_key"], r["rsid"],
                         m["strand"], m["copies"], m["source_allele"], m["user_genotype"],
                         None, None, None, None, None)], at_split(r)))

            # SNPedia: the person's genotype on the page's strand, plus the
            # genotype page if it has been fetched into genotype_annotations.
            geno_rows: dict[str, dict[str, dict]] = {}
            for g in conn.execute("SELECT rsid, genotype, magnitude, repute, summary FROM genotype_annotations"):
                geno_rows.setdefault(g["rsid"], {})[g["genotype"]] = dict(g)
            for r in conn.execute("""
                SELECT v.id AS variant_id, v.rsid, v.chrom, v.pos, v.genotype, v.ref, v.alt,
                       s.id AS source_id, s.orientation
                FROM variants v JOIN snpedia_annotations s ON s.rsid = v.rsid
                WHERE v.user_id = ?
            """, (user_id,)):
                site, rank = call(r)
                m = classify_snpedia(site[2], site[0], site[1], r["orientation"],
                                     geno_rows.get(r["rsid"], {})) if site else None
                if m:
                    emit_all(picker.offer(("snpedia", r["source_id"], r["chrom"], r["pos"]), rank, [
                        (user_id, "snpedia", r["variant_id"], r["source_id"], r["rsid"], r["rsid"],
                         m["strand"], None, None, m["user_genotype"], m["source_genotype"],
                         m["magnitude"], m["repute"], m["summary"], None)], at_split(r)))

            # PharmGKB: the per-genotype rows that are the person's.
            alleles_by_ann: dict[str, list[dict]] = {}
            for a in conn.execute("SELECT clinical_annotation_id, genotype, annotation_text "
                                  "FROM pharmgkb_alleles ORDER BY id"):
                alleles_by_ann.setdefault(a["clinical_annotation_id"], []).append(dict(a))
            for r in conn.execute("""
                SELECT v.id AS variant_id, v.rsid, v.chrom, v.pos, v.genotype, v.ref, v.alt,
                       p.id AS source_id, p.clinical_annotation_id
                FROM variants v JOIN pharmgkb_annotations p ON p.rsid = v.rsid
                WHERE v.user_id = ?
            """, (user_id,)):
                site, rank = call(r)
                ms = classify_pharmgkb(site[2], site[0], site[1],
                                       alleles_by_ann.get(r["clinical_annotation_id"], []),
                                       merged=getattr(site, "merged", False)) if site else []
                if ms:
                    emit_all(picker.offer(("pharmgkb", r["source_id"], r["chrom"], r["pos"]), rank, [
                        (user_id, "pharmgkb", r["variant_id"], r["source_id"], r["clinical_annotation_id"],
                         r["rsid"], m["strand"], None, None, m["user_genotype"], m["source_genotype"],
                         None, None, None, m["annotation_text"]) for m in ms], at_split(r)))

            for rows in picker.held():
                emit_all(rows)
        flush()
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        return_raw_connection(raw)

    counts["seconds"] = round(time.time() - started, 1)
    log(f"allele matches: {counts}")
    return counts


def refresh_all_allele_matches(log: Log = print) -> dict[int, dict]:
    """Rebuild user_allele_matches for every person who has variants.

    Called at the end of the GWAS and PharmGKB imports and by the
    annotation refresh script: both importers recreate their tables with
    fresh serial ids, and a match table keyed on the old ids would credit
    "2 copies of the risk allele" to whichever study now has that id."""
    from ..database import get_db_context

    with get_db_context() as conn:
        # Read genome_sources directly (tiny table) and UNION an index-only
        # EXISTS probe for any legacy user without a genome_sources row
        # (avoids OR-induced SeqScan of 5M+ variants rows, HUD-529).
        user_ids = [r["user_id"] for r in conn.execute(
            """
            SELECT user_id FROM genome_sources WHERE user_id IS NOT NULL
            UNION
            SELECT u.id AS user_id
            FROM users u
            WHERE NOT EXISTS (SELECT 1 FROM genome_sources gs WHERE gs.user_id = u.id)
              AND EXISTS (SELECT 1 FROM variants v WHERE v.user_id = u.id)
            ORDER BY user_id
            """
        )]
    results: dict[int, dict] = {}
    from .genome_store import ImportInProgress
    for uid in user_ids:
        log(f"allele matches for user {uid}")
        try:
            results[int(uid)] = refresh_allele_matches(int(uid), log=log)
        except ImportInProgress:
            # Their genome is being loaded; the load rebuilds these when it
            # finishes. Waiting it out would stall everyone after them.
            log(f"allele matches for user {uid}: skipped, a genome load is running")
            results[int(uid)] = {"skipped": "genome_load_running"}
    if not user_ids:
        log("allele matches: no users with variants")
    return results
