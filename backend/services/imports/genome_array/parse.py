"""23andMe and AncestryDNA raw data → normalized GRCh38 `variants` records.

Pure: no database, no network. The liftover chain and the GRCh38 reference
arrive as `ctx.providers["liftover"]` and `ctx.providers["reference"]`.

Stages, in order (spec §3, §4):

  1. read      container.open_lines: caps, strict UTF-8 (§7 R1–R5)
  2. header    vendor, build (36 → UnsupportedFormat), Ancestry chip version
  3. rows      whitelist every field (R6); Ancestry codes 23–26; PAR check
  4. liftover  GRCh37 → GRCh38 per row; MT is an identity map
  5. sex       male = ≥ 50% of Y sites called and < 1% het on non-PAR X
  6. orient    against the GRCh38 base R, never flipping strand (§4.3)
  7. dedupe    one call per GRCh38 position; agreeing duplicates collapse,
               discordant ones become a no-call
  8. gates     > 1% invalid rows, > 0.1% conflicts, < 99% reference fit at
               non-ambiguous SNVs, < 95% rCRS fit at homozygous MT calls

Every data row is accounted for: `parsed == stored + Σ skipped`. `stored`
counts genotype calls written to `variants` (including `0/0`). A row that
ends as a no-call on the chip — `no_call`, `nonref_het`, `strand_mismatch`,
`non_acgt`, `heterozygous_haploid`, `discordant_probes` — is counted under
that reason AND kept in `variants` as a `./.` row, because "on the chip, no
genotype" (no_call) and "not on the chip" (not_assayed) are different
answers (§4.4). Every such row records its reason in `no_call_reason`.

A probe the chain places on another chromosome (`liftover_other_chrom`)
also leaves a `./.` row, at the one GRCh38 position the chain gives
(HUD-71 §3): position-only, so it counts toward nothing assayed — not
`sites_assayed`, not ClinVar coverage, not PGx positions — and another
probe at that position always wins over it. Every other reason writes
nothing.
"""

from __future__ import annotations

import hashlib
import inspect
import re
import time
from collections import defaultdict
from itertools import groupby
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..contract import ImportContext, ImportSummary, MalformedInput, ParseResult, Record, TooLarge
from . import formats as F
from .container import MAX_HEADER_LINES, MAX_ROWS, MAX_SECONDS, container_of, open_lines
from . import indel_map

# The closed set of reasons a row is not stored as a call. QA's goldens key
# on these strings.
SKIP_REASONS = (
    "no_call", "nonref_het", "strand_mismatch", "non_acgt", "indel_unresolved",
    "discordant_probes", "duplicate", "liftover_unmapped", "liftover_multimap",
    "liftover_other_chrom", "liftover_alt_contig", "par_out_of_range",
    "heterozygous_haploid", "invalid_row", "apoe_withheld",
)
# Of those, the ones that leave a `./.` row (the site is on the chip).
NO_CALL_ROW_REASONS = ("no_call", "nonref_het", "strand_mismatch", "non_acgt",
                       "heterozygous_haploid", "discordant_probes", "apoe_withheld")
# A `./.` row at a position the chip reports for another chromosome: kept so
# a lookup there reads "no call" with its reason, never assayed (HUD-71 §3).
POSITION_ONLY_REASONS = ("liftover_other_chrom",)
# Every value `variants.no_call_reason` may hold (m181's CHECK).
NO_CALL_REASON_VALUES = NO_CALL_ROW_REASONS + POSITION_ONLY_REASONS

# APOE's two defining sites on GRCh38: rs429358 (T>C) and rs7412 (C>T).
APOE_RS429358 = ("chr19", 44908684)
APOE_RS7412 = ("chr19", 44908822)

# File-level gates (spec §4.3, §7 R6, §10). The statistical gates apply only
# once there is enough data for a rate to mean something; below that each row
# is still judged on its own.
MAX_INVALID_FRACTION = 0.01
MAX_CONFLICT_FRACTION = 0.001
MIN_REFERENCE_FIT = 0.99
MIN_MT_RCRS_FIT = 0.95
GATE_MIN_ROWS = 100            # conflicts gate
GATE_MIN_SNVS = 100            # reference-fit gate
GATE_MIN_MT = 20               # rCRS gate

# ASCII digits only (S1): `\d` and str.isdigit() accept Arabic-Indic and
# superscript digits, which int() then rejects or silently converts.
_RSID_RE = re.compile(r"(rs|i)[0-9]{1,10}")
_GT_RE = re.compile(r"^[ACGTDI\-0]{1,2}$")
_CHROMS = {str(i) for i in range(1, 23)} | {"X", "Y", "MT"}
_ANCESTRY_CODES = {"23": "X", "24": "Y", "25": "XPAR", "26": "MT"}
MAX_POS = 250_000_000

# GRCh37 pseudoautosomal regions on X (Ancestry's code 25 must fall in one).
PAR37 = ((60_001, 2_699_520), (154_931_044, 155_260_560))
COMPLEMENT = {"A": "T", "T": "A", "C": "G", "G": "C"}
ACGT = frozenset("ACGT")


def in_par37(pos: int) -> bool:
    return any(a <= pos <= b for a, b in PAR37)


@dataclass(slots=True)
class Row:
    line: int
    rsid: Optional[str]            # rs id, or None for an internal i-id
    probe: str                     # the id as written (rs… or i…), for preference only
    chrom37: str                   # 1–22, X, Y, MT
    pos37: int
    gt: str                        # 1–2 characters from the whitelist
    par: bool = False
    chrom38: Optional[str] = None
    pos38: Optional[int] = None
    minus: bool = False
    probe_hit: Optional[indel_map.IndelProbe] = None   # a curated indel probe (§11 G1)
    other_chrom: bool = False      # lifted to another chromosome: a position-only ./. row


@dataclass(slots=True)
class Call:
    """One oriented row, ready to be a record (or a `./.` record)."""
    line: int
    rsid: Optional[str]
    chrom: str
    pos: int
    ref: str
    alt: str
    genotype: str
    zygosity: str
    strand_ambiguous: bool = False
    reason: Optional[str] = None   # a NO_CALL_REASON_VALUES entry for a ./. row

    @property
    def called(self) -> bool:
        return self.reason is None

    def alleles(self) -> Optional[tuple]:
        if not self.called:
            return None
        if self.genotype in ("0", "1"):
            a = self.ref if self.genotype == "0" else self.alt
            return (a, a)
        idx = [int(x) for x in self.genotype.split("/")]
        letters = [self.ref if i == 0 else self.alt for i in idx]
        return tuple(sorted(letters))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------- reading --

def _read(path: Path, summary: ImportSummary):
    """(header, rows, invalid_lines). Rows are validated but not lifted."""
    header: Optional[F.Header] = None
    header_lines = 0
    head_buf: list[str] = []
    rows: list[Row] = []
    invalid = 0
    columns_seen = False
    for n, line in enumerate(open_lines(path), start=1):
        if header is None:
            # Everything up to the first data row is header. The vendor is
            # read from the first lines, before any row is parsed.
            if line.startswith("#") or not line.strip():
                header_lines += 1
                if header_lines > MAX_HEADER_LINES:
                    raise MalformedInput(f"The file has more than {MAX_HEADER_LINES} header lines.")
                head_buf.append(line)
                continue
            vendor = F.sniff_vendor("\n".join(head_buf + [line]))
            if vendor not in F.FORMATS:
                F.refuse_unknown(vendor)
            header = F.Header(vendor=vendor, header_lines=header_lines)
            for h in head_buf:
                F.parse_header_line(header, h)
            F.check_build(header)
            if not header.build_stated:
                summary.warnings.append("build not stated in the header; read as GRCh37")
        if not line.strip():
            continue
        if line.startswith("#"):
            # A comment after the data started: not a row, not counted.
            continue
        fields = line.split()
        if not columns_seen and fields and fields[0].lower() == "rsid":
            columns_seen = True        # AncestryDNA's column header line
            continue
        summary.parsed += 1
        if summary.parsed > MAX_ROWS:
            raise TooLarge(f"The file has more than {MAX_ROWS:,} rows.")
        row = _row(header.vendor, n, fields)
        if row is None:
            invalid += 1
            summary.skip("invalid_row")
            continue
        if row == "par":
            summary.skip("par_out_of_range")
            continue
        rows.append(row)
    if header is None:
        if head_buf:
            vendor = F.sniff_vendor("\n".join(head_buf))
            if vendor in F.FORMATS:
                raise MalformedInput("The file has no genotype rows.")
            F.refuse_unknown(vendor)
        raise MalformedInput("The file is empty.")
    return header, rows, invalid


def _row(vendor: str, n: int, fields: list[str]):
    if vendor == F.FORMAT_23ANDME:
        if len(fields) != 4:
            return None
        probe, chrom, pos, gt = fields
    else:
        if len(fields) != 5:
            return None
        probe, chrom, pos = fields[:3]
        a1, a2 = fields[3], fields[4]
        if len(a1) != 1 or len(a2) != 1:
            return None
        gt = a1 + a2
    if not _RSID_RE.fullmatch(probe) or not _GT_RE.fullmatch(gt):
        return None
    if not (pos.isascii() and pos.isdigit()) or len(pos) > 9:
        return None
    p = int(pos)
    if not 1 <= p <= MAX_POS:
        return None
    par = False
    if vendor == F.FORMAT_ANCESTRY and chrom in _ANCESTRY_CODES:
        chrom = _ANCESTRY_CODES[chrom]
        if chrom == "XPAR":
            if not in_par37(p):
                return "par"
            chrom, par = "X", True
    if chrom == "M":
        chrom = "MT"
    if chrom not in _CHROMS:
        return None
    rsid = probe if probe.startswith("rs") else None
    return Row(line=n, rsid=rsid, probe=probe, chrom37=chrom, pos37=p, gt=gt, par=par)


# -------------------------------------------------------------- liftover --

class _Deadline:
    """One wall-clock budget across the whole parse (S4): reading, liftover,
    the reference lookup and orientation all draw on it."""

    def __init__(self, seconds: float = MAX_SECONDS):
        self.end = time.monotonic() + seconds

    def remaining(self) -> float:
        return self.end - time.monotonic()

    def check(self) -> None:
        if self.remaining() <= 0:
            raise TooLarge("The file took too long to process.")


def _lift(rows: list[Row], liftover, summary: ImportSummary, vendor: str, chip: Optional[str],
          deadline: _Deadline) -> list[Row]:
    out = []
    for i, r in enumerate(rows):
        if not i % 50_000:
            deadline.check()
        hit = indel_map.match(vendor, chip, r.probe, r.chrom37, r.pos37)
        if hit is not None:
            # A curated probe: every call goes through the map, at the
            # mapped GRCh38 position, whatever the vendor wrote (§11 G1).
            r.probe_hit, r.chrom38, r.pos38 = hit, hit.chrom38, hit.pos38
            out.append(r)
            continue
        if r.chrom37 == "MT":
            r.chrom38, r.pos38 = "chrM", r.pos37          # rCRS both sides
            out.append(r)
            continue
        if _is_indel(r.gt):
            out.append(r)                                  # resolved by the curated map
            continue
        hits = liftover.lift(r.chrom37, r.pos37)
        if not hits:
            summary.skip("liftover_unmapped")
            continue
        if len(hits) > 1:
            summary.skip("liftover_multimap")
            continue
        c, p, strand = hits[0]
        if "_" in c:
            summary.skip("liftover_alt_contig")
            continue
        if c != f"chr{r.chrom37}":
            # One primary-assembly position on another chromosome: kept as a
            # position-only no-call there, counted under its reason in dedupe.
            r.chrom38, r.pos38, r.other_chrom = c, int(p), True
            out.append(r)
            continue
        r.chrom38, r.pos38, r.minus = c, int(p), strand == "-"
        out.append(r)
    return out


def _check_build_vote(rows: list[Row]) -> None:
    """Vote the build from the rows' own positions before anything is lifted
    (HUD-132). The header's build is the vendor's word; the marker rsIDs'
    coordinates are the evidence. A file whose markers sit at GRCh38 positions
    would otherwise be lifted a second time, and its APOE rows land near 44.4
    Mb. Too few markers to decide leaves the reference-fit gate as the check."""
    from ...prs_scoring import _BUILD_MARKERS, BUILD_QUORUM, _vote_build
    chroms = {rsid: chrom for rsid, chrom, _p37, _p38 in _BUILD_MARKERS}
    positions = {r.rsid: r.pos37 for r in rows
                 if r.rsid in chroms and chroms[r.rsid] == f"chr{r.chrom37}"}
    vote = _vote_build(positions)
    if vote["build"] == "GRCh38":
        raise MalformedInput("The positions in this file are build 38, not build 37. "
                             "Download the raw data again from your provider; current files use build 37.")
    if vote["build"] == "unknown" and max(vote["votes"].values()) >= BUILD_QUORUM:
        # Enough markers voted, and the builds split: undecided is a refusal.
        raise MalformedInput("The positions in this file don't agree on a genome build, so it can't be imported.")


def _is_indel(gt: str) -> bool:
    return "D" in gt or "I" in gt


def _is_no_call(gt: str) -> bool:
    return "-" in gt or "0" in gt


# ------------------------------------------------------------------- sex --

def infer_sex(rows: list[Row]) -> Optional[str]:
    """male / female / None from the raw calls (spec §4.3)."""
    y = [r for r in rows if r.chrom37 == "Y"]
    x = [r for r in rows if r.chrom37 == "X" and not r.par and not in_par37(r.pos37)
         and not _is_no_call(r.gt) and not _is_indel(r.gt)]
    y_called = sum(1 for r in y if not _is_no_call(r.gt))
    # A single letter (23andMe's male X) is homozygous for this count.
    x_het = sum(1 for r in x if len(r.gt) == 2 and r.gt[0] != r.gt[1])
    if y and y_called / len(y) >= 0.5 and (not x or x_het / len(x) < 0.01):
        return "male"
    if x and (not y or y_called / len(y) < 0.5):
        return "female"
    return None


def _haploid(r: Row, sex: Optional[str]) -> bool:
    if r.chrom37 in ("MT", "Y"):
        return True
    if r.chrom37 == "X" and sex == "male" and not r.par and not in_par37(r.pos37):
        return True
    return False


# ---------------------------------------------------------------- orient --

def _hom_complement(r: Row, R: Optional[str], sex: Optional[str]) -> bool:
    """A homozygous (or haploid) call of the reference base's complement:
    on an A/T or C/G SNP that is a plain hom-alt on the + strand; anywhere
    else it is a strand error. Only a known allele set can tell (§11 G5)."""
    if not R or R not in ACGT or _is_no_call(r.gt) or _is_indel(r.gt):
        return False
    letters = [COMPLEMENT.get(a, a) for a in r.gt] if r.minus else list(r.gt)
    if any(a not in ACGT for a in letters) or len(set(letters)) != 1:
        return False
    if len(letters) == 1 and not _haploid(r, sex):
        return False
    return COMPLEMENT[letters[0]] == R


def orient(r: Row, ref: Optional[str], sex: Optional[str], known: Optional[frozenset] = None) -> Call:
    """§4.3, row by row. Never flips strand. `known` is the site's allele
    set from a curated source (ClinVar, PharmCAT, PRS panels), when there is
    one: a homozygous call of the reference's complement is a hom-alt at an
    A/T or C/G SNP, trusted on the declared + strand, only when the known
    set is exactly {R, complement(R)} — a third allele (T/A/C) means the
    call could be a strand error at a multiallelic site (§11 G5)."""
    def nocall(reason: str, ref_base: str = "N") -> Call:
        return Call(r.line, r.rsid, r.chrom38, r.pos38, ref_base, ".", "./.", "missing", reason=reason)

    gt = r.gt
    letters = list(gt)
    if r.minus:
        # A minus-strand chain block: the GRCh38 + strand is the complement.
        letters = [COMPLEMENT.get(a, a) for a in letters]
    R = (ref or "N").upper()
    if R not in ACGT:
        return nocall("non_acgt")
    if _is_no_call(gt):
        return nocall("no_call", R)
    if any(a not in ACGT for a in letters):
        return nocall("non_acgt", R)

    haploid = _haploid(r, sex)
    if haploid:
        if len(letters) == 2 and letters[0] != letters[1]:
            return nocall("heterozygous_haploid", R)
        a = letters[0]
        if a == R:
            return Call(r.line, r.rsid, r.chrom38, r.pos38, R, ".", "0", "homozygous_ref")
        if COMPLEMENT[a] == R:
            if known is not None and known == {a, R}:
                return Call(r.line, r.rsid, r.chrom38, r.pos38, R, a, "1", "hemizygous",
                            strand_ambiguous=True)
            return nocall("strand_mismatch", R)
        return Call(r.line, r.rsid, r.chrom38, r.pos38, R, a, "1", "hemizygous",
                    strand_ambiguous={a, R} in ({"A", "T"}, {"C", "G"}))
    if len(letters) == 1:
        # A single letter where two are expected (autosome, female X).
        return nocall("no_call", R)

    a1, a2 = letters
    ambiguous = {a1, a2, R} in ({"A", "T"}, {"C", "G"})
    if a1 == R and a2 == R:
        return Call(r.line, r.rsid, r.chrom38, r.pos38, R, ".", "0/0", "homozygous_ref")
    if a1 == R or a2 == R:
        alt = a2 if a1 == R else a1
        return Call(r.line, r.rsid, r.chrom38, r.pos38, R, alt, "0/1", "heterozygous",
                    strand_ambiguous=ambiguous)
    # Neither allele is the reference. A call that would fit only after
    # complementing (hom C where R is G; het T/G where R is A) is reported on
    # the other strand or is wrong — a no-call either way, never flipped —
    # unless the site is a known A/T or C/G SNP and the call is homozygous
    # for the other allele: then the + strand call is simply hom-alt.
    if a1 == a2 and COMPLEMENT[a1] == R and known is not None and known == {a1, R}:
        return Call(r.line, r.rsid, r.chrom38, r.pos38, R, a1, "1/1", "homozygous_alt",
                    strand_ambiguous=True)
    if COMPLEMENT[a1] == R or COMPLEMENT[a2] == R:
        return nocall("strand_mismatch", R)
    if a1 == a2:
        return Call(r.line, r.rsid, r.chrom38, r.pos38, R, a1, "1/1", "homozygous_alt",
                    strand_ambiguous=ambiguous)
    # Heterozygous, two different non-reference alleles: v1 has no dbSNP
    # allele set to keep it as 1/2 (spec §10).
    return nocall("nonref_het", R)


def _probe_call(r: Row) -> Call:
    """A row at a curated indel probe: a D/I call, or a no-call at the
    mapped position. Stored under the map's dbSNP id (§11 G1)."""
    p = r.probe_hit
    gt = indel_map.call(r.gt)
    if gt is None:
        return Call(r.line, p.rsid, p.chrom38, p.pos38, p.ref, ".", "./.", "missing", reason="no_call")
    return Call(r.line, p.rsid, p.chrom38, p.pos38, p.ref, p.alt, gt[0], gt[1])


def _bases(reference, loci, deadline: _Deadline) -> dict:
    """reference.bases under the parse deadline, when the provider takes one."""
    try:
        takes_timeout = "timeout" in inspect.signature(reference.bases).parameters
    except (TypeError, ValueError):
        takes_timeout = False
    deadline.check()
    if takes_timeout:
        return reference.bases(loci, timeout=max(1.0, deadline.remaining()))
    return reference.bases(loci)


def _known_alleles(provider, loci, deadline: _Deadline) -> dict:
    """provider.alleles under the parse deadline: passed as its timeout when
    it takes one (the DB lookup checks it per query), and checked after."""
    if provider is None or not loci:
        return {}
    deadline.check()
    try:
        takes_timeout = "timeout" in inspect.signature(provider.alleles).parameters
    except (TypeError, ValueError):
        takes_timeout = False
    try:
        got = (provider.alleles(loci, timeout=max(0.0, deadline.remaining())) if takes_timeout
               else provider.alleles(loci)) or {}
    except TimeoutError:
        raise TooLarge("The file took too long to process.") from None
    deadline.check()
    return {k: frozenset(a.upper() for a in v) for k, v in got.items()}


# ---------------------------------------------------------------- dedupe --

def _prefer_rsid(group: list[Call]) -> Optional[str]:
    ids = sorted({c.rsid for c in group if c.rsid})
    return ids[0] if ids else None


def _chrom_order(c: str) -> tuple:
    name = c[3:] if c.startswith("chr") else c
    if name.isdigit():
        return (0, int(name))
    return (1, {"X": 23, "Y": 24, "M": 25}.get(name, 26))


# ----------------------------------------------------------------- parse --

def parse(path: Path, ctx: ImportContext) -> ParseResult:
    path = Path(path)
    liftover = ctx.providers.get("liftover")
    reference = ctx.providers.get("reference")
    known_provider = ctx.providers.get("alleles")      # optional (§11 G5)
    if liftover is None or reference is None:
        raise RuntimeError("genome_array.parse needs ctx.providers['liftover'] and ['reference']")

    deadline = _Deadline()
    summary = ImportSummary()
    with path.open("rb") as f:
        container = container_of(f.read(4))
    header, rows, invalid = _read(path, summary)
    if summary.parsed == 0:
        raise MalformedInput("The file has no genotype rows.")
    if invalid > MAX_INVALID_FRACTION * summary.parsed:
        raise MalformedInput(f"{invalid:,} of {summary.parsed:,} rows are not valid genotype rows "
                             f"(more than {MAX_INVALID_FRACTION:.0%}).")

    chip = header.chip
    if header.vendor == F.FORMAT_23ANDME:
        chip = F.infer_23andme_chip(summary.parsed)

    _check_build_vote(rows)
    sex = infer_sex(rows)
    lifted = _lift(rows, liftover, summary, header.vendor, chip, deadline)
    del rows                                   # each stage releases the last (S4)

    snv_loci = [(r.chrom38, r.pos38) for r in lifted if r.probe_hit is None and not _is_indel(r.gt)]
    bases = _bases(reference, snv_loci, deadline)
    del snv_loci
    candidates = [(r.chrom38, r.pos38) for r in lifted if r.probe_hit is None and not _is_indel(r.gt)
                  and not r.other_chrom and _hom_complement(r, bases.get((r.chrom38, r.pos38)), sex)]
    known = _known_alleles(known_provider, candidates, deadline)
    del candidates

    calls: list[Call] = []
    fit_total = fit_ok = mt_total = mt_ok = 0
    for i, r in enumerate(lifted):
        if not i % 50_000:
            deadline.check()
        if r.probe_hit is not None:
            calls.append(_probe_call(r))
            continue
        if _is_indel(r.gt):
            summary.skip("indel_unresolved")
            continue
        key = (r.chrom38, r.pos38)
        R = bases.get(key)
        if r.other_chrom:
            # Never a genotype, never in the gates: the call was made against
            # another chromosome's sequence.
            ref_base = (R or "N").upper()
            calls.append(Call(r.line, r.rsid, r.chrom38, r.pos38, ref_base if ref_base in ACGT else "N",
                              ".", "./.", "missing", reason="liftover_other_chrom"))
            continue
        k = known.get(key)
        c = orient(r, R, sex, k)
        calls.append(c)
        if c.called and c.strand_ambiguous and k is not None and c.zygosity in ("homozygous_alt", "hemizygous") \
                and _hom_complement(r, R, sex):
            # A confirmed A/T or C/G hom-alt: on neither side of the strand
            # gates, which exist to catch complemented files (§11 G5).
            continue
        # Gate bookkeeping at diploid, non-ambiguous SNV calls.
        if R and len(r.gt) == 2 and not _is_no_call(r.gt) and r.chrom37 not in ("MT", "Y"):
            letters = [COMPLEMENT.get(a, a) for a in r.gt] if r.minus else list(r.gt)
            # Ambiguous only when the call itself is A/T or C/G: a homozygous
            # call of the reference's complement is a strand mismatch, not
            # an ambiguous site.
            if all(a in ACGT for a in letters) and set(letters) not in ({"A", "T"}, {"C", "G"}):
                fit_total += 1
                if R in letters or (letters[0] == letters[1] and COMPLEMENT[letters[0]] != R):
                    fit_ok += 1
        if r.chrom37 == "MT" and R and not _is_no_call(r.gt) and all(a in ACGT for a in r.gt) \
                and len(set(r.gt)) == 1:
            # Fits the rCRS: the reference base, or a plausible variant
            # (not the base's complement, which is a strand/reference error).
            mt_total += 1
            mt_ok += int(r.gt[0] == R or COMPLEMENT[r.gt[0]] != R)
    n_lifted = sum(1 for r in lifted if not r.other_chrom)
    del lifted, bases, known

    if fit_total >= GATE_MIN_SNVS and fit_ok < MIN_REFERENCE_FIT * fit_total:
        raise MalformedInput(f"Build/strand mismatch: {fit_total - fit_ok:,} of {fit_total:,} calls don't fit "
                             "the reference genome. The file may not be build 37.")
    if mt_total >= GATE_MIN_MT and mt_ok < MIN_MT_RCRS_FIT * mt_total:
        raise MalformedInput(f"Mitochondrial calls don't match the rCRS reference: {mt_total - mt_ok:,} of "
                             f"{mt_total:,} homozygous calls differ.")

    # What happened at the positions hidden with APOE, counted apart: the
    # source row's tallies of classification leave it out (HUD-109).
    hidden_summary = ImportSummary()
    calls, conflicts = dedupe(calls, summary, hidden_summary)
    deadline.check()
    if summary.parsed >= GATE_MIN_ROWS and conflicts > MAX_CONFLICT_FRACTION * summary.parsed:
        raise MalformedInput(f"{conflicts:,} positions have conflicting calls (more than "
                             f"{MAX_CONFLICT_FRACTION:.1%} of rows).")

    apoe_withheld = header.vendor == F.FORMAT_ANCESTRY and _withhold_ancestry_apoe(calls, summary)

    n_called = sum(1 for c in calls if c.called)
    if not n_called:
        raise MalformedInput("The file has no usable genotype calls.")
    summary.stored = n_called
    # Position-only rows are stored but were not assayed at their position.
    assayed = [c for c in calls if c.reason not in POSITION_ONLY_REASONS]
    n_position_only = len(calls) - len(assayed)
    chromosomes = sorted({c.chrom for c in assayed}, key=_chrom_order)
    n_sites = len(assayed)
    # Every tally that depends on how a call was classified — and so on the
    # alleles — is over the calls outside the hidden positions (HUD-109):
    # an ε4 proxy at an A/T site is palindromic as het/hom-alt, a no-call
    # as an unconfirmed hom-alt, nothing as hom-ref. Site-decided counts
    # (rows, lifted, duplicate, position-only, sites assayed) stay whole.
    visible_assayed = [c for c in assayed if not _at_hidden([c])]
    vis_called = sum(1 for c in calls if c.called and not _at_hidden([c]))
    vis_palindromic = sum(1 for c in calls if c.called and c.strand_ambiguous and not _at_hidden([c]))
    n_visible_sites = len(visible_assayed)
    del assayed, visible_assayed

    if chip is None:
        summary.warnings.append("chip version not determined")

    user_id = ctx.user_id
    records = []
    # Consume the calls as the records are built, so the two lists are never
    # both whole (S4).
    calls.reverse()
    while calls:
        c = calls.pop()
        records.append(Record(
            table="variants", key=(c.chrom, c.pos),
            values={"user_id": user_id, "chrom": c.chrom, "pos": c.pos, "rsid": c.rsid,
                    "ref": c.ref, "alt": c.alt, "genotype": c.genotype, "zygosity": c.zygosity,
                    "assay": "array", "strand_ambiguous": bool(c.strand_ambiguous),
                    "no_call_reason": c.reason},
            source_line=c.line))
    del calls

    all_skipped = dict(summary.skipped)
    unlifted = sum(all_skipped.get(k, 0) for k in ("liftover_unmapped", "liftover_multimap",
                                                   "liftover_other_chrom", "liftover_alt_contig"))
    # Allele-decided skip reasons lose what happened at hidden positions
    # (and apoe_withheld, which only ever happens there); site-decided ones
    # stay. A reason that comes to zero is dropped, as if never counted.
    hid = dict(hidden_summary.skipped)
    hid["apoe_withheld"] = all_skipped.get("apoe_withheld", 0)
    skipped = {}
    for k, v in all_skipped.items():
        n = v if k in SITE_DECIDED_REASONS else v - hid.get(k, 0)
        if n > 0:
            skipped[k] = n
    counts = {
        "rows": summary.parsed,
        "called": vis_called,
        "no_call": n_visible_sites - vis_called,
        "lifted": n_lifted,
        "unlifted": unlifted,
        "ref_mismatch": skipped.get("nonref_het", 0) + skipped.get("non_acgt", 0),
        "strand_flipped": skipped.get("strand_mismatch", 0),
        "palindromic": vis_palindromic,
        "indel_unresolved": skipped.get("indel_unresolved", 0),
        "duplicate": skipped.get("duplicate", 0),
        "conflicts": conflicts - getattr(hidden_summary, "conflicts", 0),
        "position_only": n_position_only,
        # Assayed sites at positions hidden with APOE: a property of the
        # chip, not the alleles. called + no_call + hidden_sites = sites_assayed.
        "hidden_sites": n_sites - n_visible_sites,
        "skipped": skipped,
    }
    coverage = {
        "sites_assayed": n_sites,
        "sites_called": vis_called,
        "call_rate": round(vis_called / n_visible_sites, 5) if n_visible_sites else None,
        "chromosomes": chromosomes,
    }
    if apoe_withheld:
        coverage["apoe_withheld"] = True
    summary.detected = {
        "format": header.vendor, "vendor": header.vendor, "chip": chip, "build": "GRCh37",
        "build_out": "GRCh38", "container": container, "encoding": "utf-8", "sex": sex,
    }
    records.append(Record(
        table="genome_sources", key=("array",),
        values={"user_id": user_id, "kind": "array", "vendor": header.vendor, "chip": chip,
                "build_in": "GRCh37", "build_out": "GRCh38", "file_sha256": sha256_file(path),
                "counts": counts, "coverage": coverage, "sex_inferred": sex, "is_primary": True},
        source_line=1))      # the file as a whole; line 1 is its header
    if not summary.reconciles():
        raise AssertionError("genome_array.parse lost rows: parsed != stored + skipped")
    return ParseResult(records=records, summary=summary)


def _withhold_ancestry_apoe(calls: list[Call], summary: ImportSummary) -> bool:
    """An ε4-negative APOE result from an AncestryDNA file is not reported
    until the chip's APOE probes are verified (spec §4.6, §10), and the two
    site genotypes *are* that result (T/T + C/C is ε3/ε3). So when rs429358
    is called without its C allele, neither site's genotype is stored: both
    become `./.` rows under `apoe_withheld`, and the source records
    `coverage.apoe_withheld`. Nothing downstream — site lookups, variant
    pages, search, SQL — can then give the genotype out (review, G3
    follow-up). An ε4 call (rs429358 carries C) is stored as usual."""
    by = {(c.chrom, c.pos): c for c in calls if (c.chrom, c.pos) in (APOE_RS429358, APOE_RS7412)}
    first = by.get(APOE_RS429358)
    if first is None or not first.called or "C" in (first.alleles() or ()):
        return False
    for key in (APOE_RS429358, APOE_RS7412):
        c = by.get(key)
        if c is not None and c.called:
            c.alt, c.genotype, c.zygosity, c.strand_ambiguous = ".", "./.", "missing", False
            c.reason = "apoe_withheld"
            summary.skip("apoe_withheld")
    return True


# Skip reasons decided by the chip and the file's layout, not the alleles.
SITE_DECIDED_REASONS = frozenset({"duplicate", "invalid_row", "par_out_of_range", "indel_unresolved",
                                  "liftover_unmapped", "liftover_multimap", "liftover_alt_contig",
                                  "liftover_other_chrom"})


def _at_hidden(group: list[Call]) -> bool:
    """A position hidden with APOE (HUD-109): its calls' classification is
    left out of every count the source row stores."""
    from ...disclosure import is_apoe_site
    return any(is_apoe_site(c.chrom, c.pos, c.rsid, c.ref) for c in group)


def dedupe(calls: list[Call], summary: ImportSummary,
           hidden: Optional[ImportSummary] = None) -> tuple[list[Call], int]:
    """One call per GRCh38 position, with every row counted exactly once:
    a lone no-call under its own reason, merged rows under `duplicate` or
    `discordant_probes`. A position-only row (`liftover_other_chrom`) is
    counted under its own reason and gives way to any other probe at its
    position: it is never a `duplicate` or a conflict. Returns (calls,
    discordant positions)."""
    # Sort in place and walk runs of one position: no per-position dict of
    # lists, which for 2M rows costs more than the calls themselves (S4).
    # The sort is stable, so a run keeps file order.
    order = {}
    calls.sort(key=lambda c: (order.get(c.chrom) or order.setdefault(c.chrom, _chrom_order(c.chrom)), c.pos))
    out: list[Call] = []
    conflicts = 0
    for _key, run in groupby(calls, key=lambda c: (c.chrom, c.pos)):
        group = list(run)
        mirror = hidden if (hidden is not None and _at_hidden(group)) else None

        def skip(reason: str, n: int = 1) -> None:
            summary.skip(reason, n)
            if mirror is not None:
                mirror.skip(reason, n)
        moved = [c for c in group if c.reason in POSITION_ONLY_REASONS]
        if moved:
            for c in moved:
                skip(c.reason)
            group = [c for c in group if c.reason not in POSITION_ONLY_REASONS]
            if not group:
                keep = min(moved, key=lambda c: c.line)
                if keep.rsid is None:
                    keep.rsid = _prefer_rsid(moved)
                out.append(keep)
                continue
        if len(group) == 1:
            if not group[0].called:
                skip(group[0].reason)
            out.append(group[0])
            continue
        called = [c for c in group if c.called]
        if len({c.alleles() for c in called}) > 1:
            # Agreeing probes collapse; disagreeing ones are a no-call (§4.3).
            conflicts += 1
            if mirror is not None:
                mirror.conflicts = getattr(mirror, "conflicts", 0) + 1
            skip("discordant_probes", len(group))
            first = min(group, key=lambda c: c.line)
            ref = next((c.ref for c in group if c.ref != "N"), "N")
            out.append(Call(first.line, _prefer_rsid(group), first.chrom, first.pos, ref, ".", "./.",
                            "missing", reason="discordant_probes"))
            continue
        if called:
            keep = sorted(called, key=lambda c: (c.rsid is None, c.line))[0]
            skip("duplicate", len(group) - 1)
        else:
            # Every probe a no-call: one ./. row, under the first row's reason.
            keep = sorted(group, key=lambda c: (c.rsid is None, c.line))[0]
            skip(keep.reason)
            skip("duplicate", len(group) - 1)
        if keep.rsid is None:
            keep.rsid = _prefer_rsid(group)
        out.append(keep)
    return out, conflicts
