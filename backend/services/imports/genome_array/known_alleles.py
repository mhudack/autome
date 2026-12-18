"""Known allele sets for the strand rule at A/T and C/G SNPs (review G5).

A homozygous chip call of the GRCh38 base's complement (AA where R is T) is
either a hom-alt at an A/T SNP, reported on the + strand as the vendors
promise, or a strand error. Only the site's known alleles tell them apart,
and v1 has no dbSNP. So the parse asks this provider about those few sites
— and only those — and trusts the + strand only where the curated sources together say the
site's alleles are exactly R and its complement (a third allele, e.g.
T/A/C, leaves it a strand mismatch):

  * ClinVar's SNVs (`clinvar_annotations`, GRCh38, chr-prefixed);
  * the PharmCAT positions file, when it is on the volume;
  * the PRS panels' alleles (`prs_panel_alleles`, HUD-71 §1): the union
    over every selected score's harmonized file, palindromic positions only.

The sources are unioned and none outranks another: each can only add
alleles, so any one of them naming a third allele vetoes the call. PRS is
never asked about the APOE region (chr19:44.8–45.0 Mb, §1.5): region-led
scores are hidden with APOE, so their files must not decide a genotype
there. A site no source knows stays a strand mismatch (a no-call), which is
the conservative answer, and a source that fails contributes nothing.

The parse stays pure: this object is built by the worker and arrives as
`ctx.providers["alleles"]`; tests pass their own.
"""

from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path
from typing import Callable, Iterable, Optional

ACGT = frozenset("ACGT")
Log = Callable[[str], None]


class KnownAlleles:
    def __init__(self, pharmcat_positions: Optional[Path] = None, connect: Optional[Callable] = None,
                 log: Log = print, prs_table: Optional[Path] = None, prs_from_db: bool = True):
        """`prs_table`: a panel-alleles TSV read instead of the database
        table (the fixtures' slice). `prs_from_db`: query prs_panel_alleles
        through `connect` (production)."""
        self._log = log
        self._connect = connect
        self._prs_from_db = prs_from_db and prs_table is None
        self._prs_file = None
        if prs_table is not None:
            from ...panel_alleles import read_table
            try:
                self._prs_file = read_table(prs_table)
            except Exception as e:  # noqa: BLE001
                log(f"known alleles: PRS panel table unreadable ({type(e).__name__})")
        self._pharmcat = None
        if pharmcat_positions and Path(pharmcat_positions).exists():
            try:
                from pipeline.pgx_export import read_positions
                self._pharmcat = read_positions(pharmcat_positions)
            except Exception as e:  # noqa: BLE001 — a missing source only means fewer confirmations
                log(f"known alleles: PharmCAT positions unreadable ({type(e).__name__})")

    def alleles(self, loci: Iterable[tuple[str, int]], timeout: Optional[float] = None
                ) -> dict[tuple[str, int], set]:
        """`timeout`: the parse's remaining seconds. Checked before every
        query and enforced inside each one by statement_timeout; running out
        raises TimeoutError (the parse turns it into TooLarge)."""
        end = time.monotonic() + timeout if timeout is not None else None
        loci = sorted(set((c, int(p)) for c, p in loci))
        out: dict[tuple[str, int], set] = defaultdict(set)
        if not loci:
            return {}
        if self._pharmcat:
            for k in loci:
                e = self._pharmcat.get(k)
                if e:
                    out[k].update(a for a in {e.get("ref"), *e.get("alts", ())} if a in ACGT)
        prs_loci = prs_eligible(loci)
        if self._prs_file is not None:
            for k in prs_loci:
                a = self._prs_file.get(k)
                if a:
                    out[k].update(x for x in a if x in ACGT)
        if self._connect is not None:
            by_chrom: dict[str, list[int]] = defaultdict(list)
            for c, p in loci:
                by_chrom[c].append(p)
            prs_by_chrom: dict[str, list[int]] = defaultdict(list)
            for c, p in prs_loci:
                prs_by_chrom[c].append(p)
            try:
                with self._connect() as conn:
                    try:
                        self._clinvar(conn, by_chrom, out, end)
                        if self._prs_from_db and prs_by_chrom:
                            self._prs(conn, prs_by_chrom, out, end)
                    finally:
                        if end is not None:
                            for sql in ("ROLLBACK", "RESET statement_timeout"):
                                try:
                                    conn.execute(sql)
                                except Exception:  # noqa: BLE001
                                    pass
            except TimeoutError:
                raise
            except Exception as e:  # noqa: BLE001
                if end is not None and time.monotonic() >= end:
                    raise TimeoutError("known-allele lookup ran past the parse deadline") from None
                self._log(f"known alleles: ClinVar lookup failed ({type(e).__name__}); "
                          "complement calls stay strand mismatches")
        return {k: v for k, v in out.items() if v}

    def _prs(self, conn, by_chrom, out, end) -> None:
        """PRS panel alleles, in their own savepoint-free try: a failure
        (the table missing on an old database) contributes nothing and
        leaves the ClinVar alleles already gathered."""
        from ...panel_alleles import available, lookup
        got: dict = defaultdict(set)
        try:
            if not available(conn):
                # Not loaded yet (or an old file's build): the old, safe rule.
                self._log("known alleles: PRS panel alleles not loaded; ClinVar and PharmCAT only")
                return
            lookup(conn, by_chrom, got, end)
        except TimeoutError:
            raise
        except Exception as e:  # noqa: BLE001
            if end is not None and time.monotonic() >= end:
                raise TimeoutError("known-allele lookup ran past the parse deadline") from None
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            self._log(f"known alleles: PRS panel lookup failed ({type(e).__name__}); ClinVar and PharmCAT only")
            return
        for k, v in got.items():
            out[k].update(a for a in v if a in ACGT)

    @staticmethod
    def _clinvar(conn, by_chrom, out, end) -> None:
        for chrom, positions in by_chrom.items():
            for i in range(0, len(positions), 500):
                chunk = positions[i:i + 500]
                if end is not None:
                    left = end - time.monotonic()
                    if left <= 0:
                        raise TimeoutError("known-allele lookup ran past the parse deadline")
                    conn.execute(f"SET statement_timeout = {max(1, int(left * 1000))}")
                marks = ", ".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT chrom, pos, ref, alt FROM clinvar_annotations "
                    f"WHERE chrom = ? AND pos IN ({marks}) AND length(ref) = 1 AND length(alt) = 1",
                    (chrom, *chunk)).fetchall()
                for r in rows:
                    k = (r["chrom"], int(r["pos"]))
                    out[k].update(a for a in (str(r["ref"]).upper(), str(r["alt"]).upper()) if a in ACGT)


def prs_eligible(loci: Iterable[tuple[str, int]]) -> list[tuple[str, int]]:
    """The loci PRS may be asked about: everything outside the APOE region."""
    from ...disclosure import in_apoe_region
    return [(c, p) for c, p in loci if not in_apoe_region(c, p)]


def production_known_alleles(log: Log = print) -> KnownAlleles:
    from ....database import get_db_context
    try:
        from pipeline.genome_tools import PHARMCAT_VERSION, TOOLS
        positions = TOOLS / f"pharmcat_positions_{PHARMCAT_VERSION}.vcf"
    except Exception:  # noqa: BLE001
        positions = None
    return KnownAlleles(pharmcat_positions=positions, connect=get_db_context, log=log)
