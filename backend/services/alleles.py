"""Binding an association to the alleles a person actually carries.

The genome stores a call as `0/1` against `ref`/`alt`. Every annotation
source names alleles or genotypes in letters, on a strand of its own
choosing: the GWAS Catalog gives a risk allele (`rs123-A`), SNPedia writes
genotypes like `(C;T)` on the page's declared orientation, PharmGKB writes
`CT`. Matching on rsID alone, as the app did, cannot tell which of the
person's two alleles an effect belongs to, and a source on the other
strand looks like a mismatch — or worse, at an A/T or C/G site, like a
match for the wrong allele.

So: turn the call into letters, then say how the source's letters fit —
on the forward strand, only after complementing, ambiguously (both fit,
which happens exactly at a biallelic A/T or C/G site), or not at all.
Consumers count carried copies only when the fit is unambiguous, keep the
ambiguous ones with a flag, and drop the rest.

Two edges the first version got wrong. A site with three alleles, or an
allele that is its own reverse complement, is not strand-ambiguous: the
forward read is the only one consistent with the site, so it is reported
forward. And a haploid call — a man's chrX, chrY, the mitochondrion — is
one letter, which the sources still write as a two-letter genotype
(`(T;T)` for a hemizygous T); a single call matches such a genotype when
both letters are that call, and counts as one copy.

A third (HUD-323): a site where the person carries two different ALTs is
stored as one row per ALT, the way `bcftools norm -m -` splits it, and in
each row the other ALT reads as `0`. A `1/0` there does not mean one copy
of the reference. `merge_site` rebuilds the person's call from every row
at the position before any letters are read; a consumer that reads one
row on its own credits a reference allele the person does not carry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

# An allele at the site that cannot be written in this row's frame: a
# deletion seen from the SNV that shares its first base, say. It is not
# the reference and it matches no source letter (VCF uses `*` the same way).
OTHER = "*"

_COMP = str.maketrans("ACGTacgt", "TGCAtgca")
_GENO_RE = re.compile(r"\(?\s*([ACGTIDN\-]+)\s*[;/|]\s*([ACGTIDN\-]+)\s*\)?$", re.I)


def complement(seq: str) -> str:
    return seq.translate(_COMP)[::-1] if len(seq) > 1 else seq.translate(_COMP)


def letter_alleles(genotype: Optional[str], ref: Optional[str], alt: Optional[str]) -> Optional[tuple[str, ...]]:
    """`0/1` + ref/alt → the letters called. None when uncalled or unmappable.

    Handles the multi-allelic `alt` the old VCF loader wrote (`A,G`) and
    haploid calls. Phased separators are accepted, order is not kept."""
    if not genotype or not ref:
        return None
    alts = (alt or "").split(",")
    out = []
    for token in re.split(r"[/|]", genotype.strip()):
        if token in ("", "."):
            return None
        try:
            idx = int(token)
        except ValueError:
            return None
        if idx == 0:
            out.append(ref.upper())
        elif 1 <= idx <= len(alts) and alts[idx - 1]:
            out.append(alts[idx - 1].upper())
        else:
            return None
    return tuple(out)


@dataclass(frozen=True)
class Fit:
    strand: str            # forward | complement | ambiguous | none
    alleles: tuple[str, ...]  # the source's letters as they read on the forward strand

    @property
    def usable(self) -> bool:
        return self.strand in ("forward", "complement", "ambiguous")


def site_alleles(ref: str, alt: Optional[str]) -> set[str]:
    """The site's alleles as letters. OTHER is left out: it stands for an
    allele that has no spelling here, so nothing can fit it."""
    return {ref.upper(), *[x.upper() for x in (alt or "").split(",") if x and x != OTHER]}


# ------------------------------------------------- split multi-allelic sites --

Row = tuple  # (ref, alt, genotype) as the variants table stores them


def _gt_tokens(genotype: Optional[str]) -> Optional[list[int]]:
    if not genotype:
        return None
    out = []
    for token in re.split(r"[/|]", genotype.strip()):
        if token in ("", "."):
            return None
        try:
            out.append(int(token))
        except ValueError:
            return None
    return out


def _no_alt(alt: Optional[str]) -> bool:
    return not alt or alt.strip() in (".", "")


def _pure_indel(ref: str, alt: str) -> bool:
    """A padded insertion or deletion: the first base shared, the shorter
    allele a prefix of the longer (`A>AT`, `AT>A`). At its own position
    the anchor base is the reference."""
    r, a = (ref or "").upper(), (alt or "").upper()
    if not r or not a or len(r) == len(a) or r[0] != a[0]:
        return False
    short, long_ = sorted((r, a), key=len)
    return long_.startswith(short)


class SiteCall(tuple):
    """A (ref, alt, genotype) call read from a split site. `merged` says
    it was rebuilt from more than one row, which the strand fit treats
    more cautiously (`fit_allele`)."""
    merged: bool = False

    def __new__(cls, items, merged: bool = False):
        obj = super().__new__(cls, items)
        obj.merged = merged
        return obj


def merge_site(rows: Sequence[Row], frame: int = 0, indel_anchor_as_ref: bool = True) -> Optional[Row]:
    """Every row the person has at one position → one call, as
    (ref, alt, genotype), written in the frame of `rows[frame]`.

    A splitter writes one biallelic row per ALT and reads the other ALT
    as `0`, so `A>G 1/0` + `A>C 0/1` is the call G/C, not A/G. The rows
    are put on one reference first, the longest REF (the splitter trims a
    shared suffix: `AT>GT` becomes `A>G`), which is the record before it
    was split. Then the carried alleles are written back in the frame of
    the row asked about:

      * in an SNV row's frame, another row's padded pure indel (`AT>A`,
        `A>AT`) has the reference base at this position, so it is written
        as the reference: `AT>A,GT 1/2` read from `A>G` is A/G
        (`indel_anchor_as_ref=False` keeps the indel as its own allele,
        which is what a VCF record needs);
      * an allele that cannot be spelled there otherwise — a complex
        allele (`AT>G`) seen from the SNV, a spanning deletion (`*`) — is
        OTHER, which matches nothing and is never the reference.

    The reference is also credited for the copies no row accounts for.
    Only ALTs the person carries are kept in `alt`: one with no copy is
    not part of the call. `alt` comes back comma-joined, the row's own
    ALT first when it is carried, so `letter_alleles` and the fit
    functions read it as they are; the genotype keeps `|` and the slot
    order when every row is phased, and is sorted `/` otherwise. A single
    row comes back unchanged.

    None when the rows cannot be one call: a no-call in any of them,
    ploidies that differ, REFs that are not one reference, the same ALT
    with two different genotypes, more ALT copies than the ploidy, two
    phased rows claiming one haplotype, or a reference call with no ALT
    (a chip's `0/0`, ALT `.`) beside a row that carries one."""
    if not rows:
        return None
    if len(rows) == 1:
        return rows[frame]
    refs = [(r[0] or "").upper() for r in rows]
    long_ref = max(refs, key=len)
    if not long_ref or any(not r or not long_ref.startswith(r) for r in refs):
        return None
    phased = all("|" in (r[2] or "") for r in rows)
    ploidy: Optional[int] = None
    entries: list[tuple[str, bool, list[int]]] = []   # (allele on the long REF, pure indel, tokens)
    named: dict[str, list[int]] = {}
    no_alt_row = False
    for (_, alt, gt), ref in zip(rows, refs):
        toks = _gt_tokens(gt)
        if toks is None or any(t not in (0, 1) for t in toks):
            return None
        if ploidy is None:
            ploidy = len(toks)
        elif len(toks) != ploidy:
            return None
        if _no_alt(alt):
            if any(toks):
                return None
            no_alt_row = True
            continue
        a = alt.strip().upper()
        if "," in a:
            return None
        common = OTHER if a == OTHER else a + long_ref[len(ref):]
        if common in named:
            if (named[common] if phased else sorted(named[common])) != (toks if phased else sorted(toks)):
                return None
            continue                 # the same record twice
        named[common] = toks
        entries.append((common, a != OTHER and _pure_indel(ref, a), toks))
    if ploidy is None:
        return None
    n_carried = sum(sum(t) for _, _, t in entries)
    if n_carried > ploidy or (no_alt_row and n_carried):
        return None

    fref = refs[frame]
    suffix = long_ref[len(fref):]
    falt = (rows[frame][1] or "").strip().upper()
    snv_frame = indel_anchor_as_ref and len(fref) == 1 and len(falt) == 1 and falt not in (".", OTHER)

    def written(x: str, indel: bool) -> Optional[str]:
        """The allele as this row writes it; None for the reference."""
        if x == OTHER:
            return OTHER
        if snv_frame and indel:
            return None
        if not suffix:
            return x
        return x[:-len(suffix)] if x.endswith(suffix) and len(x) > len(suffix) else OTHER

    own = falt + suffix if not _no_alt(falt) and falt != OTHER else None
    ordered = sorted(entries, key=lambda e: e[0] != own)          # the row's own ALT first
    alts: list[str] = []
    for x, indel, toks in ordered:
        w = written(x, indel)
        if any(toks) and w is not None and w not in alts:
            alts.append(w)

    def token(x: str, indel: bool) -> int:
        w = written(x, indel)
        return 0 if w is None else alts.index(w) + 1

    if phased:
        slots: list[Optional[int]] = [None] * ploidy
        for x, indel, toks in entries:
            for i, t in enumerate(toks):
                if t:
                    if slots[i] is not None:
                        return None
                    slots[i] = token(x, indel)
        genotype = "|".join(str(t or 0) for t in slots)
    else:
        tokens = [0] * (ploidy - n_carried) + [token(x, indel) for x, indel, toks in entries
                                               for _ in range(sum(toks))]
        genotype = "/".join(str(t) for t in sorted(tokens))
    return fref, (",".join(alts) or "."), genotype


def frame_order(rows: Sequence[Row]) -> list[int]:
    """The rows of a split site, best first, for when one row has to stand
    for the site: the shortest REF, an SNV before an indel, then the
    stored order. The rsID-keyed sources are nearly all SNVs, and in an
    SNV's frame the source's single letter can be compared."""
    def key(i: int):
        ref, alt = (rows[i][0] or ""), (rows[i][1] or "")
        return (len(ref), len(alt) != len(ref), i)
    return sorted(range(len(rows)), key=key)


def preferred_frame(rows: Sequence[Row]) -> int:
    return frame_order(rows)[0]


def record_frame(rows: Sequence[Row]) -> int:
    """The row whose REF is the longest: in its frame `merge_site` gives
    the record as it was before it was split, which is what a VCF writer
    wants."""
    return max(range(len(rows)), key=lambda i: (len(rows[i][0] or ""), -i))


def strand_ambiguous(site: set[str]) -> bool:
    """Only a biallelic A/T or C/G site reads the same on both strands.
    With a third allele, or an allele that is its own reverse complement,
    the forward reading is the one consistent with the site."""
    return site in ({"A", "T"}, {"C", "G"})


def fit_allele(allele: Optional[str], ref: str, alt: str, merged: bool = False) -> Fit:
    """How one source allele relates to the site's ref/alt.

    `merged`: the call was rebuilt from a split site (`merge_site`). There
    the site's alleles are only the carried ones plus the reference, so a
    letter whose complement is also a site allele is ambiguous whatever
    the number of alleles (HUD-323 review)."""
    if not allele:
        return Fit("none", ())
    a = allele.upper()
    site = site_alleles(ref, alt)
    fwd = a in site
    comp = complement(a) in site
    if fwd and comp and (merged or strand_ambiguous(site)):
        return Fit("ambiguous", (a,))
    if fwd:
        return Fit("forward", (a,))
    if comp:
        return Fit("complement", (complement(a),))
    return Fit("none", ())


def fit_genotype(genotype_text: Optional[str], ref: str, alt: str,
                 orientation: Optional[str] = None, merged: bool = False) -> Fit:
    """How a source genotype like `(C;T)` or `CT` relates to the site.

    With a declared `orientation` ("minus" means the letters are on the
    reverse strand) the letters are complemented first and the fit is
    then forward or none — no guessing. Without one, both strands are
    tried, and a site where both fit is reported ambiguous; at a `merged`
    site, whenever both fit (see `fit_allele`)."""
    if not genotype_text:
        return Fit("none", ())
    m = _GENO_RE.match(genotype_text.strip())
    if m:
        letters = (m.group(1).upper(), m.group(2).upper())
    elif re.fullmatch(r"[ACGT]{2}", genotype_text.strip(), re.I):
        letters = (genotype_text[0].upper(), genotype_text[1].upper())
    else:
        return Fit("none", ())
    if any(l in ("I", "D", "-", "N") for l in letters):
        # SNPedia's insertion/deletion shorthand; not resolvable to a base.
        return Fit("none", ())
    site = site_alleles(ref, alt)
    if orientation:
        if orientation.lower() == "minus":
            letters = tuple(complement(l) for l in letters)
        return Fit("forward", letters) if set(letters) <= site else Fit("none", ())
    fwd = set(letters) <= site
    comp_letters = tuple(complement(l) for l in letters)
    comp = set(comp_letters) <= site
    if fwd and comp and (merged or strand_ambiguous(site)):
        return Fit("ambiguous", letters)
    if fwd:
        return Fit("forward", letters)
    if comp:
        return Fit("complement", comp_letters)
    return Fit("none", ())


def carries(user: Optional[tuple[str, ...]], source_letters: tuple[str, ...]) -> Optional[int]:
    """Copies of a single source allele the person carries, or for a
    genotype, 1 if it is exactly theirs (unordered) else 0. None when
    the person's call is unknown.

    A haploid call (one letter) matches a two-letter source genotype
    when both of its letters are that call: the sources write a
    hemizygous T as `(T;T)`."""
    if user is None:
        return None
    if len(source_letters) == 1:
        return sum(1 for a in user if a == source_letters[0])
    if len(user) == 1 and len(source_letters) == 2:
        return 1 if source_letters[0] == source_letters[1] == user[0] else 0
    return 1 if sorted(user) == sorted(source_letters) else 0


def genotype_string(user: Optional[tuple[str, ...]], orientation: Optional[str] = None,
                    diploid: bool = False) -> Optional[str]:
    """The person's call written the way a source writes it: `(C;T)`,
    complemented when the source's orientation is minus. A haploid call
    is `(T)`; with `diploid=True` it is doubled to `(T;T)`, which is how
    SNPedia and PharmGKB name the page or row for a hemizygous call."""
    if not user:
        return None
    letters = tuple(complement(a) if (orientation or "").lower() == "minus" else a for a in user)
    if diploid and len(letters) == 1:
        letters = letters * 2
    return "(" + ";".join(sorted(letters)) + ")"
