"""What a `.genome` bundle's gVCF reference blocks say at the sites the
product asserts about (HUD-321).

A bundle made from a gVCF ships `callable_regions.parquet`: every
reference-confidence block of the gVCF, one row per block, contiguous along
each chromosome (1-based, inclusive). A site with no row in
`variants.parquet` is homozygous reference only if a block covering it
says so with enough evidence; this module turns the blocks into one verdict
per asserted site, for `user_locus_depth`.

The rule (geneticist, HUD-321/HUD-322, Oct 19 2026). A site is `hom_ref`
only when every base of it is covered by blocks that are all:
`hom_ref_block`, genotype 0/0 (or 0 on a haploid contig), FILTER PASS,
minimum depth >= 20 and GQ >= 20. It is `no_call` when any covering block
is a no-call block, a filtered block (LowGQ, LowDepth, ...), a PASS block
below depth 20 or GQ 20, or a non-reference record (the caller saw a
variant there and no call is on record). Anything else, a base outside
every block or a reference block with no depth, is left out: no row means
`not_determined`. A deletion's site spans its reference allele, so a
5-base ClinVar deletion needs all five bases covered.

The spec's own shape of the table (region_id, callable, minimum_depth) is
read too: `callable` with minimum depth >= 20 is hom_ref, not callable is
no_call.

`callability.parquet` is the bundle's per-site evidence for a target panel.
Its rows for sites without a carried call are read the same way; rows for
carried alternates are the calls themselves and are skipped.

Pure: no database and no network. The caller supplies the sites and writes
the rows.
"""

from __future__ import annotations

import heapq
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

SOURCE_BLOCK = "bundle:gvcf_block"
SOURCE_CALLABILITY = "bundle:callability"
SOURCES = (SOURCE_BLOCK, SOURCE_CALLABILITY)

MIN_DEPTH = 20
MIN_GQ = 20

# Severity of one block for the site it covers; a site takes the worst of
# its blocks. 0 is the only one that makes a site hom_ref, 1 leaves it
# undetermined, everything from 2 up is no_call with that reason.
OK, UNKNOWN = 0, 1
LOW_DEPTH, LOW_GQ, F_LOWGQ, F_LOWDEPTH, F_BOTH, F_OTHER, NO_CALL_BLOCK, NON_REF = range(2, 10)
REASON = {
    LOW_DEPTH: "low_depth", LOW_GQ: "low_gq", F_LOWGQ: "LowGQ", F_LOWDEPTH: "LowDepth",
    F_BOTH: "LowDepth;LowGQ", F_OTHER: "filtered", NO_CALL_BLOCK: "no_call", NON_REF: "non_ref",
}
_FILTER_CODE = {"LOWGQ": F_LOWGQ, "LOWDEPTH": F_LOWDEPTH, "LOWDEPTH;LOWGQ": F_BOTH, "LOWGQ;LOWDEPTH": F_BOTH}
_REF_GT = {"0/0", "0|0", "0"}

# A deletion longer than this is not asserted about base by base; its span
# is capped so one 50 kb ClinVar deletion can't pull a chromosome's worth
# of blocks into one site (it still needs the capped span covered).
MAX_SPAN = 1_000


@dataclass(frozen=True)
class SiteDepth:
    chrom: str
    pos: int
    depth: int
    call_status: str       # 'hom_ref' | 'no_call'
    gq: Optional[int]
    filter: str            # 'PASS' for hom_ref, else the reason
    source: str


@dataclass(frozen=True)
class CallableBlock:
    """One coalesced, disjoint reference-block interval for user_callable_blocks."""
    chrom: str
    start_pos: int
    end_pos: int
    min_depth: int
    call_status: str       # 'hom_ref' | 'no_call'
    gq: Optional[int]
    filter: str            # 'PASS' for hom_ref, else the reason
    source: str = SOURCE_BLOCK


_VALID_CHROM_RE = re.compile(r"^chr[A-Za-z0-9_.-]{1,60}\Z")
MAX_INT32 = 2_147_483_647
MAX_CALLABLE_REGION_ROWS = 250_000_000
MAX_CALLABLE_BLOCKS = 10_000_000
MAX_TABIX_CALLABLE_BLOCKS = 50_000_000
MAX_CALLABLE_CHROMS = 512
MAX_OVERLAP_BUFFER = 500_000


def _copy_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _chrom(c) -> str:
    c = str(c or "").strip()
    if not c:
        return ""
    return c if c.startswith("chr") else f"chr{c}"


def block_severity(status: Optional[str], gt: Optional[str], filt: Optional[str],
                   min_dp: Optional[int], dp: Optional[int], gq: Optional[int]) -> int:
    """One block of the real (DRAGEN-derived) shape → its severity."""
    st = (status or "").lower()
    if st == "no_call_block":
        return NO_CALL_BLOCK
    if st == "non_ref_symbolic_block" or (gt and gt not in _REF_GT and "." not in gt):
        return NON_REF
    if gt and "." in gt:
        return NO_CALL_BLOCK
    f = (filt or "").strip().upper()
    if f and f not in ("PASS", "."):
        return _FILTER_CODE.get(f, F_OTHER)
    depth = min_dp if min_dp is not None else dp
    if depth is None:
        return UNKNOWN
    if depth < MIN_DEPTH:
        return LOW_DEPTH
    if gq is None or gq < MIN_GQ:
        return LOW_GQ
    return OK


def spec_block_severity(callable_: Optional[bool], minimum_depth: Optional[int],
                        gq: Optional[int] = None) -> int:
    """One block of the spec's shape (callable, minimum_depth, and gq when
    the file has it)."""
    if callable_ is False:
        return F_OTHER
    if callable_ is None:
        return UNKNOWN
    if minimum_depth is None:
        return UNKNOWN
    if minimum_depth < MIN_DEPTH:
        return LOW_DEPTH
    if gq is not None and gq < MIN_GQ:
        return LOW_GQ
    return OK


def group_sites(sites: Iterable[tuple[str, int, int]]) -> dict:
    """{(chrom): (positions, spans)} as sorted numpy arrays, from
    (chrom, pos, span) triples. A position listed twice keeps its widest
    span."""
    import numpy as np
    by: dict[str, dict[int, int]] = {}
    for chrom, pos, span in sites:
        d = by.setdefault(_chrom(chrom), {})
        p = int(pos)
        d[p] = max(d.get(p, 1), max(1, min(int(span or 1), MAX_SPAN)))
    out = {}
    for chrom, d in by.items():
        ps = np.array(sorted(d), dtype=np.int64)
        out[chrom] = (ps, np.array([d[int(p)] for p in ps], dtype=np.int64))
    return out


class _Acc:
    """Per-chromosome running verdicts over the sites, across batches.
    `reach` is the last base of each site covered contiguously from its
    start, so coverage is the union of the blocks, not the sum of their
    lengths: a repeated or overlapping block counts once."""

    def __init__(self, pos, span):
        import numpy as np
        self.pos = pos
        self.end = pos + span - 1
        self.span = span
        n = len(pos)
        self.worst = np.full(n, -1, dtype=np.int64)
        self.reach = pos - 1
        self.mindp = np.full(n, np.iinfo(np.int64).max, dtype=np.int64)
        self.mingq = np.full(n, np.iinfo(np.int64).max, dtype=np.int64)
        self.maxspan = int(span.max()) if n else 1


def _fold(acc: _Acc, start, end, sev, depth, gq) -> None:
    """Fold one run of blocks, sorted by start, into the sites they touch.
    Blocks may overlap or repeat (the spec doesn't forbid it): `pm`, the
    running maximum of the ends, is what is searched, never `end` itself."""
    import numpy as np
    if len(start) == 0 or len(acc.pos) == 0:
        return
    pm = np.maximum.accumulate(end)
    a = int(np.searchsorted(acc.pos, start[0] - acc.maxspan + 1, "left"))
    b = int(np.searchsorted(acc.pos, pm[-1], "right"))
    if b <= a:
        return
    idx = np.arange(a, b)
    s, e = acc.pos[idx], acc.end[idx]
    lo = np.searchsorted(pm, s, "left")       # first block reaching the site
    hi = np.searchsorted(start, e, "right")   # blocks starting at/before its end
    hit = hi > lo
    if not hit.any():
        return
    idx, s, e, lo, hi = idx[hit], s[hit], e[hit], lo[hit], hi[hit]
    big = np.iinfo(np.int64).max
    # Sentinel element so a segment may end at len(blocks).
    sev_x = np.append(sev, -1)
    dp_x = np.append(depth, big)
    gq_x = np.append(gq, big)
    pairs = np.empty(2 * len(lo), dtype=np.int64)
    pairs[0::2], pairs[1::2] = lo, hi
    worst = np.maximum.reduceat(sev_x, pairs)[0::2]
    mindp = np.minimum.reduceat(dp_x, pairs)[0::2]
    mingq = np.minimum.reduceat(gq_x, pairs)[0::2]
    acc.worst[idx] = np.maximum(acc.worst[idx], worst)
    acc.mindp[idx] = np.minimum(acc.mindp[idx], mindp)
    acc.mingq[idx] = np.minimum(acc.mingq[idx], mingq)

    # Union coverage. gap[k]: block k starts past everything before it
    # in the run. From the first uncovered base t = reach + 1, coverage
    # continues if the first block reaching t starts at or before t, and
    # runs to the end of the blocks before the next gap.
    gap = np.zeros(len(start), dtype=np.int64)
    gap[1:] = start[1:] > pm[:-1] + 1
    gcum = np.cumsum(gap)
    reach = acc.reach[idx]
    t = reach + 1
    lo_t = np.searchsorted(pm, t, "left")
    live = (reach < e) & (lo_t < hi)
    lo_c = np.minimum(lo_t, len(start) - 1)
    live &= start[lo_c] <= t
    nxt = np.searchsorted(gcum, gcum[lo_c] + 1, "left")    # first gap after lo_t
    stop = np.minimum(nxt, hi) - 1
    new_reach = np.where(live, np.maximum(reach, pm[np.maximum(stop, 0)]), reach)
    acc.reach[idx] = new_reach


def _verdicts(chrom: str, acc: _Acc, source: str) -> Iterator[SiteDepth]:
    import numpy as np
    big = np.iinfo(np.int64).max
    for i in np.nonzero(acc.worst >= 0)[0]:
        w = int(acc.worst[i])
        full = acc.reach[i] >= acc.end[i]
        if w in (OK, UNKNOWN) and (w == UNKNOWN or not full):
            continue                         # undetermined, or a base outside every block
        dp = int(acc.mindp[i]) if acc.mindp[i] != big else 0
        gq = int(acc.mingq[i]) if acc.mingq[i] != big else None
        if w == OK:
            yield SiteDepth(chrom, int(acc.pos[i]), dp, "hom_ref", gq, "PASS", source)
        else:
            yield SiteDepth(chrom, int(acc.pos[i]), dp, "no_call", gq, REASON[w], source)


def _column(batch, name):
    i = batch.schema.get_field_index(name)
    return batch.column(i) if i >= 0 else None


def _ints(arr, fill: int):
    import numpy as np
    import pyarrow.compute as pc
    if arr is None:
        return None
    return np.asarray(pc.fill_null(arr, fill).to_numpy(zero_copy_only=False), dtype=np.int64)


def _strings(batch, name, n):
    import pyarrow as pa
    col = _column(batch, name)
    if col is None:
        return pa.nulls(n, pa.string())
    return col.cast(pa.string())


def _severities(batch, depth, gq):
    """Severity per block for one record batch, in either shape. The
    string tests run once per distinct (status, gt, filter) and the depth
    tests are vectorized: a 91M-block file is not looped over in Python."""
    import numpy as np
    import pyarrow.compute as pc
    n = batch.num_rows
    big = np.iinfo(np.int64).max
    if _column(batch, "status") is not None or _column(batch, "filter") is not None:
        st, gt, fl = (_strings(batch, c, n) for c in ("status", "gt", "filter"))
        key = pc.binary_join_element_wise(st, gt, fl, "\x1f", null_handling="replace",
                                          null_replacement="\x00")
        enc = pc.dictionary_encode(key)
        values = enc.dictionary.to_pylist()
        base = np.empty(len(values), dtype=np.int64)
        for k, v in enumerate(values):
            s_, g_, f_ = (None if x == "\x00" else x for x in v.split("\x1f"))
            base[k] = block_severity(s_, g_, f_, MIN_DEPTH, MIN_DEPTH, MIN_GQ)
        sev = base[np.asarray(enc.indices.to_numpy(zero_copy_only=False), dtype=np.int64)]
        ok = sev == OK
        no_depth = depth == big
        sev[ok & no_depth] = UNKNOWN
        sev[ok & ~no_depth & (depth < MIN_DEPTH)] = LOW_DEPTH
        sev[ok & ~no_depth & (depth >= MIN_DEPTH) & ((gq == big) | (gq < MIN_GQ))] = LOW_GQ
        return sev
    cal = _column(batch, "callable")
    mdep = _column(batch, "minimum_depth")
    gqc = _column(batch, "gq")
    cl = cal.to_pylist() if cal is not None else [None] * n
    mv = mdep.to_pylist() if mdep is not None else [None] * n
    gv = gqc.to_pylist() if gqc is not None else [None] * n
    return np.array([spec_block_severity(cl[i], mv[i], gv[i]) for i in range(n)], dtype=np.int64)


def _block_depth(batch):
    """(depth the verdict reads, depth stored) per block. The verdict reads
    the block's minimum depth: a reference block without one is
    undetermined, not rescued by its mean DP. The stored depth falls back
    to DP for the no-call and non-reference records that carry no minimum."""
    import numpy as np
    big = np.iinfo(np.int64).max
    md = _column(batch, "min_dp")
    if md is None:
        md = _column(batch, "minimum_depth")
    dp = _column(batch, "dp")
    a = _ints(md, -1)
    b = _ints(dp, -1)
    if a is None and b is None:
        none = np.full(batch.num_rows, big, dtype=np.int64)
        return none, none
    verdict = np.where((a if a is not None else b) < 0, big, a if a is not None else b)
    if a is None:
        stored = b
    elif b is None:
        stored = a
    else:
        stored = np.where(a < 0, b, a)
    return verdict, np.where(stored < 0, big, stored)


def site_depths_from_regions(path: Path | str, sites: dict, *,
                             batch_size: int = 200_000) -> Iterator[SiteDepth]:
    """Verdicts at the asserted `sites` (from `group_sites`) from a
    `callable_regions.parquet`. Streams the file in batches; memory is the
    site arrays plus one batch."""
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(str(path))
    names = set(pf.schema_arrow.names)
    if not {"chrom", "start_pos", "end_pos"} <= names:
        raise ValueError("callable_regions.parquet has no chrom/start_pos/end_pos columns")
    wanted = [c for c in ("chrom", "start_pos", "end_pos", "status", "gt", "dp", "gq", "min_dp",
                          "filter", "callable", "minimum_depth") if c in names]
    accs: dict[str, _Acc] = {}
    big = np.iinfo(np.int64).max
    for batch in pf.iter_batches(batch_size=batch_size, columns=wanted):
        if batch.num_rows == 0:
            continue
        start = _ints(_column(batch, "start_pos"), 0)
        end = _ints(_column(batch, "end_pos"), 0)
        depth, stored_depth = _block_depth(batch)
        gq_col = _column(batch, "gq")
        gq = _ints(gq_col, -1) if gq_col is not None else np.full(batch.num_rows, -1, dtype=np.int64)
        gq = np.where(gq < 0, big, gq)
        sev = _severities(batch, depth, gq)
        # Split the batch into runs of one chromosome.
        enc = pc.dictionary_encode(_column(batch, "chrom").cast(pa.string()))
        names_ = [_chrom(c) for c in enc.dictionary.to_pylist()]
        codes = np.asarray(pc.fill_null(enc.indices, -1).to_numpy(zero_copy_only=False), dtype=np.int64)
        cuts = np.concatenate(([0], np.nonzero(np.diff(codes))[0] + 1, [len(codes)]))
        for i, j in zip(cuts[:-1], cuts[1:]):
            if codes[i] < 0:
                continue
            c = names_[codes[i]]
            if c not in sites:
                continue
            acc = accs.get(c)
            if acc is None:
                acc = accs[c] = _Acc(*sites[c])
            s, e = start[i:j], end[i:j]
            if len(s) > 1 and (np.diff(s) < 0).any():
                order = np.argsort(s, kind="stable")
                _fold(acc, s[order], e[order], sev[i:j][order], stored_depth[i:j][order],
                      gq[i:j][order])
            else:
                _fold(acc, s, e, sev[i:j], stored_depth[i:j], gq[i:j])
    for c in sorted(accs):
        yield from _verdicts(c, accs[c], SOURCE_BLOCK)


# callability.parquet is a target panel (2,295 rows in a real bundle). A
# file far past that is not one, and is not read into memory: the bundle
# imports without it, with a warning.
MAX_CALLABILITY_ROWS = 1_000_000
_CALLABILITY_COLUMNS = ("chrom", "pos", "variant_id", "status", "zygosity", "depth", "dp",
                        "genotype_quality", "gq", "call_confidence", "callable", "reference_observed")


class CallabilityTooLarge(ValueError):
    pass


def site_depths_from_callability(path: Path | str, sites: dict, *,
                                 max_rows: Optional[int] = None,
                                 batch_size: int = 50_000) -> Iterator[SiteDepth]:
    """Verdicts from `callability.parquet`'s per-site rows, at asserted
    sites with no carried call there. Rows for carried alternates are the
    calls themselves (`variants.parquet` has them) and are skipped.

    Streamed: only the columns read, in batches, filtered against the
    asserted sites in Arrow before any row becomes a Python object.
    Raises CallabilityTooLarge past `max_rows`, before reading a row."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    if max_rows is None:
        max_rows = MAX_CALLABILITY_ROWS
    pf = pq.ParquetFile(str(path))
    if pf.metadata.num_rows > max_rows:
        raise CallabilityTooLarge(f"callability.parquet has {pf.metadata.num_rows:,} rows "
                                  f"(over {max_rows:,}); not read")
    names = set(pf.schema_arrow.names)
    if not {"chrom", "pos"} <= names:
        return
    cols = [c for c in _CALLABILITY_COLUMNS if c in names]
    value_sets = {c: pa.array(sites[c][0], pa.int64()) for c in sites}
    for batch in pf.iter_batches(batch_size=batch_size, columns=cols):
        if batch.num_rows == 0:
            continue
        chrom_col = batch.column(batch.schema.get_field_index("chrom")).cast(pa.string())
        pos_col = batch.column(batch.schema.get_field_index("pos")).cast(pa.int64())
        mask = None
        for v in pc.unique(chrom_col).to_pylist():
            c = _chrom(v)
            if v is None or c not in value_sets:
                continue
            m = pc.and_(pc.equal(chrom_col, v), pc.is_in(pos_col, value_set=value_sets[c]))
            mask = m if mask is None else pc.or_(mask, m)
        if mask is None:
            continue
        kept = batch.filter(pc.fill_null(mask, False))
        for r in kept.to_pylist():
            out = _callability_row(r)
            if out is not None:
                yield out


def _callability_row(r: dict) -> Optional[SiteDepth]:
    chrom = _chrom(r.get("chrom"))
    try:
        pos = int(r.get("pos"))
    except (TypeError, ValueError):
        return None
    if r.get("variant_id") or (r.get("status") or "").lower() == "carried_alt":
        return None
    if (r.get("zygosity") or "") in ("het", "hom_alt", "hemizygous"):
        return None
    depth = r.get("depth") if r.get("depth") is not None else r.get("dp")
    gq = r.get("genotype_quality") if r.get("genotype_quality") is not None else r.get("gq")
    gq = int(gq) if gq is not None else None
    conf = (r.get("call_confidence") or "").lower()
    if r.get("callable") is False:
        reason = "not_callable"
    elif not r.get("reference_observed"):
        return None
    elif depth is None:
        return None
    elif depth < MIN_DEPTH:
        reason = "low_depth"
    elif gq is None or gq < MIN_GQ:
        reason = "low_gq"
    elif conf == "low":
        reason = "low_confidence"
    else:
        return SiteDepth(chrom, pos, int(depth), "hom_ref", gq, "PASS", SOURCE_CALLABILITY)
    return SiteDepth(chrom, pos, int(depth or 0), "no_call", gq, reason, SOURCE_CALLABILITY)


def bundle_site_depths(root: Path | str, sites: Iterable[tuple[str, int, int]],
                       log=None, warnings: Optional[list] = None) -> Iterator[SiteDepth]:
    """Every verdict the bundle at `root` supports at the asserted sites.
    Block verdicts first, then per-site callability rows, which override a
    block at the same site when the caller upserts in order."""
    log = log or (lambda _m: None)
    root = Path(root)
    grouped = group_sites(sites)
    regions = root / "callable_regions.parquet"
    if regions.exists():
        yield from site_depths_from_regions(regions, grouped)
    else:
        log("callable_regions.parquet not in the bundle; no reference blocks to import")
    cal = root / "callability.parquet"
    if cal.is_file():
        try:
            yield from site_depths_from_callability(cal, grouped)
        except CallabilityTooLarge as e:
            msg = f"{e}; per-site callability skipped"
            log(f"warning: {msg}")
            if warnings is not None:
                warnings.append(msg)


def copy_line(user_id: int, s: SiteDepth) -> str:
    """One tab-separated COPY line for user_locus_depth
    (user_id, chrom, pos, depth, source, call_status, gq, filter)."""
    return "\t".join((
        str(int(user_id)),
        _copy_escape(s.chrom),
        str(int(s.pos)),
        str(int(s.depth)),
        _copy_escape(s.source),
        _copy_escape(s.call_status),
        str(int(s.gq)) if s.gq is not None else "\\N",
        _copy_escape(s.filter),
    ))


COPY_DEPTH_COLUMNS = ("user_id", "chrom", "pos", "depth", "source", "call_status", "gq", "filter")


def _emit_merged_run(chrom: str, intervals: list[tuple[int, int, int, int, Optional[int]]]) -> Iterator[CallableBlock]:
    """Resolve any overlapping blocks within a chromosome into strictly
    disjoint intervals in O(N log N) time (worst severity wins on overlap),
    then coalesce contiguous intervals that share `(call_status, filter)`.

    Each input tuple is `(start, end, severity, depth, gq)` sorted by `start`.
    """
    valid = [(s, e, sev, dp, gq) for s, e, sev, dp, gq in intervals if e >= s]
    if not valid:
        return
    # Fast path (DRAGEN gVCF blocks are disjoint and sorted).
    is_disjoint = all(valid[k][0] > valid[k - 1][1] for k in range(1, len(valid)))
    if is_disjoint:
        disjoint = valid
    else:
        # Exact O(N log N) coordinate-compressed heap sweep for arbitrary
        # overlapping/nested blocks: at each elementary span [pts[k], pts[k+1]-1],
        # highest severity wins (ties take conservative min depth / min GQ).
        pts_set: set[int] = set()
        for s, e, _sev, _dp, _gq in valid:
            pts_set.add(s)
            pts_set.add(e + 1)
        pts = sorted(pts_set)
        disjoint = []
        by_end: dict[int, list[tuple[int, int, Optional[int]]]] = {}
        by_depth: dict[int, list[tuple[int, int]]] = {}
        by_gq: dict[int, list[tuple[int, int]]] = {}
        live: dict[int, set[int]] = {}
        none_gq: dict[int, int] = {}
        idx = 0
        n = len(valid)
        for k in range(len(pts) - 1):
            seg_s = pts[k]
            seg_e = pts[k + 1] - 1
            while idx < n and valid[idx][0] <= seg_s:
                _s, e, sev, dp, gq = valid[idx]
                heapq.heappush(by_end.setdefault(sev, []), (e, idx, gq))
                heapq.heappush(by_depth.setdefault(sev, []), (dp, idx))
                if gq is None:
                    none_gq[sev] = none_gq.get(sev, 0) + 1
                else:
                    heapq.heappush(by_gq.setdefault(sev, []), (gq, idx))
                live.setdefault(sev, set()).add(idx)
                idx += 1
            for sev, end_heap in list(by_end.items()):
                act = live[sev]
                while end_heap and end_heap[0][0] < seg_s:
                    _e, dead_i, dead_gq = heapq.heappop(end_heap)
                    if dead_i in act:
                        act.remove(dead_i)
                        if dead_gq is None:
                            none_gq[sev] = max(0, none_gq.get(sev, 0) - 1)
            worst = -1
            for sev, act in live.items():
                if act and sev > worst:
                    worst = sev
            if worst < 0:
                continue
            act = live[worst]
            dp_heap = by_depth[worst]
            while dp_heap and dp_heap[0][1] not in act:
                heapq.heappop(dp_heap)
            dp = dp_heap[0][0]
            if none_gq.get(worst, 0) > 0:
                gq = None
            else:
                gq_heap = by_gq.get(worst, [])
                while gq_heap and gq_heap[0][1] not in act:
                    heapq.heappop(gq_heap)
                gq = gq_heap[0][0] if gq_heap else None
            disjoint.append((seg_s, seg_e, worst, dp, gq))

    if not disjoint:
        return

    # Coalesce adjacent/contiguous disjoint intervals with the same severity.
    cs, ce, csev, cdp, cgq = disjoint[0]
    for s, e, sev, dp, gq in disjoint[1:]:
        if s <= ce + 1 and sev == csev:
            ce = max(ce, e)
            cdp = min(cdp, dp)
            if cgq is not None and gq is not None:
                cgq = min(cgq, gq)
            elif gq is None:
                cgq = None
        else:
            yield CallableBlock(
                chrom=chrom, start_pos=cs, end_pos=ce, min_depth=cdp,
                call_status="hom_ref" if csev == OK else "no_call",
                gq=cgq, filter="PASS" if csev == OK else REASON[csev],
            )
            cs, ce, csev, cdp, cgq = s, e, sev, dp, gq
    yield CallableBlock(
        chrom=chrom, start_pos=cs, end_pos=ce, min_depth=cdp,
        call_status="hom_ref" if csev == OK else "no_call",
        gq=cgq, filter="PASS" if csev == OK else REASON[csev],
    )


def callable_blocks_from_regions(
    path: Path | str,
    *,
    batch_size: int = 200_000,
    max_blocks: Optional[int] = None,
) -> Iterator[CallableBlock]:
    """Stream `callable_regions.parquet` and yield coalesced, non-overlapping
    `CallableBlock` ranges per chromosome for `user_callable_blocks`.

    Adjacent blocks with identical `(call_status, filter)` are merged in NumPy
    within each batch and stitched across batch boundaries, collapsing ~91M raw
    DRAGEN gVCF blocks into ~3-5M compact disjoint ranges while keeping exact
    minimum depth and minimum GQ invariants. `UNKNOWN` blocks are omitted
    (undetermined). Enforces strict contig validation, 32-bit integer bounds,
    batch-size invariance, and row/block/buffer caps."""
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    if max_blocks is None:
        max_blocks = MAX_CALLABLE_BLOCKS

    pf = pq.ParquetFile(str(path))
    names = set(pf.schema_arrow.names)
    if not {"chrom", "start_pos", "end_pos"} <= names:
        raise ValueError("callable_regions.parquet has no chrom/start_pos/end_pos columns")
    wanted = [c for c in ("chrom", "start_pos", "end_pos", "status", "gt", "dp", "gq", "min_dp",
                          "filter", "callable", "minimum_depth") if c in names]
    big = np.iinfo(np.int64).max

    # Buffer the active chromosome's coalesced runs so intra-chromosome
    # overlaps across any batch_size are resolved cleanly in O(N log N) while
    # keeping peak memory bounded to one chromosome at a time on sorted DRAGEN
    # bundles.
    active_chrom: Optional[str] = None
    active_buf: list[tuple[int, int, int, int, Optional[int]]] = []
    active_out_of_order = False
    last_yielded_end: dict[str, int] = {}
    seen_chroms: set[str] = set()
    total_rows = 0
    total_emitted = 0

    def _flush_active() -> Iterator[CallableBlock]:
        nonlocal active_chrom, active_buf, active_out_of_order, total_emitted
        if active_chrom is None or not active_buf:
            active_chrom = None
            active_buf = []
            active_out_of_order = False
            return
        chrom = active_chrom
        buf = active_buf
        ooo = active_out_of_order
        active_chrom = None
        active_buf = []
        active_out_of_order = False
        if ooo:
            buf.sort(key=lambda t: (t[0], t[1]))
        prev_end = last_yielded_end.get(chrom, 0)
        if prev_end and buf[0][0] <= prev_end:
            raise ValueError(f"callable_regions.parquet has out-of-order blocks across chromosome switches on {chrom}")
        for blk in _emit_merged_run(chrom, buf):
            total_emitted += 1
            if total_emitted > max_blocks:
                raise ValueError(f"callable_regions.parquet exceeds {max_blocks:,} coalesced blocks")
            last_yielded_end[chrom] = blk.end_pos
            yield blk

    for batch in pf.iter_batches(batch_size=batch_size, columns=wanted):
        if batch.num_rows == 0:
            continue
        total_rows += batch.num_rows
        if total_rows > MAX_CALLABLE_REGION_ROWS:
            raise ValueError(f"callable_regions.parquet exceeds {MAX_CALLABLE_REGION_ROWS:,} rows")
        start = _ints(_column(batch, "start_pos"), -1)
        end = _ints(_column(batch, "end_pos"), -1)
        depth, stored_depth = _block_depth(batch)
        gq_col = _column(batch, "gq")
        gq = _ints(gq_col, -1) if gq_col is not None else np.full(batch.num_rows, -1, dtype=np.int64)
        gq = np.where((gq < 0) | (gq > MAX_INT32), big, gq)
        sev = _severities(batch, depth, gq)

        enc = pc.dictionary_encode(_column(batch, "chrom").cast(pa.string()))
        names_ = [_chrom(c) for c in enc.dictionary.to_pylist()]
        codes = np.asarray(pc.fill_null(enc.indices, -1).to_numpy(zero_copy_only=False), dtype=np.int64)
        cuts = np.concatenate(([0], np.nonzero(np.diff(codes))[0] + 1, [len(codes)]))

        for i, j in zip(cuts[:-1], cuts[1:]):
            if codes[i] < 0:
                continue
            c = names_[codes[i]]
            if not c or not _VALID_CHROM_RE.match(c):
                continue
            if c not in seen_chroms:
                if len(seen_chroms) >= MAX_CALLABLE_CHROMS:
                    raise ValueError(f"callable_regions.parquet exceeds {MAX_CALLABLE_CHROMS} contigs")
                seen_chroms.add(c)
            # Drop UNKNOWN rows and invalid/out-of-range coordinates.
            keep = (sev[i:j] != UNKNOWN) & (start[i:j] >= 1) & (end[i:j] >= start[i:j]) & (end[i:j] <= MAX_INT32)
            if not keep.any():
                continue
            s = start[i:j][keep]
            e = end[i:j][keep]
            sv = sev[i:j][keep]
            # Normalize missing depth (big) to 0 before reduceat so in-batch
            # and cross-batch coalescing agree identically.
            dp = stored_depth[i:j][keep]
            dp = np.where((dp == big) | (dp < 0), 0, np.minimum(dp, MAX_INT32))
            g = gq[i:j][keep]

            if len(s) > 1 and (np.diff(s) < 0).any():
                order = np.argsort(s, kind="stable")
                s, e, sv, dp, g = s[order], e[order], sv[order], dp[order], g[order]

            if active_chrom is not None and active_chrom != c:
                yield from _flush_active()
            active_chrom = c

            # Vectorized run-length coalescing inside this chromosome slice when
            # blocks are strictly non-overlapping (the 99.99% DRAGEN case).
            no_overlap = len(s) <= 1 or not (s[1:] <= e[:-1]).any()
            if no_overlap:
                if len(s) > 1:
                    breaks = np.nonzero((s[1:] > e[:-1] + 1) | (sv[1:] != sv[:-1]))[0] + 1
                    starts_idx = np.concatenate(([0], breaks))
                    ends_idx = np.concatenate((breaks - 1, [len(s) - 1]))
                else:
                    starts_idx = np.array([0], dtype=np.int64)
                    ends_idx = np.array([0], dtype=np.int64)
                rs = s[starts_idx]
                re = e[ends_idx]
                rsv = sv[starts_idx]
                rdp = np.minimum.reduceat(dp, starts_idx)
                rg_min = np.minimum.reduceat(g, starts_idx)
                rg_max = np.maximum.reduceat(g, starts_idx)
                rg = np.where(rg_max == big, big, rg_min)
                run_tuples = [
                    (int(rs[k]), int(re[k]), int(rsv[k]), int(rdp[k]),
                     None if int(rg[k]) == big else int(rg[k]))
                    for k in range(len(rs))
                ]
            else:
                run_tuples = [
                    (int(s[k]), int(e[k]), int(sv[k]), int(dp[k]),
                     None if int(g[k]) == big else int(g[k]))
                    for k in range(len(s))
                ]
                active_out_of_order = True

            if active_buf and run_tuples[0][0] <= active_buf[-1][1]:
                active_out_of_order = True
            active_buf.extend(run_tuples)
            if active_out_of_order and len(active_buf) > MAX_OVERLAP_BUFFER:
                raise ValueError(f"callable_regions.parquet exceeds {MAX_OVERLAP_BUFFER:,} overlapping intervals on {c}")
            if total_emitted + len(active_buf) > max_blocks + 1:
                raise ValueError(f"callable_regions.parquet exceeds {max_blocks:,} coalesced blocks")

    yield from _flush_active()


def scan_regions_for_depth_and_blocks(
    path: Path | str,
    sites: dict,
    on_block,
    *,
    batch_size: int = 200_000,
    max_blocks: Optional[int] = None,
    on_block_error=None,
) -> Iterator[SiteDepth]:
    """Single-pass scan of `callable_regions.parquet` producing both per-site
    verdicts (yielded as `SiteDepth`) and coalesced genome-wide ranges (passed
    to `on_block(CallableBlock)`).

    Produces identical verdicts to `site_depths_from_regions` and identical
    coalesced intervals to `callable_blocks_from_regions` while reading the
    Parquet file once instead of twice. When `on_block_error` is provided,
    block-side cap/ordering errors are passed to it and block emission stops
    while site-depth folding finishes cleanly.
    """
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    if max_blocks is None:
        max_blocks = MAX_CALLABLE_BLOCKS

    pf = pq.ParquetFile(str(path))
    names = set(pf.schema_arrow.names)
    if not {"chrom", "start_pos", "end_pos"} <= names:
        raise ValueError("callable_regions.parquet has no chrom/start_pos/end_pos columns")
    wanted = [c for c in ("chrom", "start_pos", "end_pos", "status", "gt", "dp", "gq", "min_dp",
                          "filter", "callable", "minimum_depth") if c in names]
    big = np.iinfo(np.int64).max

    accs: dict[str, _Acc] = {}
    blocks_enabled = True
    active_chrom: Optional[str] = None
    active_buf: list[tuple[int, int, int, int, Optional[int]]] = []
    active_out_of_order = False
    last_yielded_end: dict[str, int] = {}
    seen_chroms: set[str] = set()
    total_rows = 0
    total_emitted = 0

    def _fail_blocks(exc: Exception) -> None:
        nonlocal blocks_enabled, active_chrom, active_buf, active_out_of_order
        if on_block_error is None:
            raise exc
        blocks_enabled = False
        active_chrom = None
        active_buf = []
        active_out_of_order = False
        on_block_error(exc)

    def _flush_active() -> None:
        nonlocal active_chrom, active_buf, active_out_of_order, total_emitted
        if not blocks_enabled or active_chrom is None or not active_buf:
            active_chrom = None
            active_buf = []
            active_out_of_order = False
            return
        chrom = active_chrom
        buf = active_buf
        ooo = active_out_of_order
        active_chrom = None
        active_buf = []
        active_out_of_order = False
        if ooo:
            buf.sort(key=lambda t: (t[0], t[1]))
        prev_end = last_yielded_end.get(chrom, 0)
        if prev_end and buf[0][0] <= prev_end:
            _fail_blocks(ValueError(
                f"callable_regions.parquet has out-of-order blocks across chromosome switches on {chrom}"
            ))
            return
        for blk in _emit_merged_run(chrom, buf):
            total_emitted += 1
            if total_emitted > max_blocks:
                _fail_blocks(ValueError(
                    f"callable_regions.parquet exceeds {max_blocks:,} coalesced blocks"
                ))
                return
            last_yielded_end[chrom] = blk.end_pos
            on_block(blk)

    for batch in pf.iter_batches(batch_size=batch_size, columns=wanted):
        if batch.num_rows == 0:
            continue
        if blocks_enabled:
            total_rows += batch.num_rows
            if total_rows > MAX_CALLABLE_REGION_ROWS:
                _fail_blocks(ValueError(
                    f"callable_regions.parquet exceeds {MAX_CALLABLE_REGION_ROWS:,} rows"
                ))

        start_raw = _ints(_column(batch, "start_pos"), -1)
        end_raw = _ints(_column(batch, "end_pos"), -1)
        depth, stored_depth = _block_depth(batch)
        gq_col = _column(batch, "gq")
        gq_raw = _ints(gq_col, -1) if gq_col is not None else np.full(batch.num_rows, -1, dtype=np.int64)
        gq_site = np.where(gq_raw < 0, big, gq_raw)
        sev_site = _severities(batch, depth, gq_site)
        if blocks_enabled:
            gq_blk = np.where((gq_raw < 0) | (gq_raw > MAX_INT32), big, gq_raw)
            sev_blk = _severities(batch, depth, gq_blk) if (gq_raw > MAX_INT32).any() else sev_site

        enc = pc.dictionary_encode(_column(batch, "chrom").cast(pa.string()))
        names_ = [_chrom(c) for c in enc.dictionary.to_pylist()]
        codes = np.asarray(pc.fill_null(enc.indices, -1).to_numpy(zero_copy_only=False), dtype=np.int64)
        cuts = np.concatenate(([0], np.nonzero(np.diff(codes))[0] + 1, [len(codes)]))

        for i, j in zip(cuts[:-1], cuts[1:]):
            if codes[i] < 0:
                continue
            c = names_[codes[i]]
            # 1. Per-site depth folding (exact parity with site_depths_from_regions).
            if c in sites:
                acc = accs.get(c)
                if acc is None:
                    acc = accs[c] = _Acc(*sites[c])
                s_site = np.where(start_raw[i:j] < 0, 0, start_raw[i:j])
                e_site = np.where(end_raw[i:j] < 0, 0, end_raw[i:j])
                if len(s_site) > 1 and (np.diff(s_site) < 0).any():
                    order = np.argsort(s_site, kind="stable")
                    _fold(acc, s_site[order], e_site[order], sev_site[i:j][order],
                          stored_depth[i:j][order], gq_site[i:j][order])
                else:
                    _fold(acc, s_site, e_site, sev_site[i:j], stored_depth[i:j], gq_site[i:j])

            # 2. Coalesced genome-wide blocks (exact parity with callable_blocks_from_regions).
            if not blocks_enabled or not c or not _VALID_CHROM_RE.match(c):
                continue
            if c not in seen_chroms:
                if len(seen_chroms) >= MAX_CALLABLE_CHROMS:
                    _fail_blocks(ValueError(
                        f"callable_regions.parquet exceeds {MAX_CALLABLE_CHROMS} contigs"
                    ))
                    continue
                seen_chroms.add(c)
            keep = (
                (sev_blk[i:j] != UNKNOWN)
                & (start_raw[i:j] >= 1)
                & (end_raw[i:j] >= start_raw[i:j])
                & (end_raw[i:j] <= MAX_INT32)
            )
            if not keep.any():
                continue
            s = start_raw[i:j][keep]
            e = end_raw[i:j][keep]
            sv = sev_blk[i:j][keep]
            dp = stored_depth[i:j][keep]
            dp = np.where((dp == big) | (dp < 0), 0, np.minimum(dp, MAX_INT32))
            g = gq_blk[i:j][keep]

            if len(s) > 1 and (np.diff(s) < 0).any():
                order = np.argsort(s, kind="stable")
                s, e, sv, dp, g = s[order], e[order], sv[order], dp[order], g[order]

            if active_chrom is not None and active_chrom != c:
                _flush_active()
                if not blocks_enabled:
                    continue
            active_chrom = c

            no_overlap = len(s) <= 1 or not (s[1:] <= e[:-1]).any()
            if no_overlap:
                if len(s) > 1:
                    breaks = np.nonzero((s[1:] > e[:-1] + 1) | (sv[1:] != sv[:-1]))[0] + 1
                    starts_idx = np.concatenate(([0], breaks))
                    ends_idx = np.concatenate((breaks - 1, [len(s) - 1]))
                else:
                    starts_idx = np.array([0], dtype=np.int64)
                    ends_idx = np.array([0], dtype=np.int64)
                rs = s[starts_idx]
                re = e[ends_idx]
                rsv = sv[starts_idx]
                rdp = np.minimum.reduceat(dp, starts_idx)
                rg_min = np.minimum.reduceat(g, starts_idx)
                rg_max = np.maximum.reduceat(g, starts_idx)
                rg = np.where(rg_max == big, big, rg_min)
                run_tuples = [
                    (int(rs[k]), int(re[k]), int(rsv[k]), int(rdp[k]),
                     None if int(rg[k]) == big else int(rg[k]))
                    for k in range(len(rs))
                ]
            else:
                run_tuples = [
                    (int(s[k]), int(e[k]), int(sv[k]), int(dp[k]),
                     None if int(g[k]) == big else int(g[k]))
                    for k in range(len(s))
                ]
                active_out_of_order = True

            if active_buf and run_tuples[0][0] <= active_buf[-1][1]:
                active_out_of_order = True
            active_buf.extend(run_tuples)
            if active_out_of_order and len(active_buf) > MAX_OVERLAP_BUFFER:
                _fail_blocks(ValueError(
                    f"callable_regions.parquet exceeds {MAX_OVERLAP_BUFFER:,} overlapping intervals on {c}"
                ))
                continue
            if total_emitted + len(active_buf) > max_blocks + 1:
                _fail_blocks(ValueError(
                    f"callable_regions.parquet exceeds {max_blocks:,} coalesced blocks"
                ))
                continue

    _flush_active()
    for c in sorted(accs):
        yield from _verdicts(c, accs[c], SOURCE_BLOCK)


def block_copy_line(user_id: int, b: CallableBlock) -> str:
    """One tab-separated COPY line for user_callable_blocks."""
    if not _VALID_CHROM_RE.match(b.chrom):
        raise ValueError(f"invalid chromosome name for user_callable_blocks: {b.chrom!r}")
    return "\t".join((
        str(int(user_id)),
        _copy_escape(b.chrom),
        str(int(b.start_pos)),
        str(int(b.end_pos)),
        str(int(b.min_depth)),
        str(int(b.gq)) if b.gq is not None else "\\N",
        _copy_escape(b.call_status),
        _copy_escape(b.filter),
        _copy_escape(b.source),
    ))


def tabix_block_line(b: CallableBlock) -> str:
    """One 1-based tab-separated line for `bgzip` + `tabix -s 1 -b 2 -e 3`
    (chrom, start_pos, end_pos, min_depth, gq, call_status, filter, source)."""
    if not _VALID_CHROM_RE.match(b.chrom):
        raise ValueError(f"invalid chromosome name for callable blocks tabix: {b.chrom!r}")
    return "\t".join((
        _copy_escape(b.chrom),
        str(int(b.start_pos)),
        str(int(b.end_pos)),
        str(int(b.min_depth)),
        str(int(b.gq)) if b.gq is not None else "",
        _copy_escape(b.call_status),
        _copy_escape(b.filter),
        _copy_escape(b.source),
    ))


COPY_BLOCK_COLUMNS = (
    "user_id", "chrom", "start_pos", "end_pos", "min_depth", "gq",
    "call_status", "filter", "source",
)
