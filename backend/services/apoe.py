"""APOE ε-haplotype, called explicitly from its two defining sites.

rs429358 (chr19:44,908,684 on GRCh38, T>C) and rs7412 (chr19:44,908,822,
C>T) define the three common haplotypes:

    rs429358  rs7412   haplotype
       T        T        ε2
       T        C        ε3
       C        C        ε4
       C        T        ε1 (very rare)

The diplotype is a first-class stored call (`user_apoe`), not something
inferred from an insight or a SNPedia page. Each site is classified by
backend/services/site_calls.py: a variant row gives the genotype and its
depth; no row is homozygous reference only when the locus depth is on
record and at least MIN_DEPTH, otherwise the call is `not_determined` and
says which site could not be read. Whole-genome data very often has no
row at either site — most people are ε3/ε3 and both sites are then
reference — so without depth the commonest result is exactly the one
that cannot be asserted.

Phase is unknown from genotypes alone: a double heterozygote (T/C, C/T)
is ε2/ε4 or ε1/ε3, and is reported as ε2/ε4 with a note, since ε1 is
vanishingly rare.
"""

from __future__ import annotations

from typing import Any, Optional

from .site_calls import MIN_DEPTH, site_calls

SITES = {
    "rs429358": {"chrom": "chr19", "pos": 44908684, "ref": "T", "alt": "C"},
    "rs7412": {"chrom": "chr19", "pos": 44908822, "ref": "C", "alt": "T"},
}

_HAPLOTYPE = {("T", "T"): "ε2", ("T", "C"): "ε3", ("C", "C"): "ε4", ("C", "T"): "ε1"}


def _letters(call: dict[str, Any], site: dict[str, str]) -> Optional[tuple[str, str]]:
    """The two alleles at a site from its classification, or None when the
    site cannot be read (no-call, not determined)."""
    status = call.get("status")
    if status == "hom_ref":
        return site["ref"], site["ref"]
    if status != "variant":
        return None
    gt = str(call.get("genotype") or "")
    ref, alt = call.get("ref") or site["ref"], call.get("alt") or site["alt"]
    alts = [a for a in str(alt).split(",") if a]
    alleles = [ref, *alts]
    sep = "|" if "|" in gt else "/"
    parts = [p for p in gt.split(sep) if p not in ("", "False", "True")]
    try:
        idx = [int(p) for p in parts]
    except ValueError:
        return None
    if len(idx) == 1:
        idx = idx * 2
    if len(idx) != 2 or any(i >= len(alleles) for i in idx):
        return None
    letters = tuple(alleles[i].upper() for i in idx)
    if any(l not in ("T", "C") for l in letters):
        return None  # an indel or another base at the site: not an ε allele
    return letters  # type: ignore[return-value]


def diplotype_from(rs429358: tuple[str, str], rs7412: tuple[str, str]) -> tuple[str, Optional[str]]:
    """(diplotype, note) from the two genotypes' letters (unordered)."""
    a = sorted(rs429358)
    b = sorted(rs7412)
    note = None
    # Both heterozygous: phase unknown.
    if a == ["C", "T"] and b == ["C", "T"]:
        return "ε2/ε4", "rs429358 and rs7412 are both heterozygous; ε2/ε4 assumed over the very rare ε1/ε3 (phase not resolved)"
    # Otherwise one site is homozygous and the pairing is forced.
    if a[0] == a[1]:
        haps = sorted(_HAPLOTYPE[(a[0], x)] for x in b)
    else:
        haps = sorted(_HAPLOTYPE[(x, b[0])] for x in a)
    if "ε1" in haps:
        note = "carries the very rare ε1 haplotype (rs429358 C with rs7412 T); confirm by phased sequencing"
    return "/".join(haps), note


# An APOE negative from an AncestryDNA file is not shown until the chip's
# APOE probes are verified on a real Ancestry file with known APOE (there are
# reports of misreporting). An ε4 call may be shown; "no ε4" may not
# (spec §4.6, §10).
ANCESTRY_NEGATIVE_NOTE = ("APOE not determined: an ε4-negative result from an AncestryDNA "
                          "file is not reported until the chip's APOE probes are verified")
# When the negative is withheld, so are the per-site genotypes: rs429358 T/T
# with rs7412 C/C *is* ε3/ε3, so showing the sites would report the result
# the note says is not reported. Every reader (API, MCP, insights, the
# stored row) gets nulls and `genotypes_withheld: true`.
WITHHELD_BASIS = "withheld: AncestryDNA APOE probes not yet verified"


def _withhold(out: dict[str, Any]) -> dict[str, Any]:
    out["genotypes_withheld"] = True
    for site in out["sites"].values():
        site.update(status="not_determined", genotype=None, vcf_genotype=None, depth=None,
                    basis=WITHHELD_BASIS)
    return out


def call_apoe(conn, user_id) -> dict[str, Any]:
    """Classify both sites and derive the diplotype. Pure of side effects."""
    from .genome_sources import primary_source
    source = primary_source(conn, user_id) or {}
    array = source.get("kind") == "array"
    loci = [(s["chrom"], s["pos"]) for s in SITES.values()]
    calls = site_calls(conn, user_id, loci, source=source)
    out: dict[str, Any] = {"sites": {}, "diplotype": None, "status": "not_determined", "note": None,
                           "assay": "array" if array else "wgs", "genotypes_withheld": False}
    letters: dict[str, Optional[tuple[str, str]]] = {}
    for rsid, site in SITES.items():
        c = calls[(site["chrom"], site["pos"])]
        l = _letters(dict(c, ref=site["ref"], alt=site["alt"]), site)
        letters[rsid] = l
        out["sites"][rsid] = {
            "chrom": site["chrom"], "pos": site["pos"], "ref": site["ref"], "alt": site["alt"],
            "status": c["status"], "genotype": "/".join(l) if l else None,
            "vcf_genotype": c.get("genotype"), "depth": c.get("depth"), "basis": c["basis"],
        }
    if any(c.get("status") == "withheld" for c in calls.values()):
        # site_calls withholds both APOE sites on an ε4-negative Ancestry file.
        out["note"] = ANCESTRY_NEGATIVE_NOTE
        return _withhold(out)
    missing = [r for r, l in letters.items() if l is None]
    if missing and array:
        parts = []
        for r in missing:
            st = out["sites"][r]["status"]
            parts.append(f"{r} not assayed" if st == "not_assayed" else f"{r} no call")
        out["note"] = "; ".join(parts) + "; APOE not determined"
        return out
    if missing:
        reasons = "; ".join(f"{r}: {out['sites'][r]['basis']}" for r in missing)
        out["note"] = (f"APOE not determined — {reasons}. Absence of a variant is homozygous "
                       f"reference only with ≥{MIN_DEPTH} reads on record at the site.")
        return out
    dip, note = diplotype_from(letters["rs429358"], letters["rs7412"])  # type: ignore[arg-type]
    if array and source.get("vendor") == "ancestry" and "ε4" not in dip:
        out["note"] = ANCESTRY_NEGATIVE_NOTE
        return _withhold(out)
    out.update(diplotype=dip, status="called", note=note)
    if array:
        out["note"] = "; ".join(x for x in ("rs429358 and rs7412 assayed (array genotypes)", note) if x)
    return out


def withhold_if_needed(out: dict[str, Any], live: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """For a response built from the stored row plus a live call: when
    either withheld the genotypes, null every site genotype field (keeping
    the keys) and say so with `genotypes_withheld`."""
    withheld = bool(out.get("genotypes_withheld") or (live or {}).get("genotypes_withheld"))
    out["genotypes_withheld"] = withheld
    if withheld:
        out["diplotype"] = None
        out["note"] = ANCESTRY_NEGATIVE_NOTE
        out["state"] = "not_determined"
        out["summary"] = summary_text({"genotypes_withheld": True}) if "summary" in out else None
        out["sites"] = {r: {**site, **{k: None for k in ("genotype", "vcf_genotype", "depth") if k in site},
                            "status": "not_determined", "basis": WITHHELD_BASIS}
                        for r, site in (out.get("sites") or {}).items()}
    return out


def apoe_state(result: Optional[dict[str, Any]]) -> str:
    """`called`, `not_assayed` (a defining SNP is not on the chip), `no_call`
    (on the chip, no usable call), or `not_determined` (WGS without depth, or
    an AncestryDNA negative)."""
    if not result:
        return "not_determined"
    if result.get("genotypes_withheld"):
        return "not_determined"
    if result.get("status") == "called":
        return "called"
    statuses = [s.get("status") for s in (result.get("sites") or {}).values()]
    if "not_assayed" in statuses:
        return "not_assayed"
    if "no_call" in statuses:
        return "no_call"
    return "not_determined"


def store_apoe(conn, user_id, result: dict[str, Any]) -> None:
    s1, s2 = result["sites"]["rs429358"], result["sites"]["rs7412"]
    conn.execute("""
        INSERT INTO user_apoe
            (user_id, rs429358_genotype, rs429358_depth, rs429358_basis,
             rs7412_genotype, rs7412_depth, rs7412_basis, diplotype, status, note, called_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT (user_id) DO UPDATE SET
            rs429358_genotype = EXCLUDED.rs429358_genotype, rs429358_depth = EXCLUDED.rs429358_depth,
            rs429358_basis = EXCLUDED.rs429358_basis, rs7412_genotype = EXCLUDED.rs7412_genotype,
            rs7412_depth = EXCLUDED.rs7412_depth, rs7412_basis = EXCLUDED.rs7412_basis,
            diplotype = EXCLUDED.diplotype, status = EXCLUDED.status, note = EXCLUDED.note,
            called_at = CURRENT_TIMESTAMP
    """, [user_id, s1["genotype"], s1["depth"], s1["basis"], s2["genotype"], s2["depth"], s2["basis"],
          result["diplotype"], result["status"], result["note"]])
    conn.commit()


def refresh_apoe(conn, user_id) -> dict[str, Any]:
    result = call_apoe(conn, user_id)
    store_apoe(conn, user_id, result)
    return result


def load_apoe(conn, user_id) -> Optional[dict[str, Any]]:
    r = conn.execute("SELECT * FROM user_apoe WHERE user_id = ?", [user_id]).fetchone()
    if not r:
        return None
    r = dict(r)
    # The stored row has null genotypes when they were withheld; the note
    # says why. A row stored before the withholding rule is withheld here.
    withheld = (r.get("note") or "").rstrip(".") == ANCESTRY_NEGATIVE_NOTE
    out = {
        "diplotype": r["diplotype"], "status": r["status"], "note": r["note"],
        "genotypes_withheld": withheld,
        "called_at": str(r["called_at"]) if r.get("called_at") else None,
        "sites": {
            "rs429358": {"chrom": SITES["rs429358"]["chrom"], "pos": SITES["rs429358"]["pos"],
                         "genotype": r["rs429358_genotype"], "depth": r["rs429358_depth"],
                         "basis": r["rs429358_basis"]},
            "rs7412": {"chrom": SITES["rs7412"]["chrom"], "pos": SITES["rs7412"]["pos"],
                       "genotype": r["rs7412_genotype"], "depth": r["rs7412_depth"],
                       "basis": r["rs7412_basis"]},
        },
    }
    if withheld:
        out["note"] = ANCESTRY_NEGATIVE_NOTE
        for site in out["sites"].values():
            site.update(genotype=None, depth=None, basis=WITHHELD_BASIS)
    return out


def _is_array_basis(basis: Optional[str]) -> bool:
    b = basis or ""
    return "chip" in b or "assayed on" in b or b == WITHHELD_BASIS


def summary_text(apoe: Optional[dict[str, Any]]) -> str:
    """One line for a prompt: the diplotype with both sites, genotypes and
    depths, or why it is not determined."""
    if not apoe:
        return "APOE not determined: not yet called."
    if apoe.get("genotypes_withheld"):
        return ANCESTRY_NEGATIVE_NOTE + "."
    s = apoe["sites"]

    def depth(r):
        if s[r].get("depth") is not None:
            return f" depth {s[r]['depth']}"
        return "" if _is_array_basis(s[r].get("basis")) else " depth unknown"   # a chip has no depth

    sites = ", ".join(
        f"{r} ({s[r]['chrom']}:{s[r]['pos']:,}) {s[r]['genotype'] or 'no call'}{depth(r)}"
        for r in ("rs429358", "rs7412"))
    if apoe["status"] == "called":
        text = f"APOE {apoe['diplotype']} from {sites}."
        return text + (f" {apoe['note']}." if apoe.get("note") else "")
    return f"APOE not determined. {sites}. {apoe.get('note') or ''}".strip()
